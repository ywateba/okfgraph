import os
import re
import json
import shutil
import sys
import argparse
import networkx as nx
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document
from langchain_core.prompts import PromptTemplate
from okfgraph.core.config import load_config
from okfgraph.query.sota_retriever import (
    BM25GraphIndex,
    SEMANTIC_EDGE_WEIGHTS,
    SOTARetrievalResult,
    classify_query_mode,
    compute_graph_fingerprint,
    detect_graph_communities,
    extract_grounded_code_snippet,
    extract_semantic_reasoning_paths,
    find_exact_symbol_matches,
    reciprocal_rank_fusion,
    run_personalized_pagerank,
)

GRAPH_JSON = None
CHROMA_GRAPH_DB = None
EXTRACTED_CODE_DIR = None

import llm_factory


def load_graph(graph_json_path: str | None = None) -> nx.DiGraph:
    target_path = graph_json_path or GRAPH_JSON
    if not target_path or not os.path.exists(target_path):
        print(f"[!] Graph file not found: {target_path}")
        sys.exit(1)

    with open(target_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    G = nx.DiGraph()
    for node in data.get("nodes", []):
        G.add_node(node["id"], **node)

    for edge in data.get("edges", []):
        G.add_edge(
            edge["source"],
            edge["target"],
            relationship=edge.get("relationship", edge.get("type", "related_to")),
        )

    return G


def get_or_create_vector_store(graph: nx.DiGraph, chroma_dir: str | None = None):
    """
    Build or load the Chroma dense vector index, invalidating automatically when
    the knowledge graph fingerprint changes, and falling back gracefully to sparse
    BM25 + Personalized PageRank if the embedding service is unreachable.
    """
    target_dir = chroma_dir or CHROMA_GRAPH_DB
    if not target_dir:
        return None

    fingerprint = compute_graph_fingerprint(graph)
    fp_file = os.path.join(target_dir, ".graph_fingerprint")

    try:
        embeddings = llm_factory.get_embeddings()
    except Exception as exc:
        print(f"[i] Dense embeddings unavailable ({exc}); using SOTA Sparse BM25 + PPR mode.")
        return None

    try:
        if os.path.exists(target_dir) and len(os.listdir(target_dir)) > 0:
            saved_fp = None
            if os.path.exists(fp_file):
                with open(fp_file, "r", encoding="utf-8") as f:
                    saved_fp = f.read().strip()
            if saved_fp == fingerprint:
                return Chroma(persist_directory=target_dir, embedding_function=embeddings)
            print("[*] Knowledge graph changed since last index; rebuilding vector store...")
            shutil.rmtree(target_dir, ignore_errors=True)

        print("[*] Building Vector Index for Graph Nodes...")
        docs = []
        for node_id, data in graph.nodes(data=True):
            ntype = data.get('type', data.get('label', ''))
            name = data.get('name', '')
            desc = data.get('description', '')
            tkey = data.get('ticket_key', '')
            text = f"ID: {node_id}\nName: {name}\nTicket: {tkey}\nType: {ntype}\nDescription: {desc}"
            docs.append(Document(page_content=text, metadata={"id": node_id}))

        if not docs:
            return None

        os.makedirs(target_dir, exist_ok=True)
        vectorstore = Chroma.from_documents(docs, embeddings, persist_directory=target_dir)
        with open(fp_file, "w", encoding="utf-8") as f:
            f.write(fingerprint)
        print("[*] Vector Index Built!")
        return vectorstore
    except Exception as exc:
        print(f"[i] Vector store unavailable ({exc}); continuing with SOTA Sparse BM25 + PPR retrieval.")
        return None


def find_keyword_focal_nodes(query: str, graph: nx.DiGraph, max_results: int = 5) -> list[str]:
    """Rank focal nodes using Exact Symbol + BM25 Node + BM25 Edge Triplet Reciprocal Rank Fusion."""
    bm25 = BM25GraphIndex(graph)
    exact_hits = [nid for nid, _ in find_exact_symbol_matches(query, graph, top_k=max_results * 2)]
    bm25_hits = [nid for nid, _ in bm25.search_nodes(query, top_k=max_results * 3)]
    edge_hits = [nid for nid, _ in bm25.search_edge_endpoints(query, top_k=max_results * 2)]

    fused = reciprocal_rank_fusion(
        [
            (exact_hits, 1.5),
            (bm25_hits, 1.2),
            (edge_hits, 0.9),
        ]
    )
    return [nid for nid, _ in fused[:max_results]]


def trace_call_chain(graph: nx.DiGraph, start_node: str, max_depth=3, direction="downstream"):
    """
    Traces execution call chains (downstream: who it calls, upstream: who calls it).
    """
    lines = []

    def dfs(current_node, depth, visited, prefix=""):
        if depth > max_depth or current_node in visited:
            return
        visited.add(current_node)

        # Downstream = out_edges (calls), Upstream = in_edges (called_by)
        edges = (
            graph.out_edges(current_node, data=True)
            if direction == "downstream"
            else graph.in_edges(current_node, data=True)
        )

        for u, v, data in edges:
            target = v if direction == "downstream" else u
            if data.get("relationship") == "calls":
                target_data = graph.nodes.get(target, {})
                target_name = target_data.get("name", target)
                rel_label = "calls" if direction == "downstream" else "called_by"
                lines.append(f"{prefix}└── {rel_label}: [{target_data.get('type', 'Method')}] {target_name}")
                dfs(target, depth + 1, visited.copy(), prefix + "    ")

    node_data = graph.nodes.get(start_node, {})
    lines.append(f"[{node_data.get('type', 'Method')}] {node_data.get('name', start_node)}")
    dfs(start_node, 1, set())
    return "\n".join(lines)


def retrieve_sota_subgraph(
    query: str,
    graph: nx.DiGraph,
    vectorstore=None,
    k: int = 6,
    ppr_top_k: int = 10,
    bm25_index: BM25GraphIndex | None = None,
) -> SOTARetrievalResult:
    """
    Execute the full SOTA GraphRAG retrieval pipeline:
    1. Query intent routing (local | global | path | hybrid)
    2. 4-way Reciprocal Rank Fusion (Exact Symbol + Sparse BM25 Nodes + Dual-Level Edge Triplets + Dense Vectors)
    3. Personalized PageRank (PPR) subgraph expansion with semantic edge weights & hub dampening
    4. Minimum-cost semantic reasoning paths (Dijkstra with semantic weights & hub penalty)
    5. Louvain topological community summaries (for global & hybrid queries)
    6. Symbol-targeted code snippet grounding
    """
    mode = classify_query_mode(query)
    bm25 = bm25_index if bm25_index is not None else BM25GraphIndex(graph)

    exact_list = [nid for nid, _ in find_exact_symbol_matches(query, graph, top_k=k * 2)]
    bm25_node_list = [nid for nid, _ in bm25.search_nodes(query, top_k=k * 3)]
    bm25_edge_list = [nid for nid, _ in bm25.search_edge_endpoints(query, top_k=k * 2)]

    dense_list: list[str] = []
    if vectorstore is not None:
        try:
            vec_docs = vectorstore.similarity_search(query, k=k * 2)
            dense_list = [
                doc.metadata.get("id")
                for doc in vec_docs
                if doc.metadata.get("id") in graph
            ]
        except Exception:
            dense_list = []

    ranked_lists: list[tuple[list[str], float]] = [
        (bm25_node_list, 3.0),
        (exact_list, 1.5),
        (bm25_edge_list, 0.25),
    ]
    if dense_list:
        ranked_lists.append((dense_list, 1.5))

    rrf_scored = reciprocal_rank_fusion(ranked_lists, rrf_k=25)
    focal_nodes = rrf_scored[:k]
    focal_node_ids = [nid for nid, _ in focal_nodes]

    # Seed Personalized PageRank with top RRF scores (HippoRAG-style localized multi-hop expansion)
    ppr_alpha = 0.55 if mode == "path" else 0.45
    seed_weights = {nid: score for nid, score in rrf_scored[: max(5, k)]}
    raw_ppr = run_personalized_pagerank(graph, seed_weights, alpha=ppr_alpha, top_k=ppr_top_k * 2)

    # Preserve top focal precision (Rank 1-3 MRR) while letting PPR promote multi-hop neighbors in Ranks 4+
    ppr_w = 1.4 if mode == "path" else 1.0
    rrf_w = 1.6 if mode == "path" else 2.0
    ppr_fused = reciprocal_rank_fusion(
        [
            ([nid for nid, _ in rrf_scored[: ppr_top_k * 2]], rrf_w),
            ([nid for nid, _ in raw_ppr], ppr_w),
        ],
        rrf_k=25,
    )
    ppr_nodes = ppr_fused[:ppr_top_k]

    # Extract semantic reasoning paths between top focal & PPR nodes
    candidate_seeds = list(dict.fromkeys(focal_node_ids + [nid for nid, _ in ppr_nodes[:4]]))[:8]
    reasoning_paths = extract_semantic_reasoning_paths(
        graph,
        candidate_seeds,
        max_hops=5,
        max_paths=5,
    )

    # Community summaries for global or hybrid queries
    communities = (
        detect_graph_communities(graph, max_communities=6)
        if mode in ("global", "hybrid")
        else []
    )

    context_lines: list[str] = []
    context_lines.append(f"--- QUERY ROUTING MODE: {mode.upper()} ---")

    if communities and mode == "global":
        context_lines.append("\n--- GLOBAL DOMAIN COMMUNITIES (Louvain Topological Clusters) ---")
        for comm in communities:
            context_lines.append(
                f"  * Cluster #{comm['community_id']} (Anchor: {comm['Anchor']}, {comm['size']} nodes): "
                f"{json.dumps(comm['highlights_by_type'], ensure_ascii=False)}"
            )
        context_lines.append("")

    if reasoning_paths:
        context_lines.append("--- SEMANTIC REASONING PATHS (Minimum-Cost Multi-Hop Chains) ---")
        for p in reasoning_paths:
            context_lines.append(f"  * ({p['hops']} hops, cost={p['cost']}): {p['readable']}")
        context_lines.append("")

    # Combine focal nodes + top non-duplicate PPR context nodes
    active_node_ids = list(dict.fromkeys(focal_node_ids + [nid for nid, _ in ppr_nodes]))[: k + 4]
    ppr_score_map = dict(ppr_nodes)
    rrf_score_map = dict(rrf_scored)

    source_targets: list[tuple[str, str | None]] = []
    seen_files: set[tuple[str, str | None]] = set()
    call_chains: list[str] = []

    for node_id in active_node_ids:
        if node_id not in graph:
            continue
        node_data = graph.nodes[node_id]
        ntype = node_data.get('type', node_data.get('label', 'Node'))
        nname = node_data.get('name', node_id)
        ppr_val = ppr_score_map.get(node_id, 0.0)
        rrf_val = rrf_score_map.get(node_id, 0.0)

        context_lines.append(f"--- FOCAL NODE (RRF={rrf_val:.4f}, PPR={ppr_val:.4f}) ---")
        context_lines.append(f"[{ntype}] {nname} (id={node_id}): {node_data.get('description', '')}")
        if node_data.get("url"):
            context_lines.append(f"URL: {node_data['url']}")

        fpath = node_data.get('filepath') or node_data.get('source_file')
        if fpath and (fpath, nname) not in seen_files:
            seen_files.add((fpath, nname))
            source_targets.append((fpath, nname))

        if ntype in ["CodeMethod", "CodeFunction"]:
            chain_text = trace_call_chain(graph, node_id, max_depth=3, direction="downstream")
            if "\n" in chain_text:
                call_chains.append(chain_text)

        context_lines.append("Relationships (Ranked by Semantic Weight & PPR):")

        # Sort outgoing edges by semantic weight + neighbor PPR score
        out_edges = list(graph.out_edges(node_id, data=True))
        out_edges.sort(
            key=lambda e: (
                SEMANTIC_EDGE_WEIGHTS.get(e[2].get("relationship", ""), 1.0),
                ppr_score_map.get(e[1], 0.0),
            ),
            reverse=True,
        )
        for _, neighbor, data in out_edges[:12]:
            n_data = graph.nodes[neighbor]
            rel = data.get('relationship', 'related_to')
            context_lines.append(f"  --({rel})--> [{n_data.get('type', 'Node')}] {n_data.get('name', neighbor)}")
            n_fp = n_data.get('filepath') or n_data.get('source_file')
            n_sym = n_data.get('name')
            if n_fp and (n_fp, n_sym) not in seen_files:
                seen_files.add((n_fp, n_sym))
                source_targets.append((n_fp, n_sym))

            # 2-Hop Expansion on high-value semantic edges
            if rel in [
                "modeled_by",
                "implemented_by",
                "implements",
                "has_calculation",
                "has_method",
                "inherits_from",
                "applies_to",
                "child_of",
                "belongs_to",
                "mentions_entity",
                "references_concept",
            ]:
                sub_edges = list(graph.out_edges(neighbor, data=True))
                sub_edges.sort(
                    key=lambda e: SEMANTIC_EDGE_WEIGHTS.get(e[2].get("relationship", ""), 1.0),
                    reverse=True,
                )
                for _, n2, d2 in sub_edges[:5]:
                    n2_data = graph.nodes[n2]
                    r2 = d2.get('relationship', 'related_to')
                    context_lines.append(
                        f"      --({r2})--> [{n2_data.get('type', 'Node')}] {n2_data.get('name', n2)}"
                    )

        # Sort incoming edges by semantic weight + neighbor PPR score
        in_edges = list(graph.in_edges(node_id, data=True))
        in_edges.sort(
            key=lambda e: (
                SEMANTIC_EDGE_WEIGHTS.get(e[2].get("relationship", ""), 1.0),
                ppr_score_map.get(e[0], 0.0),
            ),
            reverse=True,
        )
        for neighbor, _, data in in_edges[:12]:
            n_data = graph.nodes[neighbor]
            rel = data.get('relationship', 'related_to')
            context_lines.append(f"  <--({rel})-- [{n_data.get('type', 'Node')}] {n_data.get('name', neighbor)}")
            n_fp = n_data.get('filepath') or n_data.get('source_file')
            n_sym = n_data.get('name')
            if n_fp and (n_fp, n_sym) not in seen_files:
                seen_files.add((n_fp, n_sym))
                source_targets.append((n_fp, n_sym))

        context_lines.append("")

    if communities and mode == "hybrid":
        context_lines.append("--- DOMAIN ARCHITECTURE CLUSTERS (Overview) ---")
        for comm in communities[:3]:
            context_lines.append(
                f"  * Cluster #{comm['community_id']} ({comm['Anchor']}, {comm['size']} nodes): "
                f"{json.dumps(comm['highlights_by_type'], ensure_ascii=False)}"
            )
        context_lines.append("")

    if call_chains:
        context_lines.append("--- EXECUTION CALL TREES (Depth 3) ---")
        for cc in call_chains[:3]:
            context_lines.append(cc)
            context_lines.append("")

    snippets: list[tuple[str, str]] = []
    if source_targets:
        context_lines.append("--- RELEVANT CODE SNIPPETS (Symbol-Grounded) ---")
        for fpath, sym_name in source_targets[:4]:
            snippet = extract_grounded_code_snippet(fpath, symbol_name=sym_name, max_lines=55)
            if snippet:
                snippets.append((fpath, snippet))
                context_lines.append(f"\nFile: {fpath} (Symbol: {sym_name or 'module'})")
                context_lines.append("```")
                context_lines.append(snippet)
                context_lines.append("```\n")

    formatted = "\n".join(context_lines)
    return SOTARetrievalResult(
        query=query,
        mode=mode,
        focal_nodes=focal_nodes,
        ppr_nodes=ppr_nodes,
        reasoning_paths=reasoning_paths,
        communities=communities,
        call_chains=call_chains,
        code_snippets=snippets,
        formatted_context=formatted,
    )


def get_graph_context(query, vectorstore, graph: nx.DiGraph, k=6):
    print("[*] Executing SOTA GraphRAG Retrieval (RRF + Personalized PageRank + Semantic Paths)...")
    res = retrieve_sota_subgraph(query, graph, vectorstore=vectorstore, k=k)
    return res.formatted_context


def main():
    parser = argparse.ArgumentParser(description="Chat with Graph RAG")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--trace", help="Target method or function name to trace call hierarchy for")
    parser.add_argument("--upstream", action="store_true", help="Trace upstream callers instead of downstream calls")
    parser.add_argument("--depth", type=int, default=3, help="Max depth for call chain tracing")
    parser.add_argument("query", nargs="*", help="The question to ask")
    args = parser.parse_args()

    cfg = load_config(args.project)

    global GRAPH_JSON, CHROMA_GRAPH_DB, EXTRACTED_CODE_DIR
    GRAPH_JSON = cfg.knowledge_graph_json
    CHROMA_GRAPH_DB = os.path.join(os.path.dirname(GRAPH_JSON), "chroma_graph_db")
    EXTRACTED_CODE_DIR = cfg.extracted_code_dir

    # 1. Load Data
    G = load_graph()

    # Dedicated CLI Tracing Mode
    if args.trace:
        target = args.trace
        # Find exact or best matching node
        matching_nodes = [n for n in G.nodes if target.lower() in n.lower()]
        if not matching_nodes:
            print(f"[!] No node matching '{target}' found in graph.")
            return

        start_node = matching_nodes[0]
        direction = "upstream" if args.upstream else "downstream"
        print(f"\n=== Call Chain Trace ({direction.upper()}, Depth {args.depth}) for '{start_node}' ===")
        print(trace_call_chain(G, start_node, max_depth=args.depth, direction=direction))
        print("=========================================================================\n")
        return

    if not args.query:
        print("[!] Error: Please provide a question or use --trace <method_name>.")
        return

    query = " ".join(args.query)
    vectorstore = get_or_create_vector_store(G)

    # 2. Retrieve Graph Context
    graph_context = get_graph_context(query, vectorstore, G)
    print("\n--- EXTRACTED GRAPH CONTEXT ---")
    print(graph_context)
    print("-------------------------------\n")

    # 3. Read Business Logic Summary
    summary_file = os.path.join(cfg.structured_json_dir, "business_logic_summary.md")
    project_summary = ""
    if os.path.exists(summary_file):
        try:
            with open(summary_file, "r", encoding="utf-8") as f:
                project_summary = f.read()[:2000] + "\n...(summary truncated)...\n"
        except Exception:
            pass

    full_context = (
        f"--- HIGH LEVEL PROJECT SUMMARY ---\n{project_summary}\n\n"
        f"--- EXTRACTED GRAPH CONTEXT (RRF + Personalized PageRank + Multi-Hop Paths) ---\n{graph_context}"
    )

    # 4. Prompt LLM (or enforce MCP-only synthesis)
    if llm_factory.is_mcp_only_mode() and getattr(llm_factory, "_MCP_SAMPLING_HANDLER", None) is None:
        print(
            "[i] MCP-Only LLM Mode is active (`active_provider='mcp'`). "
            "Direct external LLM calls are disabled; returning the retrieved SOTA GraphRAG context for your MCP host LLM.\n"
        )
        return

    llm = llm_factory.get_chat_model(temperature=0)

    prompt = PromptTemplate.from_template(
        "You are an expert Supply Chain and Software Architecture Assistant. Answer the question based on the provided knowledge.\n"
        "You are given a High Level Project Summary, and specific Graph Context retrieved via Reciprocal Rank Fusion, Personalized PageRank, minimum-cost semantic reasoning paths, call trees, and symbol-grounded code snippets.\n\n"
        "{context}\n\n"
        "QUESTION: {question}\n\n"
        "ANSWER (Be precise, cite ticket keys, business rules, and software classes/methods, and explain how calculations work):"
    )

    chain = prompt | llm

    print("[*] Generating answer...\n")
    for chunk in chain.stream({"context": full_context, "question": query}):
        print(chunk.content, end="", flush=True)
    print("\n")


if __name__ == "__main__":
    main()
