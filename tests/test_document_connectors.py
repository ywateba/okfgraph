"""
Tests for plug-and-play remote document connectors (Google Drive, OneDrive, Confluence, HTTP),
incremental sync, remote metadata handoff into extractor, CLI, and MCP.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import ClassVar, Iterator
from unittest.mock import MagicMock

import yaml

from okfgraph.cli import main as cli_main
from okfgraph.core.config import load_config
from okfgraph.ingestion.documents import (
    DocumentConnector,
    RemoteDocument,
    get_document_connector,
    list_document_connectors,
    register_document_connector,
)
from okfgraph.ingestion.documents.connectors import (
    ConfluenceConnector,
    GoogleDriveConnector,
    HttpDocumentConnector,
    OneDriveConnector,
)
from okfgraph.ingestion.documents.sync import sync_project_documents
from okfgraph.query import mcp_server


def test_registry_has_builtin_connectors_and_supports_custom_registration():
    builtins = list_document_connectors()
    for name in ("google_drive", "onedrive", "confluence", "http"):
        assert name in builtins

    class _DummyCustomDocConnector(DocumentConnector):
        type_name: ClassVar[str] = "dummy_box"

        def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
            yield RemoteDocument(id="1", name="spec.md", source=self.source_name, system="dummy_box")

        def download(self, doc: RemoteDocument, dest_path: str) -> str:
            with open(dest_path, "w", encoding="utf-8") as f:
                f.write("# Dummy\n")
            return dest_path

    register_document_connector("dummy_box", _DummyCustomDocConnector)
    conn = get_document_connector({"name": "box1", "type": "dummy_box"})
    assert isinstance(conn, _DummyCustomDocConnector)


def test_google_drive_connector_lists_and_exports_google_doc(tmp_path):
    conn = GoogleDriveConnector(
        source_name="gdrive_specs",
        options={"folder_id": "FOLDER_123"},
        auth={"token": "fake-oauth-token"},
    )
    list_resp = MagicMock()
    list_resp.status_code = 200
    list_resp.json.return_value = {
        "files": [
            {
                "id": "gdoc-1",
                "name": "Architecture Overview",
                "mimeType": "application/vnd.google-apps.document",
                "modifiedTime": "2026-05-10T08:00:00Z",
                "createdTime": "2026-01-01T08:00:00Z",
                "version": "12",
                "webViewLink": "https://docs.google.com/document/d/gdoc-1",
                "lastModifyingUser": {"displayName": "Alice"},
            },
            {
                "id": "img-1",
                "name": "diagram.png",
                "mimeType": "image/png",
            },
        ]
    }
    export_resp = MagicMock()
    export_resp.status_code = 200
    export_resp.content = b"PK-fake-docx-bytes"

    conn.get_with_retry = MagicMock(side_effect=[list_resp, export_resp])

    docs = list(conn.iter_documents())
    assert len(docs) == 1
    assert docs[0].name == "Architecture_Overview.docx"
    assert docs[0].modified_at == "2026-05-10T08:00:00Z"
    assert docs[0].author == "Alice"

    dest = str(tmp_path / docs[0].name)
    written = conn.download(docs[0], dest)
    assert os.path.exists(written)
    assert open(written, "rb").read() == b"PK-fake-docx-bytes"
    assert "/files/gdoc-1/export" in conn.get_with_retry.call_args_list[1][0][0]


def test_onedrive_connector_lists_and_downloads(tmp_path):
    conn = OneDriveConnector(
        source_name="sp_docs",
        options={"site_id": "site-1", "folder_path": "Shared Documents/Specs"},
        auth={"token": "fake-ms-token"},
    )
    list_resp = MagicMock()
    list_resp.status_code = 200
    list_resp.json.return_value = {
        "value": [
            {
                "id": "od-1",
                "name": "Cutting_Rules.md",
                "file": {"mimeType": "text/markdown"},
                "lastModifiedDateTime": "2026-06-12T15:00:00Z",
                "eTag": "etag-abc",
                "webUrl": "https://contoso.sharepoint.com/Cutting_Rules.md",
                "@microsoft.graph.downloadUrl": "https://download.sharepoint.com/od-1",
                "lastModifiedBy": {"user": {"displayName": "Bob"}},
            }
        ]
    }
    dl_resp = MagicMock()
    dl_resp.status_code = 200
    dl_resp.content = b"# Cutting Rules\nRule 1."
    conn.get_with_retry = MagicMock(side_effect=[list_resp, dl_resp])

    docs = list(conn.iter_documents())
    assert len(docs) == 1
    assert docs[0].etag == "etag-abc"
    assert docs[0].author == "Bob"

    out = conn.download(docs[0], str(tmp_path / docs[0].name))
    assert open(out, "rb").read() == b"# Cutting Rules\nRule 1."


def test_confluence_connector_exports_markdown(tmp_path):
    conn = ConfluenceConnector(
        source_name="wiki",
        options={"url": "https://example.atlassian.net/wiki", "space_key": "ARCH"},
        auth={"email": "dev@example.com", "token": "secret"},
    )
    search_resp = MagicMock()
    search_resp.status_code = 200
    search_resp.json.return_value = {
        "results": [
            {
                "id": "9001",
                "title": "Inventory Policy",
                "version": {"number": 5, "when": "2026-07-01T10:00:00Z", "by": {"displayName": "Carol"}},
                "history": {"createdDate": "2025-02-01T10:00:00Z"},
                "_links": {"webui": "/spaces/ARCH/pages/9001"},
                "body": {"storage": {"value": "<p>Keep <strong>safety stock</strong> at 3 days.</p>"}},
            }
        ]
    }
    conn.get_with_retry = MagicMock(return_value=search_resp)

    docs = list(conn.iter_documents())
    assert len(docs) == 1
    assert docs[0].name == "Inventory_Policy.md"
    assert docs[0].web_url == "https://example.atlassian.net/wiki/spaces/ARCH/pages/9001"

    out = conn.download(docs[0], str(tmp_path / docs[0].name))
    text = open(out, "r", encoding="utf-8").read()
    assert "# Inventory Policy" in text
    assert "safety stock" in text


def test_http_connector_sync_incremental_and_extractor_handoff(tmp_path, monkeypatch):
    project_yaml = tmp_path / "project.yaml"
    cfg_data = {
        "schema_version": 2,
        "project_name": "RemoteDocsTest",
        "project_folder": str(tmp_path),
        "inputs": {
            "business": {
                "business_docs_dir": "inputs/business_docs",
                "sources": [
                    {
                        "name": "corp_http",
                        "type": "http",
                        "enabled": True,
                        "options": {
                            "urls": ["https://docs.example.com/specs/remote_rule.txt"],
                        },
                        "auth": {"token": "bearer-xyz"},
                    }
                ],
            }
        },
        "artifacts": {
            "extracted_text_dir": "artifacts/extracted_text",
            "structured_json_dir": "artifacts/structured_json",
        },
    }
    project_yaml.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    head_resp = MagicMock()
    head_resp.status_code = 200
    head_resp.headers = {
        "ETag": '"v1-etag"',
        "Last-Modified": "Wed, 15 Apr 2026 12:00:00 GMT",
        "Content-Type": "text/plain",
    }
    get_resp = MagicMock()
    get_resp.status_code = 200
    get_resp.content = b"Remote business rule: minimum batch is 500 kg."

    def _fake_request(self, method, url, **kwargs):
        assert kwargs["headers"]["Authorization"] == "Bearer bearer-xyz"
        return head_resp if method == "HEAD" else get_resp

    monkeypatch.setattr(HttpDocumentConnector, "request_with_retry", _fake_request)

    cfg = load_config(str(project_yaml))

    # 1. First sync via MCP downloads the file
    res1 = mcp_server.sync_documents(project_path=str(project_yaml))
    assert res1["status"] == "ok"
    assert res1["total_downloaded"] == 1
    assert res1["total_skipped"] == 0

    # 2. Second incremental sync skips unchanged ETag
    res2 = sync_project_documents(cfg, full=False)
    assert res2["total_downloaded"] == 0
    assert res2["total_skipped"] == 1

    # 3. MCP extract_raw_documents discovers the synced file AND preserves remote modified_at
    ext = mcp_server.extract_raw_documents(project_path=str(project_yaml))
    assert ext["documents_count"] == 1
    doc_entry = ext["documents"][0]
    assert doc_entry["filename"] == "remote_rule.txt"
    assert doc_entry["document_date"] == "2026-04-15T12:00:00Z"
    assert doc_entry["date_source"] == "http.modified_at"


def test_cli_docs_list_and_scaffold(tmp_path):
    assert cli_main(["docs", "list-connectors"]) == 0
    assert cli_main(["docs", "new-connector", "s3_bucket", "--dir", str(tmp_path)]) == 0
    assert (tmp_path / "s3_bucket_doc_connector.py").exists()
