"""
Atlassian Confluence Cloud and Server/Data Center document connector for OKFGraph.
Exports Confluence wiki pages as clean Markdown (.md) with version timestamps and web URLs.
"""

from __future__ import annotations

import base64
import os
from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator

from okfgraph.ingestion.documents.base import (
    DocumentConnector,
    DocumentConnectorError,
    RemoteDocument,
    sanitize_doc_filename,
)
from okfgraph.tickets.markup import html_to_markdown


class ConfluenceConnector(DocumentConnector):
    """Connector for Atlassian Confluence Cloud and Server/Data Center pages."""

    type_name: ClassVar[str] = "confluence"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth)
        self.base_url = str(self.options.get("url") or "").rstrip("/")
        self.space_key = str(self.options.get("space_key") or "").strip()
        self.extra_cql = str(self.options.get("cql") or "").strip()
        self.deployment = str(self.options.get("deployment") or "cloud").lower().strip()
        self.page_limit = int(self.options.get("limit") or 50)

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["url"],
            "optional_options": ["space_key", "cql", "deployment (cloud|server)", "limit"],
            "auth": ["email (Cloud)", "token"],
            "description": "Atlassian Confluence REST API connector exporting wiki pages to Markdown.",
        }

    def _headers(self) -> dict[str, str]:
        email = str(self.auth.get("email") or "").strip()
        token = str(self.auth.get("token") or self.auth.get("api_token") or "").strip()
        if not token:
            raise DocumentConnectorError(
                f"Confluence connector '{self.source_name}' requires 'auth.token'."
            )
        if self.deployment in ("server", "datacenter", "dc") and not email:
            auth_header = f"Bearer {token}"
        else:
            if not email:
                raise DocumentConnectorError(
                    f"Confluence Cloud connector '{self.source_name}' requires both 'auth.email' and 'auth.token'."
                )
            encoded = base64.b64encode(f"{email}:{token}".encode("utf-8")).decode("ascii")
            auth_header = f"Basic {encoded}"

        return {
            "Authorization": auth_header,
            "Accept": "application/json",
        }

    def test_connection(self) -> None:
        if not self.base_url:
            raise DocumentConnectorError(f"Confluence connector '{self.source_name}' requires 'options.url'.")
        url = (
            f"{self.base_url}/rest/api/space/{self.space_key}"
            if self.space_key
            else f"{self.base_url}/rest/api/space"
        )
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code != 200:
            raise DocumentConnectorError(
                f"Confluence connection test failed for '{self.source_name}' ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )

    def _build_cql(self, since: datetime | None) -> str:
        clauses = ['type = "page"']
        if self.space_key:
            clauses.append(f'space = "{self.space_key}"')
        if self.extra_cql:
            clauses.append(f"({self.extra_cql})")
        if since is not None:
            dt = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
            clauses.append(f'lastmodified >= "{dt.strftime("%Y-%m-%d %H:%M")}"')
        return " AND ".join(clauses) + " ORDER BY lastmodified ASC"

    def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
        if not self.base_url:
            raise DocumentConnectorError(f"Confluence connector '{self.source_name}' requires 'options.url'.")
        headers = self._headers()
        cql = self._build_cql(since)
        start = 0

        while True:
            url = f"{self.base_url}/rest/api/content/search"
            params = {
                "cql": cql,
                "limit": self.page_limit,
                "start": start,
                "expand": "version,body.storage,history",
            }
            resp = self.get_with_retry(url, headers=headers, params=params)
            if resp.status_code != 200:
                raise DocumentConnectorError(
                    f"Confluence CQL search failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                )
            data = resp.json()
            results = data.get("results") or []
            for page in results:
                pid = str(page.get("id") or "")
                title = str(page.get("title") or pid)
                version = page.get("version") or {}
                history = page.get("history") or {}
                by_obj = version.get("by") or {}
                author = by_obj.get("displayName") or by_obj.get("username") if isinstance(by_obj, dict) else None
                webui = (page.get("_links") or {}).get("webui") or ""
                web_url = f"{self.base_url}{webui}" if webui.startswith("/") else (webui or None)
                storage_html = ((page.get("body") or {}).get("storage") or {}).get("value") or ""

                yield RemoteDocument(
                    id=pid,
                    name=sanitize_doc_filename(title, default_ext=".md"),
                    source=self.source_name,
                    system="confluence",
                    modified_at=version.get("when"),
                    created_at=history.get("createdDate"),
                    etag=str(version.get("number")) if version.get("number") is not None else None,
                    author=author,
                    web_url=web_url,
                    mime_type="text/markdown",
                    extra={"title": title, "storage_html": storage_html},
                )

            if len(results) < self.page_limit:
                break
            start += len(results)

    def download(self, doc: RemoteDocument, dest_path: str) -> str:
        storage_html = doc.extra.get("storage_html")
        title = doc.extra.get("title") or os.path.splitext(doc.name)[0]
        if storage_html is None:
            url = f"{self.base_url}/rest/api/content/{doc.id}"
            resp = self.get_with_retry(url, headers=self._headers(), params={"expand": "body.storage"})
            if resp.status_code != 200:
                raise DocumentConnectorError(
                    f"Confluence page fetch failed for '{doc.id}': HTTP {resp.status_code} {resp.text[:200]}"
                )
            storage_html = ((resp.json().get("body") or {}).get("storage") or {}).get("value") or ""

        body_md = html_to_markdown(str(storage_html))
        md_content = f"# {title}\n\n{body_md}\n"
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        with open(dest_path, "w", encoding="utf-8") as f:
            f.write(md_content)
        return dest_path
