"""Tests for OKFGraph's CodeExtractor (`okfgraph.code_extractors`) and MCP (`okfgraph.mcp_plugins`) plugin standards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import networkx as nx
import pytest

from okfgraph.ingestion.code.base import CodeExtractor
from okfgraph.ingestion.code.registry import (
    get_code_extractor,
    list_code_extractors,
    register_code_extractor,
    resolve_code_extractor,
    unregister_code_extractor,
)
from okfgraph.query.mcp_plugins import MCPPluginContext, load_mcp_plugins


class _DummyDSLCodeExtractor(CodeExtractor):
    name = "dummy_dsl"
    extensions = (".dsl", ".spec")
    description = "Test external language extractor"
    priority = 90

    def extract(self, repo_path: str, cfg: Any = None) -> dict[str, Any]:
        return {
            "nodes": [{"id": "code:class:a.dsl:Demo", "type": "CodeClass", "name": "Demo", "source": "a.dsl"}],
            "edges": [],
        }


def test_code_extractor_registry_and_extension_resolution():
    try:
        register_code_extractor(_DummyDSLCodeExtractor)
        all_ext = list_code_extractors()
        assert "python" in all_ext
        assert "graphify" in all_ext
        assert "dummy_dsl" in all_ext

        # Extension auto-resolution picks specialized plugin
        resolved = resolve_code_extractor([".dsl", ".def"])
        assert resolved.name == "dummy_dsl"

        # Pure Python resolves to built-in 4-edge Python AST extractor
        py_ext = resolve_code_extractor([".py"])
        assert py_ext.name == "python"
        py_graph = py_ext.extract("benchmarks/sample_project/src")
        assert len(py_graph["nodes"]) > 0
        assert len(py_graph["edges"]) > 0

        # Explicit preferred_name overrides extension matching
        explicit = resolve_code_extractor([".py"], preferred_name="dummy_dsl")
        assert explicit.name == "dummy_dsl"
        out = explicit.extract(".")
        assert len(out["nodes"]) == 1
    finally:
        unregister_code_extractor("dummy_dsl")

    with pytest.raises(KeyError):
        get_code_extractor("nonexistent_extractor")


class _FakeMCPServer:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn
        return decorator


@dataclass
class _FakeEntryPoint:
    name: str
    value: str
    target: Any

    def load(self) -> Any:
        return self.target


def test_load_mcp_plugins_registers_tools_respects_readonly_and_isolates_errors():
    G = nx.DiGraph()
    G.add_node("code:class:orders.py:OrderService", type="CodeClass", name="OrderService")

    def good_plugin(server, ctx: MCPPluginContext) -> None:
        @server.tool()
        def custom_read_tool() -> dict:
            return {"nodes": ctx.get_graph().number_of_nodes()}

        if not ctx.is_read_only():
            @server.tool()
            def custom_write_tool() -> dict:
                return {"mutated": True}

    def broken_plugin(_server, _ctx: MCPPluginContext) -> None:
        raise RuntimeError("boom")

    eps = [
        _FakeEntryPoint("good", "pkg:good_plugin", good_plugin),
        _FakeEntryPoint("broken", "pkg:broken_plugin", broken_plugin),
    ]

    # 1. Read-write mode loads both tools and isolates broken plugin
    srv_rw = _FakeMCPServer()
    ctx_rw = MCPPluginContext(
        get_graph=lambda: G,
        get_retriever=lambda: None,
        get_config=lambda: None,
        is_read_only=lambda: False,
        reload_graph=lambda _p=None: None,
    )
    res_rw = load_mcp_plugins(srv_rw, ctx_rw, entry_points_fn=lambda: eps)
    assert [r["status"] for r in res_rw] == ["loaded", "error"]
    assert "custom_read_tool" in srv_rw.tools
    assert "custom_write_tool" in srv_rw.tools
    assert srv_rw.tools["custom_read_tool"]() == {"nodes": 1}

    # 2. Read-only mode omits mutating tool
    srv_ro = _FakeMCPServer()
    ctx_ro = MCPPluginContext(
        get_graph=lambda: G,
        get_retriever=lambda: None,
        get_config=lambda: None,
        is_read_only=lambda: True,
        reload_graph=lambda _p=None: None,
    )
    load_mcp_plugins(srv_ro, ctx_ro, entry_points_fn=lambda: eps)
    assert "custom_read_tool" in srv_ro.tools
    assert "custom_write_tool" not in srv_ro.tools

    # 3. Disabled mode loads zero plugins
    srv_off = _FakeMCPServer()
    assert load_mcp_plugins(srv_off, ctx_rw, disabled=True, entry_points_fn=lambda: eps) == []
    assert srv_off.tools == {}
