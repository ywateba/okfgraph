"""
Deprecated legacy wrapper for Jira task synchronization.
Delegates to `okfgraph.tickets.sync`.
"""

import argparse
import sys

from okfgraph.core.config import load_config
from okfgraph.tickets.sync import sync_project_tickets


def main(argv: list[str] | None = None) -> int:
    print(
        "[DEPRECATED] `okfgraph.ingestion.jira.sync` is deprecated; use `okfgraph.tickets.sync` instead.",
        file=sys.stderr,
    )
    parser = argparse.ArgumentParser(description="Update Jira data for a project (deprecated wrapper).")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--full", action="store_true", help="Perform full sync")
    args = parser.parse_args(argv)

    cfg = load_config(args.project)
    return sync_project_tickets(cfg, full=args.full)


if __name__ == "__main__":
    sys.exit(main())
