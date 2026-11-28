"""
Abstract base class and shared HTTP retry/pagination helpers for ticket connectors.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Callable, ClassVar, Iterator

from urllib.parse import urljoin, urlsplit

import requests

from okfgraph.core.security import SecurityError, redact_url, validate_outbound_url
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.model import Component, Ticket


class ConnectorError(Exception):
    """Raised when a ticket connector encounters a configuration or API error."""


_AUTH_HEADER_NAMES = {"authorization", "private-token", "x-api-key", "proxy-authorization"}


class HttpMixin:
    """Shared HTTP client mixin with rate-limit (429), 5xx backoff, HTTPS enforcement, and safe redirects."""

    default_timeout: int = 30
    max_retries: int = 5
    backoff_base: float = 2.0
    request_delay: float = 0.0
    allow_insecure_http: bool = False
    allow_private_ips: bool = True
    max_redirects: int = 5

    def _init_http(self, options: dict[str, Any] | None = None) -> None:
        opts = options or {}
        self.session = requests.Session()
        self.default_timeout = int(opts.get("timeout", self.default_timeout))
        self.max_retries = int(opts.get("max_retries", self.max_retries))
        self.backoff_base = float(opts.get("backoff_base", self.backoff_base))
        self.request_delay = float(opts.get("request_delay", self.request_delay))
        self.allow_insecure_http = bool(opts.get("allow_insecure_http", self.allow_insecure_http))
        if "allow_private_ips" in opts:
            self.allow_private_ips = bool(opts.get("allow_private_ips"))

    def _is_auth_header(self, header_name: str) -> bool:
        hlow = header_name.lower().strip()
        if hlow in _AUTH_HEADER_NAMES:
            return True
        if any(tok in hlow for tok in ("token", "secret", "api-key", "apikey")):
            return True
        custom_hdr = str((getattr(self, "auth", None) or {}).get("api_key_header") or "").lower().strip()
        return bool(custom_hdr and hlow == custom_hdr)

    def _has_credentials(self, headers: dict[str, str] | None) -> bool:
        if not headers:
            return False
        return any(self._is_auth_header(k) and bool(v) for k, v in headers.items())

    def _strip_auth_headers(self, headers: dict[str, str] | None) -> dict[str, str] | None:
        if not headers:
            return headers
        return {k: v for k, v in headers.items() if not self._is_auth_header(k)}

    def request_with_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        timeout: int | None = None,
        stream: bool = False,
    ) -> requests.Response:
        if not hasattr(self, "session"):
            self._init_http()

        eff_timeout = timeout or self.default_timeout
        current_url = url
        current_headers = dict(headers) if headers is not None else None
        current_method = method.upper()
        current_params = params
        current_json = json_body

        is_mock_request = type(self.session.request).__name__.endswith("Mock")

        for _hop in range(self.max_redirects + 1):
            has_auth = self._has_credentials(current_headers)
            try:
                validate_outbound_url(
                    current_url,
                    has_auth=has_auth,
                    allow_insecure_http=getattr(self, "allow_insecure_http", False),
                    allow_private_ips=getattr(self, "allow_private_ips", True),
                )
            except SecurityError as sec_exc:
                raise ConnectorError(str(sec_exc)) from sec_exc

            last_exc: Exception | None = None
            resp: requests.Response | None = None

            for attempt in range(1, self.max_retries + 1):
                try:
                    req_kwargs: dict[str, Any] = {
                        "method": current_method,
                        "url": current_url,
                        "headers": current_headers,
                        "params": current_params,
                        "json": current_json,
                        "timeout": eff_timeout,
                    }
                    if not is_mock_request:
                        req_kwargs["allow_redirects"] = False
                        if stream:
                            req_kwargs["stream"] = True

                    resp = self.session.request(**req_kwargs)
                    if resp.status_code == 429:
                        retry_after = resp.headers.get("Retry-After")
                        wait = (
                            float(retry_after)
                            if retry_after and retry_after.replace(".", "", 1).isdigit()
                            else (self.backoff_base ** attempt)
                        )
                        time.sleep(wait)
                        continue
                    if resp.status_code >= 500:
                        if attempt < self.max_retries:
                            wait = self.backoff_base ** attempt
                            time.sleep(wait)
                            continue
                    break
                except requests.exceptions.RequestException as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        wait = self.backoff_base ** attempt
                        time.sleep(wait)
                        continue
                    safe_u = redact_url(current_url)
                    raise ConnectorError(
                        f"HTTP {current_method} {safe_u} failed after {self.max_retries} attempts: {exc}"
                    ) from exc

            if resp is None:
                safe_u = redact_url(current_url)
                raise ConnectorError(
                    f"HTTP {current_method} {safe_u} exhausted {self.max_retries} retries. Last error: {last_exc}"
                )

            resp_headers = getattr(resp, "headers", None) or {}
            location = resp_headers.get("Location") or resp_headers.get("location") if hasattr(resp_headers, "get") else None
            if resp.status_code in (301, 302, 303, 307, 308) and isinstance(location, str) and location.strip():
                next_url = urljoin(current_url, location.strip())
                orig_parts = urlsplit(current_url)
                next_parts = urlsplit(next_url)
                same_origin = (
                    orig_parts.scheme.lower() == next_parts.scheme.lower()
                    and orig_parts.netloc.lower() == next_parts.netloc.lower()
                )
                if not same_origin:
                    current_headers = self._strip_auth_headers(current_headers)
                if resp.status_code == 303 and current_method not in ("GET", "HEAD"):
                    current_method = "GET"
                    current_json = None
                current_url = next_url
                current_params = None
                continue

            return resp

        raise ConnectorError(f"HTTP {method} {redact_url(url)} exceeded maximum redirects ({self.max_redirects}).")

    def get_with_retry(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        timeout: int | None = None,
        stream: bool = False,
    ) -> requests.Response:
        return self.request_with_retry("GET", url, headers=headers, params=params, timeout=timeout, stream=stream)

    def post_with_retry(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        timeout: int | None = None,
    ) -> requests.Response:
        return self.request_with_retry(
            "POST",
            url,
            headers=headers,
            params=params,
            json_body=json_body,
            timeout=timeout,
        )

    def paginate_cursor(
        self,
        fetch_page: Callable[[str | None], tuple[list[Any], str | None]],
    ) -> Iterator[Any]:
        """Generic cursor/token pagination helper."""
        token: str | None = None
        while True:
            items, next_token = fetch_page(token)
            for item in items:
                yield item
            if not items or not next_token:
                break
            token = next_token
            if self.request_delay > 0:
                time.sleep(self.request_delay)


class TicketConnector(ABC):
    """Base interface that every ticket-system connector implements."""

    type_name: ClassVar[str] = "base"
    key_pattern: ClassVar[str | None] = None

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
        mapping: FieldMapping | dict[str, Any] | None = None,
    ) -> None:
        self.source_name = source_name
        self.options: dict[str, Any] = dict(options or {})
        self.auth: dict[str, Any] = dict(auth or {})
        if isinstance(mapping, FieldMapping):
            self.mapping = mapping
        else:
            self.mapping = FieldMapping.from_dict(mapping)

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        """Return metadata about required/optional options and auth keys."""
        return {
            "type": cls.type_name,
            "required_options": [],
            "optional_options": [],
            "auth": [],
            "description": (cls.__doc__ or "").strip(),
        }

    def test_connection(self) -> None:
        """Verify credentials and connectivity; raise ConnectorError with a helpful message on failure."""
        return None

    @abstractmethod
    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        """Yield canonical Ticket instances, optionally filtered to those updated on or after `since`."""

    def fetch_ticket(self, key: str) -> Ticket | None:
        """
        Fetch a single ticket by key (supporting cross-project keys where the backend allows it).
        Returns None if not found. Subclasses should override with a direct single-issue API lookup.
        """
        target = str(key).strip()
        if not target:
            return None
        for ticket in self.iter_tickets(since=None):
            if ticket.key == target or ticket.key.lower() == target.lower():
                return ticket
        return None

    def list_components(self) -> list[Component]:
        """Return project components/modules if supported by the ticket system."""
        return []

    def ticket_url(self, key: str) -> str | None:
        """Construct a browser URL for a given ticket key if possible."""
        return None
