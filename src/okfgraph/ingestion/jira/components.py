"""
Deprecated legacy wrapper for Jira component download.
Component metadata is now fetched as part of `okfgraph.tickets.sync`.
"""

import argparse
import sys

from okfgraph.core.config import load_config
from okfgraph.tickets.registry import get_connector
from okfgraph.tickets.store import TicketStore


def main(argv: list[str] | None = None) -> int:
    print(
        "[DEPRECATED] `okfgraph.ingestion.jira.components` is deprecated; components are synced via `okfgraph.tickets.sync`.",
        file=sys.stderr,
    )
    parser = argparse.ArgumentParser(description="Download Jira components (deprecated wrapper).")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args(argv)

    cfg = load_config(args.project)
    store = TicketStore(root_dir=cfg.tickets_dir)
    for src in cfg.ticket_sources:
        if not src.enabled:
            continue
        conn = get_connector(src, project_folder=cfg.project_folder)
        comps = conn.list_components()
        if comps:
            store.save_components(src.name, comps)
            print(f"[+] Saved {len(comps)} components for source '{src.name}'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
