"""
export_html.py
Exports all Markdown documentation files to a fully interlinked, responsive HTML portal.
Rewrites internal markdown links (.md -> .html) while preserving anchors and relative paths.
Copies local referenced images into assets/images/ and renders Mermaid diagrams dynamically.

Layout: Left sidebar (groups + topics) | Main content | Right panel (related topics)
"""

import os
import re
import html
import json
import shutil
from pathlib import Path
import markdown
import yaml
from config import load_config

def sanitize_filename(name):
    return re.sub(r'[^a-zA-Z0-9_\-\.]', '_', name)

def sanitize_id(text):
    return re.sub(r'[^a-zA-Z0-9_]', '_', text.strip().replace(" ", "_")).lower()

def parse_and_strip_frontmatter(raw_content):
    """
    Strips Google OKF / YAML frontmatter from markdown content for clean wiki rendering.
    Returns (metadata_dict, stripped_content).
    """
    if raw_content.startswith("---"):
        parts = raw_content.split("---", 2)
        if len(parts) >= 3:
            try:
                meta = yaml.safe_load(parts[1]) or {}
                body = parts[2].lstrip("\r\n")
                return meta, body
            except Exception:
                pass
    return {}, raw_content

def extract_h1(markdown_content, fallback="Untitled"):
    for line in markdown_content.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip()
    return fallback

def extract_summary(markdown_content, max_len=160):
    lines = []
    in_code = False
    for line in markdown_content.splitlines():
        trimmed = line.strip()
        if trimmed.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not trimmed or trimmed.startswith("#") or trimmed.startswith("|") or trimmed.startswith("-"):
            continue
        # Plain paragraph found
        clean = re.sub(r'!\[([^\]]*)\]\([^)]+\)', '', trimmed) # strip images
        clean = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', clean) # strip links
        clean = re.sub(r'[*_`]', '', clean)
        lines.append(clean)
        if len(" ".join(lines)) >= max_len:
            break
    summary = " ".join(lines)
    if len(summary) > max_len:
        summary = summary[:max_len].rsplit(' ', 1)[0] + "..."
    return summary or "Documentation page."

class DocManifest:
    def __init__(self, cfg, version_override=None):
        self.cfg = cfg
        self.version = version_override or getattr(cfg, "export_version", "1.0.0")
        self.project_name = getattr(cfg, "project_name", "Documentation Portal")
        self.docs = []
        self.source_to_dest = {}
        self.sidepanel_groups = getattr(cfg, "sidepanel_groups", [])
        # group_key -> list of doc entries
        self.group_docs = {}
        self.has_graph_map = False
        self.graph_stats = None

    def collect_docs(self):
        seen_paths = set()

        def add_file(src_path, category, group_key=None, group_title=None, related_topics=None):
            abs_p = os.path.abspath(src_path)
            if abs_p in seen_paths or not os.path.exists(abs_p):
                return
            seen_paths.add(abs_p)

            with open(abs_p, "r", encoding="utf-8", errors="replace") as f:
                raw_content = f.read()

            # Strip OKF frontmatter for clean wiki presentation
            meta, content = parse_and_strip_frontmatter(raw_content)

            base_name = os.path.splitext(os.path.basename(abs_p))[0]
            title = meta.get("name") or extract_h1(content, fallback=base_name.replace("_", " ").replace("-", " ").title())
            summary = extract_summary(content)

            # Use frontmatter group info if not provided via arguments
            if not group_key and meta.get("group"):
                group_key = meta["group"]
            if not group_title and meta.get("group_title"):
                group_title = meta["group_title"]
            if not related_topics and meta.get("related_topics"):
                related_topics = meta["related_topics"]

            cat_slug = sanitize_filename(category.lower().replace(" ", "_"))
            html_filename = f"{sanitize_filename(base_name)}.html"
            rel_html_path = f"{cat_slug}/{html_filename}" if cat_slug != "root" else html_filename

            entry = {
                "source_path": abs_p,
                "category": meta.get("category", category),
                "rel_html_path": rel_html_path,
                "title": title,
                "summary": summary,
                "filename": os.path.basename(abs_p),
                "html_filename": html_filename,
                "content": content,
                "raw_content": raw_content,
                "meta": meta,
                "group_key": group_key,
                "group_title": group_title,
                "related_topics": related_topics or [],
            }
            self.docs.append(entry)
            self.source_to_dest[abs_p] = rel_html_path

            # Track docs by group
            if group_key:
                if group_key not in self.group_docs:
                    self.group_docs[group_key] = []
                self.group_docs[group_key].append(entry)

        # Rely exclusively on the content of the configured documentation folder
        # Markdown concepts and features are not exported directly into HTML
        docs_dir = (
            getattr(self.cfg, "documentation_folder", None)
            or getattr(self.cfg, "markdown_docs_dir", None)
            or os.path.abspath(os.path.join(self.cfg.project_folder, "artifacts", "markdown_docs"))
        )

        if docs_dir and os.path.isdir(docs_dir):
            md_files = []
            for root, _, files in os.walk(docs_dir):
                for f in sorted(files):
                    if f.lower().endswith(".md"):
                        md_files.append(os.path.join(root, f))

            for md_path in md_files:
                with open(md_path, "r", encoding="utf-8", errors="replace") as f:
                    raw_content = f.read()
                meta, _ = parse_and_strip_frontmatter(raw_content)

                # Tag specifies which category to be placed in (defaults to General if missing)
                raw_tag = (
                    meta.get("category")
                    or meta.get("tag")
                    or (meta.get("tags")[0] if isinstance(meta.get("tags"), list) and meta.get("tags") else meta.get("tags") if isinstance(meta.get("tags"), str) else None)
                    or meta.get("group_title")
                    or meta.get("group")
                )

                if raw_tag and str(raw_tag).strip():
                    tag_str = str(raw_tag).strip()
                else:
                    # Fallback to subfolder name if nested, else General
                    rel_sub = os.path.dirname(os.path.relpath(md_path, docs_dir))
                    if rel_sub and rel_sub != ".":
                        tag_str = os.path.basename(rel_sub)
                    else:
                        tag_str = "General"

                matched_group = None
                norm_tag = tag_str.strip().lower()
                clean_tag_key = re.sub(r'[^a-zA-Z0-9_]', '_', norm_tag.replace(" ", "_"))

                for group in self.sidepanel_groups:
                    if group["key"].lower() == clean_tag_key or group["key"].lower() == norm_tag:
                        matched_group = group
                        break
                    if group.get("title") and group["title"].strip().lower() == norm_tag:
                        matched_group = group
                        break

                if matched_group:
                    g_key = matched_group["key"]
                    g_title = matched_group["title"]
                elif norm_tag == "general":
                    g_key = "general"
                    g_title = "General"
                    if not any(g["key"] == "general" for g in self.sidepanel_groups):
                        new_g = {"key": "general", "title": "General", "priority": 0, "description": "General documentation"}
                        self.sidepanel_groups.append(new_g)
                        self.sidepanel_groups.sort(key=lambda g: g["priority"])
                else:
                    g_key = clean_tag_key
                    g_title = tag_str
                    if not any(g["key"] == g_key for g in self.sidepanel_groups):
                        new_g = {"key": g_key, "title": g_title, "priority": 90, "description": ""}
                        self.sidepanel_groups.append(new_g)
                        self.sidepanel_groups.sort(key=lambda g: g["priority"])

                add_file(
                    md_path,
                    category=g_title,
                    group_key=g_key,
                    group_title=g_title,
                    related_topics=meta.get("related_topics"),
                )

        return self.docs

def process_images_and_links(content, current_doc, manifest, out_dir):
    """
    1. Copies referenced local images to out_dir/assets/images/ and rewrites their paths.
    2. Rewrites internal .md links to .html links.
    3. Transforms ```mermaid code blocks into <div class="mermaid"> containers.
    """
    cur_src_dir = os.path.dirname(current_doc["source_path"])
    cur_html_dir = os.path.dirname(current_doc["rel_html_path"])
    images_dir = os.path.join(out_dir, "assets", "images")
    os.makedirs(images_dir, exist_ok=True)

    # ── Step A: Process Images ![alt](path) ──────────────────────────────────
    img_pattern = re.compile(r'(!\[([^\]]*)\]\(([^)]+)\))')

    def replace_image(match):
        full_match = match.group(1)
        alt_text = match.group(2)
        target = match.group(3).strip()

        # If it's a remote URL or safe raster data URI, keep as is
        if re.match(r'^(https?://|data:image/(?:png|jpeg|jpg|gif|webp);base64,)', target, re.IGNORECASE):
            return full_match
        if re.match(r'^(javascript:|vbscript:|data:)', target, re.IGNORECASE):
            return f'![{alt_text}]()'

        # Resolve local image path
        abs_img = os.path.abspath(os.path.join(cur_src_dir, target))
        if os.path.exists(abs_img) and os.path.isfile(abs_img):
            # Compute unique destination file name
            ext = os.path.splitext(abs_img)[1]
            h = abs(hash(abs_img)) % 100000
            safe_name = f"{sanitize_filename(os.path.splitext(os.path.basename(abs_img))[0])}_{h}{ext}"
            dest_img_path = os.path.join(images_dir, safe_name)
            shutil.copy2(abs_img, dest_img_path)

            # Compute relative path from this HTML file to assets/images/safe_name
            rel_to_out = os.path.join("assets", "images", safe_name)
            if cur_html_dir:
                rel_img_url = os.path.relpath(rel_to_out, cur_html_dir).replace("\\", "/")
            else:
                rel_img_url = rel_to_out.replace("\\", "/")

            return f'![{alt_text}]({rel_img_url})'

        return full_match

    content = img_pattern.sub(replace_image, content)

    # ── Step B: Rewrite Hyperlinks [text](target.md) (ignoring ![...]) ────────
    link_pattern = re.compile(r'(?<!\!)(\[([^\]]+)\]\(([^)]+)\))')

    def replace_link(match):
        full_match = match.group(1)
        link_text = match.group(2)
        target = match.group(3).strip()

        if re.match(r'^(javascript:|vbscript:|data:)', target, re.IGNORECASE):
            return f"[{link_text}](#)"

        if re.match(r'^(https?://|mailto:|#)', target, re.IGNORECASE):
            return full_match

        anchor = ""
        target_path = target
        if "#" in target:
            target_path, anchor = target.split("#", 1)
            anchor = "#" + anchor

        if target_path.lower().endswith(".md"):
            abs_target = os.path.abspath(os.path.join(cur_src_dir, target_path))
            dest_html_rel = manifest.source_to_dest.get(abs_target)

            if not dest_html_rel:
                target_fname = os.path.basename(target_path)
                for d in manifest.docs:
                    if d["filename"].lower() == target_fname.lower():
                        dest_html_rel = d["rel_html_path"]
                        break

            if dest_html_rel:
                if cur_html_dir:
                    new_rel = os.path.relpath(dest_html_rel, cur_html_dir).replace("\\", "/")
                else:
                    new_rel = dest_html_rel.replace("\\", "/")
                return f"[{link_text}]({new_rel}{anchor})"
            else:
                new_target = re.sub(r'\.md$', '.html', target_path, flags=re.IGNORECASE)
                return f"[{link_text}]({new_target}{anchor})"

        return full_match

    content = link_pattern.sub(replace_link, content)

    # ── Step C: Transform Mermaid Diagram Code Blocks ────────────────────────
    # Matches ```mermaid ... ``` blocks
    mermaid_pattern = re.compile(r'```mermaid\s*\n(.*?)\n```', re.DOTALL | re.IGNORECASE)

    def replace_mermaid(match):
        diagram_code = match.group(1).strip()
        # Escaped placeholder or raw container that won't get mangled by python-markdown
        return f'<div class="mermaid-diagram-card"><div class="mermaid-badge">📊 Interactive Diagram</div><div class="mermaid">\n{html.escape(diagram_code)}\n</div></div>'

    content = mermaid_pattern.sub(replace_mermaid, content)

    return content

def get_theme_css():
    return """
:root {
  --bg-body: #0b1120;
  --bg-surface: #1e293b;
  --bg-sidebar: #0f172a;
  --bg-right-panel: #0f172a;
  --border: #334155;
  --text-main: #f8fafc;
  --text-muted: #94a3b8;
  --accent: #38bdf8;
  --accent-hover: #0284c7;
  --accent-glow: rgba(56, 189, 248, 0.12);
  --code-bg: #090e17;
  --card-bg: #1e293b;
  --table-stripe: #152136;
  --right-panel-width: 280px;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  background-color: var(--bg-body);
  color: var(--text-main);
  line-height: 1.6;
  display: flex;
  height: 100vh;
  overflow: hidden;
}
a { color: var(--accent); text-decoration: none; transition: color 0.15s; }
a:hover { color: #7dd3fc; text-decoration: underline; }

/* ── LEFT SIDEBAR ───────────────────────────────────────────── */
#sidebar {
  width: 320px;
  min-width: 280px;
  background-color: var(--bg-sidebar);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  height: 100%;
}
.sidebar-header {
  padding: 20px;
  border-bottom: 1px solid var(--border);
}
.project-branding {
  display: flex;
  align-items: center;
  gap: 10px;
}
.project-title {
  font-size: 1.15rem;
  font-weight: 700;
  color: #fff;
  letter-spacing: -0.02em;
}
.version-tag {
  font-size: 0.72rem;
  background: var(--accent-glow);
  color: var(--accent);
  border: 1px solid rgba(56, 189, 248, 0.3);
  padding: 2px 8px;
  border-radius: 9999px;
  font-weight: 600;
}
.search-wrapper {
  margin-top: 14px;
  position: relative;
}
.search-input {
  width: 100%;
  padding: 9px 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  color: var(--text-main);
  font-size: 0.88rem;
  outline: none;
}
.search-input:focus {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-glow);
}
.search-dropdown {
  display: none;
  position: absolute;
  top: 100%;
  left: 0;
  right: 0;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  margin-top: 6px;
  max-height: 380px;
  overflow-y: auto;
  z-index: 1000;
  box-shadow: 0 10px 30px rgba(0,0,0,0.6);
}
.search-dropdown.visible { display: block; }
.search-dropdown a {
  display: block;
  padding: 10px 14px;
  color: var(--text-main);
  border-bottom: 1px solid var(--border);
  font-size: 0.88rem;
}
.search-dropdown a:hover {
  background: var(--accent-glow);
  text-decoration: none;
}

.sidebar-nav {
  flex: 1;
  overflow-y: auto;
  padding: 14px 10px;
}
.nav-section-title {
  font-size: 0.75rem;
  text-transform: uppercase;
  font-weight: 700;
  color: var(--text-muted);
  margin: 16px 10px 6px;
  letter-spacing: 0.05em;
}
.nav-link {
  display: block;
  padding: 7px 12px;
  border-radius: 6px;
  margin-bottom: 2px;
  font-size: 0.88rem;
  color: var(--text-muted);
  transition: all 0.15s;
  text-decoration: none;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.nav-link:hover {
  background: var(--bg-surface);
  color: var(--text-main);
  text-decoration: none;
}
.nav-link.active {
  background: var(--accent-glow);
  color: var(--accent);
  font-weight: 600;
  border-left: 3px solid var(--accent);
}

.nav-group-header {
  font-size: 0.72rem;
  font-weight: 800;
  text-transform: uppercase;
  color: var(--accent);
  letter-spacing: 0.08em;
  margin: 18px 10px 6px;
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  user-select: none;
}
.nav-group-header:hover {
  color: #7dd3fc;
}
.nav-group-header .toggle-icon {
  transition: transform 0.2s;
  font-size: 0.6rem;
}
.nav-group-header.collapsed .toggle-icon {
  transform: rotate(-90deg);
}
.nav-group-content {
  overflow: hidden;
  transition: max-height 0.3s ease;
}
.nav-group-content.collapsed {
  max-height: 0 !important;
}
.nav-group-desc {
  font-size: 0.72rem;
  color: var(--text-muted);
  margin: 0 10px 6px;
  font-style: italic;
  opacity: 0.8;
}
.nav-divider {
  height: 1px;
  background: var(--border);
  margin: 16px 10px 10px;
  opacity: 0.6;
}

/* ── MAIN CONTAINER ─────────────────────────────────────────── */
#main-container {
  flex: 1;
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
  background: var(--bg-body);
}
.top-nav {
  padding: 14px 36px;
  border-bottom: 1px solid var(--border);
  background: rgba(15, 23, 42, 0.6);
  backdrop-filter: blur(8px);
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 0.85rem;
  color: var(--text-muted);
  flex-shrink: 0;
}
.breadcrumbs { display: flex; align-items: center; gap: 8px; }
.breadcrumbs span { color: var(--border); }
.top-actions a {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  color: var(--text-main);
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 0.82rem;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.top-actions a:hover {
  border-color: var(--accent);
  text-decoration: none;
}

/* ── CONTENT AREA (main + right panel) ──────────────────────── */
#content-area {
  display: flex;
  flex: 1;
  overflow: hidden;
}

.content-wrapper {
  flex: 1;
  max-width: 960px;
  width: 100%;
  margin: 0 auto;
  padding: 40px 36px 80px;
  overflow-y: auto;
}
.doc-article h1 { font-size: 2.2rem; font-weight: 800; margin-bottom: 16px; color: #fff; line-height: 1.25; border-bottom: 1px solid var(--border); padding-bottom: 14px; }
.doc-article h2 { font-size: 1.5rem; font-weight: 700; margin: 36px 0 14px; color: #f1f5f9; border-bottom: 1px solid rgba(51, 65, 85, 0.4); padding-bottom: 8px; }
.doc-article h3 { font-size: 1.2rem; font-weight: 600; margin: 26px 0 10px; color: var(--accent); }
.doc-article h4 { font-size: 1.05rem; font-weight: 600; margin: 20px 0 8px; color: #e2e8f0; }
.doc-article p { margin-bottom: 16px; font-size: 0.98rem; color: #cbd5e1; }

.doc-article ul, .doc-article ol { margin: 10px 0 18px 24px; color: #cbd5e1; }
.doc-article li { margin-bottom: 6px; }

/* Images and figures */
.doc-article img {
  max-width: 100%;
  height: auto;
  border-radius: 8px;
  margin: 18px auto;
  display: block;
  border: 1px solid var(--border);
  box-shadow: 0 8px 24px rgba(0,0,0,0.4);
}

/* Mermaid interactive diagram card */
.mermaid-diagram-card {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  margin: 24px 0;
  padding: 20px;
  overflow-x: auto;
  box-shadow: 0 4px 16px rgba(0,0,0,0.25);
}
.mermaid-badge {
  font-size: 0.72rem;
  font-weight: 700;
  text-transform: uppercase;
  color: var(--accent);
  letter-spacing: 0.05em;
  margin-bottom: 14px;
}
.mermaid {
  display: flex;
  justify-content: center;
  text-align: center;
}

.doc-article blockquote {
  border-left: 4px solid var(--accent);
  background: var(--accent-glow);
  padding: 12px 18px;
  margin: 18px 0;
  border-radius: 0 8px 8px 0;
  color: #e2e8f0;
}

.doc-article pre {
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 16px;
  margin: 18px 0;
  overflow-x: auto;
  font-family: 'Fira Code', Consolas, Monaco, monospace;
  font-size: 0.9rem;
}
.doc-article code {
  font-family: 'Fira Code', Consolas, Monaco, monospace;
  font-size: 0.88em;
  background: rgba(51, 65, 85, 0.5);
  padding: 2px 6px;
  border-radius: 4px;
  color: #38bdf8;
}
.doc-article pre code {
  background: transparent;
  padding: 0;
  color: #e2e8f0;
}

.doc-article table {
  width: 100%;
  border-collapse: collapse;
  margin: 20px 0;
  font-size: 0.92rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: hidden;
}
.doc-article th {
  background: #1e293b;
  color: #fff;
  font-weight: 600;
  text-align: left;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
}
.doc-article td {
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
  color: #cbd5e1;
}
.doc-article tr:nth-child(even) { background-color: var(--table-stripe); }
.doc-article tr:hover { background-color: rgba(56, 189, 248, 0.05); }

.wiki-header-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 24px;
  padding-bottom: 14px;
  border-bottom: 1px solid rgba(51, 65, 85, 0.5);
}
.wiki-meta-label {
  font-size: 0.82rem;
  color: var(--text-muted);
}
.group-badge {
  font-size: 0.72rem;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 6px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  background: var(--accent-glow);
  color: var(--accent);
  border: 1px solid rgba(56, 189, 248, 0.3);
}

/* ── RIGHT PANEL ────────────────────────────────────────────── */
#right-panel {
  width: var(--right-panel-width);
  min-width: 240px;
  background: var(--bg-right-panel);
  border-left: 1px solid var(--border);
  padding: 28px 18px;
  overflow-y: auto;
  flex-shrink: 0;
  transition: width 0.3s ease, opacity 0.3s ease;
}
#right-panel.hidden {
  width: 0;
  min-width: 0;
  padding: 0;
  border-left: none;
  overflow: hidden;
  opacity: 0;
}
.rp-header {
  font-size: 0.72rem;
  font-weight: 800;
  text-transform: uppercase;
  color: var(--accent);
  letter-spacing: 0.08em;
  margin-bottom: 14px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.rp-group-title {
  font-size: 1rem;
  font-weight: 700;
  color: #fff;
  margin-bottom: 6px;
}
.rp-group-desc {
  font-size: 0.82rem;
  color: var(--text-muted);
  margin-bottom: 18px;
  line-height: 1.5;
}
.rp-topic-link {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-radius: 6px;
  margin-bottom: 3px;
  font-size: 0.88rem;
  color: var(--text-muted);
  transition: all 0.15s;
  text-decoration: none;
}
.rp-topic-link:hover {
  background: var(--bg-surface);
  color: var(--text-main);
  text-decoration: none;
}
.rp-topic-link.active {
  background: var(--accent-glow);
  color: var(--accent);
  font-weight: 600;
}
.rp-topic-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--border);
  flex-shrink: 0;
}
.rp-topic-link.active .rp-topic-dot {
  background: var(--accent);
  box-shadow: 0 0 6px var(--accent);
}
.rp-divider {
  height: 1px;
  background: var(--border);
  margin: 16px 0;
  opacity: 0.5;
}

/* Card grid for dashboard index */
.card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 18px;
  margin-top: 24px;
}
.feature-card {
  background: var(--card-bg);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 20px;
  transition: all 0.2s ease;
  display: flex;
  flex-direction: column;
}
.feature-card:hover {
  border-color: var(--accent);
  transform: translateY(-2px);
  box-shadow: 0 6px 20px rgba(0,0,0,0.3);
  text-decoration: none;
}
.feature-card h4 { font-size: 1.05rem; font-weight: 600; color: #fff; margin-bottom: 8px; }
.feature-card p { font-size: 0.88rem; color: var(--text-muted); margin-bottom: 12px; flex: 1; }
.feature-card .card-cat { font-size: 0.75rem; text-transform: uppercase; font-weight: 700; color: var(--accent); }

/* Group section card on index */
.group-section-card {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 24px;
  margin-bottom: 28px;
}
.group-section-card h3 {
  font-size: 1.2rem;
  font-weight: 700;
  color: #fff;
  margin-bottom: 6px;
}
.group-section-card .group-desc {
  font-size: 0.88rem;
  color: var(--text-muted);
  margin-bottom: 16px;
}

@media (max-width: 1200px) {
  #right-panel {
    width: 0;
    min-width: 0;
    padding: 0;
    border-left: none;
    overflow: hidden;
    opacity: 0;
  }
}

@media print {
  body { height: auto; overflow: visible; display: block; background: #fff; color: #000; }
  #sidebar, .top-nav, #right-panel { display: none; }
  .content-wrapper { max-width: 100%; padding: 0; }
  .doc-article h1, .doc-article h2, .doc-article h3 { color: #000; }
  .doc-article p, .doc-article td, .doc-article li { color: #222; }
}
"""

def get_search_script(rel_prefix=""):
    return f"""
<script>
window.SEARCH_INDEX = window.SEARCH_INDEX || [];

function escapeHtml(s) {{
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}}

function runSearch(q) {{
  const dropdown = document.getElementById("search-dropdown");
  if (!dropdown) return;
  if (!q || q.trim().length < 2) {{
    dropdown.innerHTML = "";
    dropdown.classList.remove("visible");
    return;
  }}
  const query = q.toLowerCase().trim();
  const hits = window.SEARCH_INDEX.filter(item => 
    item.title.toLowerCase().includes(query) || 
    (item.summary && item.summary.toLowerCase().includes(query)) ||
    (item.category && item.category.toLowerCase().includes(query))
  ).slice(0, 15);

  if (!hits.length) {{
    dropdown.innerHTML = '<div style="padding:12px; color:var(--text-muted); font-size:0.85rem;">No matching documents</div>';
    dropdown.classList.add("visible");
    return;
  }}

  dropdown.innerHTML = hits.map(h => 
    `<a href="{rel_prefix}${{encodeURI(h.url)}}">
      <div style="font-weight:600;">\U0001f4c4 ${{escapeHtml(h.title)}}</div>
      <div style="font-size:0.75rem; color:var(--text-muted); margin-top:2px;">${{escapeHtml(h.category)}}</div>
    </a>`
  ).join("");
  dropdown.classList.add("visible");
}}

// Sidebar group toggle
function toggleGroup(el) {{
  el.classList.toggle("collapsed");
  const content = el.nextElementSibling;
  if (content && content.classList.contains("nav-group-content")) {{
    content.classList.toggle("collapsed");
  }}
}}
</script>
<script type="module">
  import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.esm.min.mjs';
  mermaid.initialize({{ startOnLoad: true, theme: 'dark', securityLevel: 'strict' }});
</script>
"""

def render_right_panel(doc, manifest, rel_prefix=""):
    """Renders the right-side related topics panel based on the document's group membership."""
    group_key = doc.get("group_key")
    group_title = doc.get("group_title", "")
    cur_html_dir = os.path.dirname(doc["rel_html_path"])

    # Find the group definition for description
    group_desc = ""
    group_topics = []
    for g in manifest.sidepanel_groups:
        if g["key"] == group_key:
            group_desc = g.get("description", "")
            group_topics = g.get("topics", [])
            break

    if not group_key or group_key == "__other__":
        # For "Other Concepts", list all other concept docs as related
        other_docs = manifest.group_docs.get("__other__", [])
        if len(other_docs) <= 1:
            return '<aside id="right-panel" class="hidden"></aside>'
        
        panel_html = '<aside id="right-panel">\n'
        panel_html += '<div class="rp-header">\U0001f517 Related Concepts</div>\n'
        panel_html += '<div class="rp-group-title">Other Concepts</div>\n'
        panel_html += '<div class="rp-group-desc">Additional domain concepts and documentation.</div>\n'
        panel_html += '<div class="rp-divider"></div>\n'

        for d in other_docs:
            is_active = (d["rel_html_path"] == doc["rel_html_path"])
            href = os.path.relpath(d["rel_html_path"], cur_html_dir).replace("\\", "/") if cur_html_dir else d["rel_html_path"]
            active_cls = " active" if is_active else ""
            panel_html += f'<a href="{href}" class="rp-topic-link{active_cls}"><span class="rp-topic-dot"></span> {html.escape(d["title"])}</a>\n'

        panel_html += '</aside>\n'
        return panel_html

    # Build right panel for a group
    group_doc_list = manifest.group_docs.get(group_key, [])
    if not group_doc_list:
        return '<aside id="right-panel" class="hidden"></aside>'

    panel_html = '<aside id="right-panel">\n'
    panel_html += '<div class="rp-header">\U0001f517 Related Topics</div>\n'
    panel_html += f'<div class="rp-group-title">{html.escape(group_title)}</div>\n'
    if group_desc:
        panel_html += f'<div class="rp-group-desc">{html.escape(group_desc)}</div>\n'
    panel_html += '<div class="rp-divider"></div>\n'

    for d in group_doc_list:
        is_active = (d["rel_html_path"] == doc["rel_html_path"])
        href = os.path.relpath(d["rel_html_path"], cur_html_dir).replace("\\", "/") if cur_html_dir else d["rel_html_path"]
        active_cls = " active" if is_active else ""
        panel_html += f'<a href="{href}" class="rp-topic-link{active_cls}"><span class="rp-topic-dot"></span> {html.escape(d["title"])}</a>\n'

    panel_html += '</aside>\n'
    return panel_html


def render_sidebar(manifest, active_rel_path, rel_prefix=""):
    """Renders the left sidebar with sidepanel groups in priority order, then other categories."""

    # Build lookup of which docs belong to which sidepanel group
    group_doc_lookup = {}  # group_key -> list of docs
    non_group_categories = {}  # category -> list of docs
    
    for doc in manifest.docs:
        gk = doc.get("group_key")
        if gk and gk != "__other__":
            if gk not in group_doc_lookup:
                group_doc_lookup[gk] = []
            group_doc_lookup[gk].append(doc)
        else:
            cat = doc["category"]
            if cat not in non_group_categories:
                non_group_categories[cat] = []
            non_group_categories[cat].append(doc)

    sidebar_html = f"""
<aside id="sidebar">
  <div class="sidebar-header">
    <div class="project-branding">
      <div class="project-title">\U0001f4da {html.escape(manifest.project_name)}</div>
      <span class="version-tag">v{html.escape(manifest.version)}</span>
    </div>
    <div class="search-wrapper">
      <input type="text" class="search-input" placeholder="Search documentation..."
             oninput="runSearch(this.value)" onfocus="runSearch(this.value)"
             onblur="setTimeout(()=>document.getElementById('search-dropdown').classList.remove('visible'),250)">
      <div id="search-dropdown" class="search-dropdown"></div>
    </div>
  </div>
  <nav class="sidebar-nav">
    <a href="{rel_prefix}index.html" class="nav-link{' active' if active_rel_path == 'index.html' else ''}">
      \U0001f3e0 <strong>Overview Dashboard</strong>
    </a>
"""
    if getattr(manifest, "has_graph_map", False):
        sidebar_html += f"""    <a href="{rel_prefix}graph.html" class="nav-link{' active' if active_rel_path == 'graph.html' else ''}">
      \U0001f5fa\ufe0f <strong>Knowledge Graph Map</strong>
    </a>
"""
    # ── SIDEPANEL GROUPS (in priority order) ──
    for group in manifest.sidepanel_groups:
        gk = group["key"]
        gt = group["title"]
        gd = group.get("description", "")
        docs_in_group = group_doc_lookup.get(gk, [])

        if not docs_in_group:
            continue

        sidebar_html += f'<div class="nav-group-header" onclick="toggleGroup(this)"><span class="toggle-icon">▼</span> {html.escape(gt)}</div>\n'
        sidebar_html += '<div class="nav-group-content">\n'
        if gd:
            sidebar_html += f'<div class="nav-group-desc">{html.escape(gd)}</div>\n'
        for doc in docs_in_group:
            is_active = (doc["rel_html_path"] == active_rel_path)
            href = f"{rel_prefix}{doc['rel_html_path']}"
            sidebar_html += f'<a href="{href}" class="nav-link{" active" if is_active else ""}" title="{html.escape(doc["title"])}">{html.escape(doc["title"])}</a>\n'
        sidebar_html += '</div>\n'

    # ── DIVIDER ──
    if non_group_categories:
        sidebar_html += '<div class="nav-divider"></div>\n'

    # ── OTHER CATEGORIES (Features, Other Concepts, Architecture, etc.) ──
    for cat_name, cat_docs in sorted(non_group_categories.items()):
        sidebar_html += f'<div class="nav-section-title">{html.escape(cat_name)}</div>\n'
        for doc in cat_docs:
            is_active = (doc["rel_html_path"] == active_rel_path)
            href = f"{rel_prefix}{doc['rel_html_path']}"
            sidebar_html += f'<a href="{href}" class="nav-link{" active" if is_active else ""}" title="{html.escape(doc["title"])}">{html.escape(doc["title"])}</a>\n'

    sidebar_html += """
  </nav>
</aside>
"""
    return sidebar_html

def render_page(title, body_content, manifest, active_rel_path, category=None, doc=None):
    depth = active_rel_path.count("/")
    rel_prefix = "../" * depth if depth > 0 else ""

    sidebar = render_sidebar(manifest, active_rel_path, rel_prefix)
    search_script = get_search_script(rel_prefix)

    # Render right panel if doc has group context
    right_panel = ""
    if doc and doc.get("group_key"):
        right_panel = render_right_panel(doc, manifest, rel_prefix)
    else:
        right_panel = '<aside id="right-panel" class="hidden"></aside>'

    cat_crumb = f'<span>/</span> <span>{html.escape(category)}</span>' if category else ""

    # Group badge for wiki header
    wiki_meta_banner = ""
    if doc and doc.get("group_title"):
        wiki_meta_banner = f"""
        <div class="wiki-header-meta">
          <span class="group-badge">{html.escape(doc['group_title'])}</span>
          <span class="wiki-meta-label">Topic Documentation</span>
        </div>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html.escape(title)} - {html.escape(manifest.project_name)}</title>
  <link rel="stylesheet" href="{rel_prefix}assets/style.css">
  <script src="{rel_prefix}assets/search_index.js"></script>
</head>
<body>
  {sidebar}
  <div id="main-container">
    <header class="top-nav">
      <div class="breadcrumbs">
        <a href="{rel_prefix}index.html">\U0001f3e0 Home</a>
        {cat_crumb}
        <span>/</span>
        <strong>{html.escape(title)}</strong>
      </div>
      <div class="top-actions">
        <a href="javascript:window.print()">\U0001f5b6 Print / PDF</a>
      </div>
    </header>
    <div id="content-area">
      <main class="content-wrapper">
        <article class="doc-article">
          {wiki_meta_banner}
          {body_content}
        </article>
      </main>
      {right_panel}
    </div>
  </div>
  {search_script}
</body>
</html>
"""

def generate_html_portal(cfg, output_dir=None, version=None):
    out_dir = output_dir or getattr(cfg, "exported_html_dir", "artifacts/exported_html")
    os.makedirs(out_dir, exist_ok=True)

    manifest = DocManifest(cfg, version_override=version)
    docs = manifest.collect_docs()

    # Load Knowledge Graph payload for interactive visual map if available
    from okfgraph.docs.export.graph_map import load_graph_payload, write_graph_map_page
    kg_path = getattr(cfg, "knowledge_graph_json", None)
    graph_payload = load_graph_payload(kg_path) if kg_path else None
    if graph_payload:
        manifest.has_graph_map = True
        manifest.graph_stats = {
            "total_nodes": graph_payload["total_nodes"],
            "total_edges": graph_payload["total_edges"],
        }

    if not docs and not graph_payload:
        print(f"[!] No markdown documentation files or knowledge graph found to export.")
        return 0

    print(f"[*] Discovered {len(docs)} markdown files across categories.")

    assets_dir = os.path.join(out_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)
    with open(os.path.join(assets_dir, "style.css"), "w", encoding="utf-8") as f:
        f.write(get_theme_css())

    md_extensions = [
        'extra',
        'fenced_code',
        'tables',
        'admonition',
        'toc'
    ]

    search_records = []

    for doc in docs:
        dest_path = os.path.join(out_dir, doc["rel_html_path"])
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

        # Process images, links, and diagrams
        processed_md = process_images_and_links(doc["content"], doc, manifest, out_dir)

        # Convert to HTML and sanitize dangerous raw tags/handlers
        from okfgraph.core.security import sanitize_rendered_html
        body_html = sanitize_rendered_html(markdown.markdown(processed_md, extensions=md_extensions))

        # Render complete layout
        page_html = render_page(
            title=doc["title"],
            body_content=body_html,
            manifest=manifest,
            active_rel_path=doc["rel_html_path"],
            category=doc["category"],
            doc=doc,
        )

        with open(dest_path, "w", encoding="utf-8") as f:
            f.write(page_html)

        search_records.append({
            "title": doc["title"],
            "url": doc["rel_html_path"],
            "category": doc["category"],
            "summary": doc["summary"],
            "group": doc.get("group_key"),
        })

    with open(os.path.join(assets_dir, "search_index.js"), "w", encoding="utf-8") as f:
        f.write("window.SEARCH_INDEX = ")
        serialized_idx = json.dumps(search_records, indent=2, ensure_ascii=False).replace("</", "<\\/")
        f.write(serialized_idx)
        f.write(";\n")

    # ── Build index page ─────────────────────────────────────────────────────
    # Group cards by sidepanel groups
    index_body = f"""
<h1>{html.escape(manifest.project_name)} Documentation</h1>
<p style="font-size:1.1rem; color:var(--text-muted); margin-bottom:24px;">
  Version <strong>{html.escape(manifest.version)}</strong> &bull; Total documents: <strong>{len(docs)}</strong> across <strong>{len(set(d['category'] for d in docs))}</strong> sections.
</p>
"""
    if graph_payload:
        index_body += f"""
<div class="group-section-card" style="margin-bottom:24px;">
  <h3>\U0001f5fa\ufe0f Interactive Knowledge Graph Map</h3>
  <div class="group-desc">Visually explore <strong>{graph_payload['total_nodes']}</strong> nodes and <strong>{graph_payload['total_edges']}</strong> semantic connections across business rules, tickets, entities, and source code.</div>
  <div style="margin-top:14px;">
    <a href="graph.html" class="feature-card" style="display:inline-block; min-width:280px;">
      <div class="card-cat">GraphRAG Visualizer</div>
      <h4>Open Interactive Graph Map</h4>
      <p>Pan, zoom, filter by node or edge type, search symbols, and inspect 1-hop / 2-hop neighborhoods.</p>
      <div style="font-size:0.85rem; color:var(--accent); font-weight:600;">Launch Graph Explorer &rarr;</div>
    </a>
  </div>
</div>
"""

    # Show each sidepanel group as a section with cards
    for group in manifest.sidepanel_groups:
        gk = group["key"]
        gt = group["title"]
        gd = group.get("description", "")
        group_docs_list = manifest.group_docs.get(gk, [])
        if not group_docs_list:
            continue

        index_body += f"""
<div class="group-section-card">
  <h3>{html.escape(gt)}</h3>
  {"<div class='group-desc'>" + html.escape(gd) + "</div>" if gd else ""}
  <div class="card-grid">
"""
        for doc in group_docs_list:
            index_body += f"""
    <a href="{doc['rel_html_path']}" class="feature-card">
      <div class="card-cat">{html.escape(gt)}</div>
      <h4>{html.escape(doc['title'])}</h4>
      <p>{html.escape(doc['summary'])}</p>
      <div style="font-size:0.8rem; color:var(--accent);">Read documentation &rarr;</div>
    </a>
"""
        index_body += "  </div>\n</div>\n"

    # Other categories (flat concepts, features, etc.)
    non_group_docs = [d for d in docs if not d.get("group_key") or d.get("group_key") == "__other__"]
    if non_group_docs:
        # Group by category
        other_cats = {}
        for d in non_group_docs:
            cat = d["category"]
            if cat not in other_cats:
                other_cats[cat] = []
            other_cats[cat].append(d)

        for cat_name, cat_docs in sorted(other_cats.items()):
            index_body += f"""
<h2 style="margin: 36px 0 16px; font-size: 1.4rem; color: #fff;">\U0001f4c1 {html.escape(cat_name)}</h2>
<div class="card-grid">
"""
            for doc in cat_docs:
                index_body += f"""
  <a href="{doc['rel_html_path']}" class="feature-card">
    <div class="card-cat">{html.escape(doc['category'])}</div>
    <h4>{html.escape(doc['title'])}</h4>
    <p>{html.escape(doc['summary'])}</p>
    <div style="font-size:0.8rem; color:var(--accent);">Read documentation &rarr;</div>
  </a>
"""
            index_body += "</div>\n"

    index_page = render_page(
        title="Overview",
        body_content=index_body,
        manifest=manifest,
        active_rel_path="index.html",
        category=None,
        doc=None,
    )

    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page)

    if graph_payload:
        graph_sidebar = render_sidebar(manifest, "graph.html", "")
        graph_search = get_search_script("")
        write_graph_map_page(out_dir, graph_payload, manifest, graph_sidebar, graph_search)
        print(
            f"[+] Generated interactive Knowledge Graph map: {os.path.join(out_dir, 'graph.html')} "
            f"({graph_payload['shown_nodes']} nodes, {graph_payload['shown_edges']} edges)"
        )

    print(f"[+] Successfully exported HTML documentation portal to: {out_dir}")
    print(f"    Open in browser: file:///{os.path.abspath(os.path.join(out_dir, 'index.html')).replace(chr(92), '/')}")
    return out_dir


# Alias for backward and intuitive compatibility
export_html_portal = generate_html_portal

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Export Markdown docs to linked HTML site.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--output", help="Optional output directory override")
    parser.add_argument("--version", help="Optional documentation version tag")
    args = parser.parse_args()

    cfg = load_config(args.project)
    generate_html_portal(cfg, output_dir=args.output, version=args.version)
