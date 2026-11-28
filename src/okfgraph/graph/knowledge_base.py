"""
generate_knowledge_base.py
Reads all existing Feature and Concept Markdown files and converts them into a
single structured knowledge_base.json using Gemini to extract structured fields
from free-form prose.

Cross-references (related_concepts, related_features) and the search index are
computed locally after AI extraction — no extra API calls needed for those.
"""

import json
import os
import re
import sys
import time
import argparse
from okfgraph.core.config import load_config

# ── Configuration ──────────────────────────────────────────────────────────────
FEATURES_DIR = None
CONCEPTS_DIR = None
OUTPUT_FILE = None
PROGRESS_FILE = None
CONCEPTS_JSON = None

# ── Prompts ────────────────────────────────────────────────────────────────────

FEATURE_SYSTEM_PROMPT = """You are a documentation structuring engine.
I will give you a free-form Markdown document describing a software feature.
You must parse it and return ONLY a valid JSON object (no markdown fences) matching this exact schema:

{
  "title": "Human-readable feature title",
  "subtitle": "One-sentence summary of the feature",
  "definition": "A 2-3 sentence executive summary defining what this feature is and why it exists.",
  "goals": ["Goal 1", "Goal 2", "..."],
  "sections": [
    {
      "title": "Section Title",
      "content": "Section content MUST be formatted using concise Markdown bullet points (-). Break down long paragraphs into easily readable bulleted lists. Never output dense paragraphs.",
      "subsections": [
        {
          "title": "Subsection Title",
          "content": "Subsection content MUST be formatted using concise Markdown bullet points (-). Break down long paragraphs into easily readable bulleted lists."
        }
      ]
    }
  ],
  "streams": ["Core", "Analytics", "..."],
  "user_roles": ["Operator", "Admin", "..."],
  "impacted_kpis": ["Fulfillment Target", "Latency SLA", "..."],
  "technical_components": ["OrderService", "GlobalParameters", "..."],
  "feature_type": "UI/Dashboard or Algorithm or Data Integration"
}

- Extract the REAL title from the content, not the filename.
- "goals" should be a list of concrete objectives/deliverables mentioned in the document.
- "sections" should capture the logical structure (e.g., "How to Use", "Technical Details", "UI Instructions").
- Subsections are optional — only use them if the original document has clear sub-topics within a section.
- Categorize the feature into zero or more domain `streams` based on the text. Only include a stream if highly relevant.
- Extract `user_roles`, `impacted_kpis`, `technical_components` based on mentions in the text. Return empty arrays if none apply.
- Classify `feature_type` based on the context.
- Do NOT invent information. Only extract what is present in the document.
- Use Markdown bullet points (`- `) extensively in `content` fields to ensure high readability.
- Return ONLY the JSON object. No markdown formatting for the JSON payload itself, no explanation.
"""

CONCEPT_SYSTEM_PROMPT = """You are a documentation structuring engine.
I will give you a free-form Markdown document describing a technical domain concept.
You must parse it and return ONLY a valid JSON object (no markdown fences) matching this exact schema:

{
  "definition": "A 2-3 sentence executive summary defining what this concept is.",
  "role_in_system": "How this concept fits into the overall system architecture.",
  "capabilities": ["Capability 1", "Capability 2", "..."],
  "technical_context": "Technical integrations, APIs, databases, or business rules.",
  "sections": [
    {
      "title": "Section Title",
      "content": "Section content as plain text (no markdown). Keep it rich and detailed.",
      "subsections": [
        {
          "title": "Subsection Title",
          "content": "Subsection content as plain text."
        }
      ]
    }
  ]
}

Rules:
- "capabilities" should list the key things this concept enables or controls.
- "sections" should capture logical groupings from the original document (e.g., "Key Features", "Known Workflows", "Technical Context").
- Do NOT invent information. Only extract what is present in the document.
- Return ONLY the JSON object. No markdown formatting, no explanation.
"""

def safe_filename(name):
    return re.sub(r'[^a-zA-Z0-9_.\-]', '_', name)

def call_gemini(system_prompt, content, label=""):
    """Bypassed Gemini call: Returns procedural JSON."""
    if "goals" in system_prompt: # It's a feature
        return {
          "title": label,
          "subtitle": "Auto-generated from tasks",
          "definition": (content[:300] + "...") if len(content) > 300 else content,
          "goals": [],
          "sections": [{"title": "Content", "content": (content[:1500] + "...") if len(content) > 1500 else content}],
          "streams": [],
          "user_roles": [],
          "impacted_kpis": [],
          "technical_components": [],
          "feature_type": "Procedural"
        }
    else: # It's a concept
        return {
          "definition": (content[:300] + "...") if len(content) > 300 else content,
          "role_in_system": "Procedural Concept",
          "capabilities": [],
          "technical_context": "",
          "sections": [{"title": "Content", "content": (content[:1500] + "...") if len(content) > 1500 else content}]
        }


def load_progress():
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"features": [], "concepts": []}

def save_progress(progress):
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(progress, f)

def process_features(kb, progress):
    """Process all feature Markdown files into structured JSON."""
    if not FEATURES_DIR or not os.path.exists(FEATURES_DIR):
        print(f"[!] FEATURES_DIR not found or not configured: {FEATURES_DIR}")
        return

    files = [f for f in os.listdir(FEATURES_DIR) if f.endswith(".md")]
    print(f"[*] Processing {len(files)} features...")

    for i, fname in enumerate(sorted(files)):
        fid = fname[:-3]  # strip .md
        if fid in progress["features"]:
            continue

        with open(os.path.join(FEATURES_DIR, fname), "r", encoding="utf-8") as f:
            content = f.read()

        # Determine type
        if fid.startswith("Epic_"):
            ftype = "epic"
        elif fid.startswith("Component_"):
            ftype = "component"
        else:
            ftype = "batch"

        print(f"  [{i+1}/{len(files)}] Structuring feature: {fid}")
        structured = call_gemini(FEATURE_SYSTEM_PROMPT, content, fid)

        if structured:
            entry = {
                "id": fid,
                "type": ftype,
                "title": structured.get("title", fid),
                "subtitle": structured.get("subtitle", ""),
                "definition": structured.get("definition", ""),
                "goals": structured.get("goals", []),
                "sections": structured.get("sections", []),
                "source_task_count": 0,
                "related_concepts": [],
                "related_features": []
            }
            kb["features"].append(entry)
            progress["features"].append(fid)
            save_progress(progress)

            # Save incrementally
            with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
                json.dump(kb, f, indent=2, ensure_ascii=False)

        # removed sleep

def process_concepts(kb, progress):
    """Process all concept Markdown files into structured JSON."""
    # Load concept metadata (term + short_description)
    concept_meta = {}
    if os.path.exists(CONCEPTS_JSON):
        with open(CONCEPTS_JSON, "r", encoding="utf-8") as f:
            for c in json.load(f):
                cid = safe_filename(c["term"])
                concept_meta[cid] = c

    if not CONCEPTS_DIR or not os.path.exists(CONCEPTS_DIR):
        print(f"[!] CONCEPTS_DIR not found or not configured: {CONCEPTS_DIR}")
        return

    files = [f for f in os.listdir(CONCEPTS_DIR) if f.endswith(".md")]
    print(f"[*] Processing {len(files)} concepts...")

    for i, fname in enumerate(sorted(files)):
        cid = fname[:-3]  # strip .md
        if cid in progress["concepts"]:
            continue

        with open(os.path.join(CONCEPTS_DIR, fname), "r", encoding="utf-8") as f:
            content = f.read()

        meta = concept_meta.get(cid, {})
        term = meta.get("term", cid.replace("_", " "))
        short_desc = meta.get("short_description", "")

        print(f"  [{i+1}/{len(files)}] Structuring concept: {term}")
        structured = call_gemini(CONCEPT_SYSTEM_PROMPT, content, term)

        if structured:
            entry = {
                "id": cid,
                "term": term,
                "short_description": short_desc,
                "definition": structured.get("definition", ""),
                "role_in_system": structured.get("role_in_system", ""),
                "capabilities": structured.get("capabilities", []),
                "technical_context": structured.get("technical_context", ""),
                "sections": structured.get("sections", []),
                "related_concepts": [],
                "related_features": []
            }
            kb["concepts"].append(entry)
            progress["concepts"].append(cid)
            save_progress(progress)

            with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
                json.dump(kb, f, indent=2, ensure_ascii=False)

        # removed sleep

def compute_cross_references(kb):
    """Compute related_concepts and related_features by scanning content."""
    print("[*] Computing cross-references...")

    # Build lookup maps
    concept_terms = {c["id"]: c["term"] for c in kb["concepts"]}
    feature_titles = {f["id"]: f["title"] for f in kb["features"]}

    # For each feature, find which concepts are mentioned in its definition + sections
    for feature in kb["features"]:
        text = feature["definition"].lower()
        for sec in feature.get("sections", []):
            text += " " + sec.get("content", "").lower()
            for sub in sec.get("subsections", []):
                text += " " + sub.get("content", "").lower()

        related = []
        for cid, term in concept_terms.items():
            if term.lower() in text:
                related.append(cid)
        feature["related_concepts"] = related

    # For each concept, find which features mention it
    for concept in kb["concepts"]:
        term_lower = concept["term"].lower()
        short_term = term_lower.split()[0] if len(term_lower.split()) > 1 else term_lower

        related = []
        for feature in kb["features"]:
            text = feature["definition"].lower()
            for sec in feature.get("sections", []):
                text += " " + sec.get("content", "").lower()
                for sub in sec.get("subsections", []):
                    text += " " + sub.get("content", "").lower()

            if term_lower in text or (len(short_term) > 3 and re.search(r'\b' + re.escape(short_term) + r'\b', text)):
                related.append(feature["id"])
        concept["related_features"] = related

    # Concept-to-concept relationships
    for concept in kb["concepts"]:
        text = concept["definition"].lower() + " " + concept.get("role_in_system", "").lower()
        for sec in concept.get("sections", []):
            text += " " + sec.get("content", "").lower()

        related = []
        for cid, term in concept_terms.items():
            if cid != concept["id"] and term.lower() in text:
                related.append(cid)
        concept["related_concepts"] = related

def build_search_index(kb):
    """Build a keyword-to-entries search index."""
    print("[*] Building search index...")
    index = {}

    def add_terms(text, entry_ref):
        # Tokenize and index significant words (>3 chars)
        words = re.findall(r'[a-zA-Z]{4,}', text.lower())
        for word in set(words):
            if word not in index:
                index[word] = []
            if entry_ref not in index[word]:
                index[word].append(entry_ref)

    for f in kb["features"]:
        ref = f"features/{f['id']}"
        add_terms(f["title"] + " " + f["definition"], ref)
        for g in f.get("goals", []):
            add_terms(g, ref)
        for sec in f.get("sections", []):
            add_terms(sec.get("content", ""), ref)

    for c in kb["concepts"]:
        ref = f"concepts/{c['id']}"
        add_terms(c["term"] + " " + c.get("definition", "") + " " + c.get("short_description", ""), ref)
        for cap in c.get("capabilities", []):
            add_terms(cap, ref)

    # Only keep terms that appear in at most 50 entries (filter out noise words)
    kb["index"] = {k: v for k, v in index.items() if len(v) <= 50}
    print(f"    Indexed {len(kb['index'])} unique terms.")

def main():
    parser = argparse.ArgumentParser(description="Generate KB JSON.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()
    
    cfg = load_config(args.project)
    
    global FEATURES_DIR, CONCEPTS_DIR, OUTPUT_FILE, PROGRESS_FILE, CONCEPTS_JSON
    FEATURES_DIR = cfg.markdown_features_dir
    CONCEPTS_DIR = cfg.markdown_concepts_dir
    OUTPUT_FILE = cfg.knowledge_base_json
    PROGRESS_FILE = os.path.join(os.path.dirname(OUTPUT_FILE), "kb_progress.json")
    CONCEPTS_JSON = os.path.join(cfg.project_dir, "inputs", "global_concepts.json")
    
    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    global llm_factory, SystemMessage, HumanMessage
    import llm_factory
    from langchain_core.messages import SystemMessage, HumanMessage

    # Load or create the knowledge base
    kb = {"features": [], "concepts": [], "index": {}}
    if os.path.exists(OUTPUT_FILE):
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            kb = json.load(f)

    progress = load_progress()
    print(f"[*] Progress: {len(progress['features'])} features, {len(progress['concepts'])} concepts already done.")

    # Step 1: Process features
    process_features(kb, progress)

    # Step 2: Process concepts
    process_concepts(kb, progress)

    # Step 3: Compute cross-references (no AI needed)
    compute_cross_references(kb)

    # Step 4: Build search index (no AI needed)
    build_search_index(kb)

    # Final save
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(kb, f, indent=2, ensure_ascii=False)

    print(f"\n[+] Knowledge Base saved to {OUTPUT_FILE}")
    print(f"    Features: {len(kb['features'])}, Concepts: {len(kb['concepts'])}")
    print(f"    Search index: {len(kb['index'])} terms")

if __name__ == "__main__":
    main()
