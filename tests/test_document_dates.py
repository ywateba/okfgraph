"""
Tests for document temporal metadata extraction and propagation into the knowledge graph.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import docx
import yaml

from okfgraph.core.config import load_config
from okfgraph.graph.builder import build_knowledge_graph
from okfgraph.ingestion.business.extractor import (
    load_document_metadata,
    process_document,
)
from okfgraph.query import mcp_server
from okfgraph.tickets.model import Ticket
from okfgraph.tickets.store import TicketStore


def test_docx_core_properties_metadata_extraction(tmp_path):
    doc_path = tmp_path / "Safety_Stock_Spec.docx"
    d = docx.Document()
    d.add_paragraph("Safety stock must be at least 3 days of demand.")
    d.core_properties.created = datetime(2025, 1, 10, 9, 0, tzinfo=timezone.utc)
    d.core_properties.modified = datetime(2026, 2, 15, 14, 30, tzinfo=timezone.utc)
    d.core_properties.author = "Alice"
    d.core_properties.last_modified_by = "Bob"
    d.save(str(doc_path))

    out_dir = tmp_path / "extracted"
    meta = process_document(str(doc_path), str(out_dir))
    assert meta is not None
    assert meta["document_date"] == "2026-02-15T14:30:00Z"
    assert meta["created_at"] == "2025-01-10T09:00:00Z"
    assert meta["modified_at"] == "2026-02-15T14:30:00Z"
    assert meta["date_source"] == "docx_core_properties.modified"
    assert meta["author"] == "Bob"

    # Verify sidecar persisted on disk
    loaded = load_document_metadata(str(out_dir), "Safety_Stock_Spec")
    assert loaded["document_date"] == "2026-02-15T14:30:00Z"


def test_markdown_frontmatter_and_filename_and_fs_mtime_cascade(tmp_path):
    out_dir = tmp_path / "extracted"

    # 1. Markdown frontmatter takes priority over filename date
    md_path = tmp_path / "2024-01-01_Policy.md"
    md_path.write_text(
        "---\nupdated: 2026-04-20\nauthor: Carol\n---\n# Policy\nUpdated policy text.\n",
        encoding="utf-8",
    )
    meta_md = process_document(str(md_path), str(out_dir))
    assert meta_md["document_date"] == "2026-04-20"
    assert meta_md["date_source"] == "md_frontmatter"
    assert meta_md["author"] == "Carol"

    # 2. Plain text with filename date
    txt_dated = tmp_path / "2025-11-20_Legacy_Rules.txt"
    txt_dated.write_text("Legacy rule description.", encoding="utf-8")
    meta_fn = process_document(str(txt_dated), str(out_dir))
    assert meta_fn["document_date"] == "2025-11-20"
    assert meta_fn["date_source"] == "filename"

    # 3. Plain text with no embedded date and no filename date -> fs_mtime fallback
    txt_plain = tmp_path / "Notes.txt"
    txt_plain.write_text("General notes without date.", encoding="utf-8")
    meta_fs = process_document(str(txt_plain), str(out_dir))
    assert meta_fs["document_date"] is not None
    assert meta_fs["date_source"] == "fs_mtime"


def test_mcp_and_graph_builder_propagate_document_and_ticket_dates(tmp_path):
    docs_dir = tmp_path / "business_docs"
    docs_dir.mkdir()
    (docs_dir / "2024-06-01_Rule_V1.txt").write_text("Safety stock is 2 days.", encoding="utf-8")
    (docs_dir / "2026-03-10_Rule_V2.txt").write_text("Safety stock is now 3 days.", encoding="utf-8")

    project_yaml = tmp_path / "project.yaml"
    cfg_data = {
        "schema_version": 2,
        "project_name": "DateTest",
        "project_folder": str(tmp_path),
        "inputs": {
            "business": {"business_docs_dir": "business_docs"},
        },
        "tickets": {"output_dir": "inputs/tickets", "sources": []},
        "artifacts": {
            "extracted_text_dir": "artifacts/extracted_text",
            "structured_json_dir": "artifacts/structured_json",
            "knowledge_graph_json": "artifacts/knowledge_graph.json",
        },
    }
    project_yaml.write_text(yaml.safe_dump(cfg_data, sort_keys=False), encoding="utf-8")

    # Seed a ticket with created/updated timestamps
    cfg = load_config(str(project_yaml))
    store = TicketStore(root_dir=cfg.tickets_dir)
    store.save(
        Ticket(
            source="main",
            system="jira",
            key="DT-1",
            title="Increase safety stock to 3 days",
            description="Business requested 3 days.",
            type="story",
            status="done",
            created=datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc),
            updated=datetime(2026, 3, 12, 16, 0, tzinfo=timezone.utc),
        )
    )

    # 1. MCP extract_raw_documents surfaces document_date
    ext_res = mcp_server.extract_raw_documents(project_path=str(project_yaml))
    assert ext_res["documents_count"] == 2
    by_name = {d["filename"]: d for d in ext_res["documents"]}
    assert by_name["2024-06-01_Rule_V1.txt"]["document_date"] == "2024-06-01"
    assert by_name["2026-03-10_Rule_V2.txt"]["document_date"] == "2026-03-10"

    # 2. MCP get_raw_document_text returns document_metadata
    raw_res = mcp_server.get_raw_document_text("2026-03-10_Rule_V2.txt", project_path=str(project_yaml))
    assert raw_res["document_metadata"]["document_date"] == "2026-03-10"

    # 3. MCP submit_structured_document inherits document_date automatically
    sub1 = mcp_server.submit_structured_document(
        filename="2024-06-01_Rule_V1.txt",
        document_title="Rule V1",
        summary="Old rule.",
        business_rules=[{"category": "Constraints", "rule_description": "Safety stock is 2 days", "context": "Planning"}],
        key_entities=[{"name": "SafetyStock", "description": "Buffer inventory"}],
        project_path=str(project_yaml),
    )
    assert sub1["document_date"] == "2024-06-01"

    sub2 = mcp_server.submit_structured_document(
        filename="2026-03-10_Rule_V2.txt",
        document_title="Rule V2",
        summary="New rule.",
        business_rules=[
            {
                "category": "Constraints",
                "rule_description": "Safety stock is 3 days",
                "context": "Planning",
                "effective_date": "2026-04-01",
            }
        ],
        key_entities=[{"name": "SafetyStock", "description": "Buffer inventory updated"}],
        project_path=str(project_yaml),
    )
    assert sub2["document_date"] == "2026-03-10"

    # 4. Build graph and verify timestamps on BusinessRule, Entity, and Ticket nodes
    build_knowledge_graph(cfg)
    with open(cfg.knowledge_graph_json, "r", encoding="utf-8") as f:
        kg = json.load(f)

    nodes_by_id = {n["id"]: n for n in kg["nodes"]}
    r1 = nodes_by_id["rule:2024_06_01_rule_v1_json_0"]
    r2 = nodes_by_id["rule:2026_03_10_rule_v2_json_0"]
    ent = nodes_by_id["entity:safetystock"]
    tkt = nodes_by_id["ticket:main:DT-1"]

    assert r1["document_date"] == "2024-06-01"
    assert r1["effective_date"] == "2024-06-01"
    assert r1["updated_at"] == "2024-06-01"

    assert r2["document_date"] == "2026-03-10"
    assert r2["effective_date"] == "2026-04-01"
    assert r2["updated_at"] == "2026-04-01"

    # Entity updated_at reflects the newer document (2026-03-10 > 2024-06-01)
    assert ent["updated_at"] == "2026-03-10"

    # Ticket node carries created_at and updated_at
    assert tkt["created_at"].startswith("2026-03-01")
    assert tkt["updated_at"].startswith("2026-03-12")
