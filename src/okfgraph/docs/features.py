"""
generate_feature_docs.py
Groups tickets by their Parent Epic (Feature) or Component and generates
structured Markdown documentation (Objectives, Tech Details, Usage, UI).

This script combines RAG and Context Stuffing:
1. Retrieval/Grouping: It finds all child tasks belonging to a specific Epic or Component.
2. Context Stuffing: It formats the canonical tickets into structured Markdown.

Requires: pip install google-genai
"""

import json
import os
import sys
import argparse
import llm_factory
from langchain_core.messages import SystemMessage, HumanMessage
from okfgraph.core.config import load_config
from okfgraph.tickets.model import Ticket
from okfgraph.tickets.store import TicketStore, open_store


def load_tasks(store_or_dir) -> dict[str, Ticket]:
    """Load canonical tickets from a TicketStore or legacy directory path."""
    print("[*] Loading all tickets from store...")
    if isinstance(store_or_dir, TicketStore):
        return store_or_dir.load_all()
    if isinstance(store_or_dir, str):
        if not os.path.exists(store_or_dir):
            print(f"[!] Tasks directory not found: {store_or_dir}")
            return {}
        store = TicketStore.from_legacy_jira_dir(store_or_dir)
        return store.load_all()
    return {}


def group_by_epic(tasks: dict[str, Ticket]) -> dict[str, list[Ticket]]:
    print("[*] Grouping tickets by Parent Epic, Component, or Standalone Batches...")
    groups: dict[str, list[Ticket]] = {}
    standalone_tasks: list[Ticket] = []

    for key, t in tasks.items():
        if t.parent_key:
            group_key = f"Epic_{t.parent_key}"
            if group_key not in groups:
                groups[group_key] = []
            groups[group_key].append(t)
        elif t.components:
            comp_name = (t.components[0] or "Unknown_Component").replace(" ", "_")
            group_key = f"Component_{comp_name}"
            if group_key not in groups:
                groups[group_key] = []
            groups[group_key].append(t)
        else:
            standalone_tasks.append(t)

    # Chunk standalone tasks into batches of 50 to avoid overloading the AI with unrelated noise
    batch_size = 50
    for i in range(0, len(standalone_tasks), batch_size):
        batch = standalone_tasks[i : i + batch_size]
        groups[f"Standalone_Batch_{i // batch_size + 1}"] = batch

    return groups


def extract_essential_info(task: Ticket) -> dict:
    """Return a compact dictionary representation of a canonical Ticket."""
    return task.to_prompt_dict()


def generate_doc_for_epic(epic_key: str, epic_task: Ticket | None, child_tasks: list[Ticket]) -> str:
    payload = {
        "Epic": extract_essential_info(epic_task)
        if epic_task
        else {"key": epic_key, "note": "Epic details missing from downloaded data"},
        "Child_Tasks": [extract_essential_info(ct) for ct in child_tasks],
    }

    print(f"    -> Generating procedural Markdown for Epic {epic_key}...")

    md = []
    epic_info = payload["Epic"]
    epic_title = epic_info.get("summary") or epic_key

    md.append(f"# Feature: {epic_title}\n")

    md.append("## Overview\n")
    epic_desc = epic_info.get("description")
    if epic_desc:
        if isinstance(epic_desc, dict):
            md.append(json.dumps(epic_desc) + "\n")
        else:
            md.append(str(epic_desc) + "\n")
    else:
        md.append(f"Documentation for feature {epic_key}.\n")

    md.append("## Key Concepts\n")
    md.append("- Refer to individual tasks for detailed constraints and business logic.\n")

    md.append("## Task Breakdown\n")
    md.append("| Task Key | Summary | Status |")
    md.append("|---|---|---|")
    for ct in payload["Child_Tasks"]:
        key = ct.get("key", "")
        summary = ct.get("summary", "")
        status = ct.get("status", "")
        # Escape pipes to avoid breaking markdown tables
        summary = summary.replace("|", "\\|").replace("\n", " ") if summary else ""
        md.append(f"| {key} | {summary} | {status} |")
    md.append("\n")

    md.append("## Technical Details / Rules\n")
    for ct in payload["Child_Tasks"]:
        desc = ct.get("description")
        if desc:
            md.append(f"### {ct.get('key')}\n")
            if isinstance(desc, dict):
                md.append(json.dumps(desc) + "\n")
            else:
                md.append(str(desc) + "\n")

    return "\n".join(md)


def main():
    parser = argparse.ArgumentParser(description="Generate feature docs.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)

    store = open_store(cfg)
    output_dir = cfg.markdown_features_dir

    os.makedirs(output_dir, exist_ok=True)

    tasks = load_tasks(store)
    if not tasks:
        return

    groups = group_by_epic(tasks)

    target_groups = None
    if len(sys.argv) > 2 and not sys.argv[2].startswith("--"):
        target_groups = set(sys.argv[2:])
        print(f"[*] Limiting generation to {len(target_groups)} specific features.")
    else:
        print(f"[*] Found {len(groups)} unique Feature Groups (Epics, Components, and Standalone Batches).")

    for group_key, children in groups.items():
        if target_groups and group_key not in target_groups:
            continue

        out_file = os.path.join(output_dir, f"{group_key}.md")
        if os.path.exists(out_file) and (not target_groups):
            print(f"[*] Skipping {group_key} (already generated).")
            continue

        print(f"[*] Generating documentation for {group_key}...")

        # If it's an Epic, try to find the Epic's own task file for extra context
        epic_task = None
        if group_key.startswith("Epic_"):
            real_key = group_key.replace("Epic_", "")
            epic_task = tasks.get(real_key)

        md_content = generate_doc_for_epic(group_key, epic_task, children)
        if md_content:
            with open(out_file, "w", encoding="utf-8") as f:
                f.write(md_content)
            print(f"    -> Saved {out_file}")


if __name__ == "__main__":
    main()
