import json
import os
import sys

from okfgraph.cli import main as cli_main
from okfgraph.core.config import ProjectConfig
from okfgraph.docs.features import group_by_epic, load_tasks
from okfgraph.graph.builder import build_knowledge_graph
from okfgraph.graph.linker import link_business_to_code
from okfgraph.tickets.store import open_store


def test_cli_list_connectors_and_init(tmp_path, capsys):
    rc = cli_main(["tickets", "list-connectors"])
    assert rc == 0
    out = capsys.readouterr().out
    for expected in ("jira", "file", "github", "gitlab", "azure_devops", "python"):
        assert expected in out

    proj_yaml = tmp_path / "project.yaml"
    rc_init = cli_main(["init", "--name", "Fresh Init", "--path", str(proj_yaml)])
    assert rc_init == 0
    cfg = ProjectConfig(str(proj_yaml))
    # Fresh init has all sample sources commented out
    assert cfg.has_tickets is False


def test_cli_new_connector_scaffold(tmp_path):
    rc = cli_main(["tickets", "new-connector", "redmine", "--dir", str(tmp_path)])
    assert rc == 0
    conn_file = tmp_path / "redmine_connector.py"
    test_file = tmp_path / "test_redmine_connector.py"
    assert conn_file.exists()
    assert test_file.exists()

    # Load and execute the scaffolded test function directly
    sys.path.insert(0, str(tmp_path))
    try:
        import importlib
        mod = importlib.import_module("test_redmine_connector")
        mod.test_redmine_connector_contract()
    finally:
        sys.path.remove(str(tmp_path))


def test_csv_only_project_pipeline_end_to_end(tmp_path, capsys):
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    sample_csv = os.path.join(repo_root, "examples", "tickets", "sample.csv").replace("\\", "/")

    proj_yaml = tmp_path / "project.yaml"
    proj_yaml.write_text(
        f"""
project_name: "CSV Only Project"
project_folder: "{str(tmp_path).replace(chr(92), '/')}"
tickets:
  output_dir: "inputs/tickets"
  sources:
    - name: csv_main
      type: file
      options:
        path: "{sample_csv}"
        format: csv
        comment_separator: "||"
      mapping:
        status:
          in_progress: ["In Dev"]
        fields:
          key: "Issue ID"
          title: "Subject"
          type: "Tracker"
          parent_key: "Parent task"
artifacts:
  structured_json_dir: "artifacts/structured_json"
  markdown_features_dir: "artifacts/markdown_features"
  markdown_concepts_dir: "artifacts/markdown_concepts"
  knowledge_graph_json: "artifacts/knowledge_graph_nodes_edges.json"
""",
        encoding="utf-8",
    )

    # 1. `okfgraph tickets test`
    rc_test = cli_main(["tickets", "test", "--project", str(proj_yaml)])
    assert rc_test == 0
    test_out = capsys.readouterr().out
    assert "TCK-100" in test_out

    # 2. `okfgraph tickets sync`
    rc_sync = cli_main(["tickets", "sync", "--project", str(proj_yaml)])
    assert rc_sync == 0

    cfg = ProjectConfig(str(proj_yaml))
    store = open_store(cfg)
    tickets = load_tasks(store)
    assert set(tickets.keys()) == {"TCK-100", "TCK-101", "TCK-102"}
    groups = group_by_epic(tickets)
    assert "Epic_TCK-100" in groups

    # 3. Build Knowledge Graph -> Ticket & Component nodes appear in knowledge_graph_nodes_edges.json
    graph_json, _ = build_knowledge_graph(cfg)
    assert os.path.exists(cfg.knowledge_graph_json)

    with open(cfg.knowledge_graph_json, "r", encoding="utf-8") as f:
        persisted = json.load(f)

    ticket_nodes = [n for n in persisted["nodes"] if n.get("type") == "Ticket"]
    assert len(ticket_nodes) == 3
    ticket_ids = {n["id"] for n in ticket_nodes}
    assert "ticket:csv_main:TCK-100" in ticket_ids
    assert "ticket:csv_main:TCK-101" in ticket_ids
    assert "ticket:csv_main:TCK-102" in ticket_ids

    # 4. Link code node referencing TCK-101
    persisted["nodes"].append(
        {
            "id": "code:GetSafetyStockFairShare",
            "type": "CodeMethod",
            "name": "GetSafetyStockFairShare",
            "description": "Implements TCK-101 fair share logic.",
        }
    )
    linked_graph, new_edges = link_business_to_code(persisted, cfg=cfg)
    assert new_edges >= 1
    assert any(
        e["source"] == "code:GetSafetyStockFairShare"
        and e["target"] == "ticket:csv_main:TCK-101"
        and e["relationship"] == "implements"
        for e in linked_graph["edges"]
    )
