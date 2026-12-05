"""
Tests for 100% MCP-mediated graph creation, structuring, mutation, and querying.
"""

from pathlib import Path
import pytest

from okfgraph.core import llm_factory
from okfgraph.query import mcp_server


def test_mcp_only_enforcement_and_sampling_bridge():
    """Verify direct LLM calls are blocked in MCP-only mode unless an MCP sampling handler is registered."""
    llm_factory.register_mcp_sampling_handler(None)
    assert llm_factory.is_mcp_only_mode() is True

    model = llm_factory.get_chat_model(temperature=0.0)
    assert isinstance(model, llm_factory.MCPBridgeChatModel)

    with pytest.raises(llm_factory.MCPOnlyEnforcementError):
        model.invoke("Extract rules from this text")

    # Register an MCP sampling handler and verify prompts route through it
    captured = {}

    def fake_mcp_sampler(prompt: str, system: str | None, temperature: float) -> str:
        captured["prompt"] = prompt
        captured["system"] = system
        captured["temperature"] = temperature
        return '{"status": "sampled_via_mcp"}'

    try:
        llm_factory.register_mcp_sampling_handler(fake_mcp_sampler)
        resp = model.invoke([
            {"role": "system", "content": "System instructions"},
            {"role": "user", "content": "Hello MCP"},
        ])
        assert resp.content == '{"status": "sampled_via_mcp"}'
        assert captured["prompt"] == "Hello MCP"
        assert captured["system"] == "System instructions"
    finally:
        llm_factory.register_mcp_sampling_handler(None)


def test_end_to_end_mcp_graph_creation_and_query(tmp_path: Path):
    """
    Verify an LLM can create, populate, build, and query the knowledge graph
    entirely through MCP Server tools without any external LLM API calls.
    """
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "fair_share_spec.md").write_text(
        "# Fair Share Allocation\n"
        "When demand exceeds supply, Fair Share allocates inventory proportionally across channels.\n"
        "Tracked under ticket FS-101 and implemented in MacroStockingPoint_MP.CalcFairShare.",
        encoding="utf-8",
    )

    tickets_src_dir = tmp_path / "raw_tickets"
    tickets_src_dir.mkdir()
    (tickets_src_dir / "FS-101.md").write_text(
        "---\n"
        "key: FS-101\n"
        "title: Implement proportional Fair Share allocation\n"
        "type: Story\n"
        "status: Done\n"
        "components:\n"
        "  - AllocationEngine\n"
        "---\n"
        "Fair Share rule for StockingPoint when demand exceeds supply.\n",
        encoding="utf-8",
    )

    project_yaml = tmp_path / "project.yaml"
    project_yaml.write_text(
        f"""
project_name: "MCP Test Project"
project_folder: "{tmp_path.as_posix()}"
business_context: "Supply chain planning test project"
documentation:
  - "{docs_dir.as_posix()}"
tickets:
  sources:
    - name: local
      type: file
      key_pattern: "FS-\\\\d+"
      options:
        path: "{tickets_src_dir.as_posix()}"
""",
        encoding="utf-8",
    )

    p_str = str(project_yaml)

    # 1. Sync tickets via MCP tool
    sync_res = mcp_server.sync_tickets(project_path=p_str, full=True)
    assert sync_res["status"] == "ok"
    assert sync_res["total_tickets_in_store"] == 1

    # 2. Extract raw documents via MCP tool
    ext_res = mcp_server.extract_raw_documents(project_path=p_str)
    assert ext_res["documents_count"] == 1
    doc_entry = ext_res["documents"][0]
    assert doc_entry["filename"] == "fair_share_spec.txt"
    assert doc_entry["is_structured"] is False

    # 3. Read raw document text & schema via MCP tool
    raw_doc = mcp_server.get_raw_document_text("fair_share_spec.txt", project_path=p_str)
    assert "Fair Share allocates inventory proportionally" in raw_doc["text"]
    assert "target_schema" in raw_doc

    # 4. Submit structured document from Host LLM via MCP tool
    sub_res = mcp_server.submit_structured_document(
        filename="fair_share_spec.txt",
        document_title="Fair Share Allocation Specification",
        summary="Specifies proportional inventory allocation across sales channels during supply shortages.",
        business_rules=[
            {
                "category": "Supply Chain",
                "rule_description": "Allocate scarce inventory proportionally across channels when demand exceeds supply.",
                "context": "Shortage resolution during macro planning",
            }
        ],
        key_entities=[
            {
                "name": "MacroStockingPoint_MP",
                "description": "Stocking point entity where Fair Share allocation is computed.",
            }
        ],
        processes=[
            {
                "name": "Fair Share Calculation",
                "steps": ["Check total demand vs supply", "Compute channel ratios", "Allocate inventory"],
            }
        ],
        related_ticket_keywords=["Fair Share", "MacroStockingPoint_MP"],
        project_path=p_str,
    )
    assert sub_res["status"] == "saved"
    assert sub_res["rules_saved"] == 1
    assert sub_res["entities_saved"] == 1
    assert sub_res["related_tickets_matched"] == 1

    # 5. Build and reload the knowledge graph via MCP tool
    build_res = mcp_server.build_and_reload_graph(
        extract_code=False,
        link_entities=True,
        project_path=p_str,
    )
    assert build_res["status"] == "built_and_reloaded"
    assert build_res["graph_stats"]["total_nodes"] >= 3

    # 6. Upsert custom code node & edge via MCP tool
    upsert_res = mcp_server.upsert_graph_knowledge(
        nodes=[
            {
                "id": "CodeMethod:MacroStockingPoint_MP.CalcFairShare",
                "type": "CodeMethod",
                "name": "MacroStockingPoint_MP.CalcFairShare",
                "description": "Calculates proportional fair share allocation for FS-101.",
            }
        ],
        edges=[
            {
                "source": "CodeMethod:MacroStockingPoint_MP.CalcFairShare",
                "target": "ticket:local:FS-101",
                "relationship": "implements",
            }
        ],
        project_path=p_str,
    )
    assert upsert_res["status"] == "updated"
    assert upsert_res["nodes_upserted"] == 1
    assert upsert_res["edges_added"] == 1

    # 7. Query the newly built graph via SOTA MCP tool `query_subgraph`
    query_res = mcp_server.query_subgraph(
        query="How does MacroStockingPoint_MP.CalcFairShare implement FS-101 fair share allocation?",
        top_k=5,
    )
    assert len(query_res["focal_nodes"]) >= 2
    assert "MacroStockingPoint_MP.CalcFairShare" in query_res["formatted_context"]
    assert "FS-101" in query_res["formatted_context"]


def test_mcp_migrate_project_config_tool(tmp_path: Path):
    """Verify migrate_project_config MCP tool inspects, previews, and migrates configs."""
    legacy_file = tmp_path / "project.yaml"
    legacy_file.write_text(
        """
project_name: "MCP Migration Test"
jira:
  url: "https://mcp-test.atlassian.net"
  project_key: "MCP"
inputs:
  user_stories:
    tasks_dir: "inputs/jira_tasks"
""",
        encoding="utf-8",
    )
    p_str = str(legacy_file)

    # 1. Inspect graph summary reports legacy schema
    mcp_server.init_graph(p_str)
    summary = mcp_server.graph_summary()
    assert summary["schema_version"] == 2
    assert summary["is_legacy_schema"] is True
    assert any("schema_version 1" in w for w in summary["config_warnings"])

    # 2. Dry run preview via MCP tool
    dry_res = mcp_server.migrate_project_config(project_path=p_str, dry_run=True)
    assert dry_res["status"] == "dry_run"
    assert dry_res["current_schema_version"] == 1
    assert dry_res["target_schema_version"] == 2
    assert len(dry_res["changes"]) >= 2

    # Verify file on disk not yet modified
    assert "schema_version" not in legacy_file.read_text(encoding="utf-8")

    # 3. Apply migration via MCP tool
    mig_res = mcp_server.migrate_project_config(project_path=p_str)
    assert mig_res["status"] == "migrated"
    assert mig_res["schema_version"] == 2
    assert (tmp_path / "project.yaml.bak").exists()

    # 4. Verify file on disk is migrated and graph_summary reports up-to-date
    summary_after = mcp_server.graph_summary()
    assert summary_after["is_legacy_schema"] is False

    # 5. Subsequent call returns already_up_to_date
    already_res = mcp_server.migrate_project_config(project_path=p_str)
    assert already_res["status"] == "already_up_to_date"


def test_trace_call_hierarchy_matches_class_method_by_leaf_name_and_type_edge(tmp_path):
    import networkx as nx

    G = nx.DiGraph()
    G.add_node("code:method:orders.py:OrderService.process_order", type="CodeMethod", name="OrderService.process_order")
    G.add_node("code:func:pricing.py:compute_discount", type="Function", name="compute_discount")
    G.add_edge("code:method:orders.py:OrderService.process_order", "code:func:pricing.py:compute_discount", type="calls")

    orig_graph = mcp_server._GRAPH
    try:
        mcp_server._GRAPH = G
        res = mcp_server.trace_call_hierarchy("process_order", direction="downstream", max_depth=2)
        assert "error" not in res
        assert res["node_id"] == "code:method:orders.py:OrderService.process_order"
        assert res["calls_found"] == 1
        assert res["hierarchy"][0]["target_name"] == "compute_discount"
    finally:
        mcp_server._GRAPH = orig_graph

