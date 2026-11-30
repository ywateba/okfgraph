# OKFGraph Plugin Authoring & Architecture Guide

OKFGraph is designed as a **language-agnostic, domain-agnostic core** that third-party Python packages can extend cleanly via standard `importlib.metadata` entry points — with **zero edits to `okfgraph` core**.

---

## The 4 Official Extension Points

| Entry-Point Group | Contract / Base Class | Purpose |
|---|---|---|
| `okfgraph.code_extractors` | `okfgraph.ingestion.code.base.CodeExtractor` | Add custom language AST / architecture extractors (e.g., Go, Rust, SAP ABAP, proprietary DSLs) |
| `okfgraph.mcp_plugins` | `register_mcp_tools(server, ctx: MCPPluginContext)` | Register domain-specific MCP tools on the OKFGraph MCP server |
| `okfgraph.ticket_connectors` | `okfgraph.tickets.base.TicketConnector` | Connect custom issue trackers into `TicketStore` |
| `okfgraph.doc_connectors` | `okfgraph.ingestion.documents.base.DocumentConnector` | Connect custom remote document stores / wikis |

---

## Step-by-Step: Create & Install Your First Plugin (5 Minutes)

### 1. Create the Package Layout

```text
okfgraph-mylang/
├── pyproject.toml
├── src/
│   └── okfgraph_mylang/
│       ├── __init__.py
│       ├── extractor.py        # CodeExtractor subclass
│       └── mcp_tools.py        # register_mcp_tools(server, ctx)
└── tests/
    └── test_plugin.py
```

### 2. Write `pyproject.toml`

Declare one or more OKFGraph entry points under `[project.entry-points."..."]`:

```toml
[build-system]
requires = ["setuptools>=61.0"]
build-backend = "setuptools.build_meta"

[project]
name = "okfgraph-mylang"
version = "0.1.0"
description = "Custom MyLang AST extractor and MCP tools for OKFGraph"
requires-python = ">=3.10"
dependencies = ["okfgraph>=1.0.0"]

[project.entry-points."okfgraph.code_extractors"]
mylang = "okfgraph_mylang:MyLangExtractor"

[project.entry-points."okfgraph.mcp_plugins"]
mylang = "okfgraph_mylang:register_mcp_tools"

[tool.setuptools.packages.find]
where = ["src"]
include = ["okfgraph_mylang*"]
```

### 3. Implement Your Code Extractor (`okfgraph.code_extractors`)

Subclass `CodeExtractor` and return a standard `{"nodes": [...], "edges": [...]}` dictionary:

```python
# src/okfgraph_mylang/extractor.py
from typing import Any
from okfgraph.ingestion.code.base import CodeExtractor


class MyLangExtractor(CodeExtractor):
    name = "mylang"
    extensions = (".mlg", ".def")
    description = "Deterministic AST extractor for MyLang repositories."
    priority = 80  # > 60 takes precedence over built-in defaults for matching extensions

    def extract(self, repo_path: str, cfg: Any = None) -> dict[str, Any]:
        return {
            "nodes": [
                {
                    "id": "code:file:orders.mlg",
                    "type": "File",
                    "name": "orders.mlg",
                    "source": "orders.mlg",
                },
                {
                    "id": "code:class:orders.mlg:OrderService",
                    "type": "CodeClass",
                    "name": "OrderService",
                    "source": "orders.mlg",
                    "description": "Order lifecycle service",
                },
            ],
            "edges": [
                {
                    "source": "code:file:orders.mlg",
                    "target": "code:class:orders.mlg:OrderService",
                    "type": "contains",
                }
            ],
        }
```

### 4. Register Custom MCP Server Tools (`okfgraph.mcp_plugins`)

Export a `register_mcp_tools(server, ctx)` callable (or a class with `.register(server, ctx)`):

```python
# src/okfgraph_mylang/mcp_tools.py
from okfgraph.query.mcp_plugins import MCPPluginContext


def register_mcp_tools(server, ctx: MCPPluginContext) -> None:
    @server.tool()
    def analyze_domain_metrics(entity_name: str) -> dict:
        """Example read-only domain tool using the live OKFGraph graph."""
        G = ctx.get_graph()
        if G is None:
            return {"error": "Graph not loaded."}
        matches = [n for n in G.nodes if entity_name.lower() in n.lower()]
        return {"entity": entity_name, "matched_nodes": matches[:20]}

    # Always respect read-only mode before registering mutating tools!
    if not ctx.is_read_only():
        @server.tool()
        def custom_sync() -> dict:
            ctx.reload_graph()
            return {"status": "reloaded"}
```

Export both from `src/okfgraph_mylang/__init__.py`:

```python
from okfgraph_mylang.extractor import MyLangExtractor
from okfgraph_mylang.mcp_tools import register_mcp_tools

__all__ = ["MyLangExtractor", "register_mcp_tools"]
```

### 5. Install & Verify Discovery

Install your plugin into the same Python environment as `okfgraph`:

```bash
pip install -e ./okfgraph-mylang --no-build-isolation --no-deps
```

Verify that OKFGraph automatically discovers both entry points:

```python
from okfgraph.ingestion.code.registry import list_code_extractors, resolve_code_extractor

print(list(list_code_extractors().keys()))       # includes 'mylang'
print(resolve_code_extractor([".mlg"]).name)     # 'mylang'
```

When you run `okfgraph build` (with `file_extensions: [".mlg"]` in `project.yaml`) or start `okfgraph mcp --project project.yaml`:
- `okfgraph build` and the MCP `extract_code_ast` tool automatically route `.mlg` repositories to `MyLangExtractor`.
- `okfgraph mcp` automatically loads `register_mcp_tools` and exposes `analyze_domain_metrics` alongside all core GraphRAG tools (visible via the built-in `list_plugins` MCP tool).

---

## `MCPPluginContext` Reference

Every `okfgraph.mcp_plugins` hook receives an `MCPPluginContext` instance:

| Method | Returns |
|---|---|
| `ctx.get_graph()` | Live in-memory `networkx.DiGraph` |
| `ctx.get_retriever()` | Live `SOTAQueryEngine` (BM25 + RRF + PPR + Louvain) |
| `ctx.get_config()` | Loaded `ProjectConfig` (or `None`) |
| `ctx.is_read_only()` | `True` when `--read-only` or `OKFGRAPH_MCP_READ_ONLY=1` is active |
| `ctx.reload_graph(project_path=None)` | Hot-reloads the in-memory graph and BM25 index |

### Security & Isolation Best Practices
- **Respect read-only mode:** Check `if not ctx.is_read_only():` before registering any tool that writes files or mutates the graph.
- **Contain file paths:** Use `okfgraph.core.security.ensure_within_directory(path, [ctx.get_config().project_folder])` before reading user-supplied paths.
- **Disable plugins in locked-down runs:** Pass `--disable-plugins` (or set `OKFGRAPH_DISABLE_MCP_PLUGINS=1`) to run the MCP server with core tools only.
- **Fault isolation:** Exceptions raised by third-party plugins during registration are caught and logged to `stderr` so a faulty plugin never crashes core OKFGraph tools.

---

## Ticket & Document Connector Plugins

You can also ship custom ticket trackers or remote document connectors using the exact same entry-point pattern:

```toml
[project.entry-points."okfgraph.ticket_connectors"]
redmine = "okfgraph_redmine:RedmineConnector"

[project.entry-points."okfgraph.doc_connectors"]
notion = "okfgraph_notion:NotionDocConnector"
```

Or scaffold a connector + contract test locally in one command:

```bash
okfgraph tickets new-connector redmine --dir .
okfgraph docs new-connector notion --dir .
```
