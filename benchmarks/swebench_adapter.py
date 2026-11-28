"""
SWE-bench Lite -> OKFGraph Golden Evaluation Set Adapter.

Converts SWE-bench Lite JSON/JSONL records (`instance_id`, `problem_statement`, `patch`)
into OKFGraph's `golden_eval.json` format so `benchmarks/run_benchmark.py` can score
issue-to-file / issue-to-symbol retrieval Recall@K and MRR on real GitHub issues.

Usage:
    python benchmarks/swebench_adapter.py --input swe_bench_lite.jsonl --output swe_eval.json [--repo pallets/flask]
"""

from __future__ import annotations

import argparse
import json
import os
import re
from typing import Any

_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(.+)$", re.MULTILINE)
_HUNK_FUNC_RE = re.compile(r"^@@\s+[^@]+@@\s+(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)


def extract_targets_from_patch(patch_text: str) -> list[dict[str, str]]:
    """Extract ground-truth file basenames and modified function/class names from a unified diff."""
    targets: list[dict[str, str]] = []
    seen: set[str] = set()

    for m in _DIFF_FILE_RE.finditer(patch_text or ""):
        rel_path = m.group(1).strip()
        if rel_path == "/dev/null":
            continue
        stem = os.path.splitext(os.path.basename(rel_path))[0]
        if stem and stem.lower() not in seen:
            seen.add(stem.lower())
            targets.append({"domain": "code", "match": stem})

    for m in _HUNK_FUNC_RE.finditer(patch_text or ""):
        sym = m.group(1).strip()
        if sym and sym.lower() not in seen:
            seen.add(sym.lower())
            targets.append({"domain": "code", "match": sym})

    return targets


def convert_swebench_records(
    records: list[dict[str, Any]],
    *,
    repo_filter: str | None = None,
    max_queries: int | None = None,
) -> dict[str, Any]:
    """Convert a list of SWE-bench records into an OKFGraph golden_eval dict."""
    queries: list[dict[str, Any]] = []
    for rec in records:
        if repo_filter and str(rec.get("repo") or "").lower() != repo_filter.lower():
            continue
        instance_id = str(rec.get("instance_id") or f"SWE-{len(queries) + 1}")
        problem = str(rec.get("problem_statement") or "").strip()
        patch = str(rec.get("patch") or "")
        targets = extract_targets_from_patch(patch)
        if not problem or not targets:
            continue

        # Keep query concise (first 600 chars of problem statement)
        queries.append({
            "id": instance_id,
            "category": "issue_localization",
            "query": problem[:600],
            "expected_targets": targets,
        })
        if max_queries and len(queries) >= max_queries:
            break

    return {
        "dataset": f"SWE-bench Lite ({repo_filter or 'all'})",
        "version": "1.0",
        "queries": queries,
    }


def load_swebench_file(path: str) -> list[dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return []
    if raw.startswith("["):
        return json.loads(raw)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert SWE-bench Lite JSON/JSONL to OKFGraph golden_eval.json.")
    parser.add_argument("--input", required=True, help="Path to SWE-bench Lite .json or .jsonl file")
    parser.add_argument("--output", required=True, help="Output path for golden_eval.json")
    parser.add_argument("--repo", default=None, help="Optional repo filter (e.g. pallets/flask)")
    parser.add_argument("--limit", type=int, default=None, help="Optional max number of queries")
    args = parser.parse_args()

    records = load_swebench_file(args.input)
    eval_set = convert_swebench_records(records, repo_filter=args.repo, max_queries=args.limit)
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(eval_set, f, indent=2, ensure_ascii=False)
    print(f"[+] Wrote {len(eval_set['queries'])} SWE-bench evaluation queries to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
