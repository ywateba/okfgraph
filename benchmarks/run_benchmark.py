"""
OKFGraph Retrieval & Graph Quality Benchmark Harness.

Compares three retrieval strategies head-to-head on identical queries:
  1. Flat Keyword (token-overlap baseline, no graph)
  2. OKFGraph BM25-Only (no Personalized PageRank / no graph traversal)
  3. OKFGraph SOTA (4-way RRF + Personalized PageRank + Semantic Reasoning Paths)

Also computes Intrinsic Graph Health metrics:
  - Cross-Domain Link Coverage (% of BusinessRules/Tickets linked to Code)
  - Orphan Node Rate (% of degree-0 nodes)
  - Louvain Modularity Q
  - Temporal Coverage (% of BusinessRules & Tickets with resolved timestamps)

Usage:
    # Run built-in offline sample benchmark:
    python benchmarks/run_benchmark.py

    # Run on any project + custom golden evaluation set:
    python benchmarks/run_benchmark.py --project path/to/project.yaml --eval path/to/golden_eval.json
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import statistics
import time
from collections import Counter
from typing import Any

import networkx as nx

from okfgraph.core.config import ProjectConfig, load_config
from okfgraph.graph.builder import build_knowledge_graph
from okfgraph.graph.linker import link_business_to_code
from okfgraph.ingestion.business.deterministic_structurer import DeterministicStructurer
from okfgraph.ingestion.business.extractor import load_document_metadata, process_document
from okfgraph.ingestion.code.python_ast import extract_python_ast_graph
from okfgraph.query.graph_rag import retrieve_sota_subgraph
from okfgraph.query.sota_retriever import BM25GraphIndex
from okfgraph.tickets.sync import sync_project_tickets


_TOKEN_RE = re.compile(r"[a-zA-Z0-9_%-]+")


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "") if len(t) > 1]


def _node_text(nid: str, ndata: dict[str, Any]) -> str:
    return " ".join(
        str(x)
        for x in (
            nid,
            ndata.get("name", ""),
            ndata.get("ticket_key", ""),
            ndata.get("description", ""),
            ndata.get("category", ""),
            ndata.get("context", ""),
            ndata.get("source", ""),
        )
        if x
    )


def _node_domain(ndata: dict[str, Any]) -> str:
    ntype = str(ndata.get("type") or "").lower()
    if ntype in ("businessrule", "rule", "entity", "concept"):
        return "rule"
    if ntype in ("ticket", "component"):
        return "ticket"
    if ntype in ("codeclass", "codemethod", "function", "file", "code"):
        return "code"
    return "other"


# ── Lightweight Python AST Extractor for Self-Contained Offline Builds ────────

def extract_python_ast_to_graph(src_dir: str, graph_data: dict[str, Any]) -> dict[str, Any]:
    """Delegate to OKFGraph's production 4-edge Python AST extractor (File, imports, inherits, contains, calls)."""
    return extract_python_ast_graph(src_dir, graph_data)


def build_sample_benchmark_project(project_yaml: str) -> tuple[ProjectConfig, nx.DiGraph]:
    """Deterministically build the complete knowledge graph for a benchmark project (zero LLM calls)."""
    cfg = load_config(project_yaml)

    # Resolve relative file-connector paths against project_folder so benchmark works from any CWD
    for src in cfg.ticket_sources:
        if src.type == "file" and src.options.get("path") and not os.path.isabs(src.options["path"]):
            src.options["path"] = os.path.join(cfg.project_folder, src.options["path"])

    # 1. Sync tickets
    sync_project_tickets(cfg, full=True)

    # 2. Extract business docs + temporal metadata
    os.makedirs(cfg.extracted_text_dir, exist_ok=True)
    os.makedirs(cfg.structured_json_dir, exist_ok=True)
    if cfg.business_docs_dir and os.path.isdir(cfg.business_docs_dir):
        for fname in sorted(os.listdir(cfg.business_docs_dir)):
            fpath = os.path.join(cfg.business_docs_dir, fname)
            if os.path.isfile(fpath):
                process_document(fpath, cfg.extracted_text_dir)

    # 3. Deterministic structuring
    det = DeterministicStructurer(
        documentation_list=cfg.documentation_list,
        kg_path=cfg.knowledge_graph_json,
        use_embeddings=False,
    )
    for fname in sorted(os.listdir(cfg.extracted_text_dir)):
        if not fname.endswith(".txt"):
            continue
        stem = os.path.splitext(fname)[0]
        with open(os.path.join(cfg.extracted_text_dir, fname), "r", encoding="utf-8") as f:
            text = f.read()
        structured = det.structure(fname, text)
        doc_meta = load_document_metadata(cfg.extracted_text_dir, stem)
        if doc_meta:
            structured["document_metadata"] = doc_meta
            for field in ("document_date", "created_at", "modified_at", "date_source", "author", "revision"):
                if doc_meta.get(field):
                    structured[field] = doc_meta[field]
        with open(os.path.join(cfg.structured_json_dir, f"{stem}.json"), "w", encoding="utf-8") as f:
            json.dump(structured, f, indent=2, ensure_ascii=False)

    # 4. Build base graph (business rules, entities, tickets)
    build_knowledge_graph(cfg)
    with open(cfg.knowledge_graph_json, "r", encoding="utf-8") as f:
        graph_data = json.load(f)

    # 5. Extract Python AST code nodes + call edges
    if cfg.source_code_repo and os.path.isdir(cfg.source_code_repo):
        graph_data = extract_python_ast_to_graph(cfg.source_code_repo, graph_data)

    # 6. Cross-domain linking (Rules/Entities/Tickets <-> Code)
    graph_data, _ = link_business_to_code(graph_data, cfg=cfg)
    with open(cfg.knowledge_graph_json, "w", encoding="utf-8") as f:
        json.dump(graph_data, f, indent=2, ensure_ascii=False)

    return cfg, load_nx_graph(cfg.knowledge_graph_json)


def load_nx_graph(kg_path: str) -> nx.DiGraph:
    with open(kg_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    G = nx.DiGraph()
    for n in data.get("nodes", []):
        nid = n.get("id")
        if nid:
            G.add_node(nid, **n)
    for e in data.get("edges", []):
        u, v = e.get("source"), e.get("target")
        if u and v:
            G.add_edge(u, v, relationship=e.get("relationship", e.get("type", "related_to")))
    return G


# ── Retrieval Engines Under Test ──────────────────────────────────────────────

class FlatKeywordRetriever:
    """Baseline 1: Plain TF-IDF keyword overlap over node text (zero graph awareness)."""

    def __init__(self, G: nx.DiGraph) -> None:
        self.G = G
        self.docs: dict[str, Counter[str]] = {}
        df: Counter[str] = Counter()
        for nid, ndata in G.nodes(data=True):
            toks = _tokenize(_node_text(nid, ndata))
            c = Counter(toks)
            self.docs[nid] = c
            for term in c:
                df[term] += 1
        n_docs = max(1, len(self.docs))
        self.idf = {t: math.log((n_docs + 1) / (freq + 1)) + 1.0 for t, freq in df.items()}

    def search(self, query: str, top_k: int = 10) -> tuple[list[str], int]:
        q_toks = _tokenize(query)
        scores: list[tuple[str, float]] = []
        for nid, tf in self.docs.items():
            s = sum(tf[t] * self.idf.get(t, 0.0) for t in q_toks if t in tf)
            if s > 0:
                scores.append((nid, s))
        scores.sort(key=lambda x: x[1], reverse=True)
        ranked = [nid for nid, _ in scores[:top_k]]
        est_tokens = sum(len(_node_text(nid, self.G.nodes[nid]).split()) for nid in ranked)
        return ranked, est_tokens


class BM25OnlyRetriever:
    """Baseline 2: OKFGraph BM25 lexical index without Personalized PageRank or graph expansion."""

    def __init__(self, G: nx.DiGraph) -> None:
        self.G = G
        self.bm25 = BM25GraphIndex(G)

    def search(self, query: str, top_k: int = 10) -> tuple[list[str], int]:
        hits = self.bm25.search_nodes(query, top_k=top_k)
        ranked = [nid for nid, _ in hits]
        est_tokens = sum(len(_node_text(nid, self.G.nodes[nid]).split()) for nid in ranked)
        return ranked, est_tokens


class OKFGraphSOTARetriever:
    """OKFGraph SOTA: 4-way RRF + Personalized PageRank + Semantic Reasoning Paths."""

    def __init__(self, G: nx.DiGraph) -> None:
        self.G = G
        self.bm25 = BM25GraphIndex(G)

    def search(self, query: str, top_k: int = 10) -> tuple[list[str], int]:
        res = retrieve_sota_subgraph(
            query,
            self.G,
            vectorstore=None,
            k=min(6, top_k),
            ppr_top_k=top_k,
            bm25_index=self.bm25,
        )
        ranked: list[str] = []
        seen: set[str] = set()
        for nid, _ in res.focal_nodes + res.ppr_nodes:
            if nid not in seen and nid in self.G:
                seen.add(nid)
                ranked.append(nid)
        ranked = ranked[:top_k]
        est_tokens = max(1, len((res.formatted_context or "").split()))
        return ranked, est_tokens


# ── Metrics Computation ───────────────────────────────────────────────────────

def _target_matches_node(target: dict[str, str], nid: str, ndata: dict[str, Any]) -> bool:
    expected_domain = str(target.get("domain") or "").lower()
    if expected_domain and _node_domain(ndata) != expected_domain:
        return False
    needle = str(target.get("match") or "").lower()
    return bool(needle and needle in _node_text(nid, ndata).lower())


def evaluate_retriever(
    name: str,
    retriever: Any,
    G: nx.DiGraph,
    queries: list[dict[str, Any]],
) -> dict[str, Any]:
    r5_list: list[float] = []
    r10_list: list[float] = []
    mrr_list: list[float] = []
    bridge_hits = 0
    bridge_total = 0
    latencies_ms: list[float] = []
    token_counts: list[int] = []

    for q in queries:
        targets = q.get("expected_targets") or []
        if not targets:
            continue
        t0 = time.perf_counter()
        ranked, tokens = retriever.search(q["query"], top_k=10)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        token_counts.append(tokens)

        top5 = ranked[:5]
        top10 = ranked[:10]

        matched_5 = sum(
            1 for tgt in targets if any(_target_matches_node(tgt, nid, G.nodes[nid]) for nid in top5)
        )
        matched_10 = sum(
            1 for tgt in targets if any(_target_matches_node(tgt, nid, G.nodes[nid]) for nid in top10)
        )
        r5_list.append(matched_5 / len(targets))
        r10_list.append(matched_10 / len(targets))

        # MRR: reciprocal rank of first relevant hit
        rr = 0.0
        for rank_idx, nid in enumerate(top10, 1):
            if any(_target_matches_node(tgt, nid, G.nodes[nid]) for tgt in targets):
                rr = 1.0 / rank_idx
                break
        mrr_list.append(rr)

        # Multi-hop bridge rate: queries expecting >= 2 distinct domains
        expected_domains = {t.get("domain") for t in targets if t.get("domain")}
        if len(expected_domains) >= 2:
            bridge_total += 1
            hit_domains = {
                t.get("domain")
                for t in targets
                if any(_target_matches_node(t, nid, G.nodes[nid]) for nid in top10)
            }
            if expected_domains.issubset(hit_domains):
                bridge_hits += 1

    sorted_lat = sorted(latencies_ms) if latencies_ms else [0.0]
    p95_idx = min(len(sorted_lat) - 1, int(0.95 * len(sorted_lat)))

    return {
        "engine": name,
        "queries": len(r10_list),
        "recall_at_5": round(statistics.mean(r5_list), 4) if r5_list else 0.0,
        "recall_at_10": round(statistics.mean(r10_list), 4) if r10_list else 0.0,
        "mrr": round(statistics.mean(mrr_list), 4) if mrr_list else 0.0,
        "bridge_rate": round(bridge_hits / bridge_total, 4) if bridge_total else 0.0,
        "p50_ms": round(statistics.median(sorted_lat), 2),
        "p95_ms": round(sorted_lat[p95_idx], 2),
        "avg_tokens": int(round(statistics.mean(token_counts))) if token_counts else 0,
    }


def compute_graph_health(G: nx.DiGraph) -> dict[str, Any]:
    total_nodes = G.number_of_nodes()
    total_edges = G.number_of_edges()
    orphans = sum(1 for n in G.nodes() if G.degree(n) == 0)

    rule_nodes = [n for n, d in G.nodes(data=True) if d.get("type") == "BusinessRule"]
    ticket_nodes = [n for n, d in G.nodes(data=True) if d.get("type") == "Ticket"]

    def _has_neighbor_domain(nid: str, target_domains: set[str]) -> bool:
        nbrs = set(G.predecessors(nid)) | set(G.successors(nid))
        return any(_node_domain(G.nodes[nb]) in target_domains for nb in nbrs if nb in G)

    linked_rules = sum(1 for r in rule_nodes if _has_neighbor_domain(r, {"code", "ticket", "rule"}))
    linked_tickets = sum(1 for t in ticket_nodes if _has_neighbor_domain(t, {"code", "rule", "ticket"}))

    temporal_nodes = rule_nodes + ticket_nodes
    with_dates = sum(
        1 for n in temporal_nodes if G.nodes[n].get("updated_at") or G.nodes[n].get("document_date")
    )

    modularity = 0.0
    if total_nodes >= 2 and total_edges >= 1:
        try:
            ug = G.to_undirected()
            comms = nx.community.louvain_communities(ug, seed=42)
            modularity = round(float(nx.community.modularity(ug, comms)), 4)
        except Exception:
            modularity = 0.0

    return {
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "orphan_rate": round(orphans / total_nodes, 4) if total_nodes else 0.0,
        "rule_link_coverage": round(linked_rules / len(rule_nodes), 4) if rule_nodes else 0.0,
        "ticket_link_coverage": round(linked_tickets / len(ticket_nodes), 4) if ticket_nodes else 0.0,
        "temporal_coverage": round(with_dates / len(temporal_nodes), 4) if temporal_nodes else 0.0,
        "louvain_modularity": modularity,
    }


def format_markdown_report(dataset_name: str, health: dict[str, Any], results: list[dict[str, Any]]) -> str:
    lines = [
        f"# OKFGraph Benchmark Scorecard — {dataset_name}",
        "",
        "## 1. Retrieval Comparison",
        "",
        "| Retrieval Engine | Recall@5 | Recall@10 | MRR | Multi-Hop Bridge Rate | p50 (ms) | p95 (ms) | Avg Context Words |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| **{r['engine']}** | {r['recall_at_5']*100:.1f}% | {r['recall_at_10']*100:.1f}% | "
            f"{r['mrr']:.3f} | {r['bridge_rate']*100:.1f}% | {r['p50_ms']:.2f} | {r['p95_ms']:.2f} | {r['avg_tokens']} |"
        )

    lines.extend([
        "",
        "## 2. Intrinsic Graph Health",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Total Nodes / Edges | {health['total_nodes']} / {health['total_edges']} |",
        f"| BusinessRule Link Coverage | {health['rule_link_coverage']*100:.1f}% |",
        f"| Ticket Link Coverage | {health['ticket_link_coverage']*100:.1f}% |",
        f"| Temporal Timestamp Coverage | {health['temporal_coverage']*100:.1f}% |",
        f"| Orphan Node Rate | {health['orphan_rate']*100:.1f}% |",
        f"| Louvain Modularity ($Q$) | {health['louvain_modularity']:.4f} |",
        "",
    ])
    return "\n".join(lines)


def run_benchmark(
    project_yaml: str | None = None,
    eval_path: str | None = None,
    *,
    rebuild_sample: bool = True,
) -> dict[str, Any]:
    bench_dir = os.path.dirname(os.path.abspath(__file__))
    default_project = os.path.join(bench_dir, "sample_project", "project.yaml")
    default_eval = os.path.join(bench_dir, "golden_eval.json")

    target_project = project_yaml or default_project
    target_eval = eval_path or default_eval

    if project_yaml is None and rebuild_sample:
        _, G = build_sample_benchmark_project(target_project)
    else:
        cfg = load_config(target_project)
        G = load_nx_graph(cfg.knowledge_graph_json)

    with open(target_eval, "r", encoding="utf-8") as f:
        eval_data = json.load(f)

    queries = eval_data.get("queries") or []
    dataset_name = eval_data.get("dataset") or os.path.basename(target_eval)

    health = compute_graph_health(G)
    results = [
        evaluate_retriever("Flat Keyword (TF-IDF)", FlatKeywordRetriever(G), G, queries),
        evaluate_retriever("OKFGraph BM25-Only", BM25OnlyRetriever(G), G, queries),
        evaluate_retriever("OKFGraph SOTA (RRF + PPR)", OKFGraphSOTARetriever(G), G, queries),
    ]
    report_md = format_markdown_report(dataset_name, health, results)

    return {
        "dataset": dataset_name,
        "health": health,
        "results": results,
        "markdown": report_md,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run OKFGraph retrieval & graph quality benchmark.")
    parser.add_argument("--project", "-p", default=None, help="Path to project.yaml (defaults to built-in sample project)")
    parser.add_argument("--eval", "-e", default=None, help="Path to golden_eval.json")
    parser.add_argument("--out-md", default=None, help="Optional path to save Markdown scorecard")
    parser.add_argument("--json-out", default=None, help="Optional path to save JSON benchmark results")
    args = parser.parse_args()

    out = run_benchmark(project_yaml=args.project, eval_path=args.eval)
    print(out["markdown"])

    if args.out_md:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_md)), exist_ok=True)
        with open(args.out_md, "w", encoding="utf-8") as f:
            f.write(out["markdown"])
        print(f"[+] Saved Markdown scorecard to {args.out_md}")

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in out.items() if k != "markdown"}, f, indent=2)
        print(f"[+] Saved JSON benchmark results to {args.json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
