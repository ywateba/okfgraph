"""
Deterministic (LLM-free) Business Document Structurer
=====================================================
Extracts structured business knowledge (title, summary, business_rules,
key_entities, processes, related_ticket_keywords) directly from native
DOCX, PPTX, Markdown, or plain-text files without calling a generative LLM.

Optionally uses the configured local embedding model (e.g. embeddinggemma-2)
for multilingual rule categorization and extractive summary ranking.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from typing import Any

# Multilingual (Italian + English) stopwords for keyword extraction
_STOPWORDS = {
    # English
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "can", "will", "into", "over", "under",
    "between", "when", "where", "which", "who", "what", "how", "all", "any",
    "each", "more", "most", "other", "some", "such", "only", "also", "than",
    "then", "there", "their", "they", "them", "these", "those", "been", "being",
    "about", "after", "before", "during", "through", "using", "used", "use",
    # Italian
    "che", "con", "per", "una", "uno", "del", "della", "delle", "degli", "dei",
    "nel", "nella", "nelle", "negli", "nei", "sul", "sulla", "sulle", "sugli",
    "sui", "dal", "dalla", "dalle", "dagli", "dai", "alla", "alle", "agli",
    "come", "sono", "essere", "stato", "stata", "stati", "state", "viene",
    "vengono", "può", "possono", "deve", "devono", "non", "più", "anche",
    "solo", "tutti", "tutte", "ogni", "altro", "altra", "altri", "altre",
    "questo", "questa", "questi", "queste", "quello", "quella", "quelli",
    "quelle", "dove", "quando", "mentre", "quindi", "inoltre", "oppure",
    "ovvero", "tramite", "verso", "tra", "fra", "senza", "dopo", "prima",
    "caso", "modo", "tipo", "parte", "dato", "dati", "base", "fine", "note",
    "nota", "esempio", "fig", "figura", "tabella", "pagina", "slide", "indice",
}

# Normative / rule cues (Italian + English)
_RULE_CUES = re.compile(
    r"\b("
    r"deve|devono|obbligatori[oaie]?|vincol[oi]|regol[ae]|priorit[àa]|"
    r"non\s+pu[òo]|non\s+deve|non\s+sono|almeno|massim[oaie]|minim[oaie]|"
    r"sogli[ae]|allocazion[ei]|allocat[oaie]|fair\s*share|qualora|"
    r"nel\s+caso\s+in\s+cui|calcol[ao]|calcolat[oaie]|formul[ae]|"
    r"esclus[oaie]|ammess[oaie]|consentit[oaie]|vietat[oaie]|scadenz[ae]|"
    r"must|shall|should|required|constraint[s]?|rule[s]?|priority|"
    r"threshold[s]?|cannot|never|always|minimum|maximum|allocation|"
    r"capacity|safety\s+stock|lead\s+time|shelf\s+life|kpi|penalty|objective"
    r")\b",
    re.IGNORECASE,
)

# Category prototypes for keyword fallback and embedding similarity
_CATEGORIES = {
    "Supply Chain": (
        "supply chain logistics delivery customer order promising allocation "
        "warehouse inventory stock transport shipping distribution client JDE ERP "
        "catena fornitura logistica consegna ordini cliente magazzino giacenza"
    ),
    "Architecture": (
        "architecture integration interface API database table batch sync ETL "
        "server dataset microservice message queue protocol schema file format "
        "architettura integrazione interfaccia tabella flusso scambio dati"
    ),
    "Constraints": (
        "constraint hard soft rule violation penalty limit threshold shelf life "
        "expiration minimum maximum forbidden mandatory restriction "
        "vincolo limite soglia obbligatorio scadenza divieto penale restrizione"
    ),
    "Production Planning": (
        "production planning scheduling optimizer capacity line "
        "shift recipe BOM routing batch fair share demand forecast "
        "pianificazione produzione ottimizzazione capacità linea turno ricetta domanda"
    ),
    "General": (
        "general overview introduction governance glossary project scope user manual "
        "generale introduzione panoramica glossario manuale utente procedura"
    ),
}

_CATEGORY_KEYWORDS = {
    "Supply Chain": (
        "order", "ordin", "client", "customer", "stock", "giacenz", "magazzin",
        "deliver", "consegn", "alloc", "promis", "supply", "disponibil", "availab",
        "vendit", "sales", "spediz", "ship", "distribu", "alternativ",
    ),
    "Architecture": (
        "jde", "erp", "api", "interface", "interfac", "tabell", "table", "batch",
        "integraz", "integrat", "server", "dataset", "database", "sql", "xml",
        "json", "file", "flusso", "architettur", "architect", "errore", "error",
        "cruscotto", "ui", "mockup", "schermat", "p4210",
    ),
    "Constraints": (
        "vincol", "constraint", "penal", "sogli", "threshold", "scadenz", "shelf",
        "obbligator", "mandatory", "vietat", "forbid", "non può", "non deve",
        "limit", "max", "min", "hard", "soft", "tagli", "cut",
    ),
    "Production Planning": (
        "pianific", "plan", "schedul", "ottimizz", "optim", "capacit", "line",
        "turno", "shift", "ricett", "bom", "produzion", "product", "fair share",
        "fairshare", "domand", "demand", "forecast", "materie prime",
        "raw material", "reschedul",
    ),
}

_STEP_PREFIX = re.compile(r"^\s*(?:(?:step|fase|punto)\s*\d+[:.\-\s]+|\d+[.)]\s+)", re.IGNORECASE)
_TECH_ENTITY_RE = re.compile(
    r"\b("
    r"[A-Z][A-Z0-9_]{2,}|"                  # ERP, API, SLA
    r"[A-Z][a-z]+[A-Z][A-Za-z0-9_]*|"       # OrderService, InventoryEngine
    r"[A-Z]{2,}[a-z]+[A-Za-z0-9_]*"         # HTTPClient, ERPSystem
    r")\b"
)
_GENERIC_ACRONYMS = {
    "THE", "AND", "FOR", "PDF", "DOC", "DOCX", "PPT", "PPTX", "XLS", "XLSX",
    "URL", "HTTP", "HTTPS", "NOTE", "INFO", "TODO", "TBD", "N/A", "ETC",
    "FIG", "TAB", "PAG", "MAX", "MIN", "AVG", "SUM", "YES", "NOT", "ALL",
    "PER", "CON", "DEL", "DAL", "NEL", "SUL", "CHE", "NON", "UNA", "UNO",
}


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    out = []
    for p in parts:
        c = _clean_text(p)
        if len(c) >= 25:
            out.append(c)
    return out


def _build_source_index(documentation_list: list[str] | None) -> dict[str, str]:
    """Map lowercase filename stem -> original source file path (.docx/.pptx/.md/.txt)."""
    index: dict[str, str] = {}
    if not documentation_list:
        return index
    supported = (".docx", ".pptx", ".md", ".txt")
    for item in documentation_list:
        if not item or not os.path.exists(item):
            continue
        if os.path.isfile(item) and item.lower().endswith(supported):
            stem = os.path.splitext(os.path.basename(item))[0].lower()
            index.setdefault(stem, item)
        elif os.path.isdir(item):
            for root, _, files in os.walk(item):
                for fn in sorted(files):
                    if fn.lower().endswith(supported):
                        stem = os.path.splitext(fn)[0].lower()
                        index.setdefault(stem, os.path.join(root, fn))
    return index


def _load_known_code_symbols(kg_path: str | None) -> set[str]:
    """Optionally load existing code class/method names from the knowledge graph."""
    symbols: set[str] = set()
    if not kg_path or not os.path.exists(kg_path):
        return symbols
    try:
        import json
        with open(kg_path, "r", encoding="utf-8") as f:
            kg = json.load(f)
        for node in kg.get("nodes", []):
            if node.get("type") in ("CodeClass", "CodeMethod", "CodeFunction"):
                name = node.get("name", "")
                if len(name) >= 4:
                    symbols.add(name)
    except Exception:
        pass
    return symbols


def _parse_docx_structured(file_path: str) -> dict[str, Any]:
    """Extract headings, paragraphs, numbered steps, and tables natively from a DOCX file."""
    import docx
    from docx.document import Document as _Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(file_path)
    title = ""
    current_heading = "Overview"
    sections: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    all_paragraphs: list[tuple[str, str]] = []  # (section, text)
    step_groups: dict[str, list[str]] = {}

    def _iter_blocks(parent: _Document):
        parent_elm = parent.element.body
        for child in parent_elm.iterchildren():
            if isinstance(child, CT_P):
                yield Paragraph(child, parent)
            elif isinstance(child, CT_Tbl):
                yield Table(child, parent)

    for block in _iter_blocks(doc):
        if isinstance(block, Paragraph):
            txt = _clean_text(block.text)
            if not txt:
                continue
            style_name = (block.style.name or "").lower() if block.style else ""
            is_heading = (
                "heading" in style_name
                or "title" in style_name
                or "titolo" in style_name
            )
            if is_heading and len(txt) <= 140:
                if not title:
                    title = txt
                current_heading = txt
                sections.append({"heading": txt, "paragraphs": []})
                continue

            if not sections:
                sections.append({"heading": current_heading, "paragraphs": []})
            sections[-1]["paragraphs"].append(txt)
            all_paragraphs.append((current_heading, txt))

            if "list number" in style_name or _STEP_PREFIX.match(txt):
                step_txt = _STEP_PREFIX.sub("", txt).strip()
                if len(step_txt) >= 10:
                    step_groups.setdefault(current_heading, []).append(step_txt)

        elif isinstance(block, Table):
            rows: list[list[str]] = []
            for row in block.rows:
                cells = [_clean_text(c.text) for c in row.cells]
                # Deduplicate merged adjacent identical cells
                deduped: list[str] = []
                for c in cells:
                    if not deduped or c != deduped[-1]:
                        deduped.append(c)
                if any(deduped):
                    rows.append(deduped)
            if rows:
                tables.append({"context": current_heading, "rows": rows})

    return {
        "title": title,
        "sections": sections,
        "paragraphs": all_paragraphs,
        "tables": tables,
        "step_groups": step_groups,
    }


def _parse_pptx_structured(file_path: str) -> dict[str, Any]:
    """Extract slide titles, bullets, steps, and tables natively from a PPTX file."""
    from pptx import Presentation

    prs = Presentation(file_path)
    title = ""
    sections: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    all_paragraphs: list[tuple[str, str]] = []
    step_groups: dict[str, list[str]] = {}

    for slide_idx, slide in enumerate(prs.slides, 1):
        slide_title = ""
        if slide.shapes.title and slide.shapes.title.text:
            slide_title = _clean_text(slide.shapes.title.text)
        if slide_title and not title:
            title = slide_title
        ctx = slide_title or f"Slide {slide_idx}"
        sec_paras: list[str] = []

        for shape in slide.shapes:
            if shape.has_table:
                rows: list[list[str]] = []
                for row in shape.table.rows:
                    cells = [_clean_text(c.text) for c in row.cells]
                    if any(cells):
                        rows.append(cells)
                if rows:
                    tables.append({"context": ctx, "rows": rows})
            elif shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    txt = _clean_text(p.text)
                    if not txt or txt == slide_title:
                        continue
                    sec_paras.append(txt)
                    all_paragraphs.append((ctx, txt))
                    if _STEP_PREFIX.match(txt):
                        step_txt = _STEP_PREFIX.sub("", txt).strip()
                        if len(step_txt) >= 10:
                            step_groups.setdefault(ctx, []).append(step_txt)

        if sec_paras or slide_title:
            sections.append({"heading": ctx, "paragraphs": sec_paras})

    return {
        "title": title,
        "sections": sections,
        "paragraphs": all_paragraphs,
        "tables": tables,
        "step_groups": step_groups,
    }


def _parse_plain_text_structured(text: str, stem: str) -> dict[str, Any]:
    """Fallback structure parser for plain .txt or .md files."""
    title = ""
    current_heading = "Overview"
    sections: list[dict[str, Any]] = []
    all_paragraphs: list[tuple[str, str]] = []
    step_groups: dict[str, list[str]] = {}

    for raw_line in text.splitlines():
        line = _clean_text(raw_line)
        if not line:
            continue
        md_heading = re.match(r"^#{1,4}\s+(.+)$", line)
        if md_heading:
            h = md_heading.group(1).strip()
            if not title:
                title = h
            current_heading = h
            sections.append({"heading": h, "paragraphs": []})
            continue
        if len(line) <= 80 and line.isupper() and any(c.isalpha() for c in line):
            current_heading = line.title()
            sections.append({"heading": current_heading, "paragraphs": []})
            continue
        if not sections:
            sections.append({"heading": current_heading, "paragraphs": []})
        sections[-1]["paragraphs"].append(line)
        all_paragraphs.append((current_heading, line))
        if _STEP_PREFIX.match(line):
            step_txt = _STEP_PREFIX.sub("", line).strip()
            if len(step_txt) >= 10:
                step_groups.setdefault(current_heading, []).append(step_txt)

    if not title:
        title = stem.replace("_", " ").replace("-", " ").strip()

    return {
        "title": title,
        "sections": sections,
        "paragraphs": all_paragraphs,
        "tables": [],
        "step_groups": step_groups,
    }


def _categorize_keyword(text: str) -> str:
    lower = text.lower()
    best_cat = "General"
    best_score = 0
    for cat, kws in _CATEGORY_KEYWORDS.items():
        score = sum(1 for kw in kws if kw in lower)
        if score > best_score:
            best_score = score
            best_cat = cat
    return best_cat


def _get_embedding_helper(use_embeddings: bool):
    """Return an initialized LangChain Embeddings object if enabled and reachable, else None."""
    if not use_embeddings:
        return None
    try:
        from okfgraph.core import llm_factory
        emb = llm_factory.get_embeddings()
        return emb
    except Exception:
        return None


def _extract_entities(
    parsed: dict[str, Any],
    full_text: str,
    known_code_symbols: set[str] | None = None,
    max_entities: int = 25,
) -> list[dict[str, str]]:
    entities: dict[str, dict[str, str]] = {}

    def _add(name: str, desc: str):
        clean_name = _clean_text(name).strip(":;,-–—")
        if len(clean_name) < 2 or len(clean_name) > 65:
            return
        if clean_name.replace(".", "").replace(",", "").replace("%", "").isdigit():
            return
        key = clean_name.lower()
        if key in _STOPWORDS or clean_name.upper() in _GENERIC_ACRONYMS:
            return
        if key not in entities:
            entities[key] = {"name": clean_name, "description": _clean_text(desc)[:280]}
        elif len(desc) > len(entities[key]["description"]):
            entities[key]["description"] = _clean_text(desc)[:280]

    # 1. Extract from tables (first column = entity/field, remaining columns = description)
    for tbl in parsed.get("tables", []):
        rows = tbl.get("rows", [])
        if len(rows) < 2:
            continue
        headers = rows[0]
        if len(headers) < 2:
            continue
        for row in rows[1:]:
            if len(row) < 2:
                continue
            name_cell = row[0]
            if not name_cell or len(name_cell) > 60 or len(name_cell.split()) > 6:
                continue
            desc_parts = []
            for idx, val in enumerate(row[1:], 1):
                if not val:
                    continue
                hdr = headers[idx] if idx < len(headers) else ""
                desc_parts.append(f"{hdr}: {val}" if hdr and len(hdr) <= 30 else val)
            desc = "; ".join(desc_parts)
            if len(desc) >= 8:
                _add(name_cell, f"[{tbl['context']}] {desc}")
            if len(entities) >= max_entities:
                break
        if len(entities) >= max_entities:
            break

    # 2. Match known codebase symbols mentioned verbatim in the document
    if known_code_symbols and len(entities) < max_entities:
        # Build quick token set from document
        doc_words = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", full_text))
        matched = sorted(known_code_symbols.intersection(doc_words))
        for sym in matched:
            # Grab first sentence mentioning symbol as description
            m = re.search(rf"[^.\n]*\b{re.escape(sym)}\b[^.\n]*", full_text)
            ctx_snip = _clean_text(m.group(0)) if m else f"Code symbol referenced in document."
            _add(sym, ctx_snip)
            if len(entities) >= max_entities:
                break

    # 3. Extract frequent technical/domain identifiers (CamelCase, UPPER_SNAKE, codes like P4210)
    if len(entities) < max_entities:
        counts = Counter(_TECH_ENTITY_RE.findall(full_text))
        for token, count in counts.most_common(40):
            if token.upper() in _GENERIC_ACRONYMS or len(token) < 3:
                continue
            if count < 2 and "_" not in token and not any(ch.isdigit() for ch in token):
                continue
            m = re.search(rf"[^.\n]*\b{re.escape(token)}\b[^.\n]*", full_text)
            ctx_snip = _clean_text(m.group(0)) if m else f"Domain entity referenced {count} times."
            _add(token, ctx_snip)
            if len(entities) >= max_entities:
                break

    return list(entities.values())[:max_entities]


def _extract_rules(
    parsed: dict[str, Any],
    max_rules: int = 25,
) -> list[dict[str, str]]:
    rules: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add_rule(desc: str, ctx: str):
        clean = _clean_text(desc)
        if len(clean) < 30 or len(clean) > 450:
            return
        norm = re.sub(r"\W+", "", clean.lower())[:80]
        if norm in seen:
            return
        seen.add(norm)
        rules.append({
            "category": _categorize_keyword(f"{ctx} {clean}"),
            "rule_description": clean,
            "context": _clean_text(ctx)[:120] or "General",
        })

    # Scan paragraphs & bullets for normative rule sentences
    for ctx, para in parsed.get("paragraphs", []):
        for sent in _split_sentences(para):
            if _RULE_CUES.search(sent):
                _add_rule(sent, ctx)
                if len(rules) >= max_rules:
                    return rules

    # Also scan table rows that contain rule cues
    for tbl in parsed.get("tables", []):
        ctx = tbl.get("context", "Table")
        for row in tbl.get("rows", [])[1:]:
            row_text = " — ".join(c for c in row if c)
            if _RULE_CUES.search(row_text):
                _add_rule(row_text, ctx)
                if len(rules) >= max_rules:
                    return rules

    # Fallback: if very few normative cues were found, take key bullet points
    if len(rules) < 3:
        for ctx, para in parsed.get("paragraphs", []):
            if 40 <= len(para) <= 350:
                _add_rule(para, ctx)
                if len(rules) >= 10:
                    break

    return rules


def _extract_processes(parsed: dict[str, Any], max_processes: int = 10) -> list[dict[str, Any]]:
    processes: list[dict[str, Any]] = []
    for heading, steps in parsed.get("step_groups", {}).items():
        # Deduplicate preserving order
        clean_steps = []
        seen = set()
        for s in steps:
            cs = _clean_text(s)
            if len(cs) >= 8 and cs.lower() not in seen:
                seen.add(cs.lower())
                clean_steps.append(cs[:260])
        if len(clean_steps) >= 2:
            processes.append({
                "name": _clean_text(heading)[:120],
                "steps": clean_steps[:15],
            })
        if len(processes) >= max_processes:
            break
    return processes


def _extract_keywords(full_text: str, entities: list[dict[str, str]], max_kw: int = 12) -> list[str]:
    keywords: list[str] = []
    seen: set[str] = set()

    for ent in entities[:6]:
        name = ent.get("name", "").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            keywords.append(name)

    tokens = re.findall(r"\b[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_-]{3,}\b", full_text)
    counts = Counter(
        t.lower() for t in tokens
        if t.lower() not in _STOPWORDS and not t.isdigit()
    )
    for word, _ in counts.most_common(30):
        if word not in seen:
            seen.add(word)
            keywords.append(word)
        if len(keywords) >= max_kw:
            break

    return keywords[:max_kw]


def _build_extractive_summary(
    parsed: dict[str, Any],
    embeddings: Any | None = None,
    max_sentences: int = 4,
) -> str:
    candidates: list[str] = []
    for _, para in parsed.get("paragraphs", []):
        for sent in _split_sentences(para):
            if 40 <= len(sent) <= 320:
                candidates.append(sent)
        if len(candidates) >= 40:
            break

    if not candidates:
        return "No textual summary available."
    if len(candidates) <= max_sentences:
        return " ".join(candidates)

    if embeddings is not None:
        try:
            vecs = embeddings.embed_documents(candidates[:30])
            dim = len(vecs[0])
            centroid = [sum(v[i] for v in vecs) / len(vecs) for i in range(dim)]
            scored = [(_cosine(v, centroid), idx, candidates[idx]) for idx, v in enumerate(vecs)]
            top = sorted(scored, key=lambda x: x[0], reverse=True)[:max_sentences]
            # Preserve original reading order
            top_ordered = sorted(top, key=lambda x: x[1])
            return " ".join(item[2] for item in top_ordered)
        except Exception:
            pass

    # Deterministic fallback: lead sentences + highest keyword density
    return " ".join(candidates[:max_sentences])


def _refine_rule_categories_with_embeddings(
    rules: list[dict[str, str]],
    embeddings: Any | None,
    cat_vectors: dict[str, list[float]] | None,
) -> None:
    if not rules or embeddings is None or not cat_vectors:
        return
    try:
        texts = [f"{r['context']}: {r['rule_description']}" for r in rules]
        rule_vecs = embeddings.embed_documents(texts)
        for rule, rvec in zip(rules, rule_vecs):
            best_cat = rule["category"]
            best_sim = -1.0
            for cat, cvec in cat_vectors.items():
                sim = _cosine(rvec, cvec)
                if sim > best_sim:
                    best_sim = sim
                    best_cat = cat
            # Only override "General" or when similarity is confident
            if rule["category"] == "General" or best_sim >= 0.45:
                rule["category"] = best_cat
    except Exception:
        pass


class DeterministicStructurer:
    """Reusable deterministic document structurer with cached embeddings and code symbols."""

    def __init__(
        self,
        documentation_list: list[str] | None = None,
        kg_path: str | None = None,
        use_embeddings: bool = True,
    ) -> None:
        self.source_index = _build_source_index(documentation_list)
        self.known_code_symbols = _load_known_code_symbols(kg_path)
        self.embeddings = _get_embedding_helper(use_embeddings)
        self.category_vectors: dict[str, list[float]] | None = None

        if self.embeddings is not None:
            try:
                cats = list(_CATEGORIES.keys())
                protos = [_CATEGORIES[c] for c in cats]
                vecs = self.embeddings.embed_documents(protos)
                self.category_vectors = dict(zip(cats, vecs))
            except Exception:
                self.embeddings = None
                self.category_vectors = None

    def structure(self, filename: str, text: str) -> dict[str, Any]:
        stem = os.path.splitext(os.path.basename(filename))[0]
        orig_path = self.source_index.get(stem.lower())

        parsed = None
        if orig_path and os.path.exists(orig_path):
            lower = orig_path.lower()
            try:
                if lower.endswith(".docx"):
                    parsed = _parse_docx_structured(orig_path)
                elif lower.endswith(".pptx"):
                    parsed = _parse_pptx_structured(orig_path)
            except Exception:
                parsed = None

        if parsed is None:
            parsed = _parse_plain_text_structured(text, stem)

        title = parsed.get("title") or stem.replace("_", " ").replace("-", " ").strip()
        entities = _extract_entities(parsed, text, self.known_code_symbols)
        rules = _extract_rules(parsed)
        _refine_rule_categories_with_embeddings(rules, self.embeddings, self.category_vectors)
        processes = _extract_processes(parsed)
        summary = _build_extractive_summary(parsed, self.embeddings)
        keywords = _extract_keywords(text, entities)

        return {
            "document_title": title,
            "summary": summary,
            "business_rules": rules,
            "key_entities": entities,
            "processes": processes,
            "related_ticket_keywords": keywords,
            "_extraction_mode": "deterministic",
        }


def merge_structured_results(det_data: dict[str, Any], llm_data: dict[str, Any] | None) -> dict[str, Any]:
    """
    Merge deterministic and LLM-extracted structures for 'hybrid' mode.
    Prefers LLM title/summary when available, unions entities/rules/processes/keywords
    without duplicates, and falls back cleanly to deterministic output if LLM failed.
    """
    if not llm_data:
        out = dict(det_data)
        out["_extraction_mode"] = "hybrid_fallback_deterministic"
        return out

    merged: dict[str, Any] = {
        "document_title": llm_data.get("document_title") or det_data.get("document_title", "Untitled"),
        "summary": llm_data.get("summary") or det_data.get("summary", ""),
    }

    # Merge business_rules (LLM first, then non-duplicate deterministic rules)
    rules: list[dict[str, Any]] = []
    seen_rules: set[str] = set()
    for r in (llm_data.get("business_rules") or []) + (det_data.get("business_rules") or []):
        desc = _clean_text(r.get("rule_description", ""))
        if not desc:
            continue
        key = re.sub(r"\W+", "", desc.lower())[:60]
        if key not in seen_rules:
            seen_rules.add(key)
            rules.append(r)
    merged["business_rules"] = rules[:35]

    # Merge key_entities (deduplicated by lowercase name)
    entities: list[dict[str, Any]] = []
    seen_ents: set[str] = set()
    for e in (llm_data.get("key_entities") or []) + (det_data.get("key_entities") or []):
        name = _clean_text(e.get("name", ""))
        if not name:
            continue
        key = name.lower()
        if key not in seen_ents:
            seen_ents.add(key)
            entities.append(e)
    merged["key_entities"] = entities[:35]

    # Merge processes
    processes: list[dict[str, Any]] = []
    seen_procs: set[str] = set()
    for p in (llm_data.get("processes") or []) + (det_data.get("processes") or []):
        pname = _clean_text(p.get("name", ""))
        if not pname or not p.get("steps"):
            continue
        if pname.lower() not in seen_procs:
            seen_procs.add(pname.lower())
            processes.append(p)
    merged["processes"] = processes[:15]

    # Merge keywords
    kws: list[str] = []
    seen_kws: set[str] = set()
    for kw in (llm_data.get("related_ticket_keywords") or []) + (det_data.get("related_ticket_keywords") or []):
        ckw = _clean_text(str(kw))
        if ckw and ckw.lower() not in seen_kws:
            seen_kws.add(ckw.lower())
            kws.append(ckw)
    merged["related_ticket_keywords"] = kws[:15]
    merged["_extraction_mode"] = "hybrid"
    return merged
