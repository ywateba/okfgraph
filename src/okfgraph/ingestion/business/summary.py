import os
import json
import argparse
from okfgraph.core.config import load_config
from okfgraph.tickets.search import find_related_tickets
from okfgraph.tickets.store import TicketStore, open_store


def find_related_tasks(keywords, store_or_dir, max_tasks=4):
    if isinstance(store_or_dir, str):
        if not store_or_dir or not os.path.exists(store_or_dir):
            return []
        store = TicketStore.from_legacy_jira_dir(store_or_dir)
    else:
        store = store_or_dir
    return find_related_tickets(store, keywords, max_results=max_tasks)


def build_section(data, store_or_dir):
    title = data.get("document_title", "Unknown Document")
    lines = [f"## {title}"]
    if "summary" in data:
        lines.append(f"**Summary:** {data['summary']}\n")

    if data.get("business_rules"):
        lines.append("### Business Rules")
        for r in data["business_rules"]:
            cat = r.get("category", "General")
            desc = r.get("rule_description", "")
            ctx = r.get("context", "")
            lines.append(f"- **[{cat}]** {desc} (Context: {ctx})")
        lines.append("")

    if data.get("key_entities"):
        lines.append("### Key Entities")
        for e in data["key_entities"]:
            lines.append(f"- **{e.get('name','')}**: {e.get('description','')}")
        lines.append("")

    related_keys = data.get("related_ticket_keywords") or data.get("related_jira_keywords") or []
    if related_keys:
        related = find_related_tasks(related_keys, store_or_dir)
        if related:
            lines.append("### Related Tickets")
            for t in related:
                url = t.get("url") or ""
                st = t.get("status", "")
                sm = (t.get("summary") or "")[:80]
                if url:
                    lines.append(f"- **[{t['key']}]({url})** ({st}): {sm}")
                else:
                    lines.append(f"- **{t['key']}** ({st}): {sm}")
            lines.append("")

    lines.append("---")
    lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Update summary.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)

    OUTPUT_DIR = cfg.structured_json_dir
    store = open_store(cfg)
    SUMMARY_MD = os.path.join(OUTPUT_DIR, "business_logic_summary.md")

    if not os.path.exists(SUMMARY_MD):
        existing = f"# {cfg.project_name} Business Logic Summary\n\n"
    else:
        with open(SUMMARY_MD, encoding="utf-8") as f:
            existing = f.read()

    new_sections = []

    for doc in os.listdir(OUTPUT_DIR):
        if not doc.endswith(".json"):
            continue
        path = os.path.join(OUTPUT_DIR, doc)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)

        title = data.get("document_title", doc)
        if title in existing:
            continue

        section = build_section(data, store)
        new_sections.append(section)
        print("Added section: " + data.get("document_title", doc))

    updated = existing.rstrip() + "\n\n" + "\n".join(new_sections)
    with open(SUMMARY_MD, "w", encoding="utf-8") as f:
        f.write(updated)

    print("\nSummary updated. Total chars: " + str(len(updated)))


if __name__ == "__main__":
    main()
