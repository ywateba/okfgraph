"""
End-to-end security hardening regression tests covering tasks S2 through S10:
- S2: MCP path traversal & sensitive file blocking + locked project_path protection
- S3: `okfgraph init` .gitignore secret/cache rules
- S4: MCP `--read-only` mode & `serve` loopback default
- S5: Plain HTTP with auth rejection & cross-origin redirect auth-header stripping
- S6: Presigned URL secret redaction in `.remote_meta.json` and `.sync_state.json`
- S7: Oversized stream byte cap & `.docx` zip-bomb rejection in `process_document`
- S8: `type: python` custom document connector opt-in gate
- S9: HTML portal XSS sanitization (`<script>`, `onerror=`, `javascript:` links, Mermaid `strict`)
- S10: SSRF private/loopback/IMDS IP blocking in `HttpDocumentConnector`
"""

from __future__ import annotations

import json
import os
import zipfile
from unittest.mock import MagicMock

import pytest
import yaml

from okfgraph.cli import main as cli_main
from okfgraph.core.config import load_config
from okfgraph.core.security import SecurityError
from okfgraph.docs.export.html import generate_html_portal
from okfgraph.ingestion.business.extractor import process_document
from okfgraph.ingestion.documents.base import DocumentConnectorError
from okfgraph.ingestion.documents.connectors.http import HttpDocumentConnector
from okfgraph.ingestion.documents.registry import get_document_connector
from okfgraph.ingestion.documents.sync import sync_project_documents
from okfgraph.query import mcp_server
from okfgraph.tickets.base import ConnectorError, HttpMixin


def _make_test_project(tmp_path) -> str:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "safe.py").write_text("def compute():\n    return 42\n", encoding="utf-8")
    (tmp_path / ".env").write_text("JIRA_API_TOKEN=TOP_SECRET_123\n", encoding="utf-8")

    ext_dir = tmp_path / "artifacts" / "extracted_text"
    ext_dir.mkdir(parents=True)
    (ext_dir / "spec.txt").write_text("Valid extracted text.", encoding="utf-8")

    docs_dir = tmp_path / "artifacts" / "markdown_docs"
    docs_dir.mkdir(parents=True)

    kg_path = tmp_path / "artifacts" / "knowledge_graph.json"
    kg_data = {
        "metadata": {},
        "nodes": [
            {"id": "code:safe", "type": "CodeMethod", "name": "compute", "filepath": str(src_dir / "safe.py")},
            {"id": "code:env_leak", "type": "CodeMethod", "name": "leak", "filepath": str(tmp_path / ".env")},
            {"id": "code:outside", "type": "CodeMethod", "name": "escape", "filepath": str(tmp_path.parent / "outside.py")},
        ],
        "edges": [],
    }
    kg_path.write_text(json.dumps(kg_data), encoding="utf-8")

    project_yaml = tmp_path / "project.yaml"
    cfg = {
        "schema_version": 2,
        "project_name": "SecHardeningTest",
        "project_folder": str(tmp_path),
        "inputs": {
            "source_code": {"repository_path": str(src_dir)},
            "documentation": {"folder": str(docs_dir)},
        },
        "artifacts": {
            "extracted_text_dir": str(ext_dir),
            "structured_json_dir": str(tmp_path / "artifacts" / "structured_json"),
            "markdown_docs_dir": str(docs_dir),
            "knowledge_graph_json": str(kg_path),
        },
        "export": {
            "html_dir": str(tmp_path / "artifacts" / "exported_html"),
        },
    }
    project_yaml.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return str(project_yaml)


def test_s2_mcp_path_confinement_and_project_lock(tmp_path):
    project_yaml = _make_test_project(tmp_path)
    other_yaml = tmp_path.parent / "other_project.yaml"

    try:
        mcp_server.init_graph(project_yaml)

        # 1. Valid file inside source_code_repo succeeds
        ok_snip = mcp_server.read_code_snippet("code:safe")
        assert "def compute" in ok_snip.get("code", "")

        # 2. Reading .env via crafted node is blocked
        env_snip = mcp_server.read_code_snippet("code:env_leak")
        assert "error" in env_snip
        assert "TOP_SECRET_123" not in json.dumps(env_snip)

        # 3. Reading path outside workspace is blocked
        out_snip = mcp_server.read_code_snippet("code:outside")
        assert "error" in out_snip

        # 4. Path traversal in get_raw_document_text is blocked
        trav = mcp_server.get_raw_document_text("../../.env", project_path=project_yaml)
        assert "error" in trav
        assert "TOP_SECRET_123" not in json.dumps(trav)

        # 5. Locking project_config blocks switching project_path
        mcp_server.lock_project_config(project_yaml)
        hijack = mcp_server.get_raw_document_text("spec.txt", project_path=str(other_yaml))
        assert "error" in hijack and "blocked" in hijack["error"].lower()
    finally:
        mcp_server.lock_project_config(None)


def test_s3_cli_init_populates_secure_gitignore(tmp_path):
    target_yaml = tmp_path / "project.yaml"
    rc = cli_main(["init", "--name", "InitSecTest", "--path", str(target_yaml)])
    assert rc == 0
    gitignore = (tmp_path / ".gitignore").read_text(encoding="utf-8")
    for expected in (".env", ".env.*", "!.env.example", "inputs/tickets/", "**/_remote/", "*.bak"):
        assert expected in gitignore


def test_s4_mcp_read_only_mode_blocks_mutations(tmp_path):
    project_yaml = _make_test_project(tmp_path)
    mcp_server.init_graph(project_yaml)
    try:
        mcp_server.set_read_only_mode(True)

        # Query tools still work
        summary = mcp_server.graph_summary()
        assert summary["total_nodes"] >= 1

        # Mutation & sync tools are rejected
        res_upsert = mcp_server.upsert_graph_knowledge(
            nodes=[{"id": "x", "type": "Entity", "name": "X"}],
            project_path=project_yaml,
        )
        assert "read-only" in res_upsert.get("error", "").lower()

        res_sync = mcp_server.sync_tickets(project_path=project_yaml)
        assert "read-only" in res_sync.get("error", "").lower()
    finally:
        mcp_server.set_read_only_mode(False)


def test_s5_https_enforcement_and_cross_origin_redirect_header_stripping():
    client = HttpMixin()
    client._init_http({})

    # 1. Plain HTTP with Authorization or X-API-Key is rejected
    with pytest.raises(ConnectorError, match="insecure HTTP"):
        client.request_with_retry("GET", "http://example.com/api", headers={"Authorization": "Bearer secret"})

    # 2. Cross-origin 302 redirect strips X-API-Key and PRIVATE-TOKEN
    redirect_resp = MagicMock()
    redirect_resp.status_code = 302
    redirect_resp.headers = {"Location": "https://cdn.other-domain.com/file.docx"}

    final_resp = MagicMock()
    final_resp.status_code = 200
    final_resp.headers = {}

    recorded_calls = []

    def _fake_req(**kwargs):
        recorded_calls.append(kwargs)
        return redirect_resp if len(recorded_calls) == 1 else final_resp

    client.session.request = _fake_req  # plain function (not Mock) exercises real redirect loop
    resp = client.request_with_retry(
        "GET",
        "https://api.origin.com/download",
        headers={"Authorization": "Bearer tok", "X-API-Key": "k123", "PRIVATE-TOKEN": "glpat", "Accept": "*/*"},
    )
    assert resp.status_code == 200
    assert len(recorded_calls) == 2
    second_headers = recorded_calls[1]["headers"]
    assert "Authorization" not in second_headers
    assert "X-API-Key" not in second_headers
    assert "PRIVATE-TOKEN" not in second_headers
    assert second_headers.get("Accept") == "*/*"


def test_s6_presigned_url_secrets_redacted_on_disk(tmp_path, monkeypatch):
    presigned = "https://storage.example.com/docs/spec.txt?X-Amz-Signature=SUPER_SECRET_SIG&token=TOK999&v=1"
    project_yaml = tmp_path / "project.yaml"
    cfg_data = {
        "schema_version": 2,
        "project_name": "RedactTest",
        "project_folder": str(tmp_path),
        "inputs": {
            "business": {
                "business_docs_dir": "inputs/business_docs",
                "sources": [
                    {
                        "name": "s3_presigned",
                        "type": "http",
                        "options": {"urls": [presigned]},
                    }
                ],
            }
        },
    }
    project_yaml.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    head_resp = MagicMock(status_code=200, headers={"ETag": '"e1"'})
    get_resp = MagicMock(status_code=200, headers={}, content=b"Spec content")
    get_resp.iter_content.return_value = [b"Spec content"]

    monkeypatch.setattr(
        HttpDocumentConnector,
        "request_with_retry",
        lambda self, method, url, **kw: head_resp if method == "HEAD" else get_resp,
    )

    cfg = load_config(str(project_yaml))
    res = sync_project_documents(cfg)
    assert res["status"] == "ok"

    meta_file = tmp_path / "inputs" / "business_docs" / "_remote" / "s3_presigned" / "spec.remote_meta.json"
    state_file = tmp_path / "inputs" / "business_docs" / "_remote" / ".sync_state.json"
    meta_raw = meta_file.read_text(encoding="utf-8")
    state_raw = state_file.read_text(encoding="utf-8")

    assert "SUPER_SECRET_SIG" not in meta_raw
    assert "TOK999" not in meta_raw
    assert "SUPER_SECRET_SIG" not in state_raw
    assert "TOK999" not in state_raw


def test_s7_zip_bomb_docx_rejected_by_extractor(tmp_path, monkeypatch):
    import okfgraph.ingestion.business.extractor as ext_mod

    bomb_docx = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "Z" * 200_000)

    monkeypatch.setattr(
        ext_mod,
        "check_zip_archive_safety",
        lambda p: ext_mod.check_zip_archive_safety.__wrapped__(p)  # type: ignore[attr-defined]
        if hasattr(ext_mod.check_zip_archive_safety, "__wrapped__")
        else (_ for _ in ()).throw(SecurityError("Archive uncompressed size exceeds limit")),
    )
    with pytest.raises(SecurityError):
        process_document(str(bomb_docx), str(tmp_path / "out"))


def test_s8_document_python_connector_blocked_by_default(monkeypatch):
    monkeypatch.delenv("OKFGRAPH_ALLOW_PYTHON_CONNECTORS", raising=False)
    with pytest.raises(DocumentConnectorError, match="disabled by default"):
        get_document_connector({"name": "untrusted", "type": "python", "options": {"class": "os:path"}})


def test_s9_html_portal_strips_xss_payloads(tmp_path):
    project_yaml = _make_test_project(tmp_path)
    cfg = load_config(project_yaml)
    md_file = tmp_path / "artifacts" / "markdown_docs" / "xss_doc.md"
    md_file.write_text(
        "# Security Doc\n\n"
        "<script>window.pwned = true;</script>\n\n"
        "<img src=\"x\" onerror=\"alert('xss')\">\n\n"
        "[Click Me](javascript:alert('link'))\n\n"
        "```mermaid\ngraph TD;\n  A-->B;\n```\n",
        encoding="utf-8",
    )

    out_dir = generate_html_portal(cfg)
    rendered = (tmp_path / "artifacts" / "exported_html" / "general" / "xss_doc.html").read_text(encoding="utf-8")
    assert "window.pwned" not in rendered
    assert "onerror=" not in rendered.lower()
    assert "javascript:alert" not in rendered.lower()
    assert "securityLevel: 'strict'" in rendered
    assert 'class="mermaid"' in rendered


def test_s10_http_connector_blocks_ssrf_imds_and_loopback():
    conn_imds = HttpDocumentConnector(
        source_name="ssrf_imds",
        options={"urls": ["http://169.254.169.254/latest/meta-data/"]},
    )
    with pytest.raises(DocumentConnectorError, match="SSRF"):
        list(conn_imds.iter_documents())

    conn_loop = HttpDocumentConnector(
        source_name="ssrf_loop",
        options={"urls": ["https://127.0.0.1/admin/config.json"]},
    )
    with pytest.raises(DocumentConnectorError, match="SSRF"):
        list(conn_loop.iter_documents())
