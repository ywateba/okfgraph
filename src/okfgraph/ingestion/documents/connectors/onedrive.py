"""
OneDrive & SharePoint (Microsoft Graph REST API) document connector for OKFGraph.
Supports direct bearer token or Azure AD client-credentials OAuth2 flow.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator
from urllib.parse import quote

from okfgraph.core.security import SecurityError, redact_url, stream_download_to_file
from okfgraph.ingestion.documents.base import (
    DocumentConnector,
    DocumentConnectorError,
    RemoteDocument,
    sanitize_doc_filename,
)
from okfgraph.tickets.model import parse_datetime

_DEFAULT_EXTENSIONS = (".docx", ".pptx", ".md", ".txt")


class OneDriveConnector(DocumentConnector):
    """Connector for OneDrive and SharePoint document libraries via Microsoft Graph API."""

    type_name: ClassVar[str] = "onedrive"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth)
        self.graph_url = str(self.options.get("graph_url") or "https://graph.microsoft.com/v1.0").rstrip("/")
        self.drive_id = str(self.options.get("drive_id") or "").strip()
        self.site_id = str(self.options.get("site_id") or "").strip()
        self.folder_path = str(self.options.get("folder_path") or "").strip().strip("/")
        raw_exts = self.options.get("extensions") or list(_DEFAULT_EXTENSIONS)
        self.extensions = tuple(str(e).lower() for e in raw_exts)
        self._cached_token: str | None = None

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": [],
            "optional_options": ["drive_id", "site_id", "folder_path", "extensions", "graph_url"],
            "auth": ["token (Bearer) OR tenant_id + client_id + client_secret"],
            "description": "Microsoft OneDrive / SharePoint document connector via Microsoft Graph REST API.",
        }

    def _get_access_token(self) -> str:
        token = str(self.auth.get("token") or self.auth.get("access_token") or "").strip()
        if token:
            return token
        if self._cached_token:
            return self._cached_token

        tenant_id = str(self.auth.get("tenant_id") or "").strip()
        client_id = str(self.auth.get("client_id") or "").strip()
        client_secret = str(self.auth.get("client_secret") or "").strip()
        if tenant_id and client_id and client_secret:
            token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
            resp = self.session.post(
                token_url,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": "https://graph.microsoft.com/.default",
                    "grant_type": "client_credentials",
                },
                timeout=self.default_timeout,
            )
            if resp.status_code != 200:
                raise DocumentConnectorError(
                    f"OneDrive OAuth2 token exchange failed: HTTP {resp.status_code} {resp.text[:200]}"
                )
            data = resp.json()
            self._cached_token = str(data.get("access_token") or "")
            if not self._cached_token:
                raise DocumentConnectorError("OneDrive OAuth2 response did not contain 'access_token'.")
            return self._cached_token

        raise DocumentConnectorError(
            f"OneDrive connector '{self.source_name}' requires 'auth.token' or "
            "('auth.tenant_id', 'auth.client_id', 'auth.client_secret')."
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._get_access_token()}",
            "Accept": "application/json",
        }

    def _drive_prefix(self) -> str:
        if self.drive_id:
            return f"{self.graph_url}/drives/{self.drive_id}"
        if self.site_id:
            return f"{self.graph_url}/sites/{self.site_id}/drive"
        return f"{self.graph_url}/me/drive"

    def _children_url(self) -> str:
        prefix = self._drive_prefix()
        if self.folder_path:
            encoded = quote(self.folder_path, safe="/")
            return f"{prefix}/root:/{encoded}:/children"
        return f"{prefix}/root/children"

    def test_connection(self) -> None:
        url = self._drive_prefix()
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code != 200:
            raise DocumentConnectorError(
                f"OneDrive connection test failed for '{self.source_name}' ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )

    def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
        url: str | None = self._children_url()
        headers = self._headers()
        since_utc = None
        if since is not None:
            since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)

        while url:
            resp = self.get_with_retry(url, headers=headers)
            if resp.status_code != 200:
                raise DocumentConnectorError(
                    f"OneDrive listing failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                )
            data = resp.json()
            for item in data.get("value") or []:
                if not isinstance(item, dict) or "file" not in item:
                    continue
                raw_name = str(item.get("name") or "")
                if not raw_name.lower().endswith(self.extensions):
                    continue

                mod_str = item.get("lastModifiedDateTime")
                if since_utc is not None and mod_str:
                    mod_dt = parse_datetime(mod_str)
                    if mod_dt is not None and mod_dt < since_utc:
                        continue

                last_mod_by = ((item.get("lastModifiedBy") or {}).get("user") or {})
                author = last_mod_by.get("displayName") or last_mod_by.get("email") if isinstance(last_mod_by, dict) else None
                mime = (item.get("file") or {}).get("mimeType")

                yield RemoteDocument(
                    id=str(item["id"]),
                    name=sanitize_doc_filename(raw_name),
                    source=self.source_name,
                    system="onedrive",
                    modified_at=mod_str,
                    created_at=item.get("createdDateTime"),
                    etag=item.get("eTag") or item.get("cTag"),
                    author=author,
                    web_url=item.get("webUrl"),
                    mime_type=mime,
                    download_url=item.get("@microsoft.graph.downloadUrl"),
                )

            url = data.get("@odata.nextLink")

    def download(self, doc: RemoteDocument, dest_path: str) -> str:
        if doc.download_url:
            resp = self.get_with_retry(doc.download_url, stream=True)
            target_url = doc.download_url
        else:
            target_url = f"{self._drive_prefix()}/items/{doc.id}/content"
            resp = self.get_with_retry(target_url, headers=self._headers(), stream=True)

        if resp.status_code != 200:
            raise DocumentConnectorError(
                f"OneDrive download failed for '{doc.name}' ({doc.id}, {redact_url(target_url)}): HTTP {resp.status_code} {resp.text[:200]}"
            )
        try:
            return stream_download_to_file(resp, dest_path, max_bytes=self.max_file_size_bytes)
        except SecurityError as exc:
            raise DocumentConnectorError(str(exc)) from exc
