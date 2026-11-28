"""
Extensible MCP Server Plugin Loader (`okfgraph.mcp_plugins`).

Allows external packages (e.g. `okfgraph-rust`, `okfgraph-dbt`, etc.) to
register custom MCP tools, prompts, or resources directly on the OKFGraph MCP server
without modifying `okfgraph` core.

Plugin packages declare an entry point in their `pyproject.toml`:

    [project.entry-points."okfgraph.mcp_plugins"]
    my_plugin = "my_pkg.mcp:register_mcp_tools"

Where `register_mcp_tools(server, ctx: MCPPluginContext)` registers tools on `server`
using `@server.tool()` and reads live graph/config state through `ctx`.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys
from dataclasses import dataclass
from typing import Any, Callable, Optional

MCP_PLUGIN_ENTRY_POINT_GROUP = "okfgraph.mcp_plugins"


@dataclass
class MCPPluginContext:
    """Safe runtime handle passed to MCP server plugins during registration."""

    get_graph: Callable[[], Any]
    get_retriever: Callable[[], Any]
    get_config: Callable[[], Any]
    is_read_only: Callable[[], bool]
    reload_graph: Callable[[Optional[str]], Any]


def load_mcp_plugins(
    server: Any,
    ctx: MCPPluginContext,
    *,
    disabled: bool = False,
    entry_points_fn: Optional[Callable[[], Any]] = None,
) -> list[dict[str, Any]]:
    """
    Discover and register all installed `okfgraph.mcp_plugins` entry points.

    Security & reliability guarantees:
      - Skips all plugins when `disabled=True` or `OKFGRAPH_DISABLE_MCP_PLUGINS=1`.
      - Passes `ctx.is_read_only()` so plugins can omit mutating tools in read-only mode.
      - Isolates exceptions per plugin so one faulty plugin never crashes core MCP tools.
    """
    if disabled or os.environ.get("OKFGRAPH_DISABLE_MCP_PLUGINS") == "1":
        return []

    try:
        eps = (
            entry_points_fn()
            if entry_points_fn is not None
            else importlib.metadata.entry_points(group=MCP_PLUGIN_ENTRY_POINT_GROUP)
        )
    except Exception as exc:
        print(f"[!] Warning: failed discovering MCP plugins: {exc}", file=sys.stderr, flush=True)
        return []

    results: list[dict[str, Any]] = []
    for ep in eps:
        ep_name = getattr(ep, "name", str(ep))
        ep_val = getattr(ep, "value", "")
        try:
            loaded = ep.load()
            if hasattr(loaded, "register") and callable(loaded.register):
                # Support either a class with register(self, server, ctx) or an instance/module
                target = loaded() if isinstance(loaded, type) else loaded
                target.register(server, ctx)
            elif callable(loaded):
                loaded(server, ctx)
            else:
                raise TypeError(
                    f"MCP plugin '{ep_name}' must be a callable(server, ctx) or expose .register(server, ctx)."
                )
            results.append({"name": ep_name, "target": ep_val, "status": "loaded"})
            print(f"[+] Loaded OKFGraph MCP plugin: {ep_name}", file=sys.stderr, flush=True)
        except Exception as exc:
            results.append({"name": ep_name, "target": ep_val, "status": "error", "error": str(exc)})
            print(f"[!] Failed loading MCP plugin '{ep_name}': {exc}", file=sys.stderr, flush=True)

    return results
