"""Tests for the multi-turn MCP-first localization harness (benchmarks/run_multiturn_eval.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import networkx as nx

_BENCH_DIR = str(Path(__file__).resolve().parents[1] / "benchmarks")
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

import pytest

from run_benchmark import OKFGraphSOTARetriever
from run_multiturn_eval import (
    assert_localhost_url,
    extract_json_object,
    extract_symbol_query,
    prepare_blind_batch,
    run_deterministic_turn2,
    run_local_llm_2turn,
    score_prediction_item,
    score_predictions_vs_turn1,
)


def _mini_graph() -> nx.DiGraph:
    G = nx.DiGraph()
    G.add_node(
        "code:file:core/runserver.py",
        type="File",
        name="core/runserver.py",
        source="core/runserver.py",
        description="Development server management command",
    )
    G.add_node(
        "code:method:core/runserver.py:Command.on_bind",
        type="CodeMethod",
        name="Command.on_bind",
        source="core/runserver.py",
        description="Print startup banner and production warning on bind",
    )
    G.add_node(
        "code:file:utils/deprecation.py",
        type="File",
        name="utils/deprecation.py",
        source="utils/deprecation.py",
        description="Deprecation warning helper utilities",
    )
    G.add_node(
        "code:func:utils/deprecation.py:warn_about_use",
        type="Function",
        name="warn_about_use",
        source="utils/deprecation.py",
        description="Emit warning about deprecated usage",
    )
    G.add_edge("code:file:core/runserver.py", "code:method:core/runserver.py:Command.on_bind", type="contains")
    G.add_edge("code:file:utils/deprecation.py", "code:func:utils/deprecation.py:warn_about_use", type="contains")
    return G


def test_prepare_blind_batch_strips_ground_truth():
    G = _mini_graph()
    retr = OKFGraphSOTARetriever(G)
    records = [
        {
            "instance_id": "demo-1",
            "repo": "django/django",
            "category": "Feature Request",
            "problem_statement": "Add warning to runserver Command.on_bind",
            "edit_functions": ["django/core/runserver.py:Command.on_bind"],
            "patch": "diff --git a/django/core/runserver.py ...",
        }
    ]
    batch = prepare_blind_batch(records, G, retr, repo="django/django", limit=5)
    assert len(batch) == 1
    item = batch[0]
    assert item["instance_id"] == "demo-1"
    assert "edit_functions" not in item
    assert "patch" not in item
    assert len(item["turn1_candidates"]) > 0


def test_extract_symbol_query_finds_paths_and_identifiers():
    q = extract_symbol_query(
        "Fix `SpatialRefSysMixin.srs` in contrib/gis/models.py and call `get_bound_field` on BaseForm."
    )
    assert "contrib/gis/models.py" in q
    assert "SpatialRefSysMixin" in q
    assert "get_bound_field" in q
    assert "BaseForm" in q


def test_score_prediction_item_is_strict():
    gt_files = {"core/runserver.py", "shortcuts.py"}
    gt_funcs = {("core/runserver.py", "on_bind")}

    # Only 1 of 2 files -> strict File Acc@1/3/5 must all be 0
    partial = score_prediction_item(["core/runserver.py"], [("core/runserver.py", "on_bind")], gt_files, gt_funcs)
    assert partial["f1"] == 0
    assert partial["f5"] == 0
    assert partial["fn5"] == 1

    # Both files in top-3 -> strict File Acc@3 and Acc@5 are 1, Acc@1 is 0
    full = score_prediction_item(
        ["core/runserver.py", "shortcuts.py"],
        [("core/runserver.py", "on_bind")],
        gt_files,
        gt_funcs,
    )
    assert full["f1"] == 0
    assert full["f3"] == 1
    assert full["f5"] == 1
    assert full["fn5"] == 1


def test_score_predictions_vs_turn1_and_deterministic_turn2():
    G = _mini_graph()
    retr = OKFGraphSOTARetriever(G)
    records = [
        {
            "instance_id": "demo-1",
            "repo": "django/django",
            "problem_statement": "Add warning to `Command.on_bind` in core/runserver.py",
            "edit_functions": ["django/core/runserver.py:Command.on_bind"],
        }
    ]
    f2, fn2 = run_deterministic_turn2(G, retr, records[0]["problem_statement"])
    assert "core/runserver.py" in f2
    assert ("core/runserver.py", "on_bind") in fn2

    preds = {"demo-1": {"files": ["core/runserver.py"], "funcs": [["core/runserver.py", "on_bind"]]}}
    rep = score_predictions_vs_turn1(records, preds, G, retr, pkg_prefix="django", is_locbench=True)
    assert rep["multiturn_summary"]["file_acc_1"] == 100.0
    assert rep["multiturn_summary"]["func_acc_5"] == 100.0


def test_assert_localhost_url_blocks_cloud_endpoints():
    assert assert_localhost_url("http://localhost:1234/v1/") == "http://localhost:1234/v1"
    assert assert_localhost_url("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"
    with pytest.raises(ValueError, match="Refusing non-localhost"):
        assert_localhost_url("https://api.openai.com/v1")


def test_extract_json_object_handles_think_blocks_and_fences():
    raw = '<think>Let me analyze this...</think>\n```json\n{"files": ["a.py"], "funcs": [["a.py", "foo"]]}\n```'
    obj = extract_json_object(raw)
    assert obj == {"files": ["a.py"], "funcs": [["a.py", "foo"]]}


def test_run_local_llm_2turn_with_mock_chat():
    G = _mini_graph()
    retr = OKFGraphSOTARetriever(G)
    records = [
        {
            "instance_id": "demo-1",
            "repo": "django/django",
            "problem_statement": "Add production warning to runserver",
            "edit_functions": ["django/core/runserver.py:Command.on_bind"],
        }
    ]
    blind = prepare_blind_batch(records, G, retr, repo="django/django", limit=1)
    responses = iter([
        '{"followup_queries": ["runserver on_bind"], "inspect_nodes": ["code:file:core/runserver.py"]}',
        '{"files": ["core/runserver.py"], "funcs": [["core/runserver.py", "on_bind"]]}',
    ])

    def fake_chat(*_args, **_kwargs):
        return next(responses)

    preds, stats = run_local_llm_2turn(
        blind,
        G,
        retr,
        base_url="http://localhost:1234/v1",
        model="google/gemma-4-e4b",
        chat_fn=fake_chat,
    )
    assert stats["t1_json_ok"] == 1
    assert stats["t2_json_ok"] == 1
    assert preds["demo-1"]["files"][0] == "core/runserver.py"
    assert preds["demo-1"]["funcs"][0] == ["core/runserver.py", "on_bind"]

