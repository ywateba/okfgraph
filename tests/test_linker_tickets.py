from okfgraph.core.config import ProjectConfig
from okfgraph.graph.linker import link_business_to_code, parse_git_log_output


def test_linker_ticket_keys_in_code_and_fake_git_log(tmp_path):
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        """
project_name: "LinkTest"
tickets:
  output_dir: "inputs/tickets"
  scan_git_log: true
  sources:
    - name: main
      type: jira
      key_pattern: "[A-Z][A-Z0-9]+-\\\\d+"
    - name: gh
      type: file
      options: { path: "dummy.csv" }
      key_pattern: "#\\\\d+"
""",
        encoding="utf-8",
    )
    cfg = ProjectConfig(str(yaml_path))

    graph_data = {
        "nodes": [
            {
                "id": "ticket:main:FP-101",
                "type": "Ticket",
                "name": "FP-101 Safety Stock Fair Share",
                "ticket_key": "FP-101",
                "source": "main",
                "description": "Fair share calculation.",
            },
            {
                "id": "ticket:gh:#42",
                "type": "Ticket",
                "name": "#42 Fix batch rounding",
                "ticket_key": "#42",
                "source": "gh",
                "description": "Batch rounding issue.",
            },
            {
                "id": "code:GetSafetyStockFairShare",
                "type": "CodeMethod",
                "name": "GetSafetyStockFairShare",
                "description": "Implements requirement FP-101 and ignores FP-999 and step #42.",
                "filepath": "src/planner/fair_share.qbl",
            },
            {
                "id": "code:RoundBatchQuantity",
                "type": "CodeMethod",
                "name": "RoundBatchQuantity",
                "description": "See fixes #42 for rounding details.",
                "filepath": "src/planner/batch.qbl",
            },
        ],
        "edges": [],
    }

    fake_raw_git_log = (
        "\x1eabcdef1234567890\x1ffeat(planner): implement FP-101 and close #42\x1f"
        "Detailed commit body.\x1f\nsrc/planner/fair_share.qbl\n"
    )
    commits = parse_git_log_output(fake_raw_git_log)
    assert len(commits) == 1
    assert commits[0]["sha"] == "abcdef1234567890"
    assert commits[0]["files"] == ["src/planner/fair_share.qbl"]

    updated, _ = link_business_to_code(graph_data, cfg=cfg, git_commits=commits)

    node_ids = {n["id"] for n in updated["nodes"]}
    assert "commit:abcdef12" in node_ids

    edge_set = {(e["source"], e["target"], e["relationship"]) for e in updated["edges"]}

    # Direct docstring/description mention of FP-101 -> implements
    assert ("code:GetSafetyStockFairShare", "ticket:main:FP-101", "implements") in edge_set
    # Non-existent FP-999 is not linked
    assert not any("FP-999" in e["target"] for e in updated["edges"])
    # 'step #42' in GetSafetyStockFairShare did NOT false-positive, but commit touching fair_share.qbl linked it;
    # let's check RoundBatchQuantity had 'fixes #42' in code description:
    assert ("code:RoundBatchQuantity", "ticket:gh:#42", "implements") in edge_set
    # Commit node linked to both FP-101 and #42:
    assert ("commit:abcdef12", "ticket:main:FP-101", "implements") in edge_set
    assert ("commit:abcdef12", "ticket:gh:#42", "implements") in edge_set
