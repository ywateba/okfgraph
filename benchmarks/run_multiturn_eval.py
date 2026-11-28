"""
Reusable Multi-Turn MCP-First Code Localization Evaluation Harness.

Strictly follows OKFGraph's MCP-first architecture (zero external cloud LLM API calls):
  1. `prepare`    — Exports a strictly blind issue batch + Turn-1 OKFGraph SOTA candidates
                    (ground-truth `edit_functions` / `patch` are stripped) so a Host LLM
                    can execute 2–3 targeted OKFGraph tool calls and save predictions.
  2. `score`      — Scores a locked Host-LLM prediction JSON side-by-side against Turn-1
                    Zero-LLM OKFGraph SOTA using strict File Acc@1/3/5 & Func Acc@5/10.
  3. `demo-2turn` — Runs a deterministic offline 2-turn symbol-extraction + graph-neighbor
                    expansion baseline across Loc-Bench_V1 repos (Django, Dask, sklearn).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

_BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from run_benchmark import OKFGraphSOTARetriever, load_nx_graph
from run_strict_loc_eval import _norm_rel, _parse_locbench_gt, _parse_swebench_gt

_BACKTICK_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_./:-]{1,80})`")
_DOTTED_RE = re.compile(r"\b([a-z_][a-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){1,5})\b")
_CAMEL_RE = re.compile(r"\b([A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*)\b")
_SNAKE_RE = re.compile(r"\b([a-z][a-z0-9]*_[a-z0-9_]+)\b")
_PY_PATH_RE = re.compile(r"\b([a-zA-Z0-9_]+(?:/[a-zA-Z0-9_]+)+\.py)\b")


def extract_turn1_predictions(
    G: Any,
    retr: OKFGraphSOTARetriever,
    problem_statement: str,
    *,
    top_k: int = 25,
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """Run Turn-1 Zero-LLM OKFGraph SOTA and return (pred_files, pred_funcs, ranked_node_ids)."""
    ranked, _ = retr.search(problem_statement[:600], top_k=top_k)
    pred_files, pred_funcs = nodes_to_predictions(G, ranked)
    return pred_files, pred_funcs, ranked


def nodes_to_predictions(G: Any, node_ids: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Convert ranked graph node IDs into deduplicated (pred_files, pred_funcs) lists."""
    pred_files: list[str] = []
    seen_f: set[str] = set()
    pred_funcs: list[tuple[str, str]] = []
    seen_fn: set[tuple[str, str]] = set()

    for nid in node_ids:
        if nid not in G:
            continue
        ndata = G.nodes[nid]
        src = _norm_rel(str(ndata.get("source") or ""), "")
        if src and src.endswith(".py") and src not in seen_f:
            seen_f.add(src)
            pred_files.append(src)

        ntype = str(ndata.get("type") or "")
        if ntype in ("CodeMethod", "Function"):
            leaf = str(ndata.get("name") or "").split(".")[-1].lower()
            pair = (src, leaf)
            if src and leaf and pair not in seen_fn:
                seen_fn.add(pair)
                pred_funcs.append(pair)
    return pred_files, pred_funcs


def extract_symbol_query(problem_statement: str) -> str:
    """Deterministically extract high-signal code symbols/paths for a Turn-2 focused query."""
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        clean = tok.strip(".,:;()[]{}\"'")
        low = clean.lower()
        if clean and len(clean) >= 3 and low not in seen:
            seen.add(low)
            tokens.append(clean)

    for rx in (_PY_PATH_RE, _BACKTICK_RE, _DOTTED_RE, _CAMEL_RE, _SNAKE_RE):
        for m in rx.finditer(problem_statement[:1500]):
            _add(m.group(1))
            if "." in m.group(1):
                for part in m.group(1).split("."):
                    _add(part)

    return " ".join(tokens[:24])


def run_deterministic_turn2(
    G: Any,
    retr: OKFGraphSOTARetriever,
    problem_statement: str,
    *,
    top_k: int = 25,
) -> tuple[list[str], list[tuple[str, str]]]:
    """
    Deterministic offline 2-turn localization baseline:
      - Turn 1: Full problem statement query via OKFGraphSOTARetriever
      - Turn 2: Symbol-focused query + 1-hop graph neighbor expansion around Turn-1 top hits
      - Fusion: Reciprocal Rank Fusion (k=40) combining Turn-1, Turn-2, and 1-hop neighbors
    """
    t1_ranked, _ = retr.search(problem_statement[:600], top_k=top_k)
    sym_q = extract_symbol_query(problem_statement)
    t2_ranked = retr.search(sym_q, top_k=top_k)[0] if sym_q else []

    scores: dict[str, float] = {}
    for rank, nid in enumerate(t1_ranked, 1):
        scores[nid] = scores.get(nid, 0.0) + 1.0 / (40.0 + rank)
    for rank, nid in enumerate(t2_ranked, 1):
        scores[nid] = scores.get(nid, 0.0) + 1.15 / (40.0 + rank)

    # 1-hop structural neighbor expansion around top-5 Turn-2 / Turn-1 anchors
    anchors = (t2_ranked[:5] if t2_ranked else []) + t1_ranked[:5]
    seen_anchors: set[str] = set()
    for anchor in anchors:
        if anchor in seen_anchors or anchor not in G:
            continue
        seen_anchors.add(anchor)
        neighbors = list(G.successors(anchor))[:15] + list(G.predecessors(anchor))[:15]
        for nb in neighbors:
            ntype = str(G.nodes[nb].get("type") or "")
            if ntype in ("CodeMethod", "Function", "CodeClass"):
                scores[nb] = scores.get(nb, 0.0) + 0.008

    fused = [nid for nid, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)][:top_k]
    return nodes_to_predictions(G, fused)


def score_prediction_item(
    pred_files: list[str],
    pred_funcs: list[tuple[str, str]],
    gt_files: set[str],
    gt_funcs: set[tuple[str, str]],
) -> dict[str, int | None]:
    """Compute strict paper-standard Acc@k (zero partial credit)."""
    pf = [_norm_rel(f, "") for f in pred_files]
    pfn = [(_norm_rel(f, ""), fn.strip().split(".")[-1].lower()) for f, fn in pred_funcs]
    return {
        "f1": int(gt_files.issubset(set(pf[:1]))),
        "f3": int(gt_files.issubset(set(pf[:3]))),
        "f5": int(gt_files.issubset(set(pf[:5]))),
        "fn5": int(gt_funcs.issubset(set(pfn[:5]))) if gt_funcs else None,
        "fn10": int(gt_funcs.issubset(set(pfn[:10]))) if gt_funcs else None,
    }


def prepare_blind_batch(
    records: list[dict[str, Any]],
    G: Any,
    retr: OKFGraphSOTARetriever,
    *,
    repo: str | None = None,
    limit: int = 10,
    top_k: int = 15,
) -> list[dict[str, Any]]:
    """
    Build a strictly blind evaluation batch with NO ground-truth fields (`edit_functions`, `patch`).
    Each entry includes the problem statement and Turn-1 OKFGraph SOTA candidates.
    """
    filtered = [
        r for r in records
        if (not repo or r.get("repo") == repo)
        and (r.get("edit_functions") or r.get("patch"))
        and r.get("problem_statement")
    ][:limit]

    blind_items: list[dict[str, Any]] = []
    for r in filtered:
        prob = str(r.get("problem_statement") or "").strip()
        ranked, _ = retr.search(prob[:600], top_k=top_k)
        candidates = [
            {
                "id": nid,
                "type": G.nodes[nid].get("type"),
                "source": G.nodes[nid].get("source"),
                "name": G.nodes[nid].get("name"),
            }
            for nid in ranked
        ]
        blind_items.append({
            "instance_id": r["instance_id"],
            "repo": r.get("repo"),
            "category": r.get("category"),
            "problem_statement": prob[:2000],
            "turn1_candidates": candidates,
        })
    return blind_items


def score_predictions_vs_turn1(
    records: list[dict[str, Any]],
    predictions: dict[str, dict[str, Any]],
    G: Any,
    retr: OKFGraphSOTARetriever,
    *,
    pkg_prefix: str = "",
    is_locbench: bool = True,
) -> dict[str, Any]:
    """Score locked multi-turn predictions side-by-side against Turn-1 Zero-LLM OKFGraph SOTA."""
    rec_by_id = {r["instance_id"]: r for r in records if "instance_id" in r}
    t1_tot = {"f1": 0, "f3": 0, "f5": 0, "fn5": 0, "fn10": 0, "n": 0, "fn_n": 0}
    mt_tot = {"f1": 0, "f3": 0, "f5": 0, "fn5": 0, "fn10": 0, "n": 0, "fn_n": 0}
    details: list[dict[str, Any]] = []

    for iid, pred in predictions.items():
        rec = rec_by_id.get(iid)
        if not rec:
            continue
        gt_files, gt_funcs = (
            _parse_locbench_gt(rec, pkg_prefix) if is_locbench else _parse_swebench_gt(rec, pkg_prefix)
        )
        if not gt_files:
            continue

        t1_f, t1_fn, _ = extract_turn1_predictions(G, retr, str(rec.get("problem_statement") or ""))
        s1 = score_prediction_item(t1_f, t1_fn, gt_files, gt_funcs)

        mt_files = list(pred.get("files") or [])
        mt_funcs = [(pair[0], pair[1]) for pair in (pred.get("funcs") or []) if len(pair) == 2]
        s2 = score_prediction_item(mt_files, mt_funcs, gt_files, gt_funcs)

        for tot, s in ((t1_tot, s1), (mt_tot, s2)):
            tot["n"] += 1
            for k in ("f1", "f3", "f5"):
                tot[k] += int(s[k] or 0)
            if gt_funcs:
                tot["fn_n"] += 1
                tot["fn5"] += int(s["fn5"] or 0)
                tot["fn10"] += int(s["fn10"] or 0)

        details.append({
            "instance_id": iid,
            "gt_files": sorted(gt_files),
            "gt_funcs": [list(x) for x in sorted(gt_funcs)],
            "turn1": s1,
            "multiturn": s2,
        })

    def _summarize(tot: dict[str, int]) -> dict[str, float | int]:
        n = max(1, tot["n"])
        fn_n = max(1, tot["fn_n"])
        return {
            "n_files": tot["n"],
            "n_funcs": tot["fn_n"],
            "file_acc_1": round(100.0 * tot["f1"] / n, 1),
            "file_acc_3": round(100.0 * tot["f3"] / n, 1),
            "file_acc_5": round(100.0 * tot["f5"] / n, 1),
            "func_acc_5": round(100.0 * tot["fn5"] / fn_n, 1),
            "func_acc_10": round(100.0 * tot["fn10"] / fn_n, 1),
        }

    return {
        "turn1_summary": _summarize(t1_tot),
        "multiturn_summary": _summarize(mt_tot),
        "details": details,
    }


def _load_jsonl(path: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _cmd_prepare(args: argparse.Namespace) -> int:
    G = load_nx_graph(args.kg)
    retr = OKFGraphSOTARetriever(G)
    records = _load_jsonl(args.dataset)
    batch = prepare_blind_batch(records, G, retr, repo=args.repo, limit=args.limit, top_k=args.top_k)
    Path(args.out).write_text(json.dumps(batch, indent=2), encoding="utf-8")
    print(f"Wrote {len(batch)} blind issues (ground truth stripped) to {args.out}")
    return 0


def _cmd_score(args: argparse.Namespace) -> int:
    G = load_nx_graph(args.kg)
    retr = OKFGraphSOTARetriever(G)
    records = _load_jsonl(args.dataset)
    preds = json.loads(Path(args.predictions).read_text(encoding="utf-8"))
    report = score_predictions_vs_turn1(
        records,
        preds,
        G,
        retr,
        pkg_prefix=args.pkg_prefix,
        is_locbench=not args.swebench,
    )
    print("| Mode | N | File Acc@1 | File Acc@3 | File Acc@5 | Func Acc@5 | Func Acc@10 |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for label, key in (("Turn-1 Zero-LLM (OKFGraph SOTA)", "turn1_summary"), ("Multi-Turn Host-LLM + OKFGraph", "multiturn_summary")):
        s = report[key]
        print(
            f"| {label} | {s['n_files']} | "
            f"{s['file_acc_1']:.1f}% | {s['file_acc_3']:.1f}% | {s['file_acc_5']:.1f}% | "
            f"{s['func_acc_5']:.1f}% | {s['func_acc_10']:.1f}% |"
        )
    return 0


_LOCALHOST_HOSTS = {"localhost", "127.0.0.1", "::1"}
_THINK_BLOCK_RE = re.compile(r"<(?:think|thought)>.*?</(?:think|thought)>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def assert_localhost_url(base_url: str) -> str:
    """Enforce localhost-only endpoints so benchmark runners never call cloud LLM APIs."""
    parsed = urllib.parse.urlparse(base_url.strip())
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in _LOCALHOST_HOSTS:
        raise ValueError(
            f"Refusing non-localhost endpoint {base_url!r}. "
            "Only localhost / 127.0.0.1 / ::1 endpoints (e.g. Ollama, LM Studio) are permitted."
        )
    return base_url.rstrip("/")


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Robustly parse a JSON object from a local LLM response (handles <think> blocks and fences)."""
    cleaned = _THINK_BLOCK_RE.sub("", text or "").strip()
    m = _CODE_FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1).strip()
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(cleaned[start : end + 1])
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
    return None


def call_local_chat(
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.0,
    max_tokens: int = 512,
    timeout: int = 90,
) -> str:
    """Call a local OpenAI-compatible /chat/completions endpoint (Ollama or LM Studio)."""
    safe_base = assert_localhost_url(base_url)
    url = f"{safe_base}/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    return str(msg.get("content") or "")


def run_local_llm_2turn(
    blind_items: list[dict[str, Any]],
    G: Any,
    retr: OKFGraphSOTARetriever,
    *,
    base_url: str,
    model: str,
    chat_fn: Callable[..., str] = call_local_chat,
    max_tokens: int = 1536,
    timeout: int = 120,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """
    Execute a strictly blind 2-turn OKFGraph localization loop using a local LLM:
      - Turn 1: Issue + Turn-1 OKFGraph candidates -> followup_queries + inspect_nodes
      - Graph : Run followup queries + 1-hop neighbor lookups on G
      - Turn 2: Issue + merged graph candidates -> final ranked files (top 5) & funcs (top 10)
    """
    assert_localhost_url(base_url)
    predictions: dict[str, dict[str, Any]] = {}
    t1_ok = 0
    t2_ok = 0
    t0_all = time.perf_counter()

    sys_t1 = (
        "You are a code localization assistant using a knowledge graph retriever. Be concise. "
        "Given an issue and Turn-1 retrieved code symbols, output ONLY valid JSON with keys:\n"
        '  "followup_queries": list of 1-2 short keyword queries naming likely classes, methods, or files to search next,\n'
        '  "inspect_nodes": list of 0-2 node IDs from Turn-1 whose graph neighbors you want to inspect.\n'
        "Return ONLY raw JSON, no markdown or explanation."
    )
    sys_t2 = (
        "You are a code localization assistant. Be concise. Given an issue and candidate code symbols retrieved from the knowledge graph, "
        "rank the exact files and functions/methods that must be edited to solve the issue.\n"
        "Output ONLY valid JSON with keys:\n"
        '  "files": list of up to 5 relative .py file paths (most likely first, e.g. "shortcuts.py"),\n'
        '  "funcs": list of up to 10 [file_path, function_or_method_name] pairs (use the leaf method name without class prefix, e.g. ["forms/fields.py", "get_bound_field"]).\n'
        "Use exact file paths and symbol names from the candidates whenever possible. Return ONLY raw JSON."
    )

    for idx, item in enumerate(blind_items, 1):
        iid = item["instance_id"]
        prob = str(item.get("problem_statement") or "")[:1200]
        t1_cands = item.get("turn1_candidates") or []

        # Format Turn-1 candidates compactly
        t1_lines = [
            f"- {c['id']} | {c.get('type')} | file={c.get('source')} | name={c.get('name')}"
            for c in t1_cands[:10]
        ]
        u1 = f"Issue ({iid}):\n{prob}\n\nTurn-1 OKFGraph candidates:\n" + "\n".join(t1_lines)

        try:
            raw1 = chat_fn(base_url, model, sys_t1, u1, temperature=0.0, max_tokens=max_tokens, timeout=timeout)
            plan = extract_json_object(raw1)
        except Exception:
            plan = None

        extra_nids: list[str] = []
        seen_nids: set[str] = {c["id"] for c in t1_cands[:12]}
        if plan:
            t1_ok += 1
            for q in (plan.get("followup_queries") or [])[:2]:
                if isinstance(q, str) and q.strip():
                    hits, _ = retr.search(q.strip(), top_k=10)
                    for h in hits:
                        if h not in seen_nids:
                            seen_nids.add(h)
                            extra_nids.append(h)
            for nid in (plan.get("inspect_nodes") or [])[:2]:
                if isinstance(nid, str) and nid in G:
                    for nb in list(G.successors(nid))[:12] + list(G.predecessors(nid))[:12]:
                        if nb not in seen_nids:
                            seen_nids.add(nb)
                            extra_nids.append(nb)

        # Build merged candidate pool for Turn 2
        merged_lines = list(t1_lines)
        for nid in extra_nids[:25]:
            d = G.nodes[nid]
            merged_lines.append(
                f"- {nid} | {d.get('type')} | file={d.get('source')} | name={d.get('name')}"
            )

        u2 = (
            f"Issue ({iid}):\n{prob}\n\n"
            f"OKFGraph candidates (Turn 1 + Turn 2):\n" + "\n".join(merged_lines[:35])
        )
        try:
            raw2 = chat_fn(base_url, model, sys_t2, u2, temperature=0.0, max_tokens=max_tokens, timeout=timeout)
            final = extract_json_object(raw2)
        except Exception:
            final = None

        # Fallback to Turn-1 SOTA if Turn-2 JSON failed
        t1_f, t1_fn = nodes_to_predictions(G, [c["id"] for c in t1_cands])
        if final and (final.get("files") or final.get("funcs")):
            t2_ok += 1
            files = [str(f).strip() for f in (final.get("files") or []) if isinstance(f, str) and f.strip()]
            funcs: list[list[str]] = []
            for pair in final.get("funcs") or []:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    f_p, fn_p = str(pair[0]).strip(), str(pair[1]).strip().split(".")[-1]
                    if f_p and fn_p:
                        funcs.append([f_p, fn_p])
            # Pad with Turn-1 if model returned fewer than 5 files / 10 funcs
            for f in t1_f:
                if f not in files and len(files) < 5:
                    files.append(f)
            seen_fn = {(p[0].lower(), p[1].lower()) for p in funcs}
            for f, fn in t1_fn:
                if (f.lower(), fn.lower()) not in seen_fn and len(funcs) < 10:
                    funcs.append([f, fn])
                    seen_fn.add((f.lower(), fn.lower()))
            predictions[iid] = {"files": files[:5], "funcs": funcs[:10]}
        else:
            predictions[iid] = {"files": t1_f[:5], "funcs": [[f, fn] for f, fn in t1_fn[:10]]}

        print(f"  [{idx}/{len(blind_items)}] {iid} | t1_json={bool(plan)} t2_json={bool(final)}", flush=True)

    elapsed = time.perf_counter() - t0_all
    stats = {
        "model": model,
        "base_url": base_url,
        "n_items": len(blind_items),
        "t1_json_ok": t1_ok,
        "t2_json_ok": t2_ok,
        "total_sec": round(elapsed, 2),
        "avg_sec_per_issue": round(elapsed / max(1, len(blind_items)), 2),
    }
    return predictions, stats


def _cmd_run_local(args: argparse.Namespace) -> int:
    G = load_nx_graph(args.kg)
    retr = OKFGraphSOTARetriever(G)
    blind_items = json.loads(Path(args.blind).read_text(encoding="utf-8"))
    preds, stats = run_local_llm_2turn(
        blind_items,
        G,
        retr,
        base_url=args.base_url,
        model=args.model,
        max_tokens=args.max_tokens,
        timeout=args.timeout,
    )
    Path(args.out).write_text(json.dumps(preds, indent=2), encoding="utf-8")
    print(f"Saved {len(preds)} predictions to {args.out} | stats={json.dumps(stats)}")
    return 0


def _cmd_demo_2turn(_args: argparse.Namespace) -> int:
    loc_all = _load_jsonl("benchmarks/external/locbench_v1.jsonl")
    suites = [
        ("Loc-Bench_V1 (django)", "benchmarks/external/django_kg.json", [r for r in loc_all if r.get("repo") == "django/django"], "django"),
        ("Loc-Bench_V1 (dask)", "benchmarks/external/dask_kg.json", [r for r in loc_all if r.get("repo") == "dask/dask"], "dask"),
        ("Loc-Bench_V1 (sklearn)", "benchmarks/external/sklearn_kg.json", [r for r in loc_all if r.get("repo") == "scikit-learn/scikit-learn"], "sklearn"),
    ]
    print("| Dataset | Mode | N | File Acc@1 | File Acc@3 | File Acc@5 | Func Acc@5 | Func Acc@10 |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for label, kg_path, recs, prefix in suites:
        G = load_nx_graph(kg_path)
        retr = OKFGraphSOTARetriever(G)
        preds: dict[str, dict[str, Any]] = {}
        for r in recs:
            iid = r.get("instance_id")
            prob = str(r.get("problem_statement") or "").strip()
            if not iid or not prob:
                continue
            f2, fn2 = run_deterministic_turn2(G, retr, prob)
            preds[iid] = {"files": f2, "funcs": [[f, fn] for f, fn in fn2]}
        rep = score_predictions_vs_turn1(recs, preds, G, retr, pkg_prefix=prefix, is_locbench=True)
        for mode, key in (("Turn-1 Zero-LLM SOTA", "turn1_summary"), ("Turn-2 Deterministic Graph Expansion", "multiturn_summary")):
            s = rep[key]
            print(
                f"| {label} | {mode} | {s['n_files']} | "
                f"{s['file_acc_1']:.1f}% | {s['file_acc_3']:.1f}% | {s['file_acc_5']:.1f}% | "
                f"{s['func_acc_5']:.1f}% | {s['func_acc_10']:.1f}% |"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OKFGraph Multi-Turn MCP-First Localization Harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Export a strictly blind batch + Turn-1 candidates")
    p_prep.add_argument("--dataset", required=True)
    p_prep.add_argument("--kg", required=True)
    p_prep.add_argument("--repo", default=None)
    p_prep.add_argument("--limit", type=int, default=10)
    p_prep.add_argument("--top-k", type=int, default=15)
    p_prep.add_argument("--out", required=True)
    p_prep.set_defaults(func=_cmd_prepare)

    p_score = sub.add_parser("score", help="Score locked multi-turn predictions vs Turn-1 SOTA")
    p_score.add_argument("--dataset", required=True)
    p_score.add_argument("--kg", required=True)
    p_score.add_argument("--predictions", required=True)
    p_score.add_argument("--pkg-prefix", default="")
    p_score.add_argument("--swebench", action="store_true")
    p_score.set_defaults(func=_cmd_score)

    p_local = sub.add_parser("run-local", help="Run 2-turn blind localization using a localhost LLM (Ollama/LM Studio)")
    p_local.add_argument("--blind", required=True)
    p_local.add_argument("--kg", required=True)
    p_local.add_argument("--base-url", required=True, help="Localhost OpenAI-compatible base URL (e.g. http://localhost:1234/v1)")
    p_local.add_argument("--model", required=True, help="Local model ID from /v1/models")
    p_local.add_argument("--out", required=True)
    p_local.add_argument("--max-tokens", type=int, default=1536)
    p_local.add_argument("--timeout", type=int, default=120)
    p_local.set_defaults(func=_cmd_run_local)

    p_demo = sub.add_parser("demo-2turn", help="Run offline deterministic Turn-1 vs Turn-2 benchmark")
    p_demo.set_defaults(func=_cmd_demo_2turn)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
