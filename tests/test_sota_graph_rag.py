import json
import networkx as nx

from okfgraph.query.graph_rag import retrieve_sota_subgraph
from okfgraph.query.mcp_server import (
    find_path,
    graph_communities,
    init_graph,
    query_subgraph,
    read_code_snippet,
    search_nodes,
)
from okfgraph.query.sota_retriever import (
    BM25GraphIndex,
    classify_query_mode,
    detect_graph_communities,
    extract_grounded_code_snippet,
    extract_semantic_reasoning_paths,
    run_personalized_pagerank,
    tokenize_code_and_text,
)


def _build_sample_graph(code_file_path: str) -> nx.DiGraph:
    G = nx.DiGraph()
    G.add_node(
        "ticket:main:FP-101",
        id="ticket:main:FP-101",
        type="Ticket",
        name="FP-101 Fair Share Safety Stock",
        ticket_key="FP-101",
        description="Distribute safety stock fairly across stocking points when inventory is low.",
    )
    G.add_node(
        "rule:inventory_0",
        id="rule:inventory_0",
        type="BusinessRule",
        name="Minimum Fair Share Rule",
        description="When total supply is below safety stock, allocate proportionally.",
    )
    G.add_node(
        "entity:stocking_point",
        id="entity:stocking_point",
        type="Entity",
        name="StockingPoint",
        description="Warehouse or plant buffer location.",
    )
    G.add_node(
        "code:InventoryEngine",
        id="code:InventoryEngine",
        type="CodeClass",
        name="InventoryEngine",
        description="Core planning class.",
    )
    G.add_node(
        "code:GetSafetyStockFairShare",
        id="code:GetSafetyStockFairShare",
        type="CodeMethod",
        name="GetSafetyStockFairShare",
        description="Computes proportional fair share allocation.",
        filepath=code_file_path,
    )
    G.add_node(
        "code:ComputeProportionalRatio",
        id="code:ComputeProportionalRatio",
        type="CodeFunction",
        name="ComputeProportionalRatio",
        description="Helper ratio calculation.",
        filepath=code_file_path,
    )

    G.add_edge("code:GetSafetyStockFairShare", "ticket:main:FP-101", relationship="implements")
    G.add_edge("rule:inventory_0", "entity:stocking_point", relationship="applies_to")
    G.add_edge("ticket:main:FP-101", "entity:stocking_point", relationship="mentions_entity")
    G.add_edge("rule:inventory_0", "code:GetSafetyStockFairShare", relationship="implemented_by")
    G.add_edge("code:InventoryEngine", "code:GetSafetyStockFairShare", relationship="has_method")
    G.add_edge("code:GetSafetyStockFairShare", "code:ComputeProportionalRatio", relationship="calls")
    return G


def test_code_tokenizer_and_query_routing():
    toks = tokenize_code_and_text("How does GetSafetyStockFairShare implement FP-101 and AB#1001?")
    assert "fp-101" in toks
    assert "ab#1001" in toks
    assert "safety" in toks
    assert "stock" in toks
    assert "fair" in toks
    assert "share" in toks

    assert classify_query_mode("Give me a high-level architecture overview of all modules") == "global"
    assert classify_query_mode("How is FP-101 related to GetSafetyStockFairShare?") == "path"
    assert classify_query_mode("Explain GetSafetyStockFairShare") == "local"
    assert classify_query_mode("What rules govern fair share inventory allocation?") == "hybrid"


def test_bm25_ppr_semantic_paths_and_communities(tmp_path):
    # Create a 150-line source file where GetSafetyStockFairShare is at line 95
    code_lines = [f"// header comment line {i}" for i in range(1, 95)]
    code_lines.extend(
        [
            "Method GetSafetyStockFairShare(StockingPoint sp) : Real",
            "{",
            "  TextBody: [*",
            "    ratio := this.ComputeProportionalRatio(sp);",
            "    return sp.SafetyStockTarget() * ratio;",
            "  *]",
            "}",
        ]
    )
    code_lines.extend([f"// footer line {i}" for i in range(102, 150)])
    code_file = tmp_path / "Method_GetSafetyStockFairShare.qbl"
    code_file.write_text("\n".join(code_lines), encoding="utf-8")

    G = _build_sample_graph(str(code_file))
    bm25 = BM25GraphIndex(G)

    node_hits = bm25.search_nodes("fair share safety stock FP-101")
    assert node_hits[0][0] in ("ticket:main:FP-101", "code:GetSafetyStockFairShare")

    edge_hits = bm25.search_edge_endpoints("implements FP-101")
    endpoint_ids = [nid for nid, _ in edge_hits]
    assert "code:GetSafetyStockFairShare" in endpoint_ids
    assert "ticket:main:FP-101" in endpoint_ids

    # Personalized PageRank seeded on FP-101 surfaces GetSafetyStockFairShare and StockingPoint
    ppr = run_personalized_pagerank(G, {"ticket:main:FP-101": 1.0})
    ppr_ids = [nid for nid, _ in ppr]
    assert "code:GetSafetyStockFairShare" in ppr_ids
    assert "entity:stocking_point" in ppr_ids

    # Semantic reasoning paths
    paths = extract_semantic_reasoning_paths(G, ["ticket:main:FP-101", "code:ComputeProportionalRatio"])
    assert len(paths) >= 1
    assert paths[0]["nodes"] == [
        "ticket:main:FP-101",
        "code:GetSafetyStockFairShare",
        "code:ComputeProportionalRatio",
    ]

    # Louvain communities
    comms = detect_graph_communities(G)
    assert len(comms) >= 1
    assert comms[0]["size"] >= 1

    # Symbol-grounded code snippet jumps to line ~93 instead of line 1
    snippet = extract_grounded_code_snippet(str(code_file), symbol_name="GetSafetyStockFairShare", max_lines=15)
    assert snippet is not None
    assert "Method GetSafetyStockFairShare" in snippet
    assert "ComputeProportionalRatio" in snippet
    assert "header comment line 1\n" not in snippet

    # Full SOTA retrieval result
    sota_res = retrieve_sota_subgraph("How does GetSafetyStockFairShare implement FP-101?", G)
    assert "SEMANTIC REASONING PATHS" in sota_res.formatted_context
    assert "Method GetSafetyStockFairShare" in sota_res.formatted_context


def test_mcp_sota_tools(tmp_path):
    code_file = tmp_path / "Method_GetSafetyStockFairShare.qbl"
    code_file.write_text(
        "Method GetSafetyStockFairShare()\n{\n  return 42.0;\n}\n",
        encoding="utf-8",
    )
    G = _build_sample_graph(str(code_file))
    graph_json_path = tmp_path / "kg.json"
    graph_json_path.write_text(
        json.dumps(
            {
                "nodes": [dict( data) for _, data in G.nodes(data=True)],
                "edges": [
                    {"source": u, "target": v, "relationship": d["relationship"]}
                    for u, v, d in G.edges(data=True)
                ],
            }
        ),
        encoding="utf-8",
    )
    proj_yaml = tmp_path / "project.yaml"
    proj_yaml.write_text(
        f"""
project_name: "MCP SOTA Test"
artifacts:
  knowledge_graph_json: "{str(graph_json_path).replace(chr(92), '/')}"
""",
        encoding="utf-8",
    )

    init_graph(str(proj_yaml))

    hits = search_nodes("GetSafetyStockFairShare")
    assert hits[0]["id"] == "code:GetSafetyStockFairShare"
    assert "rrf_score" in hits[0]

    sub = query_subgraph("How is FP-101 implemented in code?")
    assert sub["focal_nodes"]
    assert sub["ppr_ranked_nodes"]
    assert sub["reasoning_paths"]

    comms = graph_communities()
    assert len(comms) >= 1

    path_res = find_path("ticket:main:FP-101", "code:ComputeProportionalRatio")
    assert path_res["has_path"] is True
    assert "semantic_cost" in path_res

    code_res = read_code_snippet("code:GetSafetyStockFairShare")
    assert "Method GetSafetyStockFairShare()" in code_res["code"]

