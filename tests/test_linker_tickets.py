from types import SimpleNamespace

from okfgraph.core.config import ProjectConfig
from okfgraph.graph.linker import link_business_to_code, parse_git_log_output


def _cfg(**overrides):
    base = dict(
        ticket_sources=[SimpleNamespace(name="main", type="jira", enabled=True, key_pattern=r"FP-\d+")],
        tickets_scan_git_log=False,
        source_code_repo=None,
        linking_max_links_per_node=8,
        linking_min_score=0.5,
        linking_scan_code_text=True,
        linking_max_commit_files=50,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _ticket(key, title, description=""):
    return {
        "id": f"ticket:main:{key}",
        "type": "Ticket",
        "name": f"{key} {title}",
        "ticket_key": key,
        "source": "main",
        "description": description,
    }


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
                "filepath": "src/planner/fair_share.py",
            },
            {
                "id": "code:RoundBatchQuantity",
                "type": "CodeMethod",
                "name": "RoundBatchQuantity",
                "description": "See fixes #42 for rounding details.",
                "filepath": "src/planner/batch.py",
            },
        ],
        "edges": [],
    }

    fake_raw_git_log = (
        "\x1eabcdef1234567890\x1ffeat(planner): implement FP-101 and close #42\x1f"
        "Detailed commit body.\x1f\nsrc/planner/fair_share.py\n"
    )
    commits = parse_git_log_output(fake_raw_git_log)
    assert len(commits) == 1
    assert commits[0]["sha"] == "abcdef1234567890"
    assert commits[0]["files"] == ["src/planner/fair_share.py"]

    updated, _ = link_business_to_code(graph_data, cfg=cfg, git_commits=commits)

    node_ids = {n["id"] for n in updated["nodes"]}
    assert "commit:abcdef12" in node_ids

    edge_set = {(e["source"], e["target"], e["relationship"]) for e in updated["edges"]}

    # Direct docstring/description mention of FP-101 -> implements
    assert ("code:GetSafetyStockFairShare", "ticket:main:FP-101", "implements") in edge_set
    # Non-existent FP-999 is not linked
    assert not any("FP-999" in e["target"] for e in updated["edges"])
    # 'step #42' in GetSafetyStockFairShare did NOT false-positive, but commit touching fair_share.py linked it;
    # let's check RoundBatchQuantity had 'fixes #42' in code description:
    assert ("code:RoundBatchQuantity", "ticket:gh:#42", "implements") in edge_set
    # Commit node linked to both FP-101 and #42:
    assert ("commit:abcdef12", "ticket:main:FP-101", "implements") in edge_set
    assert ("commit:abcdef12", "ticket:gh:#42", "implements") in edge_set


def test_linker_replaces_previous_output_and_keeps_jira_links(tmp_path):
    graph = {
        "nodes": [
            _ticket("FP-1", "Fair share weight"),
            _ticket("FP-2", "Other"),
            {"id": "CodeClass Scenario", "type": "CodeClass", "name": "Scenario"},
            {"id": "commit:deadbeef", "type": "Commit", "name": "old"},
        ],
        "edges": [
            {"source": "ticket:main:FP-1", "target": "CodeClass Scenario", "relationship": "modeled_by"},
            {"source": "commit:deadbeef", "target": "ticket:main:FP-1", "relationship": "implements"},
            {"source": "ticket:main:FP-1", "target": "ticket:main:FP-2", "relationship": "implements"},
        ],
    }
    first, _ = link_business_to_code(graph, cfg=_cfg())
    edges_after_first = sorted((e["source"], e["target"], e["relationship"]) for e in first["edges"])
    second, _ = link_business_to_code(first, cfg=_cfg())
    edges_after_second = sorted((e["source"], e["target"], e["relationship"]) for e in second["edges"])

    assert edges_after_first == edges_after_second
    assert ("ticket:main:FP-1", "ticket:main:FP-2", "implements") in edges_after_second
    assert ("ticket:main:FP-1", "CodeClass Scenario", "modeled_by") not in edges_after_second
    assert "commit:deadbeef" not in {n["id"] for n in second["nodes"]}


def test_commit_files_match_repo_relative_paths_and_skip_ambiguous_basenames(tmp_path):
    repo = tmp_path / "model"
    a = repo / "pkg_a" / "calc_weight.py"
    b = repo / "pkg_b" / "calc_weight.py"
    c = repo / "pkg_b" / "set_bounds.py"
    for p in (a, b, c):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# module\n", encoding="utf-8")
    graph = {
        "nodes": [
            _ticket("FP-7", "Decay size"),
            {"id": "m:a", "type": "CodeFunction", "name": "A.CalcWeight()", "filepath": str(a)},
            {"id": "m:b", "type": "CodeFunction", "name": "B.CalcWeight()", "filepath": str(b)},
            {"id": "m:c", "type": "CodeMethod", "name": "B.SetBounds()", "filepath": str(c)},
        ],
        "edges": [],
    }
    commits = [
        {"sha": "1111111111", "subject": "FP-7 decay", "body": "", "files": ["pkg_a/calc_weight.py"]},
        {"sha": "2222222222", "subject": "FP-7 bounds", "body": "", "files": ["other/calc_weight.py", "x/set_bounds.py"]},
    ]
    updated, _ = link_business_to_code(graph, cfg=_cfg(source_code_repo=str(repo)), git_commits=commits)
    linked = {e["source"] for e in updated["edges"] if e["target"] == "ticket:main:FP-7" and e["source"].startswith("m:")}
    assert linked == {"m:a", "m:c"}
    edge = next(e for e in updated["edges"] if e["source"] == "m:a")
    assert edge["origin"] == "linker"
    assert edge["evidence"] == ["commit:11111111"]
    assert edge["confidence"] == 0.9


def test_source_file_ticket_keys_and_document_citations(tmp_path):
    src_file = tmp_path / "calc_weight.py"
    src_file.write_text("# FP-3105 apply decay only for the first N periods\ndef calc_weight(): pass\n", encoding="utf-8")
    graph = {
        "nodes": [
            _ticket("FP-3105", "Period decay size"),
            {"id": "f:calc", "type": "CodeFunction", "name": "WeightCalculator.calc_weight()", "filepath": str(src_file)},
            {"id": "rule:1", "type": "BusinessRule", "name": "Decay", "description": "Introduced by FP-3105."},
        ],
        "edges": [],
    }
    updated, _ = link_business_to_code(graph, cfg=_cfg())
    edges = {(e["source"], e["target"], e["relationship"]): e for e in updated["edges"]}
    assert edges[("f:calc", "ticket:main:FP-3105", "implements")]["evidence"] == ["code_text"]
    assert ("rule:1", "ticket:main:FP-3105", "references_ticket") in edges

    no_scan, _ = link_business_to_code(
        {"nodes": graph["nodes"], "edges": []}, cfg=_cfg(linking_scan_code_text=False)
    )
    assert not any(e["source"] == "f:calc" for e in no_scan["edges"])


def test_name_matching_is_capped_and_prefers_rare_tokens():
    code = [{"id": f"m:{i}", "type": "CodeMethod", "name": f"Plan{i}Quantity{i}Scenario()"} for i in range(30)]
    code += [
        {"id": "m:fair", "type": "CodeMethod", "name": "SetLowerBoundOnFairShareSafetyStock()"},
        {"id": "c:scenario", "type": "CodeClass", "name": "Scenario"},
    ]
    code += [{"id": f"m:s{i}", "type": "CodeMethod", "name": f"Scenario{i}Helper()"} for i in range(40)]
    ticket = _ticket("FP-9", "Fair share safety stock lower bound", "Check the Scenario and SetLowerBoundOnFairShareSafetyStock.")
    graph = {"nodes": [ticket] + code, "edges": []}

    updated, _ = link_business_to_code(graph, cfg=_cfg(linking_max_links_per_node=3))
    targets = [e for e in updated["edges"] if e["source"] == "ticket:main:FP-9"]
    assert len(targets) <= 3
    assert targets and max(targets, key=lambda e: e["confidence"])["target"] == "m:fair"
    assert all(0 < e["confidence"] <= 0.8 for e in targets)


def test_python_ast_function_and_source_path_linking():
    graph = {
        "nodes": [
            _ticket("FP-20", "Calculate cold chain penalty", "Update calculate_cold_chain_penalty in orders."),
            {"id": "code:func:pkg/orders.py:calculate_cold_chain_penalty", "type": "Function", "name": "calculate_cold_chain_penalty", "source": "pkg/orders.py"},
            {"id": "code:func:pkg/other.py:unrelated_helper", "type": "Function", "name": "unrelated_helper", "source": "pkg/other.py"},
        ],
        "edges": [],
    }
    commits = [
        {"sha": "3333333333", "subject": "FP-20 cold chain fix", "body": "", "files": ["pkg/orders.py"]},
    ]
    updated, _ = link_business_to_code(graph, cfg=_cfg(), git_commits=commits)
    edges = {(e["source"], e["target"], e["relationship"]) for e in updated["edges"]}
    assert ("code:func:pkg/orders.py:calculate_cold_chain_penalty", "ticket:main:FP-20", "implements") in edges
    assert ("ticket:main:FP-20", "code:func:pkg/orders.py:calculate_cold_chain_penalty", "implemented_by") in edges


def test_scan_code_text_skips_sensitive_and_outside_repo_files(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env_file = repo / ".env"
    env_file.write_text("SECRET_TICKET=FP-55\n", encoding="utf-8")
    outside_file = tmp_path / "outside.py"
    outside_file.write_text("# FP-55 leaked outside repo\n", encoding="utf-8")
    inside_file = repo / "service.py"
    inside_file.write_text("# FP-55 valid inside repo\n", encoding="utf-8")

    graph = {
        "nodes": [
            _ticket("FP-55", "Security test"),
            {"id": "code:env", "type": "CodeFile", "name": ".env", "filepath": str(env_file)},
            {"id": "code:out", "type": "CodeFile", "name": "outside.py", "filepath": str(outside_file)},
            {"id": "code:in", "type": "CodeFile", "name": "service.py", "filepath": str(inside_file)},
        ],
        "edges": [],
    }
    updated, _ = link_business_to_code(graph, cfg=_cfg(source_code_repo=str(repo)))
    linked = {e["source"] for e in updated["edges"] if e["target"] == "ticket:main:FP-55"}
    assert "code:in" in linked
    assert "code:env" not in linked
    assert "code:out" not in linked
