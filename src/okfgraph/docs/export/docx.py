"""
export_docx.py
Exports Markdown documentation to Microsoft Word (.docx) format.
Generates:
1. A consolidated Master Documentation Manual with cover page, TOC structure, and numbered headings.
2. Individual .docx files mirroring the documentation hierarchy.
Embeds images and formats Mermaid diagrams into visual diagram frames.
"""

import os
import re
from datetime import datetime
import docx
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
try:
    from okfgraph.core.config import load_config
    from okfgraph.docs.export.html import DocManifest
except ImportError:
    from config import load_config
    from export_html import DocManifest

# Styling constants
COLOR_PRIMARY = RGBColor(15, 23, 42)     # Slate 900
COLOR_ACCENT = RGBColor(2, 132, 199)     # Sky 600
COLOR_TEXT_MAIN = RGBColor(30, 41, 59)   # Slate 800
COLOR_MUTED = RGBColor(100, 116, 139)    # Slate 500
COLOR_CODE_BG = "F1F5F9"                 # Slate 100
COLOR_TABLE_HEADER = "1E293B"            # Slate 800

def set_cell_background(cell, hex_color):
    shading_elm = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading_elm)

def set_cell_margins(cell, top=100, bottom=100, left=150, right=150):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement('w:tcMar')
    for m, val in [('top', top), ('bottom', bottom), ('left', left), ('right', right)]:
        node = OxmlElement(f'w:{m}')
        node.set(qn('w:w'), str(val))
        node.set(qn('w:type'), 'dxa')
        tcMar.append(node)
    tcPr.append(tcMar)

def add_formatted_text(paragraph, text, base_font_size=10.5):
    """
    Parses inline markdown tokens (bold, italic, inline code) and appends formatted runs.
    """
    token_pattern = re.compile(r'(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)')
    parts = token_pattern.split(text)

    for part in parts:
        if not part:
            continue
        run = paragraph.add_run()
        run.font.size = Pt(base_font_size)
        run.font.name = 'Calibri'
        run.font.color.rgb = COLOR_TEXT_MAIN

        if part.startswith("**") and part.endswith("**") and len(part) >= 4:
            run.text = part[2:-2]
            run.bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) >= 2:
            run.text = part[1:-1]
            run.italic = True
        elif part.startswith("`") and part.endswith("`") and len(part) >= 2:
            run.text = part[1:-1]
            run.font.name = 'Consolas'
            run.font.size = Pt(base_font_size - 0.5)
            run.font.color.rgb = RGBColor(14, 116, 144)
        else:
            run.text = part

def parse_markdown_table(lines):
    """Parses standard markdown table lines into header list and rows list."""
    if len(lines) < 2:
        return [], []
    
    def split_row(line):
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        return cells

    headers = split_row(lines[0])
    rows = []
    for line in lines[2:]:
        if '|' in line:
            rows.append(split_row(line))
    return headers, rows

def append_markdown_to_doc(doc, md_content, heading_offset=0, base_dir=None):
    """
    Renders markdown elements into python-docx Document.
    heading_offset shifts headings (e.g. for Master manual where doc title is H2).
    base_dir resolves relative image paths.
    """
    lines = md_content.splitlines()
    i = 0
    num_lines = len(lines)

    while i < num_lines:
        line = lines[i]
        trimmed = line.strip()

        # Empty line
        if not trimmed:
            i += 1
            continue

        # ── 1. Image Check ![alt](path) ──────────────────────────────────────
        img_match = re.match(r'^!\[([^\]]*)\]\(([^)]+)\)$', trimmed)
        if img_match:
            alt_text = img_match.group(1).strip()
            img_path = img_match.group(2).strip()

            abs_img_path = os.path.abspath(os.path.join(base_dir or ".", img_path)) if not os.path.isabs(img_path) else img_path

            if os.path.exists(abs_img_path) and os.path.isfile(abs_img_path):
                ext = os.path.splitext(abs_img_path)[1].lower()
                if ext in ('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tiff'):
                    try:
                        p_img = doc.add_paragraph()
                        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        p_img.paragraph_format.space_before = Pt(8)
                        p_img.paragraph_format.space_after = Pt(2)
                        run_img = p_img.add_run()
                        run_img.add_picture(abs_img_path, width=Inches(5.5))

                        if alt_text:
                            p_cap = doc.add_paragraph()
                            p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            p_cap.paragraph_format.space_after = Pt(8)
                            run_cap = p_cap.add_run(f"Figure: {alt_text}")
                            run_cap.italic = True
                            run_cap.font.size = Pt(9)
                            run_cap.font.color.rgb = COLOR_MUTED
                        i += 1
                        continue
                    except Exception as e:
                        print(f"[!] Warning: Failed to embed image {abs_img_path}: {e}")

        # ── 2. Mermaid Diagram Check ```mermaid ─────────────────────────────
        if trimmed.startswith("```mermaid"):
            diagram_lines = []
            i += 1
            while i < num_lines and not lines[i].strip().startswith("```"):
                diagram_lines.append(lines[i])
                i += 1
            i += 1 # skip closing ```

            tbl = doc.add_table(rows=2, cols=1)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            
            # Diagram Header
            c_hdr = tbl.cell(0, 0)
            set_cell_background(c_hdr, "0284C7")
            set_cell_margins(c_hdr, top=60, bottom=60, left=140, right=140)
            p_hdr = c_hdr.paragraphs[0]
            p_hdr.paragraph_format.space_after = Pt(0)
            r_hdr = p_hdr.add_run("📊 ARCHITECTURE / WORKFLOW DIAGRAM (MERMAID)")
            r_hdr.font.bold = True
            r_hdr.font.size = Pt(8.5)
            r_hdr.font.color.rgb = RGBColor(255, 255, 255)

            # Diagram Body
            c_body = tbl.cell(1, 0)
            set_cell_background(c_body, "F8FAFC")
            set_cell_margins(c_body, top=100, bottom=100, left=140, right=140)
            p_body = c_body.paragraphs[0]
            p_body.paragraph_format.space_after = Pt(0)
            r_body = p_body.add_run("\n".join(diagram_lines))
            r_body.font.name = 'Consolas'
            r_body.font.size = Pt(9)
            r_body.font.color.rgb = RGBColor(15, 23, 42)

            p_space = doc.add_paragraph()
            p_space.paragraph_format.space_after = Pt(6)
            continue

        # ── 3. Standard Code Block ──────────────────────────────────────────
        if trimmed.startswith("```"):
            code_lines = []
            i += 1
            while i < num_lines and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1

            tbl = doc.add_table(rows=1, cols=1)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            cell = tbl.cell(0, 0)
            set_cell_background(cell, COLOR_CODE_BG)
            set_cell_margins(cell, top=140, bottom=140, left=180, right=180)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run("\n".join(code_lines))
            run.font.name = 'Consolas'
            run.font.size = Pt(9.5)
            run.font.color.rgb = RGBColor(30, 41, 59)
            
            p_space = doc.add_paragraph()
            p_space.paragraph_format.space_after = Pt(4)
            continue

        # ── 4. Table block ──────────────────────────────────────────────────
        if trimmed.startswith("|") and "|" in trimmed[1:]:
            table_lines = [trimmed]
            i += 1
            while i < num_lines and lines[i].strip().startswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            headers, rows = parse_markdown_table(table_lines)
            if headers:
                tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                for c_idx, h in enumerate(headers):
                    cell = tbl.cell(0, c_idx)
                    set_cell_background(cell, COLOR_TABLE_HEADER)
                    set_cell_margins(cell, top=100, bottom=100, left=120, right=120)
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_after = Pt(0)
                    run = p.add_run(h)
                    run.bold = True
                    run.font.name = 'Calibri'
                    run.font.size = Pt(9.5)
                    run.font.color.rgb = RGBColor(255, 255, 255)

                for r_idx, row in enumerate(rows):
                    for c_idx, val in enumerate(row):
                        if c_idx < len(headers):
                            cell = tbl.cell(r_idx + 1, c_idx)
                            if (r_idx % 2) == 1:
                                set_cell_background(cell, "F8FAFC")
                            set_cell_margins(cell, top=80, bottom=80, left=120, right=120)
                            p = cell.paragraphs[0]
                            p.paragraph_format.space_after = Pt(0)
                            add_formatted_text(p, val, base_font_size=9.5)

                p_after = doc.add_paragraph()
                p_after.paragraph_format.space_after = Pt(6)
            continue

        # ── 5. Headings ─────────────────────────────────────────────────────
        if trimmed.startswith("#"):
            match = re.match(r'^(#+)\s*(.*)$', trimmed)
            if match:
                level = min(len(match.group(1)) + heading_offset, 9)
                heading_text = match.group(2).strip()
                h = doc.add_heading(level=level)
                run = h.add_run(heading_text)
                run.font.name = 'Calibri'
                if level == 1:
                    run.font.size = Pt(20)
                    run.font.color.rgb = COLOR_PRIMARY
                    run.bold = True
                    h.paragraph_format.space_before = Pt(24)
                    h.paragraph_format.space_after = Pt(10)
                elif level == 2:
                    run.font.size = Pt(15)
                    run.font.color.rgb = COLOR_ACCENT
                    run.bold = True
                    h.paragraph_format.space_before = Pt(18)
                    h.paragraph_format.space_after = Pt(6)
                elif level == 3:
                    run.font.size = Pt(12.5)
                    run.font.color.rgb = COLOR_PRIMARY
                    run.bold = True
                    h.paragraph_format.space_before = Pt(14)
                    h.paragraph_format.space_after = Pt(4)
                else:
                    run.font.size = Pt(11)
                    run.font.color.rgb = COLOR_MUTED
                    run.bold = True
                    h.paragraph_format.space_before = Pt(10)
                    h.paragraph_format.space_after = Pt(2)
                i += 1
                continue

        # ── 6. Blockquote ───────────────────────────────────────────────────
        if trimmed.startswith(">"):
            quote_text = re.sub(r'^>\s*', '', trimmed)
            tbl = doc.add_table(rows=1, cols=1)
            cell = tbl.cell(0, 0)
            set_cell_background(cell, "F0F9FF")
            set_cell_margins(cell, top=100, bottom=100, left=160, right=160)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            add_formatted_text(p, quote_text, base_font_size=10)
            i += 1
            continue

        # ── 7. Lists ────────────────────────────────────────────────────────
        if trimmed.startswith("- ") or trimmed.startswith("* "):
            item_text = trimmed[2:].strip()
            p = doc.add_paragraph(style='List Bullet')
            p.paragraph_format.space_after = Pt(3)
            add_formatted_text(p, item_text)
            i += 1
            continue

        num_match = re.match(r'^\d+\.\s*(.*)$', trimmed)
        if num_match:
            item_text = num_match.group(1).strip()
            p = doc.add_paragraph(style='List Number')
            p.paragraph_format.space_after = Pt(3)
            add_formatted_text(p, item_text)
            i += 1
            continue

        # ── 8. Paragraph ────────────────────────────────────────────────────
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.15
        add_formatted_text(p, trimmed)
        i += 1

def create_master_document(manifest, output_path):
    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(1)
        section.bottom_margin = Inches(1)
        section.left_margin = Inches(1)
        section.right_margin = Inches(1)

    # Cover Page
    p_pre = doc.add_paragraph()
    p_pre.paragraph_format.space_before = Pt(72)

    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_after = Pt(8)
    run_title = p_title.add_run(manifest.project_name)
    run_title.font.name = 'Calibri'
    run_title.font.size = Pt(32)
    run_title.font.bold = True
    run_title.font.color.rgb = COLOR_PRIMARY

    p_sub = doc.add_paragraph()
    p_sub.paragraph_format.space_after = Pt(28)
    run_sub = p_sub.add_run("Comprehensive System Knowledge Base & Architecture Manual")
    run_sub.font.name = 'Calibri'
    run_sub.font.size = Pt(15)
    run_sub.font.color.rgb = COLOR_ACCENT

    # Metadata Box
    tbl = doc.add_table(rows=3, cols=2)
    tbl.alignment = WD_TABLE_ALIGNMENT.LEFT
    meta_items = [
        ("Document Version:", f"v{manifest.version}"),
        ("Generation Date:", datetime.now().strftime("%B %d, %Y")),
        ("Total Modules:", f"{len(manifest.docs)} documentation chapters")
    ]
    for idx, (label, val) in enumerate(meta_items):
        c1, c2 = tbl.cell(idx, 0), tbl.cell(idx, 1)
        set_cell_background(c1, "F8FAFC")
        set_cell_background(c2, "F8FAFC")
        set_cell_margins(c1, top=60, bottom=60, left=100, right=100)
        set_cell_margins(c2, top=60, bottom=60, left=100, right=100)
        p1 = c1.paragraphs[0]
        r1 = p1.add_run(label)
        r1.bold = True
        r1.font.size = Pt(10)
        r1.font.color.rgb = COLOR_MUTED
        p2 = c2.paragraphs[0]
        r2 = p2.add_run(val)
        r2.font.size = Pt(10)
        r2.font.color.rgb = COLOR_TEXT_MAIN

    doc.add_page_break()

    # Executive Summary
    h_toc = doc.add_heading(level=1)
    r_toc = h_toc.add_run("Executive Summary & Document Directory")
    r_toc.font.size = Pt(18)
    r_toc.font.color.rgb = COLOR_PRIMARY

    p_desc = doc.add_paragraph()
    p_desc.paragraph_format.space_after = Pt(14)
    p_desc.add_run(
        "This master manual compiles all extracted business features, domain concepts, architecture guides, "
        "and technical specifications into a single authoritative reference."
    )

    tbl_toc = doc.add_table(rows=len(manifest.docs) + 1, cols=3)
    tbl_toc.alignment = WD_TABLE_ALIGNMENT.CENTER
    headers = ["Category", "Module / Document Title", "Summary"]
    for c_idx, h in enumerate(headers):
        cell = tbl_toc.cell(0, c_idx)
        set_cell_background(cell, COLOR_TABLE_HEADER)
        set_cell_margins(cell, top=100, bottom=100, left=120, right=120)
        p = cell.paragraphs[0]
        r = p.add_run(h)
        r.bold = True
        r.font.size = Pt(9.5)
        r.font.color.rgb = RGBColor(255, 255, 255)

    for r_idx, doc_item in enumerate(manifest.docs):
        c0 = tbl_toc.cell(r_idx + 1, 0)
        c1 = tbl_toc.cell(r_idx + 1, 1)
        c2 = tbl_toc.cell(r_idx + 1, 2)
        if (r_idx % 2) == 1:
            for c in (c0, c1, c2):
                set_cell_background(c, "F8FAFC")
        for c in (c0, c1, c2):
            set_cell_margins(c, top=80, bottom=80, left=100, right=100)
        
        c0.paragraphs[0].add_run(doc_item["category"]).font.size = Pt(9)
        c1.paragraphs[0].add_run(doc_item["title"]).font.size = Pt(9)
        c2.paragraphs[0].add_run(doc_item["summary"]).font.size = Pt(9)

    doc.add_page_break()

    # Document Chapters
    categories = {}
    for doc_item in manifest.docs:
        cat = doc_item["category"]
        if cat not in categories:
            categories[cat] = []
        categories[cat].append(doc_item)

    for cat_idx, (cat_name, cat_docs) in enumerate(sorted(categories.items()), 1):
        h_cat = doc.add_heading(level=1)
        r_cat = h_cat.add_run(f"Section {cat_idx}: {cat_name}")
        r_cat.font.size = Pt(22)
        r_cat.font.color.rgb = COLOR_PRIMARY
        r_cat.bold = True
        h_cat.paragraph_format.space_before = Pt(24)
        h_cat.paragraph_format.space_after = Pt(12)

        for doc_item in cat_docs:
            h_doc = doc.add_heading(level=2)
            r_doc = h_doc.add_run(doc_item["title"])
            r_doc.font.size = Pt(16)
            r_doc.font.color.rgb = COLOR_ACCENT
            r_doc.bold = True
            h_doc.paragraph_format.space_before = Pt(18)
            h_doc.paragraph_format.space_after = Pt(6)

            doc_dir = os.path.dirname(doc_item["source_path"])
            append_markdown_to_doc(doc, doc_item["content"], heading_offset=1, base_dir=doc_dir)

            p_div = doc.add_paragraph()
            p_div.paragraph_format.space_after = Pt(16)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    doc.save(output_path)
    print(f"[+] Generated Master Word Manual: {output_path}")

def create_individual_documents(manifest, output_dir):
    os.makedirs(output_dir, exist_ok=True)
    created = 0

    for doc_item in manifest.docs:
        doc = Document()
        for section in doc.sections:
            section.top_margin = Inches(1)
            section.bottom_margin = Inches(1)
            section.left_margin = Inches(1)
            section.right_margin = Inches(1)

        p_top = doc.add_paragraph()
        p_top.paragraph_format.space_after = Pt(2)
        r_top = p_top.add_run(f"{manifest.project_name} • {doc_item['category']} (v{manifest.version})")
        r_top.font.size = Pt(9)
        r_top.font.color.rgb = COLOR_MUTED

        p_title = doc.add_heading(level=1)
        p_title.paragraph_format.space_before = Pt(6)
        p_title.paragraph_format.space_after = Pt(12)
        r_title = p_title.add_run(doc_item["title"])
        r_title.font.size = Pt(20)
        r_title.font.color.rgb = COLOR_PRIMARY
        r_title.bold = True

        doc_dir = os.path.dirname(doc_item["source_path"])
        append_markdown_to_doc(doc, doc_item["content"], heading_offset=0, base_dir=doc_dir)

        base_name = os.path.splitext(doc_item["rel_html_path"])[0] + ".docx"
        dest_file = os.path.join(output_dir, base_name)
        os.makedirs(os.path.dirname(dest_file), exist_ok=True)
        doc.save(dest_file)
        created += 1

    print(f"[+] Generated {created} individual Word (.docx) documents in: {output_dir}")

def generate_docx_exports(cfg, output_dir=None, version=None):
    out_dir = output_dir or getattr(cfg, "exported_docx_dir", "artifacts/exported_docx")
    os.makedirs(out_dir, exist_ok=True)

    manifest = DocManifest(cfg, version_override=version)
    docs = manifest.collect_docs()

    if not docs:
        print("[!] No markdown documentation files found to export to DOCX.")
        return 0

    master_name = f"{re.sub(r'[^a-zA-Z0-9_\-]', '_', manifest.project_name)}_Master_Documentation.docx"
    master_path = os.path.join(out_dir, master_name)
    create_master_document(manifest, master_path)

    individual_dir = os.path.join(out_dir, "modules")
    create_individual_documents(manifest, individual_dir)

    return len(docs)

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Export Markdown docs to Microsoft Word (.docx) format.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--output", help="Optional output directory override")
    parser.add_argument("--version", help="Optional documentation version tag")
    args = parser.parse_args()

    cfg = load_config(args.project)
    generate_docx_exports(cfg, output_dir=args.output, version=args.version)
