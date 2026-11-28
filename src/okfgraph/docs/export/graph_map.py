"""
Interactive Knowledge Graph visual explorer (`graph.html`) for OKFGraph HTML portals.

100% self-contained (pure HTML5 Canvas + vanilla JS, zero external CDN dependencies)
so exported portals work offline, over `file:///`, and behind corporate firewalls.
"""

from __future__ import annotations

import html
import json
import os
from typing import Any


NODE_COLORS: dict[str, str] = {
    "BusinessRule": "#f59e0b",   # amber
    "Entity": "#38bdf8",         # sky
    "Concept": "#a78bfa",        # violet
    "Ticket": "#fb7185",         # rose
    "Component": "#2dd4bf",      # teal
    "File": "#94a3b8",           # slate
    "CodeClass": "#34d399",      # emerald
    "CodeMethod": "#60a5fa",     # blue
    "Function": "#818cf8",       # indigo
    "Document": "#f472b6",       # pink
}


def load_graph_payload(kg_path: str, *, max_nodes: int = 600) -> dict[str, Any] | None:
    """
    Load and normalize `knowledge_graph.json` into a compact viewer payload.
    For very large graphs (> max_nodes), keeps the highest-degree hub nodes
    so browser force layout remains fluid while preserving full graph totals.
    """
    if not kg_path or not os.path.isfile(kg_path):
        return None
    try:
        with open(kg_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return None

    raw_nodes = raw.get("nodes") or []
    raw_edges = raw.get("edges") or raw.get("links") or []
    if not raw_nodes:
        return None

    total_nodes = len(raw_nodes)
    total_edges = len(raw_edges)

    # Compute degree per node for sizing and optional capping
    deg: dict[str, int] = {}
    for e in raw_edges:
        s = e.get("source")
        t = e.get("target")
        if s:
            deg[s] = deg.get(s, 0) + 1
        if t:
            deg[t] = deg.get(t, 0) + 1

    if len(raw_nodes) > max_nodes:
        # Prioritize non-orphan, high-degree nodes and preserve business/ticket diversity
        ranked = sorted(
            raw_nodes,
            key=lambda n: (
                1 if n.get("type") in ("BusinessRule", "Ticket", "Entity", "Concept") else 0,
                deg.get(n.get("id", ""), 0),
            ),
            reverse=True,
        )
        kept_nodes = ranked[:max_nodes]
    else:
        kept_nodes = raw_nodes

    kept_ids = {n.get("id") for n in kept_nodes if n.get("id")}
    nodes_out: list[dict[str, Any]] = []
    type_counts: dict[str, int] = {}
    for n in kept_nodes:
        nid = str(n.get("id") or "")
        if not nid:
            continue
        ntype = str(n.get("type") or "Node")
        type_counts[ntype] = type_counts.get(ntype, 0) + 1
        nodes_out.append({
            "id": nid,
            "name": str(n.get("name") or n.get("label") or nid.split(":")[-1]),
            "type": ntype,
            "source": str(n.get("source") or n.get("file_path") or ""),
            "desc": str(n.get("description") or "")[:360],
            "deg": deg.get(nid, 0),
        })

    edges_out: list[dict[str, str]] = []
    edge_types: dict[str, int] = {}
    for e in raw_edges:
        s = str(e.get("source") or "")
        t = str(e.get("target") or "")
        if s in kept_ids and t in kept_ids and s != t:
            et = str(e.get("type") or e.get("relation") or "related_to")
            edge_types[et] = edge_types.get(et, 0) + 1
            edges_out.append({"source": s, "target": t, "type": et})

    return {
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "shown_nodes": len(nodes_out),
        "shown_edges": len(edges_out),
        "truncated": total_nodes > len(nodes_out),
        "type_counts": type_counts,
        "edge_types": edge_types,
        "colors": NODE_COLORS,
        "nodes": nodes_out,
        "edges": edges_out,
    }


def write_graph_map_page(
    out_dir: str,
    payload: dict[str, Any],
    manifest: Any,
    sidebar_html: str,
    search_script: str,
) -> str:
    """Write `assets/graph_data.js` and `graph.html` into `out_dir`."""
    assets_dir = os.path.join(out_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)

    # Escape </ so JSON cannot prematurely close a <script> tag
    serialized = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    with open(os.path.join(assets_dir, "graph_data.js"), "w", encoding="utf-8") as f:
        f.write(f"window.OKF_GRAPH_DATA = {serialized};\n")

    trunc_note = (
        f" (showing top {payload['shown_nodes']} hubs of {payload['total_nodes']})"
        if payload.get("truncated")
        else ""
    )

    page_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Knowledge Graph - {html.escape(manifest.project_name)}</title>
  <link rel="stylesheet" href="assets/style.css">
  <script src="assets/search_index.js"></script>
  <script src="assets/graph_data.js"></script>
  <style>
    #graph-shell {{
      display: flex;
      flex-direction: column;
      flex: 1;
      min-height: 0;
      height: calc(100vh - 56px);
      overflow: hidden;
    }}
    .graph-toolbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      padding: 10px 16px;
      background: var(--bg-surface, #1e293b);
      border-bottom: 1px solid var(--border-color, #334155);
      font-size: 0.85rem;
    }}
    .graph-toolbar input, .graph-toolbar select, .graph-toolbar button {{
      background: var(--bg-primary, #0f172a);
      color: var(--text-main, #f8fafc);
      border: 1px solid var(--border-color, #334155);
      border-radius: 6px;
      padding: 6px 10px;
      font-size: 0.85rem;
    }}
    .graph-toolbar button {{
      cursor: pointer;
      transition: border-color 0.15s, background 0.15s;
    }}
    .graph-toolbar button:hover {{
      border-color: var(--accent, #38bdf8);
      background: rgba(56, 189, 248, 0.12);
    }}
    .graph-toolbar button.active-btn {{
      border-color: var(--accent, #38bdf8);
      background: rgba(56, 189, 248, 0.22);
      color: #fff;
    }}
    .graph-stats {{
      margin-left: auto;
      color: var(--text-muted, #94a3b8);
      font-size: 0.82rem;
    }}
    .graph-legend {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      padding: 8px 16px;
      background: rgba(15, 23, 42, 0.85);
      border-bottom: 1px solid var(--border-color, #334155);
      font-size: 0.78rem;
    }}
    .legend-chip {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 3px 9px;
      border-radius: 999px;
      border: 1px solid var(--border-color, #334155);
      background: var(--bg-surface, #1e293b);
      color: var(--text-main, #f8fafc);
      cursor: pointer;
      user-select: none;
    }}
    .legend-chip.off {{
      opacity: 0.35;
      text-decoration: line-through;
    }}
    .legend-dot {{
      width: 9px;
      height: 9px;
      border-radius: 50%;
      display: inline-block;
    }}
    .graph-body {{
      display: flex;
      flex: 1;
      min-height: 0;
      position: relative;
      overflow: hidden;
    }}
    #graph-canvas {{
      flex: 1;
      width: 100%;
      height: 100%;
      background: radial-gradient(circle at 50% 45%, #162238 0%, #0b1120 100%);
      cursor: grab;
      display: block;
    }}
    #graph-canvas:active {{ cursor: grabbing; }}
    #node-inspector {{
      width: 340px;
      min-width: 280px;
      max-width: 40%;
      background: var(--bg-sidebar, #0b1329);
      border-left: 1px solid var(--border-color, #334155);
      padding: 16px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 12px;
      font-size: 0.88rem;
    }}
    .insp-title {{ font-size: 1.05rem; font-weight: 700; color: #fff; word-break: break-word; }}
    .insp-badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 600;
      color: #0b1120;
    }}
    .insp-meta {{ color: var(--text-muted, #94a3b8); font-size: 0.8rem; word-break: break-all; }}
    .insp-desc {{
      background: var(--bg-surface, #1e293b);
      border: 1px solid var(--border-color, #334155);
      border-radius: 8px;
      padding: 10px;
      color: var(--text-main, #e2e8f0);
      line-height: 1.5;
      font-size: 0.83rem;
    }}
    .insp-actions {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .insp-actions button {{
      background: var(--bg-surface, #1e293b);
      color: var(--text-main, #f8fafc);
      border: 1px solid var(--border-color, #334155);
      border-radius: 6px;
      padding: 5px 9px;
      font-size: 0.78rem;
      cursor: pointer;
    }}
    .insp-actions button:hover {{ border-color: var(--accent, #38bdf8); }}
    .nb-list {{ display: flex; flex-direction: column; gap: 5px; }}
    .nb-item {{
      display: flex;
      align-items: center;
      gap: 6px;
      padding: 6px 8px;
      border-radius: 6px;
      background: rgba(30, 41, 59, 0.7);
      border: 1px solid transparent;
      cursor: pointer;
      font-size: 0.8rem;
      color: var(--text-main, #f8fafc);
    }}
    .nb-item:hover {{ border-color: var(--accent, #38bdf8); }}
    .nb-rel {{
      font-size: 0.7rem;
      color: var(--accent, #38bdf8);
      font-family: monospace;
      white-space: nowrap;
    }}
    .graph-hint {{
      position: absolute;
      left: 14px;
      bottom: 12px;
      background: rgba(15, 23, 42, 0.8);
      border: 1px solid var(--border-color, #334155);
      border-radius: 8px;
      padding: 6px 10px;
      font-size: 0.75rem;
      color: var(--text-muted, #94a3b8);
      pointer-events: none;
    }}
  </style>
</head>
<body>
  {sidebar_html}
  <div id="main-container">
    <header class="top-nav">
      <div class="breadcrumbs">
        <a href="index.html">\U0001f3e0 Home</a>
        <span>/</span>
        <strong>Knowledge Graph Map</strong>
      </div>
      <div class="top-actions">
        <span style="color:var(--text-muted); font-size:0.82rem;">{payload['total_nodes']} nodes &bull; {payload['total_edges']} edges{html.escape(trunc_note)}</span>
      </div>
    </header>
    <div id="graph-shell">
      <div class="graph-toolbar">
        <input id="graph-search" type="text" placeholder="Find node (symbol, ticket, rule)..." style="min-width:230px;">
        <select id="edge-filter">
          <option value="">All relationship types</option>
        </select>
        <button id="btn-fit" title="Fit graph to screen">Fit View</button>
        <button id="btn-reset" title="Clear focus and filters">Reset</button>
        <button id="btn-labels" class="active-btn" title="Toggle node labels">Labels: ON</button>
        <span class="graph-stats" id="graph-stats"></span>
      </div>
      <div class="graph-legend" id="graph-legend"></div>
      <div class="graph-body">
        <canvas id="graph-canvas"></canvas>
        <div class="graph-hint">Scroll to zoom &bull; Drag background to pan &bull; Drag node to pin &bull; Click node to inspect</div>
        <aside id="node-inspector">
          <div class="insp-title">Knowledge Graph Explorer</div>
          <div class="insp-desc">
            Click any node on the map to inspect its metadata, source file, description, and connected business rules, tickets, or code symbols.
          </div>
          <div class="insp-meta" id="insp-summary"></div>
        </aside>
      </div>
    </div>
  </div>
  {search_script}
  <script>
  (function() {{
    const DATA = window.OKF_GRAPH_DATA || {{ nodes: [], edges: [], colors: {{}} }};
    const canvas = document.getElementById('graph-canvas');
    const ctx = canvas.getContext('2d');
    const legendEl = document.getElementById('graph-legend');
    const edgeFilterEl = document.getElementById('edge-filter');
    const searchEl = document.getElementById('graph-search');
    const statsEl = document.getElementById('graph-stats');
    const inspEl = document.getElementById('node-inspector');

    const COLORS = DATA.colors || {{}};
    const fallbackPalette = ['#38bdf8','#34d399','#f59e0b','#fb7185','#a78bfa','#2dd4bf','#f472b6','#60a5fa'];
    function colorFor(t) {{
      if (COLORS[t]) return COLORS[t];
      let h = 0;
      for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) >>> 0;
      COLORS[t] = fallbackPalette[h % fallbackPalette.length];
      return COLORS[t];
    }}

    // Build nodes & edges state
    const nodes = DATA.nodes.map((n, i) => {{
      const angle = (i / Math.max(1, DATA.nodes.length)) * Math.PI * 2;
      const rad = 140 + (i % 7) * 35;
      return {{
        ...n,
        x: Math.cos(angle) * rad + (Math.random() - 0.5) * 40,
        y: Math.sin(angle) * rad + (Math.random() - 0.5) * 40,
        vx: 0,
        vy: 0,
        r: Math.max(6, Math.min(20, 6 + Math.sqrt(n.deg || 0) * 2.4)),
        pinned: false,
      }};
    }});
    const nodeById = new Map(nodes.map(n => [n.id, n]));
    const edges = DATA.edges
      .map(e => ({{ source: nodeById.get(e.source), target: nodeById.get(e.target), type: e.type }}))
      .filter(e => e.source && e.target);

    // Adjacency map
    const adjOut = new Map();
    const adjIn = new Map();
    nodes.forEach(n => {{ adjOut.set(n.id, []); adjIn.set(n.id, []); }});
    edges.forEach(e => {{
      adjOut.get(e.source.id).push(e);
      adjIn.get(e.target.id).push(e);
    }});

    // Filters & interaction state
    const hiddenTypes = new Set();
    let edgeTypeFilter = '';
    let showLabels = true;
    let selectedNode = null;
    let hoveredNode = null;
    let focusSet = null; // Set<nodeId> when focusing 1-hop / 2-hop
    let searchTerm = '';

    // Camera transform (world -> screen: sx = x * cam.k + cam.x)
    const cam = {{ x: 0, y: 0, k: 1 }};

    function resize() {{
      const rect = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(rect.width * dpr));
      canvas.height = Math.max(1, Math.floor(rect.height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }}
    window.addEventListener('resize', resize);
    resize();

    // Populate legend chips
    Object.entries(DATA.type_counts || {{}})
      .sort((a, b) => b[1] - a[1])
      .forEach(([t, cnt]) => {{
        const chip = document.createElement('span');
        chip.className = 'legend-chip';
        chip.innerHTML = `<span class="legend-dot" style="background:${{colorFor(t)}}"></span>${{t}} (${{cnt}})`;
        chip.onclick = () => {{
          if (hiddenTypes.has(t)) {{ hiddenTypes.delete(t); chip.classList.remove('off'); }}
          else {{ hiddenTypes.add(t); chip.classList.add('off'); }}
          updateStats();
        }};
        legendEl.appendChild(chip);
      }});

    // Populate edge filter dropdown
    Object.entries(DATA.edge_types || {{}})
      .sort((a, b) => b[1] - a[1])
      .forEach(([et, cnt]) => {{
        const opt = document.createElement('option');
        opt.value = et;
        opt.textContent = `${{et}} (${{cnt}})`;
        edgeFilterEl.appendChild(opt);
      }});
    edgeFilterEl.onchange = () => {{ edgeTypeFilter = edgeFilterEl.value; updateStats(); }};

    function isNodeVisible(n) {{
      if (hiddenTypes.has(n.type)) return false;
      if (focusSet && !focusSet.has(n.id)) return false;
      return true;
    }}
    function isEdgeVisible(e) {{
      if (edgeTypeFilter && e.type !== edgeTypeFilter) return false;
      return isNodeVisible(e.source) && isNodeVisible(e.target);
    }}

    function updateStats() {{
      const vn = nodes.filter(isNodeVisible).length;
      const ve = edges.filter(isEdgeVisible).length;
      statsEl.textContent = `Visible: ${{vn}} nodes, ${{ve}} edges`;
    }}
    updateStats();

    function fitView() {{
      const vis = nodes.filter(isNodeVisible);
      if (!vis.length) return;
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      vis.forEach(n => {{
        if (n.x < minX) minX = n.x;
        if (n.x > maxX) maxX = n.x;
        if (n.y < minY) minY = n.y;
        if (n.y > maxY) maxY = n.y;
      }});
      const rect = canvas.getBoundingClientRect();
      const pad = 70;
      const w = Math.max(100, maxX - minX);
      const h = Math.max(100, maxY - minY);
      cam.k = Math.min(2.2, Math.max(0.15, Math.min((rect.width - pad * 2) / w, (rect.height - pad * 2) / h)));
      cam.x = rect.width / 2 - ((minX + maxX) / 2) * cam.k;
      cam.y = rect.height / 2 - ((minY + maxY) / 2) * cam.k;
    }}

    function centerOn(n) {{
      const rect = canvas.getBoundingClientRect();
      cam.k = Math.max(cam.k, 1.15);
      cam.x = rect.width / 2 - n.x * cam.k;
      cam.y = rect.height / 2 - n.y * cam.k;
    }}

    function computeFocus(startNode, maxHops) {{
      const set = new Set([startNode.id]);
      let frontier = [startNode.id];
      for (let h = 0; h < maxHops; h++) {{
        const next = [];
        frontier.forEach(id => {{
          (adjOut.get(id) || []).forEach(e => {{ if (!set.has(e.target.id)) {{ set.add(e.target.id); next.push(e.target.id); }} }});
          (adjIn.get(id) || []).forEach(e => {{ if (!set.has(e.source.id)) {{ set.add(e.source.id); next.push(e.source.id); }} }});
        }});
        frontier = next;
      }}
      focusSet = set;
      updateStats();
      fitView();
    }}

    function escHtml(s) {{
      return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
    }}

    function renderInspector(n) {{
      if (!n) {{
        inspEl.innerHTML = '<div class="insp-title">Knowledge Graph Explorer</div><div class="insp-desc">Click any node to inspect its connections and metadata.</div>';
        return;
      }}
      const outs = adjOut.get(n.id) || [];
      const ins = adjIn.get(n.id) || [];
      const nbHtml = [
        ...outs.map(e => `<div class="nb-item" data-nid="${{escHtml(e.target.id)}}"><span class="nb-rel">&rarr; ${{escHtml(e.type)}}</span><span>${{escHtml(e.target.name)}}</span></div>`),
        ...ins.map(e => `<div class="nb-item" data-nid="${{escHtml(e.source.id)}}"><span class="nb-rel">&larr; ${{escHtml(e.type)}}</span><span>${{escHtml(e.source.name)}}</span></div>`),
      ].slice(0, 40).join('');

      inspEl.innerHTML = `
        <div><span class="insp-badge" style="background:${{colorFor(n.type)}}">${{escHtml(n.type)}}</span></div>
        <div class="insp-title">${{escHtml(n.name)}}</div>
        <div class="insp-meta">ID: ${{escHtml(n.id)}}</div>
        ${{n.source ? `<div class="insp-meta">Source: ${{escHtml(n.source)}}</div>` : ''}}
        ${{n.desc ? `<div class="insp-desc">${{escHtml(n.desc)}}</div>` : ''}}
        <div class="insp-actions">
          <button id="insp-1hop">Focus 1-Hop</button>
          <button id="insp-2hop">Focus 2-Hop</button>
          <button id="insp-all">Show All</button>
        </div>
        <div style="font-size:0.78rem; text-transform:uppercase; color:var(--text-muted); margin-top:4px;">Connections (${{outs.length + ins.length}})</div>
        <div class="nb-list">${{nbHtml || '<div class="insp-meta">No direct edges.</div>'}}</div>
      `;
      document.getElementById('insp-1hop').onclick = () => computeFocus(n, 1);
      document.getElementById('insp-2hop').onclick = () => computeFocus(n, 2);
      document.getElementById('insp-all').onclick = () => {{ focusSet = null; updateStats(); fitView(); }};
      inspEl.querySelectorAll('.nb-item').forEach(el => {{
        el.onclick = () => {{
          const target = nodeById.get(el.getAttribute('data-nid'));
          if (target) {{ selectedNode = target; renderInspector(target); centerOn(target); }}
        }};
      }});
    }}

    // Toolbar actions
    document.getElementById('btn-fit').onclick = fitView;
    document.getElementById('btn-reset').onclick = () => {{
      hiddenTypes.clear();
      legendEl.querySelectorAll('.legend-chip').forEach(c => c.classList.remove('off'));
      edgeTypeFilter = '';
      edgeFilterEl.value = '';
      focusSet = null;
      selectedNode = null;
      searchTerm = '';
      searchEl.value = '';
      nodes.forEach(n => n.pinned = false);
      renderInspector(null);
      updateStats();
      fitView();
    }};
    const btnLabels = document.getElementById('btn-labels');
    btnLabels.onclick = () => {{
      showLabels = !showLabels;
      btnLabels.textContent = showLabels ? 'Labels: ON' : 'Labels: OFF';
      btnLabels.classList.toggle('active-btn', showLabels);
    }};
    searchEl.oninput = () => {{ searchTerm = searchEl.value.trim().toLowerCase(); }};
    searchEl.onkeydown = (ev) => {{
      if (ev.key === 'Enter' && searchTerm) {{
        const hit = nodes.find(n => isNodeVisible(n) && (n.name.toLowerCase().includes(searchTerm) || n.id.toLowerCase().includes(searchTerm)));
        if (hit) {{ selectedNode = hit; renderInspector(hit); centerOn(hit); }}
      }}
    }};

    // Force-directed simulation (fast damped cooling)
    let alpha = 1.0;
    function stepPhysics() {{
      if (alpha < 0.015) return;
      const nCount = nodes.length;
      const repulse = nCount > 250 ? 900 : 1800;
      const springLen = nCount > 250 ? 85 : 115;

      // Center gravity + pairwise repulsion (capped stride for large graphs)
      const stride = nCount > 350 ? 2 : 1;
      for (let i = 0; i < nCount; i++) {{
        const a = nodes[i];
        if (a.pinned) continue;
        a.vx += -a.x * 0.0025 * alpha;
        a.vy += -a.y * 0.0025 * alpha;
        for (let j = i + 1; j < nCount; j += stride) {{
          const b = nodes[j];
          let dx = a.x - b.x;
          let dy = a.y - b.y;
          let d2 = dx * dx + dy * dy + 16;
          if (d2 > 220000) continue;
          const f = (repulse * alpha) / d2;
          const dist = Math.sqrt(d2);
          const fx = (dx / dist) * f;
          const fy = (dy / dist) * f;
          a.vx += fx; a.vy += fy;
          if (!b.pinned) {{ b.vx -= fx; b.vy -= fy; }}
        }}
      }}
      // Edge springs
      for (let i = 0; i < edges.length; i++) {{
        const e = edges[i];
        const dx = e.target.x - e.source.x;
        const dy = e.target.y - e.source.y;
        const dist = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = (dist - springLen) * 0.025 * alpha;
        const fx = (dx / dist) * f;
        const fy = (dy / dist) * f;
        if (!e.source.pinned) {{ e.source.vx += fx; e.source.vy += fy; }}
        if (!e.target.pinned) {{ e.target.vx -= fx; e.target.vy -= fy; }}
      }}
      for (let i = 0; i < nCount; i++) {{
        const n = nodes[i];
        if (n.pinned) {{ n.vx = 0; n.vy = 0; continue; }}
        n.vx *= 0.82;
        n.vy *= 0.82;
        n.x += n.vx;
        n.y += n.vy;
      }}
      alpha *= 0.992;
    }}

    // Pre-settle slightly before first fit
    for (let i = 0; i < 90; i++) stepPhysics();
    fitView();

    // Mouse interaction (pan, zoom, drag node, click)
    function screenToWorld(sx, sy) {{ return {{ x: (sx - cam.x) / cam.k, y: (sy - cam.y) / cam.k }}; }}
    function hitTest(wx, wy) {{
      for (let i = nodes.length - 1; i >= 0; i--) {{
        const n = nodes[i];
        if (!isNodeVisible(n)) continue;
        const dx = wx - n.x, dy = wy - n.y;
        if (dx * dx + dy * dy <= (n.r + 4) * (n.r + 4)) return n;
      }}
      return null;
    }}

    let draggingNode = null;
    let panning = false;
    let dragMoved = false;
    let lastX = 0, lastY = 0;

    canvas.addEventListener('mousedown', (ev) => {{
      const rect = canvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left, sy = ev.clientY - rect.top;
      const w = screenToWorld(sx, sy);
      const hit = hitTest(w.x, w.y);
      dragMoved = false;
      lastX = sx; lastY = sy;
      if (hit) {{ draggingNode = hit; hit.pinned = true; alpha = Math.max(alpha, 0.25); }}
      else {{ panning = true; }}
    }});
    window.addEventListener('mousemove', (ev) => {{
      const rect = canvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left, sy = ev.clientY - rect.top;
      if (draggingNode) {{
        const w = screenToWorld(sx, sy);
        draggingNode.x = w.x; draggingNode.y = w.y;
        dragMoved = true;
      }} else if (panning) {{
        cam.x += sx - lastX; cam.y += sy - lastY;
        lastX = sx; lastY = sy;
        dragMoved = true;
      }} else if (sx >= 0 && sy >= 0 && sx <= rect.width && sy <= rect.height) {{
        const w = screenToWorld(sx, sy);
        hoveredNode = hitTest(w.x, w.y);
        canvas.style.cursor = hoveredNode ? 'pointer' : 'grab';
      }}
    }});
    window.addEventListener('mouseup', () => {{
      if (draggingNode && !dragMoved) {{
        selectedNode = draggingNode;
        renderInspector(selectedNode);
      }}
      draggingNode = null;
      panning = false;
    }});
    canvas.addEventListener('wheel', (ev) => {{
      ev.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left, sy = ev.clientY - rect.top;
      const factor = ev.deltaY < 0 ? 1.12 : 0.89;
      const nextK = Math.min(4.0, Math.max(0.12, cam.k * factor));
      cam.x = sx - ((sx - cam.x) / cam.k) * nextK;
      cam.y = sy - ((sy - cam.y) / cam.k) * nextK;
      cam.k = nextK;
    }}, {{ passive: false }});

    // Render loop
    function draw() {{
      stepPhysics();
      const rect = canvas.getBoundingClientRect();
      ctx.clearRect(0, 0, rect.width, rect.height);
      ctx.save();
      ctx.translate(cam.x, cam.y);
      ctx.scale(cam.k, cam.k);

      const active = hoveredNode || selectedNode;
      const activeNeighbors = new Set();
      if (active) {{
        activeNeighbors.add(active.id);
        (adjOut.get(active.id) || []).forEach(e => activeNeighbors.add(e.target.id));
        (adjIn.get(active.id) || []).forEach(e => activeNeighbors.add(e.source.id));
      }}

      // Draw edges
      for (let i = 0; i < edges.length; i++) {{
        const e = edges[i];
        if (!isEdgeVisible(e)) continue;
        const isHi = active && (e.source.id === active.id || e.target.id === active.id);
        ctx.beginPath();
        ctx.moveTo(e.source.x, e.source.y);
        ctx.lineTo(e.target.x, e.target.y);
        ctx.strokeStyle = isHi ? 'rgba(56, 189, 248, 0.85)' : (active ? 'rgba(148, 163, 184, 0.08)' : 'rgba(148, 163, 184, 0.28)');
        ctx.lineWidth = isHi ? 1.8 / cam.k : 1.0 / cam.k;
        ctx.stroke();

        // Draw edge label when highlighted
        if (isHi && cam.k > 0.55) {{
          const mx = (e.source.x + e.target.x) / 2;
          const my = (e.source.y + e.target.y) / 2;
          ctx.font = `${{Math.max(8, 10 / cam.k)}}px monospace`;
          ctx.fillStyle = '#7dd3fc';
          ctx.fillText(e.type, mx + 3, my - 3);
        }}
      }}

      // Draw nodes
      for (let i = 0; i < nodes.length; i++) {{
        const n = nodes[i];
        if (!isNodeVisible(n)) continue;
        const matchesSearch = searchTerm && (n.name.toLowerCase().includes(searchTerm) || n.id.toLowerCase().includes(searchTerm));
        const dimmed = active && !activeNeighbors.has(n.id) && !matchesSearch;
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
        ctx.fillStyle = colorFor(n.type);
        ctx.globalAlpha = dimmed ? 0.18 : 1.0;
        ctx.fill();

        if (n === selectedNode || matchesSearch) {{
          ctx.lineWidth = 2.5 / cam.k;
          ctx.strokeStyle = '#ffffff';
          ctx.stroke();
        }}

        if (showLabels && (!dimmed || n === active || matchesSearch) && (cam.k > 0.55 || n.deg >= 4 || n === active || matchesSearch)) {{
          ctx.font = `${{Math.max(9, 11 / cam.k)}}px Inter, sans-serif`;
          ctx.fillStyle = '#f8fafc';
          ctx.fillText(n.name.slice(0, 32), n.x + n.r + 4, n.y + 3);
        }}
        ctx.globalAlpha = 1.0;
      }}

      ctx.restore();
      requestAnimationFrame(draw);
    }}
    requestAnimationFrame(draw);
  }})();
  </script>
</body>
</html>
"""
    dest = os.path.join(out_dir, "graph.html")
    with open(dest, "w", encoding="utf-8") as f:
        f.write(page_html)
    return dest
