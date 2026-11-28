"""Tests for the interactive Knowledge Graph map exported into the HTML portal."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from okfgraph.docs.export.graph_map import load_graph_payload
from okfgraph.docs.export.html import generate_html_portal


def test_load_graph_payload_caps_large_graphs_and_keeps_stats(tmp_path: Path):
    nodes = [{"id": f"code:func:m.py:f{i}", "type": "Function", "name": f"f{i}", "source": "m.py"} for i in range(25)]
    edges = [{"source": "code:func:m.py:f0", "target": f"code:func:m.py:f{i}", "type": "calls"} for i in range(1, 25)]
    kg_file = tmp_path / "kg.json"
    kg_file.write_text(json.dumps({"nodes": nodes, "edges": edges}), encoding="utf-8")

    payload = load_graph_payload(str(kg_file), max_nodes=10)
    assert payload is not None
    assert payload["total_nodes"] == 25
    assert payload["total_edges"] == 24
    assert payload["shown_nodes"] == 10
    assert payload["truncated"] is True
    # Highest-degree hub f0 must be preserved
    assert any(n["id"] == "code:func:m.py:f0" for n in payload["nodes"])


def test_generate_html_portal_creates_graph_map_and_escapes_script_tags(tmp_path: Path):
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "policy.md").write_text("# Policy\n\nKeep cold chain below 4C.\n", encoding="utf-8")

    kg_file = tmp_path / "knowledge_graph.json"
    kg_file.write_text(
        json.dumps({
            "nodes": [
                {
                    "id": "rule:cold_chain",
                    "type": "BusinessRule",
                    "name": "Cold Chain Limit",
                    "description": "Alert if </script><script>alert(1)</script> temp > 4C",
                },
                {
                    "id": "code:func:cold_chain.py:check_temp",
                    "type": "Function",
                    "name": "check_temp",
                    "source": "cold_chain.py",
                },
            ],
            "edges": [
                {"source": "code:func:cold_chain.py:check_temp", "target": "rule:cold_chain", "type": "implements"}
            ],
        }),
        encoding="utf-8",
    )

    out_dir = tmp_path / "exported_html"
    cfg = SimpleNamespace(
        project_name="Test Portal",
        project_folder=str(tmp_path),
        documentation_folder=str(docs_dir),
        markdown_docs_dir=str(docs_dir),
        knowledge_graph_json=str(kg_file),
        exported_html_dir=str(out_dir),
        export_version="1.0.0",
        sidepanel_groups=[],
    )

    generate_html_portal(cfg, output_dir=str(out_dir))

    assert (out_dir / "index.html").is_file()
    assert (out_dir / "graph.html").is_file()
    assert (out_dir / "assets" / "graph_data.js").is_file()

    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert 'href="graph.html"' in index_html
    assert "Interactive Knowledge Graph Map" in index_html

    # Nested doc page should link back to ../graph.html
    doc_html = (out_dir / "general" / "policy.html").read_text(encoding="utf-8")
    assert 'href="../graph.html"' in doc_html

    # Ensure </script> is safely escaped inside graph_data.js
    graph_js = (out_dir / "assets" / "graph_data.js").read_text(encoding="utf-8")
    assert "</script>" not in graph_js
    assert "<\\/script>" in graph_js
