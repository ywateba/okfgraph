"""
generate_concept_docs.py
Generates and maintains topic documentation organized by sidepanel groups.

Each sidepanel group defined in project.yaml becomes a folder under the concepts
directory, and each topic within a group becomes a markdown file with OKF
YAML frontmatter. Existing files in the concepts root that don't belong to any
group are preserved as "Other Concepts."
"""

import os
import sys
import re
import yaml
import argparse
from config import load_config

def sanitize_id(text):
    return re.sub(r'[^a-zA-Z0-9_]', '_', text.strip().replace(" ", "_")).lower()

def title_case(text):
    return text.replace("_", " ").title()

def parse_frontmatter(content):
    """Parses existing YAML frontmatter if present."""
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            try:
                meta = yaml.safe_load(parts[1])
                body = parts[2].lstrip("\r\n")
                return meta or {}, body
            except Exception:
                pass
    return {}, content

def build_okf_frontmatter(topic_id, name, group_key, group_title, related_topics=None, category=None, extra_meta=None):
    """Builds YAML frontmatter with group and related-topics metadata."""
    meta = {
        "id": f"topic:{topic_id}",
        "type": "Topic",
        "name": name,
        "group": group_key,
        "group_title": group_title,
        "category": category or group_title,
        "status": "Active",
    }
    if related_topics:
        meta["related_topics"] = related_topics
    if extra_meta:
        meta.update(extra_meta)

    yaml_text = yaml.dump(meta, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{yaml_text}\n---\n\n"


def build_scaffold_body(topic_name, group_title, related_topics, project_name):
    """Creates a clean scaffold markdown body for a new topic document."""
    related_section = ""
    if related_topics:
        related_links = "\n".join(f"- [{t}]({sanitize_id(t)}.md)" for t in related_topics)
        related_section = f"""
## Related Topics

{related_links}
"""

    return f"""# {topic_name}

## Definition

{topic_name} is a key topic in the **{group_title}** area of {project_name}.

## Overview

_Describe the purpose, scope, and context of this topic._

## Operational Details

- Key parameters and constraints
- Business rules and logic
- Dependencies and interactions

## Configuration & Settings

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| _parameter_ | _type_ | _default_ | _description_ |
{related_section}
"""


def generate_topic_docs(cfg):
    """
    Generates topic documentation organized by sidepanel groups.
    
    For each group in cfg.sidepanel_groups:
      1. Creates a folder: <concepts_dir>/<group_key>/
      2. For each topic, creates or updates <sanitized_topic>.md

    Returns (total_generated, total_updated) counts.
    """
    docs_dir = getattr(cfg, "markdown_docs_dir", None) or os.path.join(cfg.project_folder, "artifacts", "markdown_docs")
    os.makedirs(docs_dir, exist_ok=True)
    
    concepts_dir = getattr(cfg, "markdown_concepts_dir", None) or os.path.join(cfg.project_folder, "artifacts", "markdown_concepts")
    if not os.path.exists(concepts_dir):
        # We don't necessarily create it if we're only reading it, but for safety:
        os.makedirs(concepts_dir, exist_ok=True)

    sidepanel_groups = getattr(cfg, "sidepanel_groups", [])
    if not sidepanel_groups:
        print("[*] No sidepanel groups configured in project.yaml under documentation.sidepanel.")
        return 0, 0

    total_generated = 0
    total_updated = 0
    all_group_topics = set()  # Track all topics managed by groups

    for group in sidepanel_groups:
        group_key = group["key"]
        group_title = group["title"]
        group_desc = group.get("description", "")
        topics = group.get("topics") or []

        if not topics:
            print(f"[*] Group '{group_title}' (priority {group['priority']}) has no topics, skipping folder creation.")
            continue

        # Create group folder
        group_dir = os.path.join(docs_dir, group_key)
        os.makedirs(group_dir, exist_ok=True)
        print(f"\n[*] Processing group: {group_title} ({len(topics)} topics) -> {group_key}/")

        for topic_name in topics:
            norm_id = sanitize_id(topic_name)
            all_group_topics.add(norm_id)
            filename = f"{norm_id}.md"
            target_path = os.path.join(group_dir, filename)

            # Compute related topics (siblings in the same group, excluding self)
            related_topics = [t for t in topics if sanitize_id(t) != norm_id]

            if os.path.exists(target_path):
                # Update frontmatter of existing document, preserve body
                with open(target_path, "r", encoding="utf-8") as f:
                    content = f.read()

                meta, body = parse_frontmatter(content)
                frontmatter = build_okf_frontmatter(
                    topic_id=norm_id,
                    name=topic_name,
                    group_key=group_key,
                    group_title=group_title,
                    related_topics=related_topics,
                    category=meta.get("category", group_title),
                    extra_meta={k: v for k, v in meta.items() if k not in {
                        "id", "type", "name", "group", "group_title", "category", "status", "related_topics"
                    }}
                )
                with open(target_path, "w", encoding="utf-8") as f:
                    f.write(frontmatter + body)

                print(f"  [~] Updated frontmatter: {group_key}/{filename}")
                total_updated += 1
            else:
                # Generate new topic scaffold
                body = build_scaffold_body(topic_name, group_title, related_topics, cfg.project_name)
                frontmatter = build_okf_frontmatter(
                    topic_id=norm_id,
                    name=topic_name,
                    group_key=group_key,
                    group_title=group_title,
                    related_topics=related_topics,
                    category=group_title,
                )
                with open(target_path, "w", encoding="utf-8") as f:
                    f.write(frontmatter + body)

                print(f"  [+] Generated new topic: {group_key}/{filename}")
                total_generated += 1

    # Report on existing files not in any group (Other Concepts)
    other_concepts = []
    for f in os.listdir(concepts_dir):
        if f.endswith(".md") and os.path.isfile(os.path.join(concepts_dir, f)):
            norm = sanitize_id(os.path.splitext(f)[0])
            if norm not in all_group_topics:
                other_concepts.append(f)

    if other_concepts:
        print(f"\n[*] Found {len(other_concepts)} existing concept files not in any sidepanel group (Other Concepts):")
        for f in sorted(other_concepts):
            print(f"  [i] {f}")

    return total_generated, total_updated


# Keep backward compatibility alias
def generate_concept_docs(cfg):
    """Backward compatible wrapper — calls generate_topic_docs."""
    gen, upd = generate_topic_docs(cfg)
    return gen + upd


def main():
    parser = argparse.ArgumentParser(description="Generate Topic Documentation by Sidepanel Groups.")
    parser.add_argument("--project", "-p", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)
    generated, updated = generate_topic_docs(cfg)
    print(f"\n[*] Total topic documents: {generated} generated, {updated} updated.")

if __name__ == "__main__":
    main()
