# OKFGraph Plugin Architecture Standard

OKFGraph is designed as a **language-agnostic, domain-agnostic core** that third-party packages can extend cleanly via standard Python `importlib.metadata` entry points — with **zero edits to `okfgraph` core**.

## The 4 Official Extension Points

| Entry-Point Group | Contract / Base Class | Purpose |
|---|---|---|
| `okfgraph.code_extractors` | `okfgraph.ingestion.code.base.CodeExtractor` | Add custom language AST / architecture extractors (e.g., Go, Rust, SAP ABAP, proprietary DSLs) |
| `okfgraph.mcp_plugins` | `register_mcp_tools(server, ctx: MCPPluginContext)` | Register domain-specific MCP tools on the OKFGraph MCP server |
| `okfgraph.ticket_connectors` | `okfgraph.tickets.base.TicketConnector` | Connect custom issue trackers into `TicketStore` |
| `okfgraph.doc_connectors` | `okfgraph.ingestion.business.connectors.base.DocumentConnector` | Connect custom remote document stores / wikis |

---

## 1. Building a Code Extractor Plugin (`okfgraph.code_extractors`)

Subclass `CodeExtractor` and return a standard `{"nodes": [...], "edges": [...]}` dictionary:

```python
from okfgraph.ingestion.code.base import CodeExtractor

class MyLangExtractor(CodeExtractor):
    name = "mylang"
    extensions = (".mlg", ".def")
    description = "Deterministic AST extractor for MyLang repositories."
    priority = 80  # > 60 takes precedence over built-in defaults for matching extensions

    def extract(self, repo_path: str, cfg=None) -> dict:
        return {
            "nodes": [
                {
                    "id": "code:class:orders.mlg:OrderService",
                    "type": "CodeClass",
                    "name": "OrderService",
                    "source": "orders.mlg",
                    "description": "Order lifecycle service",
                }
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

Register it in your plugin package's `pyproject.toml`:

```toml
[project.entry-points."okfgraph.code_extractors"]
mylang = "okfgraph_mylang:MyLangExtractor"
```

Once installed (`pip install okfgraph-mylang`), both `okfgraph build` and the MCP `extract_code_ast` tool automatically detect it whenever `project.yaml` includes `.mlg` or `.def` in `inputs.source_code.file_extensions`.

---

## 2. Extending the MCP Server (`okfgraph.mcp_plugins`)

A plugin package can register its own MCP tools alongside OKFGraph's built-in GraphRAG tools by exporting a `register_mcp_tools(server, ctx)` callable (or a class with `.register(server, ctx)`):

```python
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

Declare the entry point in your plugin's `pyproject.toml`:

```toml
[project.entry-points."okfgraph.mcp_plugins"]
mylang = "okfgraph_mylang.mcp:register_mcp_tools"
```

### `MCPPluginContext` API
- `ctx.get_graph()` — Live in-memory `networkx.DiGraph`
- `ctx.get_retriever()` — Live `SOTAQueryEngine` (BM25 + RRF + PPR + Louvain)
- `ctx.get_config()` — Loaded `ProjectConfig`
- `ctx.is_read_only()` — `True` when `--read-only` or `OKFGRAPH_MCP_READ_ONLY=1` is active
- `ctx.reload_graph(project_path=None)` — Hot-reloads the in-memory graph and BM25 index

### Security & Isolation Controls
- Pass `--disable-plugins` (or set `OKFGRAPH_DISABLE_MCP_PLUGINS=1`) to run the MCP server with core tools only.
- Exceptions raised by third-party plugins during registration are caught and logged to `stderr` so a faulty plugin never crashes core OKFGraph tools.
- Agents can inspect active plugins at runtime via the built-in `list_plugins` MCP tool.

---

## 3. Ticket & Document Connector Plugins

```toml
[project.entry-points."okfgraph.ticket_connectors"]
redmine = "okfgraph_redmine:RedmineConnector"

[project.entry-points."okfgraph.doc_connectors"]
notion = "okfgraph_notion:NotionDocConnector"
```

Use `okfgraph tickets new-connector <name>` or `okfgraph docs new-connector <name>` to scaffold a connector and contract test automatically.
