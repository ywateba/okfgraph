import json
import os
import re
import html
import argparse
from datetime import datetime
from config import load_config

PROJECT_KEY = "FP"
KB_FILE = None
DOCS_DIR = None

def esc(text):
    if not text: return ""
    return html.escape(str(text)).replace("\n", "<br>")

def safe_filename(name):
    return re.sub(r'[^a-zA-Z0-9_\-]', '_', name)

def write_css():
    css = """
    :root {
      --bg-primary: #0f172a;
      --bg-surface: #1e293b;
      --bg-sidebar: #0b1329;
      --border-color: #334155;
      --text-main: #f8fafc;
      --text-muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0284c7;
      --accent-glow: rgba(56, 189, 248, 0.15);
      --card-bg: #1e293b;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; background-color: var(--bg-primary); color: var(--text-main); display: flex; height: 100vh; overflow: hidden; }
    
    #sidebar { width: 340px; min-width: 300px; background-color: var(--bg-sidebar); border-right: 1px solid var(--border-color); display: flex; flex-direction: column; height: 100%; }
    #main-content { flex: 1; display: flex; flex-direction: column; height: 100%; overflow-y: auto; padding: 40px; background: var(--bg-primary); }
    
    .sidebar-header { padding: 20px; border-bottom: 1px solid var(--border-color); }
    .project-title { font-size: 1.25rem; font-weight: 700; color: var(--accent); }
    .search-box { margin-top: 15px; position: relative; }
    .search-box input { width: 100%; padding: 10px 14px; background: var(--bg-surface); border: 1px solid var(--border-color); border-radius: 8px; color: var(--text-main); font-size: 0.9rem; outline: none; }
    .search-box input:focus { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-glow); }
    #search-results { display: none; position: absolute; top: 100%; left: 0; right: 0; background: var(--bg-surface); border: 1px solid var(--border-color); border-radius: 8px; margin-top: 8px; max-height: 400px; overflow-y: auto; z-index: 1000; box-shadow: 0 10px 25px rgba(0,0,0,0.5); }
    #search-results.visible { display: block; }
    #search-results a { display: block; padding: 12px; color: var(--text-main); text-decoration: none; border-bottom: 1px solid var(--border-color); font-size: 0.9rem; }
    #search-results a:hover { background: var(--accent-glow); }
    
    .sidebar-list { flex: 1; overflow-y: auto; padding: 10px; }
    .nav-group-title { font-size: 0.75rem; text-transform: uppercase; font-weight: 700; color: var(--text-muted); margin: 20px 10px 8px; letter-spacing: 0.05em; }
    .nav-item { padding: 8px 12px; border-radius: 6px; margin-bottom: 2px; cursor: pointer; display: flex; flex-direction: column; font-size: 0.9rem; color: var(--text-muted); transition: background 0.15s, color 0.15s; text-decoration: none; line-height: 1.4; }
    .nav-item:hover { background: var(--bg-surface); color: var(--text-main); }
    .nav-item.active { background: var(--accent-glow); color: var(--accent); font-weight: 600; border-left: 3px solid var(--accent); }
    
    .page-header { margin-bottom: 30px; padding-bottom: 20px; border-bottom: 1px solid var(--border-color); }
    h1 { font-size: 2rem; font-weight: 700; margin-bottom: 8px; }
    .subtitle { color: var(--text-muted); font-size: 1.1rem; }
    
    .kb-section { margin-bottom: 30px; background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 12px; padding: 24px; }
    .kb-section h3 { font-size: 1.25rem; font-weight: 600; margin-bottom: 16px; color: var(--accent); border-bottom: 1px solid var(--border-color); padding-bottom: 8px; }
    .kb-section h4 { font-size: 1.05rem; font-weight: 600; margin: 20px 0 10px; color: var(--text-main); }
    .section-content { font-size: 0.95rem; line-height: 1.7; color: var(--text-muted); margin-bottom: 16px; }
    
    .badge-container { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
    .badge { padding: 4px 10px; border-radius: 12px; font-size: 0.8rem; font-weight: 600; display: inline-block; }
    .stream-badge { background: #312e81; color: #a5b4fc; border: 1px solid #4338ca; }
    .type-badge { background: #064e3b; color: #34d399; border: 1px solid #047857; }
    .role-badge { background: #701a75; color: #f0abfc; border: 1px solid #a21caf; }
    
    
    .kb-formula { display: block; background: #090d16; border: 1px solid var(--border-color); border-radius: 6px; padding: 16px; margin: 16px 0; font-family: 'Fira Code', monospace; font-size: 0.9rem; color: #a5b4fc; overflow-x: auto; }
    
    .search-page-results { margin-top: 24px; }
    .search-result-item { padding: 20px; border: 1px solid var(--border-color); border-radius: 12px; margin-bottom: 16px; background: var(--card-bg); transition: all 0.2s ease; }
    .search-result-item h3 { font-size: 1.1rem; font-weight: 600; margin-bottom: 8px; color: var(--accent); }
    .search-result-item p { font-size: 0.95rem; color: var(--text-muted); margin: 0; line-height: 1.6; }
    .search-result-item:hover { border-color: var(--accent); box-shadow: 0 4px 20px rgba(0,0,0,0.2); }
    
    ul { margin-left: 20px; }
    li { margin-bottom: 8px; }
    """
    css_dir = os.path.join(DOCS_DIR, "css")
    os.makedirs(css_dir, exist_ok=True)
    with open(os.path.join(css_dir, "style.css"), "w", encoding="utf-8") as f:
        f.write(css)

def create_formatter():
    import re
    import html
    eq_pattern = re.compile(r'\b([A-Za-z0-9_]+)\s*=\s*([A-Za-z0-9_\.\(\)]+(?:\s*[\+\-\*\/]\s*[A-Za-z0-9_\.\(\)]+)*)\b')
    
    def format_text(text):
        if not text: return ""
        escaped_text = html.escape(text)
        
        formulas = []
        def formula_repl(m):
            idx = len(formulas)
            formulas.append(m.group(0))
            return f"__FORMULA_{idx}__"
            
        escaped_text = eq_pattern.sub(formula_repl, escaped_text)
        
        lines = escaped_text.split('\n')
        in_list = False
        out_lines = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("- ") or stripped.startswith("* "):
                if not in_list:
                    out_lines.append('<ul style="margin-top:8px; margin-bottom:8px;">')
                    in_list = True
                out_lines.append(f'<li>{stripped[2:]}</li>')
            else:
                if in_list:
                    out_lines.append('</ul>')
                    in_list = False
                if stripped:
                    out_lines.append(line + "<br>")
                else:
                    out_lines.append("<br>")
        if in_list:
            out_lines.append('</ul>')
            
        html_text = "".join(out_lines)
            
        for idx, form in enumerate(formulas):
            html_text = html_text.replace(f"__FORMULA_{idx}__", f'<span class="kb-formula">{form}</span>')
        return html_text
    return format_text

def render_sidebar(kb, active_id, rel_prefix=""):
    epics = [f for f in kb["features"] if f["type"] == "epic"]
    comps = [f for f in kb["features"] if f["type"] == "component"]
    batches = [f for f in kb["features"] if f["type"] == "batch"]
    
    streams_dict = {}
    for f in kb["features"]:
        for stream in f.get("streams", []):
            if stream not in streams_dict:
                streams_dict[stream] = []
            streams_dict[stream].append(f)

    html_out = f"""<aside id="sidebar">
  <div class="sidebar-header">
    <div class="project-title">\U0001f4d8 {esc(PROJECT_KEY)} Knowledge Base</div>
    <div class="search-box">
      <form action="{rel_prefix}search.html" method="GET" style="margin:0; padding:0;">
        <input type="text" name="q" id="searchInput" placeholder="Search features..." oninput="doSearch(this.value)" onfocus="doSearch(this.value)" onblur="setTimeout(()=>document.getElementById('search-results').classList.remove('visible'),200)">
      </form>
      <div id="search-results"></div>
    </div>
  </div>
  <div class="sidebar-list">
    <a href="{rel_prefix}index.html" class="nav-item{" active" if active_id=="index" else ""}">\U0001f3e0 Overview</a>
"""
    def render_nav_group(group, label):
        if not group: return ""
        out = f'<div class="nav-group-title">{label}</div>\n'
        for f in sorted(group, key=lambda x: x["title"].lower()):
            cls = "nav-item active" if f["id"] == active_id else "nav-item"
            href = f"{rel_prefix}feature/{safe_filename(f['id'])}.html"
            out += f'<a href="{href}" class="{cls}">\u2728 {esc(f["title"][:50])}</a>\n'
        return out

    for stream_name, group in sorted(streams_dict.items()):
        html_out += render_nav_group(group, f"STREAM: {stream_name.upper()}")

    html_out += render_nav_group(epics, "Epics")
    html_out += render_nav_group(comps, "Components")
    html_out += render_nav_group(batches, "Standalone Features")
    html_out += "</div></aside>"
    return html_out

def search_script(rel_prefix=""):
    return f"""<script src="{rel_prefix}search_index.js"></script>
<script>
function doSearch(q){{
    const el=document.getElementById("search-results");
    if(!q||q.trim().length<2){{el.innerHTML="";el.classList.remove("visible");return}}
    if(typeof window.SEARCH_INDEX === 'undefined') {{
      el.innerHTML='<div style="padding:12px;color:var(--text-muted)">Loading search index...</div>';
      el.classList.add("visible");
      return;
    }}
    const _idx = window.SEARCH_INDEX;
    const words = q.toLowerCase().match(/[a-z0-9]{{3,}}/g) || [q.toLowerCase().trim()];
    const scores = {{}};
    for (const w of words) {{
      const matchedKeys = Object.keys(_idx.idx).filter(k => k.includes(w));
      for (const mk of matchedKeys) {{
        for (const did of _idx.idx[mk]) {{
          scores[did] = (scores[did] || 0) + (w === mk ? 2 : 1);
        }}
      }}
    }}
    const hits = Object.keys(scores).sort((a,b)=>scores[b]-scores[a]).slice(0,20).map(id=>_idx.docs[id]);
    if(!hits.length){{
      const lq = q.toLowerCase();
      const fallbackHits = Object.values(_idx.docs).filter(i=>i.t.toLowerCase().includes(lq)||(i.d&&i.d.toLowerCase().includes(lq))).slice(0,20);
      if(!fallbackHits.length) {{
        el.innerHTML='<div style="padding:12px;color:var(--text-muted)">No results</div>';el.classList.add("visible");return;
      }}
      el.innerHTML=fallbackHits.map(h=>'<a href="{rel_prefix}'+h.u+'">\u2728 '+h.t+'</a>').join("");
      el.classList.add("visible");
      return;
    }}
    el.innerHTML=hits.map(h=>'<a href="{rel_prefix}'+h.u+'">\u2728 '+h.t+'</a>').join("");
    el.classList.add("visible");
}}
</script>"""

def render_sections(sections, formatter):
    html = ""
    for sec in sections:
        html += '<div class="kb-section">\n'
        html += f'<h3>{esc(sec.get("title", ""))}</h3>\n'
        if sec.get("content"):
            html += f'<div class="section-content">{formatter(sec["content"])}</div>\n'
        for sub in sec.get("subsections", []):
            html += f'<h4>{esc(sub.get("title", ""))}</h4>\n'
            if sub.get("content"):
                html += f'<div class="section-content">{formatter(sub["content"])}</div>\n'
        html += '</div>\n'
    return html

def gen_page(kb, active_id, title, content_html, rel_prefix=""):
    html_out = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(title)}</title>
<link rel="stylesheet" href="{rel_prefix}css/style.css">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Fira+Code:wght@400;500&display=swap" rel="stylesheet">
</head>
<body>
{render_sidebar(kb, active_id, rel_prefix)}
<main id="main-content">
{content_html}
</main>
{search_script(rel_prefix)}
</body>
</html>
"""
    return html_out

def gen_index(kb):
    content = f"""<div class="page-header">
  <h1>{esc(PROJECT_KEY)} Knowledge Base</h1>
  <div class="subtitle">Select a feature from the sidebar to view its documentation.</div>
</div>
<div class="kb-section">
  <h3>Overview</h3>
  <div class="section-content">
    This Knowledge Base contains <strong>{len(kb['features'])}</strong> documented features extracted from the ticket system(s). 
    Use the sidebar to navigate through the Epics and Components.
  </div>
</div>
"""
    html = gen_page(kb, "index", f"{PROJECT_KEY} - Overview", content)
    with open(os.path.join(DOCS_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

def gen_feature_pages(kb, formatter):
    feat_dir = os.path.join(DOCS_DIR, "feature")
    os.makedirs(feat_dir, exist_ok=True)

    for f in kb["features"]:
        fname = safe_filename(f["id"])
        
        content = f"""<div class="page-header">
  <h1>\u2728 {esc(f["title"])}</h1>
  <div class="subtitle">{esc(f.get("subtitle", ""))}</div>
"""
        badges = []
        for stream in f.get("streams", []):
            badges.append(f'<span class="badge stream-badge">{esc(stream)}</span>')
        if f.get("feature_type"):
             badges.append(f'<span class="badge type-badge">{esc(f.get("feature_type"))}</span>')
        for r in f.get("user_roles", []):
             badges.append(f'<span class="badge role-badge">{esc(r)}</span>')
             
        if badges:
            content += '<div class="badge-container">' + "".join(badges) + '</div>\n'
            
        content += "</div>\n"

        if f.get("impacted_kpis") or f.get("technical_components"):
            content += '<div class="kb-section" style="padding:16px; background:var(--bg-primary); border-left: 3px solid var(--accent);">'
            if f.get("impacted_kpis"):
                content += f'<div style="margin-bottom:8px;"><strong style="color:var(--text-main);">Impacted KPIs:</strong> <span style="color:var(--text-muted);">{esc(", ".join(f["impacted_kpis"]))}</span></div>'
            if f.get("technical_components"):
                content += f'<div><strong style="color:var(--text-main);">Tech Components:</strong> <span style="color:var(--text-muted);">{esc(", ".join(f["technical_components"]))}</span></div>'
            content += '</div>\n'

        if f.get("definition"):
            content += f'<div class="kb-section"><h3>Definition</h3><div class="section-content">{formatter(f["definition"])}</div></div>\n'

        if f.get("goals"):
            content += '<div class="kb-section"><h3>Goals & Objectives</h3><div class="section-content"><ul>\n'
            for g in f["goals"]:
                content += f'<li>{formatter(g)}</li>\n'
            content += '</ul></div></div>\n'

        if f.get("sections"):
            content += render_sections(f["sections"], formatter)

        html = gen_page(kb, f["id"], f["title"], content, "../")
        with open(os.path.join(feat_dir, f"{fname}.html"), "w", encoding="utf-8") as f_out:
            f_out.write(html)

def gen_search_index(kb):
    docs = {}
    index = {}
    def add_terms(text, doc_id):
        if not text: return
        words = re.findall(r'[a-zA-Z0-9]{3,}', text.lower())
        for word in set(words):
            if word not in index:
                index[word] = []
            if doc_id not in index[word]:
                index[word].append(doc_id)

    for f in kb["features"]:
        doc_id = f"f_{f['id']}"
        docs[doc_id] = {
            "t": f["title"],
            "d": f.get("subtitle", f.get("definition", "")),
            "u": f"feature/{safe_filename(f['id'])}.html",
        }
        add_terms(f["title"] + " " + f.get("definition", ""), doc_id)
        for g in f.get("goals", []): add_terms(g, doc_id)
        for sec in f.get("sections", []):
            add_terms(sec.get("content", ""), doc_id)
            for sub in sec.get("subsections", []):
                add_terms(sub.get("content", ""), doc_id)

    num_docs = len(docs)
    filtered_index = {k: v for k, v in index.items() if len(v) <= max(20, num_docs * 0.5)}

    with open(os.path.join(DOCS_DIR, "search_index.js"), "w", encoding="utf-8") as f:
        f.write("window.SEARCH_INDEX = ")
        json.dump({"docs": docs, "idx": filtered_index}, f, ensure_ascii=False)
        f.write(";")

def gen_search_page(kb):
    content = """<div class="page-header">
  <h1 id="search-title">Search Results</h1>
  <div class="subtitle" id="search-subtitle"></div>
</div>
<div id="full-search-results" class="search-page-results"></div>
<script>
function performFullSearch() {
  const params = new URLSearchParams(window.location.search);
  const q = params.get('q');
  if(!q) { document.getElementById('search-subtitle').innerText = "No query provided."; return; }
  
  document.getElementById('search-title').innerText = `Search Results for "${q}"`;
  
  if(typeof window.SEARCH_INDEX === 'undefined') {
    document.getElementById('full-search-results').innerHTML = "Loading search index...";
    setTimeout(performFullSearch, 200);
    return;
  }
  
  const _idx = window.SEARCH_INDEX;
  const words = q.toLowerCase().match(/[a-z0-9]{3,}/g) || [q.toLowerCase().trim()];
  const scores = {};
  for (const w of words) {
    const matchedKeys = Object.keys(_idx.idx).filter(k => k.includes(w));
    for (const mk of matchedKeys) {
      for (const did of _idx.idx[mk]) {
        scores[did] = (scores[did] || 0) + (w === mk ? 2 : 1);
      }
    }
  }
  
  let hits = Object.keys(scores).sort((a,b)=>scores[b]-scores[a]).slice(0,50).map(id=>_idx.docs[id]);
  
  if(!hits.length){
    const lq = q.toLowerCase();
    hits = Object.values(_idx.docs).filter(i=>i.t.toLowerCase().includes(lq)||(i.d&&i.d.toLowerCase().includes(lq))).slice(0,50);
  }
  
  const el = document.getElementById('full-search-results');
  if(!hits.length) {
    el.innerHTML = '<div style="padding:20px; text-align:center; color:var(--text-muted);">No results found.</div>';
    return;
  }
  
  document.getElementById('search-subtitle').innerText = `Found ${hits.length} results`;
  
  el.innerHTML = hits.map(h => `
    <a href="${h.u}" style="display:block; text-decoration:none;">
      <div class="search-result-item">
        <h3>\u2728 ${h.t}</h3>
        <p>${h.d}</p>
      </div>
    </a>
  `).join("");
}
window.onload = performFullSearch;
</script>
"""
    html = gen_page(kb, "search", "Search Results", content, "")
    with open(os.path.join(DOCS_DIR, "search.html"), "w", encoding="utf-8") as f:
        f.write(html)

def main():
    parser = argparse.ArgumentParser(description="Build KB Site.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()
    
    cfg = load_config(args.project)
    
    global KB_FILE, DOCS_DIR
    KB_FILE = cfg.knowledge_base_json
    DOCS_DIR = cfg.html_site_dir
    
    if not os.path.exists(KB_FILE):
        print(f"[!] {KB_FILE} not found.")
        return

    with open(KB_FILE, "r", encoding="utf-8") as f:
        kb = json.load(f)

    os.makedirs(DOCS_DIR, exist_ok=True)
    write_css()
    formatter = create_formatter()
    
    print("[*] Generating index.html...")
    gen_index(kb)
    
    print("[*] Generating feature pages...")
    gen_feature_pages(kb, formatter)
    
    print("[*] Generating search index & search page...")
    gen_search_index(kb)
    gen_search_page(kb)
    
    print(f"[+] Javadoc UI complete. Open {DOCS_DIR}/index.html")

if __name__ == "__main__":
    main()
