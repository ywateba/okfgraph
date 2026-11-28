"""Tests for benchmarks/run_locagent_bench.py (LocAgent-protocol N-turn runner)."""

from __future__ import annotations

import sys
from pathlib import Path

import networkx as nx
import pytest

_BENCH_DIR = str(Path(__file__).resolve().parents[1] / "benchmarks")
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from run_benchmark import OKFGraphSOTARetriever
from run_locagent_bench import (
    execute_graph_tool,
    localize_issue_nturns,
    run_benchmark,
    validate_endpoint_url,
)


def _mini_graph() -> nx.DiGraph:
    G = nx.DiGraph()
    G.add_node(
        "code:file:core/management/commands/runserver.py",
        type="File",
        name="core/management/commands/runserver.py",
        source="core/management/commands/runserver.py",
        description="Django runserver development command",
    )
    G.add_node(
        "code:class:core/management/commands/runserver.py:Command",
        type="CodeClass",
        name="Command",
        source="core/management/commands/runserver.py",
        description="Runserver command class",
    )
    G.add_node(
        "code:method:core/management/commands/runserver.py:Command.on_bind",
        type="CodeMethod",
        name="Command.on_bind",
        source="core/management/commands/runserver.py",
        description="Emit startup banner and warning on bind",
    )
    G.add_node(
        "code:file:utils/deprecation.py",
        type="File",
        name="utils/deprecation.py",
        source="utils/deprecation.py",
        description="Deprecation warning helper",
    )
    G.add_edge(
        "code:file:core/management/commands/runserver.py",
        "code:class:core/management/commands/runserver.py:Command",
        type="contains",
    )
    G.add_edge(
        "code:class:core/management/commands/runserver.py:Command",
        "code:method:core/management/commands/runserver.py:Command.on_bind",
        type="contains",
    )
    return G


def test_validate_endpoint_url_enforces_opt_in_for_external():
    assert validate_endpoint_url("http://localhost:11434/v1/") == "http://localhost:11434/v1"
    with pytest.raises(ValueError, match="allow-external"):
        validate_endpoint_url("https://api.openai.com/v1")
    assert (
        validate_endpoint_url("https://api.openai.com/v1/", allow_external=True)
        == "https://api.openai.com/v1"
    )


def test_execute_graph_tools():
    G = _mini_graph()
    retr = OKFGraphSOTARetriever(G)

    s = execute_graph_tool(G, retr, "search_graph", {"query": "runserver on_bind"})
    assert "Command.on_bind" in s

    nb = execute_graph_tool(G, retr, "get_neighbors", {"node_id": "code:class:core/management/commands/runserver.py:Command"})
    assert "Command.on_bind" in nb

    tr = execute_graph_tool(
        G,
        retr,
        "trace_call_hierarchy",
        {"node_id": "code:file:core/management/commands/runserver.py", "direction": "downstream", "depth": 2},
    )
    assert "Command.on_bind" in tr

    det = execute_graph_tool(G, retr, "get_node_details", {"node_id": "code:method:core/management/commands/runserver.py:Command.on_bind"})
    assert "Emit startup banner" in det


def test_nturn_loop_uses_tools_and_scores_locagent_metrics():
    G = _mini_graph()
    retr = OKFGraphSOTARetriever(G)
    records = [
        {
            "instance_id": "django__django-18435",
            "repo": "django/django",
            "problem_statement": "Add warning to runserver that it should not be used for production",
            "edit_functions": ["django/core/management/commands/runserver.py:Command.on_bind"],
        }
    ]

    turns = iter([
        (
            '{"action": "tools", "calls": [{"tool": "search_graph", "args": {"query": "runserver Command on_bind"}}]}',
            {"prompt_tokens": 120, "completion_tokens": 30},
        ),
        (
            '{"action": "tools", "calls": [{"tool": "get_neighbors", "args": {"node_id": "code:class:core/management/commands/runserver.py:Command"}}]}',
            {"prompt_tokens": 180, "completion_tokens": 35},
        ),
        (
            '{"action": "finish", "files": ["core/management/commands/runserver.py"], "funcs": [["core/management/commands/runserver.py", "on_bind"]]}',
            {"prompt_tokens": 240, "completion_tokens": 40},
        ),
    ])

    def fake_chat(*_args, **_kwargs):
        return next(turns)

    report = run_benchmark(
        records,
        G,
        retr,
        pkg_prefix="django",
        is_locbench=True,
        max_turns=4,
        base_url="http://localhost:11434/v1",
        model="llama3.1:latest",
        chat_fn=fake_chat,
    )
    s = report["nturn_summary"]
    assert s["file_acc_1"] == 100.0
    assert s["module_acc_5"] == 100.0
    assert s["func_acc_5"] == 100.0
    assert report["telemetry"]["avg_turns"] == 3.0
    assert report["telemetry"]["avg_tool_calls"] == 2.0
    assert report["telemetry"]["total_prompt_tokens"] == 540
    assert report["telemetry"]["total_completion_tokens"] == 105
