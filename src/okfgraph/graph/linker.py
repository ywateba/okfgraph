"""
Cross-domain linker connecting business knowledge (BusinessRule, Entity, Concept, Feature, Ticket)
to code components and git commits.

Links are produced in decreasing order of confidence:
1. Explicit evidence: ticket keys in commit messages (linked to the files each commit touched),
   ticket keys in code text or source files, and ticket keys cited by business documents.
2. Name matching: business text vs code identifiers, scored by token rarity (IDF) and capped
   to the best `max_links_per_node` candidates per business node.

Every edge the linker writes carries `origin="linker"`, a `confidence` in [0, 1] and an `evidence`
list. Re-running the linker replaces its previous output instead of accumulating it.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
from collections import defaultdict
from typing import Any

from okfgraph.core.config import ProjectConfig, load_config
from okfgraph.core.security import SecurityError, ensure_within_directory, is_sensitive_file
from okfgraph.tickets.registry import list_connectors
from okfgraph.tickets.store import open_store

LINKER_ORIGIN = "linker"
BUSINESS_TYPES = {"BusinessRule", "Entity", "Concept", "Feature", "Ticket"}
DOCUMENT_TYPES = BUSINESS_TYPES - {"Ticket"}
NAME_MATCH_TYPES = {"CodeClass", "CodeMethod", "CodeFunction", "CodeFile", "Function", "File"}
LINK_RELATIONSHIPS = {"modeled_by", "implemented_by", "implements", "references_ticket"}

_IDENTIFIER_STOPWORDS = {"get", "set", "gui", "lib", "opt", "def", "type"}
_NAME_STOPWORDS = {"rule", "entity", "the", "and", "for", "with", "this", "table", "custom"}
_COMPOUND_IDENTIFIER_RE = re.compile(r"\b[A-Za-z][a-z0-9]*(?:[A-Z_][A-Za-z0-9]*)+\b")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]+")
_CODE_TEXT_FIELDS = ("name", "description", "docstring", "comments", "code")


def split_identifier(ident):
    """Splits camelCase, PascalCase, and snake_case into lowercase word tokens."""
    clean = re.sub(r"^[A-Za-z]+:\s*|\(\)|\.[A-Za-z0-9]{1,6}$", "", ident)
    clean = clean.split(".")[-1]  # take method name if class.method
    words = re.findall(r'[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z0-9]|\b)', clean)
    return {w.lower() for w in words if len(w) > 2 and w.lower() not in _IDENTIFIER_STOPWORDS}


def _short_name(name: str) -> str:
    return re.sub(r"\(.*\)$", "", str(name or "")).split(".")[-1].strip()


def extract_business_phrases(node):
    """Return `(full_text, tokens)` for a business node.

    Tokens come from the node name plus compound identifiers (CamelCase / snake_case) found in
    its description and context; plain prose words in long descriptions are ignored.
    """
    name = node.get("name", "")
    desc = node.get("description", "")
    context = node.get("context", "")
    full_text = f"{name} {desc} {context}"

    tokens = {
        w.lower()
        for w in _WORD_RE.findall(name)
        if len(w) > 2 and w.lower() not in _NAME_STOPWORDS
    }
    for ident in _COMPOUND_IDENTIFIER_RE.findall(f"{name} {desc} {context}"):
        tokens |= split_identifier(ident)
    return full_text, tokens


def _build_source_patterns(cfg: ProjectConfig | None) -> list[tuple[str | None, re.Pattern[str], re.Pattern[str]]]:
    """
    Return a list of `(source_name, code_regex, commit_regex)` tuples.
    For `#\\d+` style patterns (e.g. GitHub issues), `code_regex` requires a repo/issue prefix
    (e.g. `owner/repo#42` or `GH-42` or `issue #42`) to avoid false positives in code comments,
    whereas `commit_regex` matches bare `#42` in commit messages.
    """
    patterns: list[tuple[str | None, re.Pattern[str], re.Pattern[str]]] = []
    connectors = list_connectors()

    if cfg and getattr(cfg, "ticket_sources", None):
        for src in cfg.ticket_sources:
            if not src.enabled:
                continue
            raw_pat = src.key_pattern
            if not raw_pat and src.type in connectors:
                raw_pat = connectors[src.type].key_pattern
            if not raw_pat:
                raw_pat = r"[A-Z][A-Z0-9]+-\d+"

            commit_re = re.compile(rf"(?<![A-Za-z0-9])({raw_pat})(?![A-Za-z0-9])")
            if raw_pat.startswith("#"):
                code_re = re.compile(
                    rf"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|(?:issue|fixes|closes|refs|ticket)\s+)({raw_pat})(?!\d)",
                    re.IGNORECASE,
                )
            else:
                code_re = commit_re
            patterns.append((src.name, code_re, commit_re))
    else:
        default_re = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]+-\d+)(?![A-Za-z0-9])")
        patterns.append((None, default_re, default_re))

    return patterns


def parse_git_log_output(raw_log: str) -> list[dict[str, Any]]:
    """
    Parse output produced by `git log --format=%x1e%H%x1f%s%x1f%b%x1f --name-only`.
    Returns a list of `{"sha": str, "subject": str, "body": str, "files": list[str]}`.
    """
    commits: list[dict[str, Any]] = []
    for entry in raw_log.split("\x1e"):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split("\x1f")
        if len(parts) < 3:
            continue
        sha = parts[0].strip()
        subject = parts[1].strip()
        body = parts[2].strip()
        files_block = parts[3].strip() if len(parts) > 3 else ""
        files = [line.strip() for line in files_block.splitlines() if line.strip()]
        if sha:
            commits.append({"sha": sha, "subject": subject, "body": body, "files": files})
    return commits


def _fetch_git_commits(repo_path: str, branches: list[Any] | None = None, max_commits: int = 5000) -> list[dict[str, Any]]:
    if not repo_path or not os.path.isdir(repo_path):
        return []
    branch_names: list[str] = []
    for b in branches or []:
        if isinstance(b, dict) and b.get("name"):
            branch_names.append(str(b["name"]))
        elif isinstance(b, str) and b.strip():
            branch_names.append(b.strip())

    def _log(ref: str) -> list[dict[str, Any]] | None:
        cmd = ["git", "log", ref, "--no-merges", f"-n{max_commits}", "--format=%x1e%H%x1f%s%x1f%b%x1f", "--name-only"]
        try:
            proc = subprocess.run(
                cmd, cwd=repo_path, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
            )
        except Exception:
            return None
        return parse_git_log_output(proc.stdout) if proc.returncode == 0 else None

    all_commits: dict[str, dict[str, Any]] = {}
    for ref in branch_names:
        for c in _log(ref) or []:
            all_commits[c["sha"]] = c
    if not all_commits:
        if branch_names:
            print(f"[!] None of the configured branches {branch_names} produced a git log; falling back to HEAD.")
        for c in _log("HEAD") or []:
            all_commits[c["sha"]] = c
    return list(all_commits.values())


def _setting(cfg: Any, name: str, default: Any) -> Any:
    value = getattr(cfg, name, None) if cfg is not None else None
    return default if value is None else value


def _node_type(node: dict[str, Any]) -> str:
    return node.get("type", node.get("label", ""))


def _is_previous_linker_edge(edge: dict[str, Any], types: dict[str, str]) -> bool:
    """True for edges written by this linker, including runs that predate the `origin` marker."""
    if edge.get("origin") == LINKER_ORIGIN:
        return True
    rel = edge.get("relationship", edge.get("type"))
    src_t, tgt_t = types.get(edge.get("source"), ""), types.get(edge.get("target"), "")
    if rel in ("modeled_by", "implemented_by"):
        return src_t in BUSINESS_TYPES and tgt_t not in BUSINESS_TYPES
    if rel == "implements":
        return tgt_t == "Ticket" and src_t not in BUSINESS_TYPES
    return False


def _read_source_text(path: str, cache: dict[str, str]) -> str:
    if path in cache:
        return cache[path]
    text = ""
    try:
        with open(path, "rb") as fp:
            raw = fp.read(2_000_000)
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16", errors="ignore")
        else:
            text = raw.decode("utf-8", errors="ignore")
    except OSError:
        pass
    cache[path] = text
    return text


def _relative_code_path(filepath: str, repo_root: str | None) -> str:
    fp = str(filepath).replace("\\", "/")
    if repo_root and os.path.isabs(filepath):
        try:
            fp = os.path.relpath(filepath, repo_root).replace("\\", "/")
        except ValueError:
            pass
    return fp.lstrip("./").lower()


def link_business_to_code(
    graph_data: dict[str, Any],
    cfg: ProjectConfig | None = None,
    git_commits: list[dict[str, Any]] | None = None,
):
    """Link business/ticket nodes to code and commits in-place; returns `(graph_data, linker_edge_count)`."""
    max_links = int(_setting(cfg, "linking_max_links_per_node", 8))
    min_score = float(_setting(cfg, "linking_min_score", 0.5))
    scan_code_text = bool(_setting(cfg, "linking_scan_code_text", True))
    max_commit_files = int(_setting(cfg, "linking_max_commit_files", 50))
    repo_root = _setting(cfg, "source_code_repo", None)

    nodes = graph_data.get("nodes", [])
    types = {n["id"]: _node_type(n) for n in nodes}

    # Replace (not accumulate) the output of previous linker runs.
    stale_commits = {nid for nid, t in types.items() if t == "Commit"}
    nodes[:] = [n for n in nodes if n["id"] not in stale_commits]
    edges = [
        e for e in graph_data.get("edges", [])
        if not _is_previous_linker_edge(e, types) and e.get("source") not in stale_commits
    ]
    graph_data["edges"] = edges
    existing_node_ids = {n["id"]: n for n in nodes}

    known_tickets_by_key: dict[str, list[str]] = {}
    known_tickets_by_source_key: dict[tuple[str, str], str] = {}
    business_nodes: list[dict[str, Any]] = []
    code_nodes: list[dict[str, Any]] = []

    for n in nodes:
        ntype = _node_type(n)
        if ntype in BUSINESS_TYPES:
            business_nodes.append(n)
        if ntype == "Ticket":
            tkey = n.get("ticket_key") or str(n["id"]).split(":", 2)[-1]
            tsrc = n.get("source") or "main"
            known_tickets_by_key.setdefault(tkey, []).append(n["id"])
            known_tickets_by_source_key[(tsrc, tkey)] = n["id"]
        elif ntype in NAME_MATCH_TYPES or ((n.get("filepath") or n.get("source")) and ntype not in BUSINESS_TYPES):
            code_nodes.append(n)

    if cfg is not None:
        try:
            store = open_store(cfg)
            for t in store.load_all().values():
                tid = f"ticket:{t.source}:{t.key}"
                if tid not in existing_node_ids:
                    t_node = {
                        "id": tid,
                        "type": "Ticket",
                        "name": f"{t.key} {t.title}".strip(),
                        "ticket_key": t.key,
                        "description": (t.description or "")[:2000],
                        "ticket_type": t.type,
                        "status": t.status,
                        "url": t.url,
                        "source": t.source,
                    }
                    nodes.append(t_node)
                    existing_node_ids[tid] = t_node
                    business_nodes.append(t_node)
                if tid not in known_tickets_by_key.get(t.key, []):
                    known_tickets_by_key.setdefault(t.key, []).append(tid)
                known_tickets_by_source_key[(t.source, t.key)] = tid
        except Exception:
            pass

    print(f"[*] Linking {len(business_nodes)} business/ticket nodes against {len(code_nodes)} code nodes.")

    links: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add_link(source: str, target: str, rel: str, confidence: float, evidence: str) -> None:
        key = (source, target, rel)
        edge = links.get(key)
        if edge is None:
            links[key] = {
                "source": source,
                "target": target,
                "relationship": rel,
                "origin": LINKER_ORIGIN,
                "confidence": round(confidence, 3),
                "evidence": [evidence],
            }
            return
        edge["confidence"] = round(max(edge["confidence"], confidence), 3)
        if evidence not in edge["evidence"] and len(edge["evidence"]) < 5:
            edge["evidence"].append(evidence)

    source_patterns = _build_source_patterns(cfg)

    def _resolve_ticket_targets(src_name: str | None, matched_key: str) -> list[str]:
        if src_name and (src_name, matched_key) in known_tickets_by_source_key:
            return [known_tickets_by_source_key[(src_name, matched_key)]]
        return known_tickets_by_key.get(matched_key, [])

    def _ticket_mentions(text: str, use_code_regex: bool) -> set[str]:
        found: set[str] = set()
        for src_name, code_re, commit_re in source_patterns:
            for match in (code_re if use_code_regex else commit_re).finditer(text):
                found.update(_resolve_ticket_targets(src_name, match.group(1)))
        return found

    # 1a. Ticket keys in code node text and (optionally) the source file itself.
    source_cache: dict[str, str] = {}
    for c_node in code_nodes:
        code_text = " ".join(str(c_node.get(field) or "") for field in _CODE_TEXT_FIELDS)
        fp = c_node.get("filepath")
        if scan_code_text and fp:
            candidate_fp = fp
            if repo_root and not os.path.isabs(candidate_fp):
                candidate_fp = os.path.join(repo_root, candidate_fp)
            if not is_sensitive_file(candidate_fp):
                allowed = True
                if repo_root:
                    try:
                        candidate_fp = ensure_within_directory(candidate_fp, [repo_root])
                    except SecurityError:
                        allowed = False
                if allowed and os.path.isfile(candidate_fp):
                    code_text = f"{code_text}\n{_read_source_text(candidate_fp, source_cache)}"
        for ticket_id in _ticket_mentions(code_text, use_code_regex=True):
            add_link(c_node["id"], ticket_id, "implements", 0.95, "code_text")

    # 1b. Ticket keys cited by business documents.
    for b_node in business_nodes:
        if _node_type(b_node) not in DOCUMENT_TYPES:
            continue
        text = " ".join(str(b_node.get(f) or "") for f in ("name", "description", "context"))
        for ticket_id in _ticket_mentions(text, use_code_regex=False):
            add_link(b_node["id"], ticket_id, "references_ticket", 0.9, "document_text")

    # 1c. Ticket keys in commit messages, linked to the code files each commit touched.
    commits_to_scan = git_commits
    if commits_to_scan is None and cfg and getattr(cfg, "tickets_scan_git_log", False) and repo_root:
        commits_to_scan = _fetch_git_commits(
            repo_root,
            getattr(cfg, "source_code_branches", None),
            max_commits=int(_setting(cfg, "linking_max_commits", 5000)),
        )

    if commits_to_scan:
        code_by_path: dict[str, list[str]] = defaultdict(list)
        paths_by_basename: dict[str, set[str]] = defaultdict(set)
        for cn in code_nodes:
            fp = cn.get("filepath") or cn.get("source_file") or cn.get("source") or ""
            if fp:
                rel = _relative_code_path(fp, repo_root)
                code_by_path[rel].append(cn["id"])
                paths_by_basename[os.path.basename(rel)].add(rel)
        # Basenames repeat across folders (e.g. utils.py across packages); only unique ones are usable.
        basename_owner = {
            b: code_by_path[next(iter(paths))] for b, paths in paths_by_basename.items() if len(paths) == 1
        }

        for commit in commits_to_scan:
            sha = str(commit.get("sha") or "").strip()
            if not sha:
                continue
            short_sha = sha[:8]
            subject = str(commit.get("subject") or "").strip()
            body = str(commit.get("body") or "").strip()
            msg = f"{subject}\n{body}".strip()

            matched_ticket_ids = sorted(_ticket_mentions(msg, use_code_regex=False))
            if not matched_ticket_ids:
                continue

            commit_node_id = f"commit:{short_sha}"
            if commit_node_id not in existing_node_ids:
                cnode = {
                    "id": commit_node_id,
                    "type": "Commit",
                    "name": f"{short_sha} {subject}".strip(),
                    "sha": sha,
                    "description": msg[:1000],
                }
                nodes.append(cnode)
                existing_node_ids[commit_node_id] = cnode
            for tid in matched_ticket_ids:
                add_link(commit_node_id, tid, "implements", 1.0, f"commit:{short_sha}")

            touched = commit.get("files") or []
            if len(touched) > max_commit_files:
                continue
            for path in touched:
                rel = _relative_code_path(path, None)
                linked_cids = code_by_path.get(rel) or basename_owner.get(os.path.basename(rel)) or []
                for cid in linked_cids:
                    for tid in matched_ticket_ids:
                        add_link(cid, tid, "implements", 0.9, f"commit:{short_sha}")

    # 2. Name matching, scored by token rarity and capped per business node.
    name_nodes = [c for c in code_nodes if _node_type(c) in NAME_MATCH_TYPES]
    code_tokens = [split_identifier(c.get("name", "")) for c in name_nodes]
    df: dict[str, int] = defaultdict(int)
    postings: dict[str, list[int]] = defaultdict(list)
    for idx, toks in enumerate(code_tokens):
        for t in toks:
            df[t] += 1
            postings[t].append(idx)
    n_code = len(name_nodes)

    def idf(token: str) -> float:
        d = df.get(token, 0)
        return math.log(1 + (n_code - d + 0.5) / (d + 0.5))

    max_idf = math.log(1 + (n_code + 0.5) / 0.5)

    by_short_name: dict[str, list[int]] = defaultdict(list)
    for idx, c in enumerate(name_nodes):
        short = _short_name(c.get("name", "")).lower()
        if len(short) > 4:
            by_short_name[short].append(idx)

    candidates_by_business: dict[str, dict[int, tuple[float, str]]] = {}
    for b_node in business_nodes:
        full_text, b_tokens = extract_business_phrases(b_node)
        scores: dict[int, tuple[float, str]] = {}

        candidate_idx: set[int] = set()
        for t in b_tokens:
            candidate_idx.update(postings.get(t, ()))
        for idx in candidate_idx:
            c_toks = code_tokens[idx]
            if len(c_toks) < 2:
                continue
            shared = b_tokens & c_toks
            if len(shared) < 2:
                continue
            score = sum(idf(t) for t in shared) / sum(idf(t) for t in c_toks)
            if score >= min_score:
                scores[idx] = (score, "name_tokens:" + ",".join(sorted(shared)))

        for word in set(w.lower() for w in _WORD_RE.findall(full_text)):
            owners = by_short_name.get(word)
            if not owners:
                continue
            name_tokens = code_tokens[owners[0]] or {word}
            if len(name_tokens) >= 2:
                score = 1.0
            else:
                score = min(1.0, sum(idf(t) for t in name_tokens) / max_idf)
            score /= len(owners) ** 0.5
            for idx in owners:
                if score >= min_score and score > scores.get(idx, (0.0, ""))[0]:
                    scores[idx] = (score, f"name_mention:{word}")
        if scores:
            candidates_by_business[b_node["id"]] = scores

    # Hub dampening: code nodes matched by many business nodes carry little information.
    matched_by: dict[int, int] = defaultdict(int)
    for scores in candidates_by_business.values():
        for idx in scores:
            matched_by[idx] += 1
    n_business = max(1, len(business_nodes))
    hub_norm = math.log(n_business + 1)

    name_linked = 0
    for b_id, scores in candidates_by_business.items():
        damped = {
            idx: (score * math.log((n_business + 1) / matched_by[idx]) / hub_norm, evidence)
            for idx, (score, evidence) in scores.items()
        }
        best = sorted(
            ((idx, se) for idx, se in damped.items() if se[0] >= min_score * 0.5),
            key=lambda kv: kv[1][0],
            reverse=True,
        )[:max_links]
        for idx, (score, evidence) in best:
            c_node = name_nodes[idx]
            rel = "modeled_by" if _node_type(c_node) == "CodeClass" else "implemented_by"
            add_link(b_id, c_node["id"], rel, min(0.8, score), evidence)
        if best:
            name_linked += 1

    new_edges = list(links.values())
    evidence_links = sum(1 for e in new_edges if not e["evidence"][0].startswith("name_"))
    print(
        f"[+] Created {len(new_edges)} cross-domain links ({evidence_links} from explicit evidence, "
        f"{len(new_edges) - evidence_links} from name matching; {name_linked} business/ticket nodes name-matched)."
    )
    edges.extend(new_edges)
    if "metadata" in graph_data and isinstance(graph_data["metadata"], dict):
        graph_data["metadata"]["nodes_count"] = len(nodes)
        graph_data["metadata"]["edges_count"] = len(edges)
    return graph_data, len(new_edges)


def main():
    parser = argparse.ArgumentParser(description="Link business knowledge to code knowledge.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)

    graph_file = cfg.knowledge_graph_json
    if not os.path.exists(graph_file):
        print(f"[!] Graph file not found: {graph_file}")
        return

    with open(graph_file, "r", encoding="utf-8") as f:
        graph_data = json.load(f)

    updated_graph, new_links_count = link_business_to_code(graph_data, cfg=cfg)

    with open(graph_file, "w", encoding="utf-8") as f:
        json.dump(updated_graph, f, indent=2)

    # Invalidate Chroma vector DB so it rebuilds with new cross-domain relationships
    chroma_db_dir = os.path.join(os.path.dirname(graph_file), "chroma_graph_db")
    if new_links_count > 0 and os.path.exists(chroma_db_dir):
        print(f"[*] Invalidating vector database at {chroma_db_dir} to index new links...")
        shutil.rmtree(chroma_db_dir, ignore_errors=True)

    print("[+] Cross-domain linking completed successfully!")


if __name__ == "__main__":
    main()
