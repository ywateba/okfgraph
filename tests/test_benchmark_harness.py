"""
Tests for the OKFGraph benchmark harness and SWE-bench Lite adapter.
"""

from __future__ import annotations

import os
import sys

# Ensure benchmarks/ is importable
_BENCH_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "benchmarks"))
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from run_benchmark import run_benchmark
from swebench_adapter import convert_swebench_records, extract_targets_from_patch


def test_offline_sample_benchmark_runs_and_reports_valid_metrics():
    out = run_benchmark(rebuild_sample=True)
    assert out["dataset"] == "FreshFlow Order & Inventory Benchmark"

    health = out["health"]
    assert health["total_nodes"] >= 20
    assert health["total_edges"] >= 20
    assert health["ticket_link_coverage"] > 0.5
    assert health["temporal_coverage"] == 1.0
    assert health["louvain_modularity"] > 0.2

    results = out["results"]
    assert len(results) == 3
    for r in results:
        assert r["queries"] == 12
        assert 0.0 <= r["recall_at_5"] <= 1.0
        assert 0.0 <= r["recall_at_10"] <= 1.0
        assert 0.0 <= r["mrr"] <= 1.0
        assert r["recall_at_10"] >= r["recall_at_5"]

    assert "# OKFGraph Benchmark Scorecard" in out["markdown"]


def test_swebench_adapter_extracts_files_and_functions_from_patch():
    sample_patch = (
        "diff --git a/src/flask/app.py b/src/flask/app.py\n"
        "--- a/src/flask/app.py\n"
        "+++ b/src/flask/app.py\n"
        "@@ -120,6 +120,8 @@ def full_dispatch_request(self):\n"
        "+    pass\n"
    )
    targets = extract_targets_from_patch(sample_patch)
    matches = {t["match"] for t in targets}
    assert "app" in matches
    assert "full_dispatch_request" in matches

    converted = convert_swebench_records(
        [
            {
                "instance_id": "pallets__flask-4045",
                "repo": "pallets/flask",
                "problem_statement": "Blueprint name should not contain a dot.",
                "patch": sample_patch,
            },
            {
                "instance_id": "other__repo-1",
                "repo": "other/repo",
                "problem_statement": "Other repo issue.",
                "patch": sample_patch,
            },
        ],
        repo_filter="pallets/flask",
    )
    assert len(converted["queries"]) == 1
    assert converted["queries"][0]["id"] == "pallets__flask-4045"
