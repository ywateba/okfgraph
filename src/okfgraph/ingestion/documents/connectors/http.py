"""
Authenticated HTTP / HTTPS document connector for OKFGraph.
Supports Bearer token, Basic auth, API-Key header, or custom headers over a configured list of URLs.
"""

from __future__ import annotations

import base64
import hashlib
import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, Iterator
from urllib.parse import unquote, urlparse

from okfgraph.core.security import (
    SecurityError,
    is_disallowed_ip,
    redact_url,
    stream_download_to_file,
    validate_outbound_url,
)
from okfgraph.ingestion.documents.base import (
    DocumentConnector,
    DocumentConnectorError,
    RemoteDocument,
    sanitize_doc_filename,
)


def _parse_http_date(val: str | None) -> str | None:
    if not val:
        return None
    try:
        dt = parsedate_to_datetime(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


class HttpDocumentConnector(DocumentConnector):
    """Connector for downloading documents from authenticated HTTP/HTTPS endpoints."""

    type_name: ClassVar[str] = "http"
    allow_private_ips: bool = False

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth)
        raw_urls = self.options.get("urls") or []
        if isinstance(raw_urls, str):
            raw_urls = [raw_urls]
        self.urls: list[dict[str, str]] = []
        for entry in raw_urls:
            if isinstance(entry, str) and entry.strip():
                self.urls.append({"url": entry.strip()})
            elif isinstance(entry, dict) and entry.get("url"):
                self.urls.append({
                    "url": str(entry["url"]).strip(),
                    "name": str(entry.get("name") or "").strip(),
                })
        self.custom_headers: dict[str, str] = {
            str(k): str(v) for k, v in (self.options.get("headers") or {}).items()
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["urls"],
            "optional_options": ["headers", "max_file_size_mb", "allow_private_ips", "allow_insecure_http", "timeout", "max_retries"],
            "auth": ["token (Bearer)", "username + password (Basic)", "api_key (+ api_key_header)"],
            "description": "Authenticated HTTP/HTTPS document downloader supporting Bearer, Basic, and API-key headers.",
        }

    def _precheck_url_policy(self, url: str, headers: dict[str, str]) -> None:
        has_auth = self._has_credentials(headers)
        parsed = urlparse(url)
        host = parsed.hostname or ""
        # Always enforce scheme + literal private/IMDS IP check prior to any network/mock call
        try:
            validate_outbound_url(
                url,
                has_auth=has_auth,
                allow_insecure_http=self.allow_insecure_http,
                allow_private_ips=True,
            )
            if not self.allow_private_ips and host:
                try:
                    import ipaddress
                    ipaddress.ip_address(host)
                    if is_disallowed_ip(host):
                        raise SecurityError(
                            f"Outbound URL blocked by SSRF policy (private/loopback/link-local IP '{host}')."
                        )
                except ValueError:
                    pass
        except SecurityError as exc:
            raise DocumentConnectorError(str(exc)) from exc

    def _headers(self) -> dict[str, str]:
        headers = dict(self.custom_headers)
        token = str(self.auth.get("token") or "").strip()
        username = str(self.auth.get("username") or "").strip()
        password = str(self.auth.get("password") or "").strip()
        api_key = str(self.auth.get("api_key") or "").strip()
        api_key_header = str(self.auth.get("api_key_header") or "X-API-Key").strip()

        if token:
            headers.setdefault("Authorization", f"Bearer {token}")
        elif username or password:
            encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            headers.setdefault("Authorization", f"Basic {encoded}")
        if api_key:
            headers.setdefault(api_key_header, api_key)
        return headers

    def test_connection(self) -> None:
        if not self.urls:
            raise DocumentConnectorError(f"HTTP connector '{self.source_name}' requires 'options.urls'.")
        first_url = self.urls[0]["url"]
        headers = self._headers()
        self._precheck_url_policy(first_url, headers)
        resp = self.request_with_retry("HEAD", first_url, headers=headers)
        if resp.status_code == 405:
            resp = self.get_with_retry(first_url, headers=headers)
        if resp.status_code >= 400:
            raise DocumentConnectorError(
                f"HTTP connection test failed for '{redact_url(first_url)}': HTTP {resp.status_code}"
            )

    def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
        headers = self._headers()
        since_utc = None
        if since is not None:
            since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)

        for entry in self.urls:
            url = entry["url"]
            self._precheck_url_policy(url, headers)
            doc_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            parsed = urlparse(url)
            inferred_name = unquote(os.path.basename(parsed.path)) or f"doc_{doc_id}.txt"
            name = sanitize_doc_filename(entry.get("name") or inferred_name)

            etag: str | None = None
            modified_at: str | None = None
            mime_type: str | None = None
            try:
                head = self.request_with_retry("HEAD", url, headers=headers)
                if head.status_code < 400:
                    etag = head.headers.get("ETag")
                    modified_at = _parse_http_date(head.headers.get("Last-Modified"))
                    mime_type = head.headers.get("Content-Type")
            except DocumentConnectorError:
                raise
            except Exception as exc:
                if isinstance(exc, PermissionError) or "SSRF" in str(exc) or "insecure HTTP" in str(exc):
                    raise DocumentConnectorError(str(exc)) from exc

            if since_utc is not None and modified_at:
                try:
                    mod_dt = datetime.fromisoformat(modified_at.replace("Z", "+00:00"))
                    if mod_dt < since_utc:
                        continue
                except ValueError:
                    pass

            yield RemoteDocument(
                id=doc_id,
                name=name,
                source=self.source_name,
                system="http",
                modified_at=modified_at,
                etag=etag,
                web_url=redact_url(url),
                mime_type=mime_type,
                download_url=url,
            )

    def download(self, doc: RemoteDocument, dest_path: str) -> str:
        url = doc.download_url or doc.web_url
        if not url:
            raise DocumentConnectorError(f"HTTP document '{doc.name}' has no download URL.")
        headers = self._headers()
        self._precheck_url_policy(url, headers)
        resp = self.get_with_retry(url, headers=headers, stream=True)
        if resp.status_code != 200:
            raise DocumentConnectorError(
                f"HTTP download failed for '{redact_url(url)}': HTTP {resp.status_code} {resp.text[:200]}"
            )
        try:
            return stream_download_to_file(resp, dest_path, max_bytes=self.max_file_size_bytes)
        except SecurityError as exc:
            raise DocumentConnectorError(str(exc)) from exc
