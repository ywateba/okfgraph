---
name: Open-Source Strategy & Phased Roadmap (v2)
category: General
---

# OKFGraph: Positioning & Phased Open-Source Roadmap (v2)

> Revision of [roadmap_and_opensource_strategy.md](roadmap_and_opensource_strategy.md). Adds priorities, phases, positioning, success metrics, risks, and security notes, and aligns items with what already exists in the codebase.

## 1. Positioning

### The problem
AI coding tools see **code in isolation** or **flat document chunks**. They struggle with: *"Why does this code exist, which business rule or ticket required it, and what breaks if I change it?"*

### What OKFGraph does
It links **requirements/specs (`.docx`, `.pptx`, `.md`, `.txt`) ↔ tickets (Jira, GitHub, GitLab, Azure DevOps, CSV/JSON/Markdown) ↔ code AST** into one local knowledge graph. It is queried through an MCP server, with hybrid retrieval (BM25 + dense + exact symbol + graph neighborhood, fused with RRF, Personalized PageRank and Louvain communities) on `networkx` + `chromadb`, with no graph database or Docker required.

### Target users (personas)
| Persona | Pain | Why OKFGraph |
|---|---|---|
| Teams on **niche/proprietary stacks** | Almost no AI tooling understands their code | Pluggable `okfgraph.code_extractors` & `okfgraph.mcp_plugins` architecture |
| Teams with **Jira + spec documents + code** | Requirements and code live in separate worlds | Traceability graph across all three |
| **MCP-first developers** (Claude Desktop, Cursor, Antigravity, Windsurf) | Want context tools without extra LLM API bills | The host LLM builds and queries the graph through MCP |

### Differentiation vs. alternatives
A comparison table must be written and backed by evidence (see Phase 2). Candidates to compare:
- Generic GraphRAG / LightRAG (document-centric, no code or tickets)
- Code-search tools (Sourcegraph/Cody) and code-graph MCP servers (code only, no requirements)
- Plain vector RAG over the repository

> [!IMPORTANT]
> Lead with the niche (specs + tickets + code traceability + pluggable language/MCP plugins) before chasing generic multi-language support, where stronger tools already exist.

## 2. Current State (verified)

| Area | Status |
|---|---|
| CLI: `init`, `migrate-config`, `build`, `export`, `chat`, `trace`, `serve`, `mcp`, `tickets {list-connectors,test,sync,new-connector}`, `diagnose` | Exists |
| MCP server with query and graph-creation tools | Exists |
| Incremental ticket sync (`last_updated` state) | Exists |
| Incremental document processing | Partial (structured JSON is skipped if present; text extraction is not hash-aware) |
| Multi-branch graph | Not implemented (config lists branches only) |
| `schema_version` and config migration | Exists |
| Tests | 51 passing |
| `LICENSE`, `CONTRIBUTING.md`, CI workflow, PyPI release | **Missing** |
| `examples/` | Ticket samples only; no end-to-end quickstart |
| README | Contains placeholder `git+https://github.com/your-org/okfgraph.git` |

## 3. Phased Roadmap

Effort: **S** < 1 day, **M** 1–3 days, **L** 1–2 weeks, **XL** > 2 weeks.

### Phase 0: Adoptability (days)
Goal: anyone can legally and safely use and contribute to the project.

| Item | Effort | Done when |
|---|---|---|
| Add `LICENSE` (MIT or Apache-2.0) | S | File present; `pyproject.toml` license field set |
| CI workflow `.github/workflows/ci.yml` running `pytest` on Python 3.10–3.12, Linux + Windows | S | Green badge on `main` |
| `CONTRIBUTING.md` pointing to `okfgraph tickets new-connector` for writing a connector | S | A contributor can add a connector from the doc alone |
| Fix README placeholders (repo URL), add badges | S | No `your-org` left |
| `SECURITY.md` and data-handling note (see §6) | S | Published |

### Phase 1: First impression (1–2 weeks)
Goal: a new user sees value in under 5 minutes, with **no LLM key and no Jira token**.

| Item | Effort | Done when |
|---|---|---|
| `examples/quickstart`: tiny sample project (a few issues, one spec, a few source files) with a **prebuilt, committed graph** | M | `okfgraph chat`/MCP queries work immediately |
| `okfgraph demo` command that serves the prebuilt example (no LLM needed, which matters because MCP-only mode needs a host LLM for building) | M | Works offline |
| README GIF (30 s): an MCP agent answering a multi-hop ticket → rule → code question | S | Embedded at top of README |
| PyPI release | M | `pip install okfgraph` works; version tagged |
| Copy-paste MCP configs for Claude Desktop, Cursor, Antigravity (`uvx okfgraph mcp --project project.yaml`) | S | Tested on each client |

### Phase 2: Credibility (2–4 weeks)
Goal: back the claims with evidence and slim the install.

| Item | Effort | Done when |
|---|---|---|
| Small benchmark: multi-hop questions over the quickstart (and one public repo + issues) vs. flat vector RAG; report precision/recall and tokens used | L | Reproducible script in `benchmarks/`, results table in README |
| Comparison table vs. alternatives (§1) | S | Published with the benchmark |
| Optional extras: `okfgraph[vector]`, `okfgraph[office]`; slim core install | M | Core install < target size; tests pass per extra |
| Replace deprecated `langchain-community` Chroma import (`query/graph_rag.py`) | M | No deprecation warning in test run |

### Phase 3: Differentiators (1–2 months)
Goal: features that competitors lack.

| Item | Effort | Done when |
|---|---|---|
| **`okfgraph update`**: unified incremental run (tickets since last sync, documents by content hash + mtime, graph rebuild); expose as MCP tool | L | Re-run with no changes does ~no work; changed doc re-processed only |
| **Multi-branch graph**: write a short design doc first (node ID scheme `branch::symbol` vs `branches` metadata, `branch` param on MCP query tools, branch diff) then implement | XL | Query filtered by branch; diff between two branches |
| **PR impact GitHub Action**: comment listing changed symbols → linked rules and tickets | L | Action usable on a sample repo |
| **Drift detection** (build on `diagnose`): requirements with no code, code with no requirement or ticket | M | CLI + MCP report |

### Phase 4: Reach (later)
| Item | Effort | Done when |
|---|---|---|
| Native `tree-sitter` multi-language extractor (Python, TS/JS, Go, Java, C#) removing the Node.js dependency | XL | Parity with the Graphify path on a sample repo |
| Interactive graph visualizer in the HTML portal (e.g. Cytoscape.js / Sigma.js) | L | Click a ticket → highlights linked rules and methods |

## 4. Success Metrics

| Metric | Target |
|---|---|
| Time from install to first answered query (quickstart) | < 5 minutes |
| CI status on `main` | Always green |
| Core install time (no extras) | Tracked and reduced each release |
| Benchmark advantage over flat vector RAG on multi-hop questions | Documented, reproducible |
| Adoption signals | PyPI downloads, GitHub stars, external connector contributions |

## 5. Risks & Non-Goals

### Risks
| Risk | Mitigation |
|---|---|
| MCP-only mode blocks users without an MCP host | Document the setup clearly; keep the prebuilt demo LLM-free; consider an optional direct-provider mode later |
| Node.js dependency for the Graphify path | Phase 4 native tree-sitter; document the requirement meanwhile |
| `langchain-community` is sunset | Phase 2 replacement |
| Multi-branch changes node IDs and store layout | Design doc first; bump `schema_version` and ship a migration |
| Unproven "SOTA" claims | Replace with measured benchmark results; drop the wording until then |
| Scope creep into generic multi-language tooling | Stay focused on traceability; Phase 4 is optional |

### Non-goals (for now)
- Hosted/SaaS offering
- Replacing a full code-search product
- Real-time editor integration beyond MCP

## 6. Security & Privacy
- Tickets and specifications can be sensitive; all graph data is stored **locally** in the project's `artifacts/` and `inputs/` folders.
- Credentials are read from `.env` / environment variables (`${VAR}` interpolation); never commit `.env` and keep `.env.example` current.
- With MCP-only mode, content is sent only to the LLM of the host the user already trusts; document this explicitly.
- Add `SECURITY.md` with a vulnerability reporting process (Phase 0).

## 7. Open Decisions
1. License: MIT or Apache-2.0?
2. Is the primary wedge spec ↔ ticket ↔ code traceability or pluggable enterprise language ecosystems?
3. Should a non-MCP direct-LLM mode return as an optional extra?
4. Branch ID scheme: namespaced IDs vs. a `branches` attribute on shared nodes?

