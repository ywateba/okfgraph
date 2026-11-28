"""
LocAgent-Protocol N-Turn Code Localization Benchmark Runner for OKFGraph.

Evaluates OKFGraph on the exact LocAgent / Agentless criteria:
  - Strict File-level Acc@1, Acc@3, Acc@5   (all GT modified .py files in top-k)
  - Strict Module-level Acc@5, Acc@10       (all GT modified file:class/module scopes in top-k)
  - Strict Function-level Acc@5, Acc@10     (all GT modified (file, leaf_func) pairs in top-k)
  - Efficiency telemetry: avg turns, avg tool calls, latency, prompt/completion tokens

Supports configurable `--turns N` (1..10+) and any OpenAI-compatible LLM:
  - Local (default, zero API key): Ollama (`http://localhost:11434/v1`),
    LM Studio (`http://localhost:1234/v1`), vLLM, etc.
  - External (explicit opt-in via `--allow-external --api-key-env <VAR>`):
    OpenAI, Gemini OpenAI-compat, OpenRouter, DeepSeek, etc.

Example (Local Ollama, 3 turns):
  python benchmarks/run_locagent_bench.py \
    --dataset benchmarks/external/locbench_v1.jsonl \
    --kg benchmarks/external/django_kg.json \
    --repo django/django --pkg-prefix django \
    --turns 3 --limit 10 \
    --base-url http://localhost:11434/v1 --model llama3.1:latest

Example (External OpenAI-compatible API, 5 turns):
  python benchmarks/run_locagent_bench.py \
    --dataset benchmarks/external/locbench_v1.jsonl \
    --kg benchmarks/external/django_kg.json \
    --repo django/django --pkg-prefix django \
    --turns 5 --limit 35 \
    --base-url https://api.openai.com/v1 --model gpt-4o \
    --api-key-env OPENAI_API_KEY --allow-external
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

_BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from run_benchmark import OKFGraphSOTARetriever, load_nx_graph
from run_multiturn_eval import (
    _LOCALHOST_HOSTS,
    extract_json_object,
    extract_turn1_predictions,
    nodes_to_predictions,
)
from run_strict_loc_eval import _norm_rel, _parse_locbench_gt, _parse_swebench_gt


def validate_endpoint_url(base_url: str, *, allow_external: bool = False) -> str:
    """Validate endpoint URL; refuse non-localhost unless `--allow-external` is explicitly set."""
    parsed = urllib.parse.urlparse(base_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid endpoint URL: {base_url!r}")
    is_local = parsed.hostname.lower() in _LOCALHOST_HOSTS
    if not is_local and not allow_external:
        raise ValueError(
            f"Refusing non-localhost endpoint {base_url!r} without --allow-external. "
            "Pass --allow-external (and --api-key-env <ENV_VAR>) to benchmark an external LLM."
        )
    return base_url.rstrip("/")


def call_openai_compat_chat(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    *,
    api_key: str = "local",
    temperature: float = 0.0,
    max_tokens: int = 1536,
    timeout: int = 120,
    allow_external: bool = False,
) -> tuple[str, dict[str, int]]:
    """Call any OpenAI-compatible /chat/completions endpoint and return (content, usage_dict)."""
    safe_base = validate_endpoint_url(base_url, allow_external=allow_external)
    url = f"{safe_base}/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key or 'local'}",
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choices = data.get("choices") or []
    content = str((choices[0].get("message") or {}).get("content") or "") if choices else ""
    usage_raw = data.get("usage") or {}
    usage = {
        "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0),
        "completion_tokens": int(usage_raw.get("completion_tokens") or 0),
    }
    return content, usage


# ---------------------------------------------------------------------------
# Graph Tool Execution (mirrors OKFGraph MCP tools)
# ---------------------------------------------------------------------------

def _fmt_node(G: Any, nid: str) -> str:
    d = G.nodes[nid]
    return f"{nid} | {d.get('type')} | file={d.get('source')} | name={d.get('name')}"


def execute_graph_tool(G: Any, retr: OKFGraphSOTARetriever, tool_name: str, args: dict[str, Any]) -> str:
    """Execute one OKFGraph read-only graph tool and return compact observation text."""
    t = (tool_name or "").strip().lower()
    if t == "search_graph":
        q = str(args.get("query") or "").strip()
        top_k = max(1, min(20, int(args.get("top_k") or 10)))
        if not q:
            return "ERROR: missing 'query'."
        hits, _ = retr.search(q, top_k=top_k)
        if not hits:
            return f"search_graph({q!r}): 0 results."
        return "search_graph results:\n" + "\n".join(f"- {_fmt_node(G, nid)}" for nid in hits)

    if t == "get_neighbors":
        nid = str(args.get("node_id") or "").strip()
        if nid not in G:
            # Soft substring fallback so minor ID typos still help
            cands = [n for n in G.nodes if nid and nid.lower() in n.lower()][:5]
            return f"Node {nid!r} not found." + (f" Did you mean: {cands}" if cands else "")
        outs = list(G.out_edges(nid, data=True))[:15]
        ins = list(G.in_edges(nid, data=True))[:15]
        lines = [f"Neighbors of {nid}:"]
        for _, tgt, ed in outs:
            lines.append(f"  OUT [{ed.get('type') or 'rel'}] -> {_fmt_node(G, tgt)}")
        for src, _, ed in ins:
            lines.append(f"  IN  [{ed.get('type') or 'rel'}] <- {_fmt_node(G, src)}")
        return "\n".join(lines)

    if t == "trace_call_hierarchy":
        nid = str(args.get("node_id") or "").strip()
        direction = str(args.get("direction") or "both").lower()
        max_depth = max(1, min(3, int(args.get("depth") or 2)))
        if nid not in G:
            return f"Node {nid!r} not found."
        lines = [f"Call/dependency hierarchy for {nid} (depth={max_depth}):"]
        for dir_label, get_next in (
            ("DOWNSTREAM", lambda u: list(G.successors(u))[:10]),
            ("UPSTREAM", lambda u: list(G.predecessors(u))[:10]),
        ):
            if direction not in ("both", dir_label.lower()):
                continue
            visited = {nid}
            q_bfs: deque[tuple[str, int]] = deque([(nid, 0)])
            found: list[str] = []
            while q_bfs and len(found) < 15:
                cur, dep = q_bfs.popleft()
                if dep >= max_depth:
                    continue
                for nb in get_next(cur):
                    if nb not in visited:
                        visited.add(nb)
                        found.append(f"  [{dir_label} d={dep + 1}] {_fmt_node(G, nb)}")
                        q_bfs.append((nb, dep + 1))
            lines.extend(found or [f"  [{dir_label}] (none)"])
        return "\n".join(lines)

    if t == "get_node_details":
        nid = str(args.get("node_id") or "").strip()
        if nid not in G:
            return f"Node {nid!r} not found."
        d = G.nodes[nid]
        desc = str(d.get("description") or "")[:400]
        return f"Details for {nid}:\n  type={d.get('type')} | file={d.get('source')} | name={d.get('name')}\n  desc={desc}"

    return f"Unknown tool {tool_name!r}. Available: search_graph, get_neighbors, trace_call_hierarchy, get_node_details."


# ---------------------------------------------------------------------------
# Strict LocAgent Metrics (File + Module + Function)
# ---------------------------------------------------------------------------

def _parse_gt_with_modules(
    rec: dict[str, Any], pkg_prefix: str, is_locbench: bool
) -> tuple[set[str], set[tuple[str, str]], set[tuple[str, str]]]:
    """Return (gt_files, gt_modules, gt_funcs) using LocAgent's exact granularity."""
    gt_files, gt_funcs = (
        _parse_locbench_gt(rec, pkg_prefix) if is_locbench else _parse_swebench_gt(rec, pkg_prefix)
    )
    gt_modules: set[tuple[str, str]] = set()
    if is_locbench:
        for ef in rec.get("edit_functions") or []:
            if ":" not in ef:
                continue
            fpath, sym = ef.split(":", 1)
            nf = _norm_rel(fpath, pkg_prefix)
            parts = sym.strip().split(".")
            # Module/class scope: class name if method (Class.method), else module basename
            mod = parts[0].lower() if len(parts) >= 2 else Path(nf).stem.lower()
            if nf and mod:
                gt_modules.add((nf, mod))
    else:
        for nf in gt_files:
            gt_modules.add((nf, Path(nf).stem.lower()))
    return gt_files, gt_modules, gt_funcs


def _extract_pred_modules(
    G: Any, pred_files: list[str], pred_funcs: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Map predicted files/functions to (file, class_or_module) scopes for Module Acc@k."""
    mods: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    # Index (file, leaf_func) -> parent class from graph
    fn_to_cls: dict[tuple[str, str], str] = {}
    for _, d in G.nodes(data=True):
        if d.get("type") == "CodeMethod":
            src = _norm_rel(str(d.get("source") or ""), "")
            name = str(d.get("name") or "")
            if "." in name and src:
                cls_name, leaf = name.split(".", 1)
                fn_to_cls[(src, leaf.split(".")[-1].lower())] = cls_name.lower()
    for f, fn in pred_funcs:
        nf = _norm_rel(f, "")
        leaf = fn.strip().split(".")[-1].lower()
        mod = fn_to_cls.get((nf, leaf), Path(nf).stem.lower())
        if nf and mod and (nf, mod) not in seen:
            seen.add((nf, mod))
            mods.append((nf, mod))
    for f in pred_files:
        nf = _norm_rel(f, "")
        mod = Path(nf).stem.lower()
        if nf and mod and (nf, mod) not in seen:
            seen.add((nf, mod))
            mods.append((nf, mod))
    return mods


def score_locagent_item(
    G: Any,
    pred_files: list[str],
    pred_funcs: list[tuple[str, str]],
    gt_files: set[str],
    gt_modules: set[tuple[str, str]],
    gt_funcs: set[tuple[str, str]],
) -> dict[str, int | None]:
    """Compute strict LocAgent File Acc@1/3/5, Module Acc@5/10, and Func Acc@5/10."""
    pf = [_norm_rel(f, "") for f in pred_files]
    pfn = [(_norm_rel(f, ""), fn.strip().split(".")[-1].lower()) for f, fn in pred_funcs]
    pmod = _extract_pred_modules(G, pf, pfn)
    return {
        "f1": int(gt_files.issubset(set(pf[:1]))),
        "f3": int(gt_files.issubset(set(pf[:3]))),
        "f5": int(gt_files.issubset(set(pf[:5]))),
        "m5": int(gt_modules.issubset(set(pmod[:5]))) if gt_modules else None,
        "m10": int(gt_modules.issubset(set(pmod[:10]))) if gt_modules else None,
        "fn5": int(gt_funcs.issubset(set(pfn[:5]))) if gt_funcs else None,
        "fn10": int(gt_funcs.issubset(set(pfn[:10]))) if gt_funcs else None,
    }


# ---------------------------------------------------------------------------
# N-Turn Agent Loop
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = (
    "You are a code localization agent navigating a software repository via OKFGraph knowledge-graph tools. "
    "Be concise. On each turn, output ONLY a single raw JSON object in ONE of two formats:\n"
    '1) To call 1-3 graph tools:\n'
    '   {"action": "tools", "calls": [{"tool": "search_graph", "args": {"query": "BaseForm get_bound_field"}}, '
    '{"tool": "get_neighbors", "args": {"node_id": "code:class:forms/boundfield.py:BoundField"}}]}\n'
    "   Available tools:\n"
    '   - search_graph(query, top_k=10)\n'
    '   - get_neighbors(node_id)\n'
    '   - trace_call_hierarchy(node_id, direction="both", depth=2)\n'
    '   - get_node_details(node_id)\n'
    '2) When ready to submit your final ranked localization (or on the final turn):\n'
    '   {"action": "finish", "files": ["path1.py", ...], "funcs": [["path1.py", "leaf_method_name"], ...]}\n'
    "Provide up to 5 relative .py file paths and up to 10 [file, leaf_func_name] pairs (no class prefix on leaf_func_name). "
    "Output ONLY valid raw JSON."
)


def localize_issue_nturns(
    G: Any,
    retr: OKFGraphSOTARetriever,
    instance_id: str,
    problem_statement: str,
    *,
    max_turns: int,
    base_url: str,
    model: str,
    api_key: str = "local",
    max_tokens: int = 1536,
    timeout: int = 120,
    allow_external: bool = False,
    chat_fn: Callable[..., tuple[str, dict[str, int]]] = call_openai_compat_chat,
) -> tuple[list[str], list[tuple[str, str]], dict[str, Any]]:
    """Run an N-turn ReAct/tool localization loop over OKFGraph for a single blind issue."""
    t0 = time.perf_counter()
    t1_files, t1_funcs, t1_nids = extract_turn1_predictions(G, retr, problem_statement, top_k=15)
    t1_lines = "\n".join(f"- {_fmt_node(G, nid)}" for nid in t1_nids[:10])

    messages: list[dict[str, str]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Issue ({instance_id}):\n{problem_statement[:1400]}\n\n"
                f"Initial OKFGraph SOTA candidates:\n{t1_lines}\n\n"
                f"You have up to {max_turns} turn(s). Choose tools to explore or finish with your ranked localization."
            ),
        },
    ]

    turns_used = 0
    tool_calls_made = 0
    json_ok_turns = 0
    prompt_tokens = 0
    completion_tokens = 0
    final_obj: dict[str, Any] | None = None

    for turn in range(1, max(1, max_turns) + 1):
        turns_used = turn
        is_last = turn == max_turns
        if is_last and turn > 1:
            messages.append({
                "role": "user",
                "content": (
                    'Final turn reached. Output ONLY {"action": "finish", "files": [...], "funcs": [[file, func], ...]} '
                    "with your top-5 relative .py files and top-10 [file, leaf_func] pairs."
                ),
            })

        try:
            raw, usage = chat_fn(
                base_url,
                model,
                messages,
                api_key=api_key,
                temperature=0.0,
                max_tokens=max_tokens,
                timeout=timeout,
                allow_external=allow_external,
            )
            prompt_tokens += int(usage.get("prompt_tokens") or 0)
            completion_tokens += int(usage.get("completion_tokens") or 0)
            obj = extract_json_object(raw)
        except Exception as exc:
            raw = f"ERROR: {exc}"
            obj = None

        messages.append({"role": "assistant", "content": raw[:2000]})
        if not obj:
            if not is_last:
                messages.append({"role": "user", "content": "Invalid JSON. Please reply with ONLY valid raw JSON."})
            continue

        json_ok_turns += 1
        action = str(obj.get("action") or "").lower()

        if action == "finish" or obj.get("files") or obj.get("funcs"):
            final_obj = obj
            break

        calls = obj.get("calls") or []
        if not isinstance(calls, list) or not calls:
            if is_last:
                break
            messages.append({
                "role": "user",
                "content": 'Please either provide tool calls in "calls" or return {"action": "finish", "files": [...], "funcs": [...]}.',
            })
            continue

        obs_blocks: list[str] = []
        for call in calls[:3]:
            if not isinstance(call, dict):
                continue
            tool_calls_made += 1
            obs = execute_graph_tool(G, retr, str(call.get("tool") or ""), call.get("args") or {})
            obs_blocks.append(obs)
        messages.append({
            "role": "user",
            "content": f"Tool observations (turn {turn}/{max_turns}):\n\n" + "\n\n".join(obs_blocks),
        })

    # Parse final predictions with Turn-1 SOTA fallback/padding
    files: list[str] = []
    funcs: list[tuple[str, str]] = []
    if final_obj:
        for f in final_obj.get("files") or []:
            if isinstance(f, str) and f.strip() and f.strip() not in files:
                files.append(f.strip())
        seen_fn: set[tuple[str, str]] = set()
        for pair in final_obj.get("funcs") or []:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                fp = str(pair[0]).strip()
                fn = str(pair[1]).strip().split(".")[-1]
                key = (fp.lower(), fn.lower())
                if fp and fn and key not in seen_fn:
                    seen_fn.add(key)
                    funcs.append((fp, fn))

    for f in t1_files:
        if f not in files and len(files) < 5:
            files.append(f)
    seen_fn_pad = {(f.lower(), fn.lower()) for f, fn in funcs}
    for f, fn in t1_funcs:
        if (f.lower(), fn.lower()) not in seen_fn_pad and len(funcs) < 10:
            funcs.append((f, fn))
            seen_fn_pad.add((f.lower(), fn.lower()))

    meta = {
        "turns_used": turns_used,
        "tool_calls": tool_calls_made,
        "json_ok_turns": json_ok_turns,
        "finished_cleanly": final_obj is not None,
        "latency_sec": round(time.perf_counter() - t0, 2),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }
    return files[:5], funcs[:10], meta


def run_benchmark(
    records: list[dict[str, Any]],
    G: Any,
    retr: OKFGraphSOTARetriever,
    *,
    pkg_prefix: str,
    is_locbench: bool,
    max_turns: int,
    base_url: str,
    model: str,
    api_key: str = "local",
    max_tokens: int = 1536,
    timeout: int = 120,
    allow_external: bool = False,
    chat_fn: Callable[..., tuple[str, dict[str, int]]] = call_openai_compat_chat,
) -> dict[str, Any]:
    """Run Turn-1 Zero-LLM baseline and N-Turn LLM + OKFGraph across records and compute LocAgent metrics."""
    validate_endpoint_url(base_url, allow_external=allow_external)

    def _empty_tot() -> dict[str, int]:
        return {"n": 0, "m_n": 0, "fn_n": 0, "f1": 0, "f3": 0, "f5": 0, "m5": 0, "m10": 0, "fn5": 0, "fn10": 0}

    t1_tot = _empty_tot()
    nt_tot = _empty_tot()
    details: list[dict[str, Any]] = []
    tot_turns = 0
    tot_tools = 0
    tot_sec = 0.0
    tot_ptok = 0
    tot_ctok = 0

    for idx, rec in enumerate(records, 1):
        iid = str(rec.get("instance_id") or f"case-{idx}")
        prob = str(rec.get("problem_statement") or "").strip()
        gt_files, gt_modules, gt_funcs = _parse_gt_with_modules(rec, pkg_prefix, is_locbench)
        if not prob or not gt_files:
            continue

        # Turn-1 Zero-LLM baseline
        t1_f, t1_fn, _ = extract_turn1_predictions(G, retr, prob)
        s1 = score_locagent_item(G, t1_f, t1_fn, gt_files, gt_modules, gt_funcs)

        # N-Turn LLM + OKFGraph
        nt_f, nt_fn, meta = localize_issue_nturns(
            G,
            retr,
            iid,
            prob,
            max_turns=max_turns,
            base_url=base_url,
            model=model,
            api_key=api_key,
            max_tokens=max_tokens,
            timeout=timeout,
            allow_external=allow_external,
            chat_fn=chat_fn,
        )
        s2 = score_locagent_item(G, nt_f, nt_fn, gt_files, gt_modules, gt_funcs)

        for tot, s in ((t1_tot, s1), (nt_tot, s2)):
            tot["n"] += 1
            for k in ("f1", "f3", "f5"):
                tot[k] += int(s[k] or 0)
            if gt_modules:
                tot["m_n"] += 1
                tot["m5"] += int(s["m5"] or 0)
                tot["m10"] += int(s["m10"] or 0)
            if gt_funcs:
                tot["fn_n"] += 1
                tot["fn5"] += int(s["fn5"] or 0)
                tot["fn10"] += int(s["fn10"] or 0)

        tot_turns += meta["turns_used"]
        tot_tools += meta["tool_calls"]
        tot_sec += meta["latency_sec"]
        tot_ptok += meta["prompt_tokens"]
        tot_ctok += meta["completion_tokens"]

        details.append({
            "instance_id": iid,
            "pred_files": nt_f,
            "pred_funcs": [[f, fn] for f, fn in nt_fn],
            "gt_files": sorted(gt_files),
            "gt_funcs": [list(x) for x in sorted(gt_funcs)],
            "turn1_scores": s1,
            "nturn_scores": s2,
            "telemetry": meta,
        })
        print(
            f"  [{idx}/{len(records)}] {iid} | turns={meta['turns_used']}/{max_turns} tools={meta['tool_calls']} "
            f"({meta['latency_sec']:.1f}s) | F@5: {s1['f5']}->{s2['f5']} Fn@5: {s1['fn5']}->{s2['fn5']}",
            flush=True,
        )

    def _pct(num: int, den: int) -> float:
        return round(100.0 * num / max(1, den), 1)

    def _summarize(tot: dict[str, int]) -> dict[str, Any]:
        return {
            "n_files": tot["n"],
            "n_modules": tot["m_n"],
            "n_funcs": tot["fn_n"],
            "file_acc_1": _pct(tot["f1"], tot["n"]),
            "file_acc_3": _pct(tot["f3"], tot["n"]),
            "file_acc_5": _pct(tot["f5"], tot["n"]),
            "module_acc_5": _pct(tot["m5"], tot["m_n"]),
            "module_acc_10": _pct(tot["m10"], tot["m_n"]),
            "func_acc_5": _pct(tot["fn5"], tot["fn_n"]),
            "func_acc_10": _pct(tot["fn10"], tot["fn_n"]),
        }

    n_done = max(1, len(details))
    return {
        "config": {
            "model": model,
            "base_url": base_url,
            "max_turns": max_turns,
            "n_issues": len(details),
        },
        "turn1_summary": _summarize(t1_tot),
        "nturn_summary": _summarize(nt_tot),
        "telemetry": {
            "avg_turns": round(tot_turns / n_done, 2),
            "avg_tool_calls": round(tot_tools / n_done, 2),
            "avg_latency_sec": round(tot_sec / n_done, 2),
            "total_prompt_tokens": tot_ptok,
            "total_completion_tokens": tot_ctok,
        },
        "details": details,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocAgent-Protocol N-Turn OKFGraph Localization Benchmark")
    parser.add_argument("--dataset", required=True, help="Path to Loc-Bench_V1 or SWE-bench JSONL")
    parser.add_argument("--kg", required=True, help="Path to OKFGraph knowledge_graph.json")
    parser.add_argument("--repo", default=None, help="Filter dataset to repo (e.g. django/django)")
    parser.add_argument("--pkg-prefix", default="", help="Strip package prefix (e.g. django, dask, sklearn)")
    parser.add_argument("--swebench", action="store_true", help="Parse SWE-bench diff patches instead of Loc-Bench edit_functions")
    parser.add_argument("--limit", type=int, default=10, help="Max issues to evaluate (default: 10)")
    parser.add_argument("--turns", type=int, default=3, help="Max LLM turns per issue (default: 3)")
    parser.add_argument("--base-url", default="http://localhost:11434/v1", help="OpenAI-compatible base URL")
    parser.add_argument("--model", required=True, help="Model ID (local or external)")
    parser.add_argument("--api-key-env", default="", help="Env var holding API key for external endpoints")
    parser.add_argument("--allow-external", action="store_true", help="Allow non-localhost API endpoints")
    parser.add_argument("--max-tokens", type=int, default=1536, help="Max completion tokens per turn")
    parser.add_argument("--timeout", type=int, default=120, help="HTTP timeout per turn in seconds")
    parser.add_argument("--out", default="", help="Optional path to save full JSON report")
    args = parser.parse_args(argv)

    api_key = os.environ.get(args.api_key_env, "") if args.api_key_env else "local"
    validate_endpoint_url(args.base_url, allow_external=args.allow_external)

    G = load_nx_graph(args.kg)
    retr = OKFGraphSOTARetriever(G)
    all_recs = [json.loads(line) for line in Path(args.dataset).read_text(encoding="utf-8").splitlines() if line.strip()]
    recs = [
        r for r in all_recs
        if (not args.repo or r.get("repo") == args.repo)
        and (r.get("edit_functions") or r.get("patch"))
        and r.get("problem_statement")
    ][: args.limit]

    print(
        f"Running LocAgent-protocol benchmark | model={args.model} | turns={args.turns} | issues={len(recs)}",
        flush=True,
    )
    report = run_benchmark(
        recs,
        G,
        retr,
        pkg_prefix=args.pkg_prefix,
        is_locbench=not args.swebench,
        max_turns=args.turns,
        base_url=args.base_url,
        model=args.model,
        api_key=api_key,
        max_tokens=args.max_tokens,
        timeout=args.timeout,
        allow_external=args.allow_external,
    )

    print("\n| Mode | N | File@1 | File@3 | File@5 | Mod@5 | Mod@10 | Func@5 | Func@10 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for label, key in (
        ("Turn-1 Zero-LLM (OKFGraph SOTA)", "turn1_summary"),
        (f"{args.turns}-Turn {args.model} + OKFGraph", "nturn_summary"),
    ):
        s = report[key]
        print(
            f"| {label} | {s['n_files']} | "
            f"{s['file_acc_1']:.1f}% | {s['file_acc_3']:.1f}% | {s['file_acc_5']:.1f}% | "
            f"{s['module_acc_5']:.1f}% | {s['module_acc_10']:.1f}% | "
            f"{s['func_acc_5']:.1f}% | {s['func_acc_10']:.1f}% |"
        )
    t = report["telemetry"]
    print(
        f"\nTelemetry: avg_turns={t['avg_turns']}, avg_tools={t['avg_tool_calls']}, "
        f"avg_latency={t['avg_latency_sec']}s, tokens={t['total_prompt_tokens']}in/{t['total_completion_tokens']}out"
    )

    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Saved full report to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
