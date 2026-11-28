"""
Strict Apples-to-Apples Code Localization Scorecard (LocAgent / Agentless Protocol).

Computes exact paper-standard metrics with ZERO partial credit and ZERO body-text substring credit:
  - File-level Acc@1, Acc@3, Acc@5:
      1 iff ALL ground-truth modified `.py` files appear in the top-k unique predicted file paths.
  - Function-level Acc@5, Acc@10:
      1 iff ALL ground-truth modified functions/methods appear as exact (file_path, symbol_name)
      matches among the top-k retrieved `CodeMethod` / `Function` nodes.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

_BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from run_benchmark import (
    BM25OnlyRetriever,
    FlatKeywordRetriever,
    OKFGraphSOTARetriever,
    load_nx_graph,
)

_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(.+\.py)$", re.MULTILINE)
_HUNK_RE = re.compile(
    r"^\+\+\+\s+b/(?P<file>.+\.py)$|^@@\s+[^@]+@@\s+(?:async\s+)?(?:def|class)\s+(?P<sym>[A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)


def _norm_rel(path: str, pkg_prefix: str) -> str:
    p = path.replace("\\", "/").lstrip("/")
    if pkg_prefix and p.startswith(pkg_prefix + "/"):
        p = p[len(pkg_prefix) + 1 :]
    return p.lower()


def _parse_locbench_gt(rec: dict[str, Any], pkg_prefix: str) -> tuple[set[str], set[tuple[str, str]]]:
    gt_files: set[str] = set()
    gt_funcs: set[tuple[str, str]] = set()
    for ef in rec.get("edit_functions") or []:
        if ":" not in ef:
            continue
        fpath, sym = ef.split(":", 1)
        nf = _norm_rel(fpath, pkg_prefix)
        gt_files.add(nf)
        # Keep exact leaf function/method name (strip class prefix if present)
        leaf = sym.strip().split(".")[-1].lower()
        if leaf and not leaf.startswith("__"):
            gt_funcs.add((nf, leaf))
    return gt_files, gt_funcs


def _parse_swebench_gt(rec: dict[str, Any], pkg_prefix: str) -> tuple[set[str], set[tuple[str, str]]]:
    patch = str(rec.get("patch") or "")
    gt_files: set[str] = set()
    gt_funcs: set[tuple[str, str]] = set()
    cur_file: str | None = None
    for m in _HUNK_RE.finditer(patch):
        if m.group("file"):
            cur_file = _norm_rel(m.group("file"), pkg_prefix)
            gt_files.add(cur_file)
        elif m.group("sym") and cur_file:
            sym = m.group("sym").lower()
            if not sym.startswith("__"):
                gt_funcs.add((cur_file, sym))
    return gt_files, gt_funcs


def evaluate_strict(
    label: str,
    kg_path: str,
    records: list[dict[str, Any]],
    *,
    pkg_prefix: str,
    is_locbench: bool,
) -> list[dict[str, Any]]:
    G = load_nx_graph(kg_path)
    retrievers = [
        ("Flat Keyword (TF-IDF)", FlatKeywordRetriever(G)),
        ("OKFGraph BM25-Only", BM25OnlyRetriever(G)),
        ("OKFGraph SOTA (RRF + PPR)", OKFGraphSOTARetriever(G)),
    ]

    parsed_cases: list[tuple[str, set[str], set[tuple[str, str]]]] = []
    for rec in records:
        q = str(rec.get("problem_statement") or "").strip()[:600]
        if not q:
            continue
        gt_files, gt_funcs = (
            _parse_locbench_gt(rec, pkg_prefix) if is_locbench else _parse_swebench_gt(rec, pkg_prefix)
        )
        if gt_files:
            parsed_cases.append((q, gt_files, gt_funcs))

    rows: list[dict[str, Any]] = []
    for eng_name, retr in retrievers:
        f_acc = {1: 0, 3: 0, 5: 0}
        fn_acc = {5: 0, 10: 0}
        fn_total = 0

        for q, gt_files, gt_funcs in parsed_cases:
            # Retrieve top 25 nodes so we can cleanly extract top-5 unique files & top-10 functions
            ranked, _ = retr.search(q, top_k=25)

            pred_files: list[str] = []
            seen_f: set[str] = set()
            pred_funcs: list[tuple[str, str]] = []
            seen_fn: set[tuple[str, str]] = set()

            for nid in ranked:
                ndata = G.nodes[nid]
                src = _norm_rel(str(ndata.get("source") or ""), "")
                if src and src not in seen_f:
                    seen_f.add(src)
                    pred_files.append(src)

                ntype = str(ndata.get("type") or "")
                if ntype in ("CodeMethod", "Function"):
                    leaf_name = str(ndata.get("name") or "").split(".")[-1].lower()
                    pair = (src, leaf_name)
                    if src and leaf_name and pair not in seen_fn:
                        seen_fn.add(pair)
                        pred_funcs.append(pair)

            for k in (1, 3, 5):
                if gt_files.issubset(set(pred_files[:k])):
                    f_acc[k] += 1

            if gt_funcs:
                fn_total += 1
                for k in (5, 10):
                    if gt_funcs.issubset(set(pred_funcs[:k])):
                        fn_acc[k] += 1

        n = max(1, len(parsed_cases))
        fn_n = max(1, fn_total)
        rows.append({
            "dataset": label,
            "engine": eng_name,
            "n_files": len(parsed_cases),
            "n_funcs": fn_total,
            "file_acc_1": round(100.0 * f_acc[1] / n, 1),
            "file_acc_3": round(100.0 * f_acc[3] / n, 1),
            "file_acc_5": round(100.0 * f_acc[5] / n, 1),
            "func_acc_5": round(100.0 * fn_acc[5] / fn_n, 1),
            "func_acc_10": round(100.0 * fn_acc[10] / fn_n, 1),
        })

    return rows


def main() -> int:
    swe_dj = [json.loads(l) for l in open("benchmarks/external/swebench_django.jsonl", encoding="utf-8") if l.strip()]
    loc_all = [json.loads(l) for l in open("benchmarks/external/locbench_v1.jsonl", encoding="utf-8") if l.strip()]

    suites = [
        ("SWE-bench Lite (django)", "benchmarks/external/django_kg.json", swe_dj, "django", False),
        ("Loc-Bench_V1 (django)", "benchmarks/external/django_kg.json", [r for r in loc_all if r.get("repo") == "django/django"], "django", True),
        ("Loc-Bench_V1 (dask)", "benchmarks/external/dask_kg.json", [r for r in loc_all if r.get("repo") == "dask/dask"], "dask", True),
        ("Loc-Bench_V1 (sklearn)", "benchmarks/external/sklearn_kg.json", [r for r in loc_all if r.get("repo") == "scikit-learn/scikit-learn"], "sklearn", True),
    ]

    print("| Dataset | Engine | N | File Acc@1 | File Acc@3 | File Acc@5 | Func Acc@5 | Func Acc@10 |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for label, kg_path, recs, prefix, is_loc in suites:
        for r in evaluate_strict(label, kg_path, recs, pkg_prefix=prefix, is_locbench=is_loc):
            print(
                f"| {r['dataset']} | {r['engine']} | {r['n_files']} | "
                f"{r['file_acc_1']:.1f}% | {r['file_acc_3']:.1f}% | {r['file_acc_5']:.1f}% | "
                f"{r['func_acc_5']:.1f}% | {r['func_acc_10']:.1f}% |"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
