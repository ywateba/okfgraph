"""
link_business_to_code.py
Cross-domain semantic linker that connects business requirements (BusinessRule, Entity, Concept, Ticket)
to code components (CodeClass, CodeMethod, CodeFunction, CodeFile) and Git commits.
"""

import os
import re
import json
import shutil
import subprocess
import argparse
from typing import Any

from okfgraph.core.config import ProjectConfig, load_config
from okfgraph.tickets.registry import list_connectors
from okfgraph.tickets.store import open_store


def split_identifier(ident):
    """Splits camelCase, PascalCase, and snake_case into lowercase word tokens."""
    # Strip method signatures or class prefixes
    clean = re.sub(r"^[A-Za-z]+:\s*|\(\)|\.qbl|\.def|\.ts|\.js|\.py", "", ident)
    clean = clean.split(".")[-1]  # take method name if class.method
    words = re.findall(r'[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z0-9]|\b)', clean)
    tokens = {
        w.lower()
        for w in words
        if len(w) > 2 and w.lower() not in {"get", "set", "gui", "lib", "opt", "ama", "def", "type"}
    }
    return tokens


def extract_business_phrases(node):
    """Extracts key searchable phrases and tokens from a business node."""
    name = node.get("name", "")
    desc = node.get("description", "")
    context = node.get("context", "")

    # Combined text for searching
    full_text = f"{name} {desc} {context}".lower()

    # Direct tokens
    words = re.findall(r'[a-zA-Z0-9_]+', name)
    tokens = {
        w.lower()
        for w in words
        if len(w) > 2
        and w.lower() not in {"rule", "entity", "the", "and", "for", "with", "this", "table", "custom"}
    }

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

    if cfg and cfg.ticket_sources:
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
                # In code docstrings/comments, require repo prefix or 'issue/fixes/closes/ref' before #<num>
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
            commits.append(
                {
                    "sha": sha,
                    "subject": subject,
                    "body": body,
                    "files": files,
                }
            )
    return commits


def _fetch_git_commits(repo_path: str, branches: list[Any] | None = None, max_commits: int = 500) -> list[dict[str, Any]]:
    if not repo_path or not os.path.isdir(repo_path):
        return []
    branch_names: list[str] = []
    for b in branches or []:
        if isinstance(b, dict) and b.get("name"):
            branch_names.append(str(b["name"]))
        elif isinstance(b, str) and b.strip():
            branch_names.append(b.strip())
    if not branch_names:
        branch_names = ["HEAD"]

    all_commits: dict[str, dict[str, Any]] = {}
    for ref in branch_names:
        cmd = [
            "git",
            "log",
            ref,
            f"-n{max_commits}",
            "--format=%x1e%H%x1f%s%x1f%b%x1f",
            "--name-only",
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=repo_path,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if proc.returncode == 0 and proc.stdout:
                for c in parse_git_log_output(proc.stdout):
                    all_commits[c["sha"]] = c
        except Exception:
            continue
    return list(all_commits.values())


def link_business_to_code(
    graph_data: dict[str, Any],
    cfg: ProjectConfig | None = None,
    git_commits: list[dict[str, Any]] | None = None,
):
    nodes = graph_data.get("nodes", [])
    edges = graph_data.get("edges", [])

    existing_node_ids = {n["id"]: n for n in nodes}
    existing_edge_keys = {(e["source"], e["target"], e.get("relationship", e.get("type"))) for e in edges}

    business_nodes = []
    code_classes = []
    code_methods = []
    code_nodes = []

    # Index known tickets by key and (source, key)
    known_tickets_by_key: dict[str, list[str]] = {}
    known_tickets_by_source_key: dict[tuple[str, str], str] = {}

    for n in nodes:
        ntype = n.get("type", n.get("label", ""))
        if ntype in ["BusinessRule", "Entity", "Concept", "Feature", "Ticket"]:
            business_nodes.append(n)
        if ntype == "Ticket":
            tkey = n.get("ticket_key") or str(n["id"]).split(":", 2)[-1]
            tsrc = n.get("source") or "main"
            known_tickets_by_key.setdefault(tkey, []).append(n["id"])
            known_tickets_by_source_key[(tsrc, tkey)] = n["id"]
        elif ntype == "CodeClass":
            code_classes.append(n)
            code_nodes.append(n)
        elif ntype in ["CodeMethod", "CodeFunction"]:
            code_methods.append(n)
            code_nodes.append(n)
        elif ntype == "CodeFile":
            code_nodes.append(n)

    # Also consult TicketStore if cfg is provided so tickets in store are known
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

    print(
        f"[*] Found {len(business_nodes)} business/ticket nodes, "
        f"{len(code_classes)} code classes, {len(code_methods)} code methods."
    )

    new_edges = []

    def add_edge(source, target, rel):
        key = (source, target, rel)
        if key not in existing_edge_keys:
            new_edges.append({
                "source": source,
                "target": target,
                "relationship": rel
            })
            existing_edge_keys.add(key)

    # Index code symbols by their token sets
    class_tokens = [(c, split_identifier(c.get("name", ""))) for c in code_classes]
    method_tokens = [(m, split_identifier(m.get("name", ""))) for m in code_methods]

    linked_rules = set()

    for b_node in business_nodes:
        b_id = b_node["id"]
        full_text, b_tokens = extract_business_phrases(b_node)

        # 1. Match against Code Classes (modeled_by)
        for c_node, c_toks in class_tokens:
            if not c_toks:
                continue

            c_name_lower = c_node.get("name", "").lower()

            # Exact class name in business text or high token intersection
            if c_name_lower in full_text and len(c_name_lower) > 4:
                add_edge(b_id, c_node["id"], "modeled_by")
                linked_rules.add(b_id)
            elif len(b_tokens) > 1 and len(c_toks) > 1:
                intersection = b_tokens.intersection(c_toks)
                if len(intersection) >= 2 or (len(intersection) == len(c_toks) and len(c_toks) >= 2):
                    add_edge(b_id, c_node["id"], "modeled_by")
                    linked_rules.add(b_id)

        # 2. Match against Code Methods (implemented_by)
        for m_node, m_toks in method_tokens:
            if not m_toks:
                continue

            m_name_lower = m_node.get("name", "").lower()

            # Direct mention of method name in description or heavy token match
            if len(m_toks) >= 2:
                intersection = b_tokens.intersection(m_toks)
                if len(intersection) >= 2:
                    add_edge(b_id, m_node["id"], "implemented_by")
                    linked_rules.add(b_id)
                elif m_name_lower in full_text and len(m_name_lower) > 5:
                    add_edge(b_id, m_node["id"], "implemented_by")
                    linked_rules.add(b_id)

    # 3. Explicit Ticket Key Detection in Code Nodes & Git Commits
    source_patterns = _build_source_patterns(cfg)

    def _resolve_ticket_targets(src_name: str | None, matched_key: str) -> list[str]:
        if src_name and (src_name, matched_key) in known_tickets_by_source_key:
            return [known_tickets_by_source_key[(src_name, matched_key)]]
        return known_tickets_by_key.get(matched_key, [])

    for c_node in code_nodes:
        code_text = " ".join(
            str(c_node.get(field) or "")
            for field in ("name", "description", "docstring", "comments", "code")
        )
        if not code_text.strip():
            continue
        for src_name, code_re, _ in source_patterns:
            for match in code_re.finditer(code_text):
                matched_key = match.group(1)
                for ticket_id in _resolve_ticket_targets(src_name, matched_key):
                    add_edge(c_node["id"], ticket_id, "implements")

    # Optional Git commit log scanning
    commits_to_scan = git_commits
    if commits_to_scan is None and cfg and getattr(cfg, "tickets_scan_git_log", False) and cfg.source_code_repo:
        commits_to_scan = _fetch_git_commits(
            cfg.source_code_repo,
            getattr(cfg, "source_code_branches", None),
        )

    if commits_to_scan:
        # Index code nodes by basename / normalized relative filepath
        code_nodes_by_file: dict[str, list[str]] = {}
        for cn in code_nodes:
            fp = cn.get("filepath") or cn.get("source_file") or ""
            if fp:
                norm_fp = str(fp).replace("\\", "/").lower()
                code_nodes_by_file.setdefault(norm_fp, []).append(cn["id"])
                base_fp = os.path.basename(norm_fp)
                code_nodes_by_file.setdefault(base_fp, []).append(cn["id"])

        for commit in commits_to_scan:
            sha = str(commit.get("sha") or "").strip()
            if not sha:
                continue
            short_sha = sha[:8]
            subject = str(commit.get("subject") or "").strip()
            body = str(commit.get("body") or "").strip()
            msg = f"{subject}\n{body}".strip()

            matched_ticket_ids: list[str] = []
            for src_name, _, commit_re in source_patterns:
                for match in commit_re.finditer(msg):
                    mkey = match.group(1)
                    for tid in _resolve_ticket_targets(src_name, mkey):
                        if tid not in matched_ticket_ids:
                            matched_ticket_ids.append(tid)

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
                add_edge(commit_node_id, tid, "implements")

            # Link touched code nodes to those tickets
            for touched in commit.get("files") or []:
                norm_t = str(touched).replace("\\", "/").lower()
                base_t = os.path.basename(norm_t)
                linked_cids = code_nodes_by_file.get(norm_t) or code_nodes_by_file.get(base_t) or []
                for cid in linked_cids:
                    for tid in matched_ticket_ids:
                        add_edge(cid, tid, "implements")

    print(
        f"[+] Created {len(new_edges)} cross-domain links connecting "
        f"{len(linked_rules)} business/ticket nodes to code!"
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
