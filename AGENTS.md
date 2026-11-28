# OKFGraph MCP-First Rules (`AGENTS.md`)

All LLM interactions with `okfgraph`—both for **creating/updating the knowledge graph** and for **querying/reasoning over it**—**MUST** go through the `okfgraph` MCP Server (`okfgraph.query.mcp_server`).

## 1. Never Call External LLMs Directly from Pipeline Scripts
- `llm_config.json` is configured with `"active_provider": "mcp"` and `"enforce_mcp_only": true`.
- Do not bypass the MCP server to call cloud LLM APIs (`gemini`, `openai`, `deepseek`, `anthropic`) directly from standalone scripts.

## 2. Creating & Updating the Knowledge Graph via MCP Tools
When building or updating a project's knowledge graph, always use the `okfgraph` MCP server creation tools in order:
0. **`migrate_project_config`** — If `graph_summary` indicates `is_legacy_schema: true`, run `migrate_project_config` to upgrade `project.yaml` to schema v2.
1. **`sync_tickets`** — Pull and normalize tickets from configured ticket connectors (`jira`, `github`, `gitlab`, `azure_devops`, `file`) into `TicketStore`.
2. **`extract_raw_documents`** — Extract raw text from business/technical documentation (`.docx`, `.pptx`, `.txt`, `.md`).
3. **`get_raw_document_text`** & **`submit_structured_document`** — Read each extracted document's text via MCP, extract structured `business_rules`, `key_entities`, `processes`, and `related_ticket_keywords` using the Host LLM, and persist them via `submit_structured_document`.
4. **`extract_code_ast`** — Run deterministic AST extraction (built-in `python` / `graphify` or any installed `okfgraph.code_extractors` plugin) on the source code repository.
5. **`upsert_graph_knowledge`** — Directly add or refine custom nodes (`Entity`, `BusinessRule`, `Concept`, `Ticket`, `CodeClass`, `CodeMethod`) and semantic edges (`implements`, `applies_to`, `references_concept`, `calls`).
6. **`build_and_reload_graph`** — Assemble `knowledge_graph.json`, run cross-domain entity/ticket/commit linking, and hot-reload the in-memory graph and BM25 index.

## 3. Querying & Reasoning Over the Knowledge Graph via MCP Tools
When answering questions about business rules, tickets, architecture, or code implementation, always use the `okfgraph` MCP query tools:
- **`query_subgraph`** — Primary SOTA GraphRAG retrieval (4-way Reciprocal Rank Fusion + Personalized PageRank + minimum-cost semantic reasoning paths + Louvain community summaries).
- **`graph_summary`** / **`graph_communities`** — Inspect high-level graph statistics and Louvain domain communities.
- **`search_nodes`** / **`get_node_details`** / **`get_neighbors`** — Inspect specific graph nodes and their incoming/outgoing edges.
- **`find_path`** — Find minimum-cost semantic paths between two nodes.
- **`trace_call_hierarchy`** — Trace upstream callers or downstream callees of a method/function.
- **`get_ticket`** — Retrieve a canonical ticket from `TicketStore` along with its connected graph neighborhood.
- **`read_code_snippet`** — Read symbol-grounded source code snippets around a class/method definition.
