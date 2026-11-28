---
name: Open-Source Strategy & Roadmap
category: General
---

# OKFGraph: Relevance & Open-Source Growth Strategy

## 1. Why OKFGraph Is Relevant to the Broader Community

Most AI coding tools (Cursor, GitHub Copilot, standard RAG over vector databases) only see **source code in isolation** or **flat document chunks**. They struggle with the hardest question in software engineering:

> *"Why does this code exist, which business rule or ticket required it, and what breaks if I change it?"*

### Core Differentiators ("Tri-Modal Traceability")
1. **Requirements $\leftrightarrow$ Tickets $\leftrightarrow$ Code AST**: Links functional specifications (`.docx`, `.pptx`, `.md`, `.txt`), issue trackers (Jira, GitHub Issues, GitLab Issues, Azure DevOps, CSV/JSON/Markdown), Git commit history, and deterministic code ASTs into a single semantic knowledge graph.
2. **Zero-API-Cost MCP-First Workflow**: By enabling the host IDE's LLM (Claude Desktop, Cursor, Antigravity, Windsurf) to act as both the graph builder and reasoner via the `okfgraph` MCP server (`okfgraph.query.mcp_server`), teams do not need to pay for separate cloud LLM batch pipelines.
3. **Hybrid SOTA Retrieval Without Heavy Infrastructure**: Combines 4-way Reciprocal Rank Fusion (BM25 + Dense Vector + Exact Symbol + Graph Neighborhood), Personalized PageRank, minimum-cost semantic reasoning paths, and Louvain community detection in a lightweight local package (`networkx` + `chromadb`, with no Neo4j or Docker setup required).

---

## 2. Roadmap to a High-Star Open-Source Repository

### A. "60-Second Wow Factor" & Onboarding
1. **Interactive Graph Visualizer in the HTML Portal**:
   - Embed an interactive WebGL/Canvas graph explorer (e.g., `Cytoscape.js`, `Sigma.js`, or `force-graph`) inside the generated HTML portal. Clicking a ticket highlights the connected business rules and exact code methods/classes.
   - Include a 30-second GIF of this visual explorer at the top of `README.md`.
2. **Self-Contained Demo / Playground (`examples/quickstart`)**:
   - Ship a small, ready-to-run sample project (e.g., a sample service with 5 issues, 1 specification document, and 3 source files) so anyone can run:
     ```bash
     pip install okfgraph
     okfgraph demo
     ```
     and explore a live knowledge graph and HTML portal in seconds without configuring external credentials.
3. **PyPI Publication & One-Line `uvx` / `pipx` MCP Setup**:
   - Publish to PyPI so users can drop `okfgraph` directly into their IDE's MCP configuration without cloning the repository:
     ```json
     "mcpServers": {
       "okfgraph": {
         "command": "uvx",
         "args": ["okfgraph", "mcp", "--project", "project.yaml"]
       }
     }
     ```

### B. Core Technical & Architectural Enhancements
1. **Native Multi-Language Tree-Sitter Extractor (Zero Node.js Dependency)**:
   - Use Python `tree-sitter` bindings (`tree-sitter-language-pack`) natively to support **Python, TypeScript, JavaScript, Go, Rust, Java, and C#**, plus pluggable external language extractors via `okfgraph.code_extractors` entry points.
2. **Incremental `okfgraph update` & Git Diff Awareness**:
   - Add content-hash (`sha256`) and `mtime` tracking for documentation files alongside `TicketStore`'s incremental `last_updated` sync.
   - Add **Multi-Branch Graph Support & Diffing** to compare business rule coverage and call hierarchies across branches (e.g., `main` vs. `develop` or feature branches).
3. **Modular Optional Dependencies**:
   - Split heavy dependencies into extras in `pyproject.toml` (e.g., `pip install okfgraph[vector]`, `okfgraph[office]`) so the core MCP + BM25 + NetworkX engine installs rapidly with minimal footprint.
   - Replace deprecated `langchain-community` vectorstore imports with lightweight native SDKs or `langchain-chroma`.

### C. High-Value Developer Workflows
1. **PR Impact Analysis GitHub Action**:
   - Provide a reusable GitHub Action that runs `okfgraph` on Pull Requests and posts an automated impact summary: *"This PR modifies `InventoryCalculator.compute()`, which implements Business Rule `BR-104` and impacts Tickets `PROJ-42`, `PROJ-88`."*
2. **Architecture & Requirement Drift Detection**:
   - Add a CLI/MCP diagnostic command that surfaces:
     - **Unimplemented Requirements**: Business rules defined in specs with no linked code or tickets.
     - **Undocumented / Orphan Code**: High-complexity classes or methods with no linked business rule or ticket context.

### D. Repository Polish & Community Standards
1. **Visual README Header & Badges**:
   - Add a project banner/logo, GitHub Actions CI badge, PyPI version badge, Python version badge, and License badge (`MIT` or `Apache-2.0`).
2. **Retrieval Benchmarks**:
   - Publish a benchmark comparison showing multi-hop retrieval precision/recall and token efficiency of OKFGraph's hybrid PPR + RRF subgraph retrieval compared to standard flat chunk vector RAG.
3. **Open-Source Governance**:
   - Add `LICENSE`, `CONTRIBUTING.md` (with a guide on writing custom 50-line ticket connectors and AST extractors), and `.github/workflows/ci.yml` to run the `pytest` suite automatically on every push.

