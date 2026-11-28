"""
Google Drive REST API v3 document connector for OKFGraph.
Supports OAuth bearer tokens or optional Google Service Account JSON credentials,
and automatically exports Google Docs (.docx) and Google Slides (.pptx).
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator

from okfgraph.core.security import SecurityError, redact_url, stream_download_to_file
from okfgraph.ingestion.documents.base import (
    DocumentConnector,
    DocumentConnectorError,
    RemoteDocument,
    sanitize_doc_filename,
)

_GOOGLE_EXPORT_MAP: dict[str, tuple[str, str]] = {
    "application/vnd.google-apps.document": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
    ),
    "application/vnd.google-apps.presentation": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".pptx",
    ),
}

_DEFAULT_EXTENSIONS = (".docx", ".pptx", ".md", ".txt")


class GoogleDriveConnector(DocumentConnector):
    """Connector for Google Drive folders and files (REST API v3)."""

    type_name: ClassVar[str] = "google_drive"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth)
        self.api_url = str(self.options.get("api_url") or "https://www.googleapis.com/drive/v3").rstrip("/")
        self.folder_id = str(self.options.get("folder_id") or "").strip()
        self.extra_query = str(self.options.get("query") or "").strip()
        self.include_google_docs = bool(self.options.get("include_google_docs", True))
        raw_exts = self.options.get("extensions") or list(_DEFAULT_EXTENSIONS)
        self.extensions = tuple(str(e).lower() for e in raw_exts)
        self._cached_token: str | None = None

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": [],
            "optional_options": ["folder_id", "query", "extensions", "include_google_docs", "api_url"],
            "auth": ["token (OAuth bearer)", "service_account_file (optional, requires google-auth)"],
            "description": "Google Drive API v3 connector (auto-exports Google Docs to .docx and Slides to .pptx).",
        }

    def _get_access_token(self) -> str:
        token = str(self.auth.get("token") or self.auth.get("access_token") or "").strip()
        if token:
            return token
        if self._cached_token:
            return self._cached_token

        sa_file = str(self.auth.get("service_account_file") or "").strip()
        if sa_file:
            try:
                from google.auth.transport.requests import Request  # type: ignore[import-not-found]
                from google.oauth2 import service_account  # type: ignore[import-not-found]
            except ImportError as exc:
                raise DocumentConnectorError(
                    "Google Drive service_account_file requires 'google-auth' (`pip install google-auth`). "
                    "Alternatively, supply an OAuth bearer 'auth.token'."
                ) from exc
            creds = service_account.Credentials.from_service_account_file(
                sa_file,
                scopes=["https://www.googleapis.com/auth/drive.readonly"],
            )
            creds.refresh(Request())
            self._cached_token = str(creds.token)
            return self._cached_token

        raise DocumentConnectorError(
            f"Google Drive connector '{self.source_name}' requires 'auth.token' or 'auth.service_account_file'."
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._get_access_token()}",
            "Accept": "application/json",
        }

    def test_connection(self) -> None:
        url = f"{self.api_url}/about"
        resp = self.get_with_retry(url, headers=self._headers(), params={"fields": "user(displayName,emailAddress)"})
        if resp.status_code != 200:
            raise DocumentConnectorError(
                f"Google Drive connection test failed for '{self.source_name}': HTTP {resp.status_code} {resp.text[:200]}"
            )

    def _build_query(self, since: datetime | None) -> str:
        clauses = ["trashed = false"]
        if self.folder_id:
            clauses.append(f"'{self.folder_id}' in parents")
        if self.extra_query:
            clauses.append(f"({self.extra_query})")
        if since is not None:
            dt = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
            clauses.append(f"modifiedTime >= '{dt.strftime('%Y-%m-%dT%H:%M:%SZ')}'")
        return " and ".join(clauses)

    def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
        url = f"{self.api_url}/files"
        headers = self._headers()
        q = self._build_query(since)
        page_token: str | None = None

        while True:
            params: dict[str, Any] = {
                "q": q,
                "pageSize": 100,
                "fields": (
                    "nextPageToken, files(id, name, mimeType, modifiedTime, createdTime, "
                    "md5Checksum, version, webViewLink, lastModifyingUser(displayName,emailAddress))"
                ),
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token

            resp = self.get_with_retry(url, headers=headers, params=params)
            if resp.status_code != 200:
                raise DocumentConnectorError(
                    f"Google Drive listing failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                )
            data = resp.json()
            for item in data.get("files") or []:
                mime = str(item.get("mimeType") or "")
                raw_name = str(item.get("name") or item.get("id") or "document")

                if mime in _GOOGLE_EXPORT_MAP:
                    if not self.include_google_docs:
                        continue
                    _, export_ext = _GOOGLE_EXPORT_MAP[mime]
                    filename = sanitize_doc_filename(raw_name, default_ext=export_ext)
                else:
                    if not raw_name.lower().endswith(self.extensions):
                        continue
                    filename = sanitize_doc_filename(raw_name)

                user_obj = item.get("lastModifyingUser") or {}
                author = user_obj.get("displayName") or user_obj.get("emailAddress") if isinstance(user_obj, dict) else None
                etag = str(item.get("md5Checksum") or item.get("version") or "") or None

                yield RemoteDocument(
                    id=str(item["id"]),
                    name=filename,
                    source=self.source_name,
                    system="google_drive",
                    modified_at=item.get("modifiedTime"),
                    created_at=item.get("createdTime"),
                    etag=etag,
                    author=author,
                    web_url=item.get("webViewLink"),
                    mime_type=mime,
                )

            page_token = data.get("nextPageToken")
            if not page_token:
                break

    def download(self, doc: RemoteDocument, dest_path: str) -> str:
        headers = self._headers()
        if doc.mime_type in _GOOGLE_EXPORT_MAP:
            export_mime, _ = _GOOGLE_EXPORT_MAP[doc.mime_type]
            url = f"{self.api_url}/files/{doc.id}/export"
            resp = self.get_with_retry(url, headers=headers, params={"mimeType": export_mime}, stream=True)
        else:
            url = f"{self.api_url}/files/{doc.id}"
            resp = self.get_with_retry(url, headers=headers, params={"alt": "media", "supportsAllDrives": "true"}, stream=True)

        if resp.status_code != 200:
            raise DocumentConnectorError(
                f"Google Drive download failed for '{doc.name}' ({doc.id}, {redact_url(url)}): HTTP {resp.status_code} {resp.text[:200]}"
            )
        try:
            return stream_download_to_file(resp, dest_path, max_bytes=self.max_file_size_bytes)
        except SecurityError as exc:
            raise DocumentConnectorError(str(exc)) from exc
