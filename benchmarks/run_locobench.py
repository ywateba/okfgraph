"""
LoCoBench Python Retrieval Benchmark Runner for OKFGraph.

Extracts a subset of hard Python projects and their evaluation scenarios from
LoCoBench's `data.zip` (`benchmarks/external/locobench/data.zip`), builds OKFGraph
AST graphs, and compares Flat TF-IDF vs. OKFGraph BM25-Only vs. OKFGraph SOTA (RRF + PPR).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import zipfile

_BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from run_benchmark import (
    BM25OnlyRetriever,
    FlatKeywordRetriever,
    OKFGraphSOTARetriever,
    compute_graph_health,
    evaluate_retriever,
    extract_python_ast_to_graph,
    load_nx_graph,
)

_PY_PATH_RE = re.compile(r"([A-Za-z0-9_./-]+\.py)")


def run_locobench(zip_path: str, *, num_projects: int = 8) -> dict:
    zf = zipfile.ZipFile(zip_path)
    names = [n for n in zf.namelist() if "__MACOSX" not in n]

    proj_prefixes = sorted({
        n.split("/")[2]
        for n in names
        if n.startswith("data/generated/python_") and "_hard_" in n and len(n.split("/")) > 3
    })[:num_projects]

    agg: dict[str, list[dict]] = {
        "Flat Keyword (TF-IDF)": [],
        "OKFGraph BM25-Only": [],
        "OKFGraph SOTA (RRF + PPR)": [],
    }
    total_nodes = 0
    total_edges = 0
    total_queries = 0
    mods: list[float] = []

    out_base = os.path.join(os.path.dirname(zip_path), "projects")

    for proj in proj_prefixes:
        out_src = os.path.join(out_base, proj)
        os.makedirs(out_src, exist_ok=True)
        proj_files = [n for n in names if n.startswith(f"data/generated/{proj}/") and n.endswith(".py")]
        known_stems: set[str] = set()
        for pf in proj_files:
            rel = pf[len(f"data/generated/{proj}/"):]
            dest = os.path.join(out_src, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(zf.read(pf))
            known_stems.add(os.path.splitext(os.path.basename(rel))[0].lower())

        gdata = extract_python_ast_to_graph(out_src, {"metadata": {}, "nodes": [], "edges": []})
        kg_path = os.path.join(out_src, "kg.json")
        with open(kg_path, "w", encoding="utf-8") as f:
            json.dump(gdata, f)
        G = load_nx_graph(kg_path)
        h = compute_graph_health(G)
        total_nodes += h["total_nodes"]
        total_edges += h["total_edges"]
        mods.append(h["louvain_modularity"])

        scen_files = [n for n in names if n.startswith(f"data/output/scenarios/{proj}_") and n.endswith(".json")]
        queries = []
        for sf in scen_files:
            s = json.loads(zf.read(sf))
            gt = str(s.get("ground_truth") or "")
            matches = []
            seen: set[str] = set()
            for m in _PY_PATH_RE.findall(gt):
                stem = os.path.splitext(os.path.basename(m))[0].lower()
                if stem in known_stems and stem not in seen and stem != "__init__":
                    seen.add(stem)
                    matches.append({"domain": "code", "match": stem})
            if not matches:
                continue
            qtext = f"{s.get('title', '')}. {s.get('description', '')}"[:600]
            queries.append({
                "id": s.get("id"),
                "category": s.get("task_category"),
                "query": qtext,
                "expected_targets": matches,
            })

        if not queries:
            continue
        total_queries += len(queries)
        for eng_name, retr in [
            ("Flat Keyword (TF-IDF)", FlatKeywordRetriever(G)),
            ("OKFGraph BM25-Only", BM25OnlyRetriever(G)),
            ("OKFGraph SOTA (RRF + PPR)", OKFGraphSOTARetriever(G)),
        ]:
            agg[eng_name].append(evaluate_retriever(eng_name, retr, G, queries))

    print(
        f"\n=== LoCoBench Summary ({len(proj_prefixes)} hard Python projects, {total_queries} scenarios, "
        f"{total_nodes} nodes, {total_edges} edges, avg Q={statistics.mean(mods):.4f}) ==="
    )
    summary = {}
    for eng, lst in agg.items():
        r5 = statistics.mean(x["recall_at_5"] for x in lst) * 100
        r10 = statistics.mean(x["recall_at_10"] for x in lst) * 100
        mrr = statistics.mean(x["mrr"] for x in lst)
        p50 = statistics.mean(x["p50_ms"] for x in lst)
        p95 = statistics.mean(x["p95_ms"] for x in lst)
        summary[eng] = {"r5": round(r5, 1), "r10": round(r10, 1), "mrr": round(mrr, 3), "p50_ms": round(p50, 2), "p95_ms": round(p95, 2)}
        print(f"{eng:28s} | R@5={r5:5.1f}% | R@10={r10:5.1f}% | MRR={mrr:.3f} | p50={p50:6.2f} ms | p95={p95:6.2f} ms")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run LoCoBench retrieval benchmark on hard Python projects.")
    parser.add_argument("--zip", default="benchmarks/external/locobench/data.zip")
    parser.add_argument("--projects", type=int, default=8)
    args = parser.parse_args()
    run_locobench(args.zip, num_projects=args.projects)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
