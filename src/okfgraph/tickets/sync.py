"""
Generic ticket synchronization runner for OKFGraph.

Usage:
    python -m okfgraph.tickets.sync --project project.yaml [--source NAME] [--full] [--follow-links]
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from typing import Any

import yaml

from okfgraph.core.config import ProjectConfig, TicketSourceConfig, load_config
from okfgraph.tickets.base import ConnectorError, TicketConnector
from okfgraph.tickets.model import Ticket, format_datetime, parse_datetime
from okfgraph.tickets.registry import get_connector
from okfgraph.tickets.store import TicketStore


def _is_allowed_external_key(key: str, allowed_projects: list[str]) -> bool:
    """Return True if `key` is permitted by `allowed_projects` (empty list allows all)."""
    if not allowed_projects:
        return True
    norm_allowed = {p.strip().lower() for p in allowed_projects if p and p.strip()}
    if not norm_allowed:
        return True
    k = key.strip().lower()
    if k in norm_allowed:
        return True
    if "#" in k:
        prefix = k.rsplit("#", 1)[0]
        if prefix in norm_allowed:
            return True
        if "/" in prefix and prefix.split("/", 1)[1] in norm_allowed:
            return True
    if "-" in k:
        prefix = k.split("-", 1)[0]
        if prefix in norm_allowed:
            return True
    return False


def _collect_linked_keys(ticket: Ticket) -> list[str]:
    """Collect deduplicated parent and linked ticket keys referenced by `ticket`."""
    refs: list[str] = []
    seen: set[str] = set()
    if ticket.parent_key and ticket.parent_key.strip():
        pk = ticket.parent_key.strip()
        seen.add(pk.lower())
        refs.append(pk)
    for lnk in ticket.links or []:
        tk = (lnk.target_key or "").strip()
        if tk and tk.lower() not in seen:
            seen.add(tk.lower())
            refs.append(tk)
    return refs


def _follow_linked_tickets(
    connector: TicketConnector,
    store: TicketStore,
    seed_tickets: list[Ticket],
    *,
    max_depth: int = 1,
    allowed_external_projects: list[str] | None = None,
) -> list[str]:
    """
    Follow parent/issue links from `seed_tickets` up to `max_depth` hops,
    fetching any missing tickets via `connector.fetch_ticket` and saving them to `store`.
    Returns the list of newly fetched ticket keys.
    """
    existing_keys = {k.lower() for k in store.load_all().keys()}
    allowed = list(allowed_external_projects or [])
    fetched_keys: list[str] = []
    frontier: list[Ticket] = list(seed_tickets)
    depth = max(1, int(max_depth or 1))

    for hop in range(1, depth + 1):
        next_frontier: list[Ticket] = []
        candidate_keys: list[str] = []
        seen_candidates: set[str] = set()

        for t in frontier:
            for ref in _collect_linked_keys(t):
                rlow = ref.lower()
                if rlow in existing_keys or rlow in seen_candidates:
                    continue
                if not _is_allowed_external_key(ref, allowed):
                    continue
                seen_candidates.add(rlow)
                candidate_keys.append(ref)

        if not candidate_keys:
            break

        print(f"    [follow-links hop {hop}/{depth}] Fetching {len(candidate_keys)} linked ticket(s)...")
        for ref_key in candidate_keys:
            existing_keys.add(ref_key.lower())
            try:
                ext_ticket = connector.fetch_ticket(ref_key)
            except Exception as exc:
                print(f"      [!] Could not fetch linked ticket {ref_key}: {exc}")
                continue
            if ext_ticket is None:
                print(f"      [-] Linked ticket {ref_key} not found.")
                continue
            store.save(ext_ticket)
            existing_keys.add(ext_ticket.key.lower())
            fetched_keys.append(ext_ticket.key)
            next_frontier.append(ext_ticket)
            print(f"      [+] {ext_ticket.key:14s} ... saved (linked)")

        frontier = next_frontier

    return fetched_keys


def sync_source(
    src_cfg: TicketSourceConfig,
    store: TicketStore,
    *,
    full: bool = False,
    follow_links: bool | None = None,
) -> tuple[int, int]:
    """
    Sync a single TicketSourceConfig into `store`.
    Returns `(saved_tickets_count, saved_components_count)`.
    Raises `ConnectorError` (or any unexpected exception) on failure.
    """
    connector = get_connector(src_cfg, project_folder=src_cfg.project_folder)
    state = {} if full else store.get_state(src_cfg.name)
    since_dt = None if full else parse_datetime(state.get("last_updated"))

    print(
        f"[*] Syncing ticket source '{src_cfg.name}' (type: {src_cfg.type})"
        + (f" since {since_dt.isoformat()}" if since_dt else " (full sync)")
    )

    # 1. Fetch & save components if supported
    comps = connector.list_components()
    if comps:
        store.save_components(src_cfg.name, comps)
        print(f"    Saved {len(comps)} components for source '{src_cfg.name}'.")

    # 2. Stream main-project tickets into store and track max updated timestamp
    max_updated: datetime | None = since_dt
    saved_count = 0
    synced_tickets: list[Ticket] = []

    for idx, ticket in enumerate(connector.iter_tickets(since=since_dt), 1):
        store.save(ticket)
        saved_count += 1
        synced_tickets.append(ticket)
        n_comments = len(ticket.comments)
        print(f"  [{idx:>4}] {ticket.key:14s} ... saved ({n_comments} comments)", flush=True)
        if ticket.updated is not None:
            if max_updated is None or ticket.updated > max_updated:
                max_updated = ticket.updated

    # Persist incremental cursor based ONLY on main-project tickets
    now_iso = format_datetime(datetime.now(timezone.utc))
    new_state = {
        "last_updated": format_datetime(max_updated) or state.get("last_updated"),
        "last_sync": now_iso,
        "tickets_synced": saved_count,
    }
    store.set_state(src_cfg.name, new_state)

    # 3. Fetch pinned cross-project extra_tickets (if configured)
    extra_tickets_saved: list[Ticket] = []
    if src_cfg.extra_tickets:
        print(f"    [*] Syncing {len(src_cfg.extra_tickets)} pinned extra ticket(s)...")
        for key in src_cfg.extra_tickets:
            try:
                ext = connector.fetch_ticket(key)
            except Exception as exc:
                print(f"      [!] Failed fetching pinned ticket {key}: {exc}")
                continue
            if ext is None:
                print(f"      [-] Pinned ticket {key} not found.")
                continue
            store.save(ext)
            saved_count += 1
            extra_tickets_saved.append(ext)
            print(f"      [+] {ext.key:14s} ... saved (pinned)")

    # 4. Optionally follow linked cross-project tickets
    effective_follow = src_cfg.follow_links if follow_links is None else bool(follow_links)
    if effective_follow:
        seeds = synced_tickets + extra_tickets_saved
        if not seeds:
            # On an incremental sync with 0 new tickets, still allow following links from existing source tickets
            seeds = [t for t in store.load_all().values() if t.source == src_cfg.name]
        linked_keys = _follow_linked_tickets(
            connector,
            store,
            seeds,
            max_depth=src_cfg.follow_links_depth,
            allowed_external_projects=src_cfg.allowed_external_projects,
        )
        saved_count += len(linked_keys)

    print(f"[+] Source '{src_cfg.name}' sync complete ({saved_count} tickets saved).")
    return saved_count, len(comps)


def _pin_tickets_in_project_yaml(yaml_path: str, source_name: str, keys: list[str]) -> list[str]:
    """
    Append `keys` to `extra_tickets` for `source_name` in `project.yaml`.
    Returns the list of newly added keys.
    """
    if not yaml_path or not os.path.exists(yaml_path) or not keys:
        return []

    with open(yaml_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    tickets_cfg = data.get("tickets")
    if not isinstance(tickets_cfg, dict):
        tickets_cfg = (data.get("inputs") or {}).get("tickets")
    if not isinstance(tickets_cfg, dict):
        return []

    sources = tickets_cfg.get("sources")
    if not isinstance(sources, list):
        return []

    target_src: dict[str, Any] | None = None
    for src in sources:
        if isinstance(src, dict) and str(src.get("name") or "").strip() == source_name:
            target_src = src
            break
    if target_src is None and len(sources) == 1 and isinstance(sources[0], dict):
        target_src = sources[0]
    if target_src is None:
        return []

    existing = target_src.get("extra_tickets")
    if not isinstance(existing, list):
        existing = []
    existing_lower = {str(k).strip().lower() for k in existing}

    newly_pinned: list[str] = []
    for k in keys:
        clean_k = str(k).strip()
        if clean_k and clean_k.lower() not in existing_lower:
            existing.append(clean_k)
            existing_lower.add(clean_k.lower())
            newly_pinned.append(clean_k)

    if newly_pinned:
        target_src["extra_tickets"] = existing
        with open(yaml_path, "w", encoding="utf-8") as f:
            yaml.dump(data, f, sort_keys=False, indent=2, allow_unicode=True)

    return newly_pinned


def fetch_tickets_by_keys(
    cfg: ProjectConfig,
    keys: list[str],
    *,
    source_filter: str | None = None,
    pin: bool = False,
    follow_links: bool = False,
) -> dict[str, Any]:
    """
    Fetch specific (potentially cross-project) ticket keys on demand into `TicketStore`
    using the credentials and base URL of an enabled ticket source.
    Does NOT modify the source's incremental sync cursor (`last_updated`).
    """
    clean_keys = list(dict.fromkeys(str(k).strip() for k in keys if str(k).strip()))
    if not clean_keys:
        return {
            "status": "error",
            "error": "No ticket keys provided.",
            "fetched": [],
            "not_found": [],
            "linked_fetched": [],
            "pinned": [],
            "errors": [],
        }

    sources = [s for s in cfg.ticket_sources if s.enabled]
    if source_filter:
        sources = [s for s in sources if s.name == source_filter]
        if not sources:
            return {
                "status": "error",
                "error": f"No enabled ticket source named '{source_filter}' found in configuration.",
                "fetched": [],
                "not_found": [],
                "linked_fetched": [],
                "pinned": [],
                "errors": [],
            }
    if not sources:
        return {
            "status": "error",
            "error": "No enabled ticket sources configured in project.yaml.",
            "fetched": [],
            "not_found": [],
            "linked_fetched": [],
            "pinned": [],
            "errors": [],
        }

    src_cfg = sources[0]
    connector = get_connector(src_cfg, project_folder=src_cfg.project_folder)
    store = TicketStore(
        root_dir=cfg.tickets_dir,
        legacy_jira_dir=cfg.jira_tasks_dir,
        legacy_base_url=cfg.jira_url,
        legacy_components_dir=cfg.jira_components_dir,
    )

    fetched: list[str] = []
    fetched_tickets: list[Ticket] = []
    not_found: list[str] = []
    errors: list[dict[str, str]] = []

    print(f"[*] Fetching {len(clean_keys)} ticket(s) via source '{src_cfg.name}' ({src_cfg.type})...")
    for key in clean_keys:
        try:
            ticket = connector.fetch_ticket(key)
        except Exception as exc:
            print(f"  [!] {key}: {exc}", file=sys.stderr)
            errors.append({"key": key, "error": str(exc)})
            continue
        if ticket is None:
            print(f"  [-] {key}: not found")
            not_found.append(key)
            continue
        store.save(ticket)
        fetched.append(ticket.key)
        fetched_tickets.append(ticket)
        print(f"  [+] {ticket.key:14s} ... saved ({len(ticket.comments)} comments)")

    linked_fetched: list[str] = []
    if follow_links and fetched_tickets:
        linked_fetched = _follow_linked_tickets(
            connector,
            store,
            fetched_tickets,
            max_depth=src_cfg.follow_links_depth,
            allowed_external_projects=src_cfg.allowed_external_projects,
        )

    pinned: list[str] = []
    if pin and fetched:
        pinned = _pin_tickets_in_project_yaml(cfg.yaml_path, src_cfg.name, fetched)
        if pinned:
            print(f"[+] Pinned {len(pinned)} ticket(s) to extra_tickets in {cfg.yaml_path}: {', '.join(pinned)}")

    status = "ok"
    if errors and not fetched:
        status = "error"
    elif errors or not_found:
        status = "partial"

    return {
        "status": status,
        "source": src_cfg.name,
        "fetched": fetched,
        "not_found": not_found,
        "linked_fetched": linked_fetched,
        "pinned": pinned,
        "errors": errors,
    }


def sync_project_tickets(
    cfg: ProjectConfig,
    *,
    source_filter: str | None = None,
    full: bool = False,
    follow_links: bool | None = None,
) -> int:
    """
    Synchronize all enabled ticket sources in `cfg`.
    Returns 0 if all targeted sources succeeded, 1 if any failed.
    """
    store = TicketStore(
        root_dir=cfg.tickets_dir,
        legacy_jira_dir=cfg.jira_tasks_dir,
        legacy_base_url=cfg.jira_url,
        legacy_components_dir=cfg.jira_components_dir,
    )

    sources = [s for s in cfg.ticket_sources if s.enabled]
    if source_filter:
        sources = [s for s in sources if s.name == source_filter]
        if not sources:
            print(f"[!] No enabled ticket source named '{source_filter}' found in configuration.", file=sys.stderr)
            return 1

    if not sources:
        print("[*] No enabled ticket sources configured.")
        return 0

    failures: list[tuple[str, str]] = []
    for src in sources:
        try:
            sync_source(src, store, full=full, follow_links=follow_links)
        except Exception as exc:
            print(f"[!] Failed syncing source '{src.name}' ({src.type}): {exc}", file=sys.stderr)
            failures.append((src.name, str(exc)))

    if failures:
        print(f"\n[!] {len(failures)}/{len(sources)} ticket source(s) failed:", file=sys.stderr)
        for name, err in failures:
            print(f"    - {name}: {err}", file=sys.stderr)
        return 1

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synchronize tickets from configured ticket sources.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--source", default=None, help="Sync only the specified source name")
    parser.add_argument("--full", action="store_true", help="Ignore sync cursor and fetch all tickets")
    parser.add_argument(
        "--follow-links",
        action="store_true",
        default=None,
        help="Automatically fetch linked cross-project tickets missing from TicketStore",
    )
    args = parser.parse_args(argv)

    cfg = load_config(args.project)
    return sync_project_tickets(
        cfg,
        source_filter=args.source,
        full=args.full,
        follow_links=args.follow_links,
    )


if __name__ == "__main__":
    sys.exit(main())
