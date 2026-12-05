"""
Business Data Structuration Script
====================================
Reads extracted text from extracted_text/, structures it using the configured mode,
and integrates with existing ticket data via TicketStore.

Usage: python scripts/structure_business_data.py
"""

import os
import json
import re
import sys
import argparse

import llm_factory
from langchain_core.messages import SystemMessage, HumanMessage
from okfgraph.core.config import load_config
from okfgraph.ingestion.business.extractor import load_document_metadata
from okfgraph.ingestion.business.deterministic_structurer import (
    DeterministicStructurer,
    merge_structured_results,
)
from okfgraph.tickets.search import find_related_tickets
from okfgraph.tickets.store import TicketStore, open_store

ALREADY_DONE = set()


# -- Helpers ---------------------------------------------------------------------

STRUCT_PROMPT = """
{business_context}

Analyse the following document text. Your tasks:
1. Understand the core business rules, constraints, architecture decisions, and planning logic.
2. Translate every insight into English.
3. Return ONLY a single valid JSON object (no markdown fences) with this exact schema:

{{
  "document_title": "<clear English title>",
  "summary": "<3-5 sentence English summary of the document>",
  "business_rules": [
    {{
      "category": "<Supply Chain | Architecture | Constraints | Production Planning | General>",
      "rule_description": "<full English description of the rule>",
      "context": "<when / where this rule applies>",
      "effective_date": "<YYYY-MM-DD if explicitly stated in the text, else null>"
    }}
  ],
  "key_entities": [
    {{
      "name": "<entity name>",
      "description": "<English description>"
    }}
  ],
  "processes": [
    {{
      "name": "<process name>",
      "steps": ["<step 1>", "<step 2>", "..."]
    }}
  ],
  "related_ticket_keywords": ["<keyword1>", "<keyword2>"]
}}

Document text:
{text}
"""


def _max_input_chars() -> int:
    cfg = getattr(llm_factory, "config", None) or {}
    if cfg.get("active_provider") == "ollama":
        num_ctx = (cfg.get("providers", {}).get("ollama", {}) or {}).get("num_ctx", 8192)
        # Reserve ~2,000 tokens for prompt template + JSON response; ~3 chars/token for Italian/mixed text
        return max(4000, min(30000, (int(num_ctx) - 2000) * 3))
    return 30000


def _parse_json_response(raw: str) -> dict:
    cleaned = raw.strip()
    cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned)
    cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def structure_document(filename: str, text: str, business_context: str) -> dict | None:
    max_chars = _max_input_chars()
    prompt = STRUCT_PROMPT.format(business_context=business_context, text=text[:max_chars])
    try:
        try:
            llm = llm_factory.get_chat_model(temperature=0.0, json_mode=True)
        except TypeError:
            llm = llm_factory.get_chat_model(temperature=0.0)
        messages = [HumanMessage(content=prompt)]
        resp = llm.invoke(messages)
        return _parse_json_response(resp.content)
    except Exception as exc:
        print(f"  [FAIL] LLM error for {filename}: {exc}")
        return None


def find_related_tasks(keywords: list[str], store_or_dir, max_tasks: int = 5) -> list[dict]:
    """Scan ticket summaries/descriptions for keyword matches and return top hits."""
    if isinstance(store_or_dir, str):
        if not store_or_dir or not os.path.exists(store_or_dir):
            return []
        store = TicketStore.from_legacy_jira_dir(store_or_dir)
    else:
        store = store_or_dir
    return find_related_tickets(store, keywords, max_results=max_tasks)


def build_summary_section(data: dict, related_tasks: list[dict]) -> str:
    """Convert a structured doc dict into a Markdown section."""
    lines = []
    lines.append(f"## {data.get('document_title', 'Untitled')}\n")
    lines.append(f"**Summary**: {data.get('summary', '')}\n")

    rules = data.get("business_rules", [])
    if rules:
        lines.append("### Key Business Rules")
        for r in rules:
            lines.append(
                f"- **[{r.get('category')}]** {r.get('rule_description')} "
                f"_(Context: {r.get('context')})_"
            )
        lines.append("")

    entities = data.get("key_entities", [])
    if entities:
        lines.append("### Key Entities")
        for e in entities:
            lines.append(f"- **{e.get('name')}**: {e.get('description')}")
        lines.append("")

    processes = data.get("processes", [])
    if processes:
        lines.append("### Processes")
        for p in processes:
            lines.append(f"#### {p.get('name')}")
            for i, step in enumerate(p.get("steps", []), 1):
                lines.append(f"{i}. {step}")
            lines.append("")

    if related_tasks:
        lines.append("### Related Tickets")
        for t in related_tasks:
            status_badge = f"[{t['status']}]" if t.get("status") else ""
            if t.get("url"):
                lines.append(f"- [{t['key']}]({t['url']}) {status_badge} — {t['summary']}")
            else:
                lines.append(f"- {t['key']} {status_badge} — {t['summary']}")
        lines.append("")

    lines.append("---\n")
    return "\n".join(lines)


# ── Main loop ─────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Structure business data.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument(
        "--mode",
        choices=["llm", "deterministic", "hybrid", "none"],
        default=None,
        help="Override per-input structuring_mode from project.yaml",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-structure documents even if output JSON already exists",
    )
    args = parser.parse_args()

    cfg = load_config(args.project)
    mode = args.mode or getattr(cfg, "structuring_mode", "llm")

    TEXT_DIR = cfg.extracted_text_dir
    OUTPUT_DIR = cfg.structured_json_dir
    store = open_store(cfg)
    SUMMARY_MD = os.path.join(OUTPUT_DIR, "business_logic_summary.md")

    if not TEXT_DIR or not os.path.exists(TEXT_DIR):
        print(f"[!] Extracted text dir not found: {TEXT_DIR}")
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    print(f"\n[*] Structuring Documents (default mode: {mode})...")

    det_structurer = None

    def _get_det_structurer() -> DeterministicStructurer:
        nonlocal det_structurer
        if det_structurer is None:
            use_emb = getattr(cfg, "use_embeddings_for_structuring", True)
            doc_paths = list(getattr(cfg, "documentation_list", []) or [])
            for di in getattr(cfg, "document_inputs", []) or []:
                if di.enabled and di.path not in doc_paths:
                    doc_paths.append(di.path)
            det_structurer = DeterministicStructurer(
                documentation_list=doc_paths,
                kg_path=cfg.knowledge_graph_json,
                use_embeddings=use_emb,
            )
            emb_status = "enabled" if det_structurer.embeddings is not None else "disabled/fallback"
            print(f"[*] Deterministic structurer ready (embeddings: {emb_status}, code symbols: {len(det_structurer.known_code_symbols)})")
        return det_structurer

    # Load existing summary
    if os.path.exists(SUMMARY_MD):
        with open(SUMMARY_MD, encoding="utf-8") as f:
            existing_md = f.read()
    else:
        existing_md = f"# {cfg.project_name} Business Logic Summary\n\nThis document aggregates the business rules, entities, and processes extracted from the unstructured data.\n\n"

    new_sections = []

    for fname in sorted(os.listdir(TEXT_DIR)):
        if not fname.endswith(".txt"):
            continue
        stem = os.path.splitext(fname)[0]
        if stem in ALREADY_DONE:
            print(f"  [SKIP] Already done: {fname}")
            continue

        # Load per-document sidecar metadata (carries per-input structuring_mode & description)
        doc_meta = load_document_metadata(TEXT_DIR, stem)
        doc_mode = args.mode or (doc_meta.get("structuring_mode") if doc_meta else None) or mode
        doc_context = (doc_meta.get("input_description") if doc_meta else None) or cfg.business_context

        if doc_mode == "none":
            print(f"  [SKIP] Structuring disabled (mode=none): {fname}")
            continue

        json_out = os.path.join(OUTPUT_DIR, stem + ".json")
        if os.path.exists(json_out) and not args.force:
            print(f"  [SKIP] JSON exists: {fname}")
            with open(json_out, encoding="utf-8") as f:
                data = json.load(f)
            kws = data.get("related_ticket_keywords") or data.get("related_jira_keywords") or [stem.replace("_", " ")]
            related = find_related_tickets(store, kws, max_results=5)
            new_sections.append(build_summary_section(data, related))
            continue

        print(f"  [RUN] Processing ({doc_mode}): {fname}")
        with open(os.path.join(TEXT_DIR, fname), encoding="utf-8") as f:
            text = f.read()

        if doc_mode == "deterministic":
            data = _get_det_structurer().structure(fname, text)
        elif doc_mode == "hybrid":
            det_data = _get_det_structurer().structure(fname, text)
            llm_data = structure_document(fname, text, doc_context)
            data = merge_structured_results(det_data, llm_data)
        else:
            data = structure_document(fname, text, doc_context)
            if data is not None:
                data.setdefault("_extraction_mode", "llm")

        if not data:
            print(f"  [FAIL] Could not structure {fname}, skipping.")
            continue

        # Attach temporal/provenance metadata from extractor sidecar (<stem>.meta.json)
        if doc_meta:
            data.setdefault("document_metadata", doc_meta)
            if doc_meta.get("input_name"):
                data.setdefault("input_source", doc_meta["input_name"])
            for field in ("document_date", "created_at", "modified_at", "date_source", "author", "revision"):
                if doc_meta.get(field) and not data.get(field):
                    data[field] = doc_meta[field]

        # Save JSON
        with open(json_out, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print(f"  [OK] Saved: {json_out} (rules={len(data.get('business_rules', []))}, entities={len(data.get('key_entities', []))})")

        kws = data.get("related_ticket_keywords") or data.get("related_jira_keywords") or [stem]
        related = find_related_tickets(store, kws, max_results=5)
        new_sections.append(build_summary_section(data, related))

    # Append new sections to summary
    if new_sections:
        updated_md = existing_md + "\n".join(new_sections)
        with open(SUMMARY_MD, "w", encoding="utf-8") as f:
            f.write(updated_md)
        print(f"\n[DONE] Summary updated: {SUMMARY_MD}")
    else:
        print("\n[INFO] No new documents to add to summary.")


if __name__ == "__main__":
    main()
