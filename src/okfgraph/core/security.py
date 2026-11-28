"""
Shared stdlib-only security primitives for OKFGraph:
- Filesystem path confinement & sensitive-file denylist
- URL credential/token redaction
- Outbound URL scheme & SSRF IP-range validation
- Bounded streaming downloads & ZIP/Office archive bomb protection
- Rendered HTML XSS sanitization
"""

from __future__ import annotations

import html
import ipaddress
import os
import re
import socket
import zipfile
from html.parser import HTMLParser
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class SecurityError(PermissionError):
    """Raised when a security policy check (path confinement, SSRF, size cap, etc.) fails."""


_SENSITIVE_EXACT_NAMES = {
    ".env",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "credentials.json",
    ".sync_state.json",
}

_SAFE_ENV_TEMPLATES = {
    ".env.example",
    ".env.sample",
    ".env.template",
}

_SENSITIVE_EXTENSIONS = (
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".kdbx",
    ".bak",
    ".remote_meta.json",
)

_SENSITIVE_DIR_SEGMENTS = {
    ".git",
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
}

_SENSITIVE_QUERY_KEYWORDS = (
    "token",
    "secret",
    "password",
    "passwd",
    "pwd",
    "sig",
    "signature",
    "key",
    "apikey",
    "api_key",
    "auth",
    "credential",
    "code",
)

_SENSITIVE_EXACT_QUERY_KEYS = {
    "sp",
    "sv",
    "se",
    "sr",
    "st",
    "spr",
}


def ensure_within_directory(path: str, allowed_roots: Iterable[str]) -> str:
    """
    Resolve `path` (following symlinks) and verify it resides within at least one directory
    in `allowed_roots`. Returns the resolved real path or raises `SecurityError`.
    """
    if not path or not str(path).strip():
        raise SecurityError("Empty path is not allowed.")

    real_target = os.path.realpath(path)
    valid_roots = [os.path.realpath(r) for r in allowed_roots if r and str(r).strip()]
    if not valid_roots:
        raise SecurityError("No allowed root directories configured for path check.")

    for real_root in valid_roots:
        try:
            common = os.path.commonpath([real_target, real_root])
        except ValueError:
            # Different drive letters on Windows
            continue
        if os.path.normcase(common) == os.path.normcase(real_root):
            return real_target

    raise SecurityError(f"Access denied: path '{path}' escapes allowed workspace directories.")


def is_sensitive_file(path: str) -> bool:
    """Return True if `path` points to a secret, key, backup, or credential file."""
    if not path:
        return False
    norm = path.replace("\\", "/")
    parts = [p.lower() for p in norm.split("/") if p]
    if not parts:
        return False

    if any(seg in _SENSITIVE_DIR_SEGMENTS for seg in parts[:-1]):
        return True

    base = parts[-1]
    if base in _SAFE_ENV_TEMPLATES:
        return False
    if base in _SENSITIVE_EXACT_NAMES:
        return True
    if base.startswith(".env."):
        return True
    if any(base.endswith(ext) for ext in _SENSITIVE_EXTENSIONS):
        return True
    return False


def redact_url(url: str | None, *, strip_all_query: bool = False) -> str | None:
    """
    Remove userinfo (`user:pass@`), fragments, and sensitive query parameters from `url`
    so it can be safely persisted in metadata or logged in error messages.
    """
    if not url:
        return url
    raw = str(url).strip()
    if not raw:
        return raw

    try:
        parts = urlsplit(raw)
    except Exception:
        return "<redacted-url>"

    # Strip user:pass@ from netloc
    netloc = parts.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]

    if strip_all_query or not parts.query:
        new_query = ""
    else:
        redacted_pairs: list[tuple[str, str]] = []
        for k, v in parse_qsl(parts.query, keep_blank_values=True):
            k_low = k.lower().strip()
            if k_low in _SENSITIVE_EXACT_QUERY_KEYS or any(kw in k_low for kw in _SENSITIVE_QUERY_KEYWORDS):
                redacted_pairs.append((k, "REDACTED"))
            else:
                redacted_pairs.append((k, v))
        new_query = urlencode(redacted_pairs)

    return urlunsplit((parts.scheme, netloc, parts.path, new_query, ""))


def is_disallowed_ip(ip_str: str) -> bool:
    """Return True if `ip_str` is loopback, private, link-local (IMDS), multicast, or unspecified."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_outbound_url(
    url: str,
    *,
    has_auth: bool = False,
    allow_insecure_http: bool = False,
    allow_private_ips: bool = True,
) -> None:
    """
    Validate an outbound HTTP(S) request URL:
    1. Only `http` and `https` schemes are allowed.
    2. Plain `http://` is rejected when `has_auth=True` unless `allow_insecure_http=True`.
    3. When `allow_private_ips=False`, resolves hostname and blocks loopback, RFC1918,
       and cloud metadata (`169.254.169.254`) addresses to prevent SSRF.
    """
    if not url or not str(url).strip():
        raise SecurityError("Outbound URL cannot be empty.")

    parts = urlsplit(str(url).strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise SecurityError(f"Unsupported URL scheme '{scheme or 'none'}': only http/https are permitted.")

    hostname = parts.hostname
    if not hostname:
        raise SecurityError("Outbound URL is missing a valid hostname.")

    if scheme == "http" and has_auth and not allow_insecure_http:
        raise SecurityError(
            f"Refusing to send credentials over insecure HTTP to '{redact_url(url)}'. "
            "Use https:// or explicitly set options.allow_insecure_http: true for trusted local testing."
        )

    if not allow_private_ips:
        # Check literal IP first
        try:
            ipaddress.ip_address(hostname)
            is_literal = True
        except ValueError:
            is_literal = False

        if is_literal:
            if is_disallowed_ip(hostname):
                raise SecurityError(
                    f"Outbound URL blocked by SSRF policy (private/loopback/link-local IP '{hostname}'). "
                    "Set options.allow_private_ips: true only for trusted internal hosts."
                )
            return

        try:
            addr_infos = socket.getaddrinfo(hostname, None)
        except socket.gaierror as exc:
            raise SecurityError(f"Could not resolve hostname '{hostname}': {exc}") from exc

        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            resolved_ip = str(sockaddr[0])
            if is_disallowed_ip(resolved_ip):
                raise SecurityError(
                    f"Outbound URL host '{hostname}' resolved to disallowed internal IP '{resolved_ip}'. "
                    "Set options.allow_private_ips: true only for trusted internal hosts."
                )


def stream_download_to_file(
    resp: Any,
    dest_path: str,
    *,
    max_bytes: int = 50 * 1024 * 1024,
    chunk_size: int = 65536,
) -> str:
    """
    Safely write an HTTP response body to `dest_path` enforcing `max_bytes`.
    Cleans up any temporary file if the byte limit is exceeded.
    """
    headers = getattr(resp, "headers", None) or {}
    if isinstance(headers, dict) or hasattr(headers, "get"):
        cl = headers.get("Content-Length") or headers.get("content-length")
        if cl is not None and str(cl).isdigit() and int(cl) > max_bytes:
            raise SecurityError(
                f"Remote file Content-Length ({int(cl)} bytes) exceeds limit ({max_bytes} bytes)."
            )

    abs_dest = os.path.abspath(dest_path)
    os.makedirs(os.path.dirname(abs_dest), exist_ok=True)
    tmp_path = f"{abs_dest}.{os.getpid()}.tmp"

    total = 0
    try:
        iter_fn = getattr(resp, "iter_content", None)
        raw_content = getattr(resp, "content", None)

        chunks: Iterable[bytes] | None = None
        if callable(iter_fn):
            candidate = iter_fn(chunk_size=chunk_size)
            # Handle unittest.mock MagicMock objects where iter_content() wasn't configured
            if hasattr(candidate, "__iter__") and not type(candidate).__name__.endswith("Mock"):
                chunks = candidate

        if chunks is None:
            if isinstance(raw_content, (bytes, bytearray)):
                chunks = [bytes(raw_content)]
            else:
                chunks = []

        with open(tmp_path, "wb") as f:
            for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise SecurityError(
                        f"Download aborted: size exceeded maximum limit of {max_bytes} bytes."
                    )
                f.write(chunk)

        os.replace(tmp_path, abs_dest)
        return abs_dest
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def check_zip_archive_safety(
    file_path: str,
    *,
    max_uncompressed_bytes: int = 100 * 1024 * 1024,
    max_ratio: float = 100.0,
    max_entries: int = 5000,
) -> None:
    """
    Inspect a `.docx` / `.pptx` / `.zip` archive before parsing to defend against
    zip bombs (excessive uncompressed size or compression ratio) and zip-slip entries.
    """
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise SecurityError(
                    f"Archive '{os.path.basename(file_path)}' contains {len(infos)} entries (limit: {max_entries})."
                )
            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                norm_name = info.filename.replace("\\", "/")
                if norm_name.startswith("/") or ".." in norm_name.split("/"):
                    raise SecurityError(
                        f"Archive '{os.path.basename(file_path)}' contains unsafe path '{info.filename}'."
                    )
                total_uncompressed += max(0, int(info.file_size))
                total_compressed += max(0, int(info.compress_size))
                if total_uncompressed > max_uncompressed_bytes:
                    raise SecurityError(
                        f"Archive '{os.path.basename(file_path)}' uncompressed size exceeds {max_uncompressed_bytes} bytes."
                    )
            if total_compressed > 1024 and (total_uncompressed / total_compressed) > max_ratio:
                raise SecurityError(
                    f"Archive '{os.path.basename(file_path)}' compression ratio exceeds {max_ratio}:1."
                )
    except zipfile.BadZipFile as exc:
        raise SecurityError(f"Invalid or corrupted Office/ZIP archive '{os.path.basename(file_path)}': {exc}") from exc


# ── HTML Sanitizer for Exported Documentation Portal ─────────────────────────

_DROP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "applet"}
_STRIP_ONLY_TAGS = {"form", "input", "button", "textarea", "select", "base", "meta", "link"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_URL_ATTRS = {"href", "src", "action", "formaction", "xlink:href", "poster"}
_UNSAFE_URL_SCHEME_RE = re.compile(r"^\s*(?:javascript|vbscript|data\s*:\s*text/html)\s*:", re.IGNORECASE)


class _SafeDocHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._drop_depth: int = 0

    def _clean_attrs(self, attrs: list[tuple[str, str | None]]) -> str:
        rendered: list[str] = []
        for raw_name, raw_val in attrs:
            if not raw_name:
                continue
            name_low = raw_name.lower().strip()
            if name_low.startswith("on") or name_low in ("srcdoc", "formaction"):
                continue
            if raw_val is None:
                rendered.append(raw_name)
                continue
            val = raw_val
            if name_low in _URL_ATTRS and _UNSAFE_URL_SCHEME_RE.match(val):
                val = "#"
            rendered.append(f'{raw_name}="{html.escape(val, quote=True)}"')
        return (" " + " ".join(rendered)) if rendered else ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tlow = tag.lower()
        if tlow in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or tlow in _STRIP_ONLY_TAGS:
            return
        attr_str = self._clean_attrs(attrs)
        self._out.append(f"<{tag}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tlow = tag.lower()
        if tlow in _DROP_CONTENT_TAGS or self._drop_depth > 0 or tlow in _STRIP_ONLY_TAGS:
            return
        attr_str = self._clean_attrs(attrs)
        self._out.append(f"<{tag}{attr_str} />")

    def handle_endtag(self, tag: str) -> None:
        tlow = tag.lower()
        if tlow in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or tlow in _STRIP_ONLY_TAGS or tlow in _VOID_TAGS:
            return
        self._out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._drop_depth == 0:
            self._out.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._out.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        # Strip HTML comments from rendered output
        return

    def get_html(self) -> str:
        return "".join(self._out)


def sanitize_rendered_html(raw_html: str) -> str:
    """Sanitize rendered Markdown HTML, stripping scripts, dangerous embeds, `on*` handlers, and `javascript:` URLs."""
    if not raw_html:
        return ""
    parser = _SafeDocHTMLSanitizer()
    parser.feed(raw_html)
    parser.close()
    return parser.get_html()
