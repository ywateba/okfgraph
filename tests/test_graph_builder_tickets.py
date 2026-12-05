import json
from okfgraph.core.config import ProjectConfig
from okfgraph.graph.builder import build_knowledge_graph
from okfgraph.query.mcp_server import get_ticket, init_graph
from okfgraph.tickets.model import Component, Ticket, TicketLink
from okfgraph.tickets.store import TicketStore


def test_builder_emits_ticket_and_component_nodes_and_edges(tmp_path):
    # Prepare project dirs
    struct_dir = tmp_path / "artifacts" / "structured_json"
    concepts_dir = tmp_path / "artifacts" / "markdown_concepts"
    tickets_dir = tmp_path / "inputs" / "tickets"
    struct_dir.mkdir(parents=True)
    concepts_dir.mkdir(parents=True)

    # 1. Structured JSON with an Entity "StockingPoint"
    (struct_dir / "doc1.json").write_text(
        json.dumps(
            {
                "document_title": "Doc 1",
                "key_entities": [{"name": "StockingPoint", "description": "Warehouse node"}],
                "business_rules": [
                    {
                        "title": "Rule 1",
                        "rule_description": "Safety_Stock must be respected at every StockingPoint.",
                        "category": "Supply Chain",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # 2. Concept Markdown "Safety_Stock"
    (concepts_dir / "Safety_Stock.md").write_text("# Safety Stock\n", encoding="utf-8")

    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        """
project_name: "GraphTest"
jira:
  url: "https://{SUBDOMAIN}.atlassian.net"
  project_key: "FP"
tickets:
  output_dir: "inputs/tickets"
  sources: []
artifacts:
  structured_json_dir: "artifacts/structured_json"
  markdown_concepts_dir: "artifacts/markdown_concepts"
  knowledge_graph_json: "artifacts/knowledge_graph_nodes_edges.json"
""",
        encoding="utf-8",
    )

    cfg = ProjectConfig(str(yaml_path))
    base_url = cfg.base_url

    # 3. Canonical tickets in store
    store = TicketStore(str(tickets_dir))
    store.save_components("main", [Component(source="main", id="1", name="Fair Share", description="FS module")])
    store.save_many(
        [
            Ticket(
                source="main",
                system="jira",
                key="FP-100",
                title="Inventory Epic",
                description="High-level inventory epic.",
                type="epic",
                status="in_progress",
                url=f"{base_url}/browse/FP-100",
            ),
            Ticket(
                source="main",
                system="jira",
                key="FP-101",
                title="Enforce Safety Stock on StockingPoint",
                description="Apply Safety Stock targets across each StockingPoint.",
                type="story",
                status="done",
                parent_key="FP-100",
                components=["Fair Share"],
                links=[TicketLink(type="blocks", target_key="FP-102")],
                url=f"{base_url}/browse/FP-101",
            ),
        ]
    )

    graph_json, json_ld = build_knowledge_graph(cfg)

    node_ids = {n["id"]: n for n in graph_json["nodes"]}
    assert "ticket:main:FP-100" in node_ids
    assert "ticket:main:FP-101" in node_ids
    assert "component:main:Fair Share" in node_ids

    t101_node = node_ids["ticket:main:FP-101"]
    assert t101_node["type"] == "Ticket"
    assert t101_node["ticket_type"] == "story"
    assert t101_node["status"] == "done"
    assert t101_node["url"] == f"{base_url}/browse/FP-101"

    edge_tuples = {(e["source"], e["target"], e["relationship"]) for e in graph_json["edges"]}
    assert ("ticket:main:FP-101", "ticket:main:FP-100", "child_of") in edge_tuples
    assert ("ticket:main:FP-101", "component:main:Fair Share", "belongs_to") in edge_tuples
    assert ("ticket:main:FP-101", "ticket:main:FP-102", "blocks") in edge_tuples
    assert ("ticket:main:FP-101", "concept:safety_stock", "references_concept") in edge_tuples
    assert ("ticket:main:FP-101", "entity:stockingpoint", "mentions_entity") in edge_tuples

    # JSON-LD check
    ld_types = {item["@id"]: item for item in json_ld["@graph"]}
    assert ld_types["okf:ticket:main:FP-101"]["@type"] == "Ticket"
    assert ld_types["okf:ticket:main:FP-101"]["url"] == f"{base_url}/browse/FP-101"

    # MCP get_ticket tool check
    init_graph(str(yaml_path))
    res = get_ticket("FP-101")
    assert res["node_id"] == "ticket:main:FP-101"
    assert res["ticket"]["title"] == "Enforce Safety Stock on StockingPoint"
    assert len(res["neighbors"]) >= 4
