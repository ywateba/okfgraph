from okfgraph.ingestion.code.merge import CODE_ORIGIN, merge_code_graph


def test_merge_replaces_stale_code_and_keeps_business_layer():
    existing = {
        "metadata": {},
        "nodes": [
            {"id": "BR-1", "type": "BusinessRule", "name": "Rule"},
            {"id": "FP-1", "type": "Ticket", "name": "Ticket"},
            {"id": "CodeMethod A.Old()", "type": "CodeMethod", "name": "A.Old()"},
            {"id": "CodeMethod A.Keep()", "type": "CodeMethod", "name": "A.Keep()"},
            {"id": "CodeClass A", "type": "CodeClass", "name": "A"},
            {"id": "UIView Gone", "type": "UIView", "name": "Gone", "origin": CODE_ORIGIN},
        ],
        "edges": [
            {"source": "BR-1", "target": "CodeMethod A.Old()", "relationship": "implemented_by"},
            {"source": "BR-1", "target": "CodeMethod A.Keep()", "relationship": "implemented_by"},
            {"source": "BR-1", "target": "FP-1", "relationship": "relates_to"},
            {"source": "CodeClass A", "target": "CodeMethod A.Old()", "relationship": "has_method"},
            {"source": "CodeMethod A.Keep()", "target": "CodeMethod A.Old()", "relationship": "calls"},
        ],
    }
    code_graph = {
        "nodes": [
            {"id": "CodeClass A", "type": "CodeClass", "name": "A"},
            {"id": "CodeMethod A.Keep()", "type": "CodeMethod", "name": "A.Keep()", "filepath": "a.py"},
            {"id": "CodeMethod A.New()", "type": "CodeMethod", "name": "A.New()"},
        ],
        "edges": [
            {"source": "CodeClass A", "target": "CodeMethod A.Keep()", "relationship": "has_method"},
            {"source": "CodeMethod A.Keep()", "target": "CodeMethod A.New()", "relationship": "calls"},
        ],
    }

    merged, stats = merge_code_graph(existing, code_graph)

    ids = {n["id"] for n in merged["nodes"]}
    assert ids == {"BR-1", "FP-1", "CodeClass A", "CodeMethod A.Keep()", "CodeMethod A.New()"}
    keep = next(n for n in merged["nodes"] if n["id"] == "CodeMethod A.Keep()")
    assert keep["filepath"] == "a.py" and keep["origin"] == CODE_ORIGIN
    edges = {(e["source"], e["target"], e["relationship"]) for e in merged["edges"]}
    assert edges == {
        ("BR-1", "CodeMethod A.Keep()", "implemented_by"),
        ("BR-1", "FP-1", "relates_to"),
        ("CodeClass A", "CodeMethod A.Keep()", "has_method"),
        ("CodeMethod A.Keep()", "CodeMethod A.New()", "calls"),
    }
    assert stats["code_nodes_removed"] == 2
    assert stats["code_nodes_added"] == 1
    assert merged["metadata"]["nodes_count"] == 5

    again, again_stats = merge_code_graph(merged, code_graph)
    assert {n["id"] for n in again["nodes"]} == ids
    assert again_stats["code_nodes_removed"] == 0 and again_stats["code_nodes_added"] == 0


def test_merge_preserves_ticket_component_nodes_when_extractor_emits_component():
    existing = {
        "metadata": {},
        "nodes": [
            {"id": "component:main:Backend", "type": "Component", "name": "Backend"},
            {"id": "ticket:main:TCK-1", "type": "Ticket", "name": "TCK-1"},
        ],
        "edges": [
            {"source": "ticket:main:TCK-1", "target": "component:main:Backend", "relationship": "belongs_to"},
        ],
    }
    code_graph = {
        "nodes": [
            {"id": "ui:Navbar", "type": "Component", "name": "Navbar"},
        ],
        "edges": [],
    }
    merged, _ = merge_code_graph(existing, code_graph)
    ids = {n["id"] for n in merged["nodes"]}
    assert "component:main:Backend" in ids
    assert "ui:Navbar" in ids
    assert ("ticket:main:TCK-1", "component:main:Backend", "belongs_to") in {
        (e["source"], e["target"], e["relationship"]) for e in merged["edges"]
    }
