"""
mcp_server.py
Model Context Protocol (MCP) server for interactive exploration and reasoning
over the OKFGraph Knowledge Graph (Business Requirements <---> Tickets <---> Architecture <---> Code AST).
"""

import os
import re
import json
import inspect
from typing import Optional, List, Dict, Any
import networkx as nx

from mcp.server import MCPServer
from okfgraph.core.config import load_config, ProjectConfig
from okfgraph.core.security import SecurityError, ensure_within_directory, is_sensitive_file
from okfgraph.query.graph_rag import retrieve_sota_subgraph
from okfgraph.query.sota_retriever import (
    BM25GraphIndex,
    detect_graph_communities,
    extract_grounded_code_snippet,
    extract_semantic_reasoning_paths,
    find_exact_symbol_matches,
    reciprocal_rank_fusion,
)

# Global graph & configuration state
_PROJECT_CONFIG: Optional[ProjectConfig] = None
_GRAPH: Optional[nx.DiGraph] = None
_GRAPH_DATA: Optional[Dict[str, Any]] = None
_BM25_INDEX: Optional[BM25GraphIndex] = None
_LOCKED_PROJECT_PATH: Optional[str] = None
_READ_ONLY_MODE: bool = False


def lock_project_config(project_path: Optional[str]) -> None:
    """Lock the MCP server to a single canonical project.yaml path (pass None to unlock)."""
    global _LOCKED_PROJECT_PATH
    _LOCKED_PROJECT_PATH = os.path.realpath(project_path) if project_path else None


def set_read_only_mode(enabled: bool) -> None:
    """Enable or disable read-only mode on the MCP server (disabling all mutation/sync tools)."""
    global _READ_ONLY_MODE
    _READ_ONLY_MODE = bool(enabled)


def _check_mutation_allowed(tool_name: str) -> None:
    if _READ_ONLY_MODE or os.environ.get("OKFGRAPH_MCP_READ_ONLY") == "1":
        raise SecurityError(
            f"Tool '{tool_name}' is disabled because the OKFGraph MCP server is running in read-only mode."
        )


def _validate_project_path_override(project_path: Optional[str]) -> Optional[str]:
    if not project_path:
        return None
    if _LOCKED_PROJECT_PATH and os.environ.get("OKFGRAPH_ALLOW_DYNAMIC_PROJECT") != "1":
        requested = os.path.realpath(project_path)
        if os.path.normcase(requested) != os.path.normcase(_LOCKED_PROJECT_PATH):
            raise SecurityError(
                f"Access denied: dynamic project_path override ('{project_path}') is blocked while "
                "MCP server is locked to its startup project."
            )
    return project_path


def init_graph(project_path: Optional[str] = None):
    """Loads and caches the NetworkX graph, BM25 index, and configuration."""
    global _PROJECT_CONFIG, _GRAPH, _GRAPH_DATA, _BM25_INDEX

    if not project_path:
        # Check standard locations
        candidates = ["project.yaml", "okfgraph.yaml", ".okfgraph.yaml"]
        for c in candidates:
            if os.path.exists(c):
                project_path = os.path.abspath(c)
                break

    if not project_path or not os.path.exists(project_path):
        raise FileNotFoundError(
            f"Project configuration not found at '{project_path}'. Run okfgraph init or specify --project."
        )

    _PROJECT_CONFIG = load_config(project_path)
    graph_file = _PROJECT_CONFIG.knowledge_graph_json

    if not graph_file or not os.path.exists(graph_file):
        # Create an empty graph with a warning if the build hasn't run yet
        _GRAPH = nx.DiGraph()
        _GRAPH_DATA = {"nodes": [], "edges": []}
        _BM25_INDEX = BM25GraphIndex(_GRAPH)
        return _GRAPH

    with open(graph_file, "r", encoding="utf-8") as f:
        _GRAPH_DATA = json.load(f)

    G = nx.DiGraph()
    for node in _GRAPH_DATA.get("nodes", []):
        G.add_node(node["id"], **node)

    for edge in _GRAPH_DATA.get("edges", []):
        G.add_edge(
            edge["source"],
            edge["target"],
            relationship=edge.get("relationship", edge.get("type", "related_to"))
        )

    _GRAPH = G
    _BM25_INDEX = BM25GraphIndex(G)
    return _GRAPH


def get_graph() -> nx.DiGraph:
    global _GRAPH
    if _GRAPH is None:
        init_graph()
    return _GRAPH


def get_bm25_index() -> BM25GraphIndex:
    global _BM25_INDEX
    G = get_graph()
    if _BM25_INDEX is None or _BM25_INDEX.graph is not G:
        _BM25_INDEX = BM25GraphIndex(G)
    return _BM25_INDEX


# Create MCP server instance
server = MCPServer(
    name="okfgraph-mcp",
    version="1.0.0",
    description="Interactive Multi-Hop Knowledge Graph & Code-to-Requirement Intelligence Server"
)


@server.tool()
def graph_summary() -> Dict[str, Any]:
    """
    Returns summary statistics for the loaded knowledge graph, including
    total node/edge counts, breakdown by entity type, and relationship distributions.
    """
    G = get_graph()
    node_types: Dict[str, int] = {}
    for _, data in G.nodes(data=True):
        ntype = data.get("type", data.get("label", "Unknown"))
        node_types[ntype] = node_types.get(ntype, 0) + 1

    rel_types: Dict[str, int] = {}
    for _, _, data in G.edges(data=True):
        rel = data.get("relationship", "related_to")
        rel_types[rel] = rel_types.get(rel, 0) + 1

    return {
        "project_name": _PROJECT_CONFIG.project_name if _PROJECT_CONFIG else "Unknown",
        "schema_version": _PROJECT_CONFIG.schema_version if _PROJECT_CONFIG else None,
        "is_legacy_schema": _PROJECT_CONFIG.is_legacy_schema if _PROJECT_CONFIG else False,
        "config_warnings": _PROJECT_CONFIG.config_warnings if _PROJECT_CONFIG else [],
        "total_nodes": G.number_of_nodes(),
        "total_edges": G.number_of_edges(),
        "node_type_breakdown": dict(sorted(node_types.items(), key=lambda x: x[1], reverse=True)),
        "relationship_breakdown": dict(sorted(rel_types.items(), key=lambda x: x[1], reverse=True)),
        "graph_file": _PROJECT_CONFIG.knowledge_graph_json if _PROJECT_CONFIG else None
    }


@server.tool()
def search_nodes(
    query: str,
    node_type: Optional[str] = None,
    limit: int = 15
) -> List[Dict[str, Any]]:
    """
    Search nodes across names, IDs, ticket keys, types, and descriptions using
    Reciprocal Rank Fusion (Exact Symbol + Code-Aware Okapi BM25 + Edge Triplet BM25).

    Args:
        query: The search term or symbol name (e.g. 'Order', 'CalculateStock', 'TCK-101', 'InventoryService').
        node_type: Optional filter by node type (e.g. 'BusinessRule', 'Entity', 'CodeClass', 'CodeMethod', 'Concept', 'Ticket', 'Component').
        limit: Maximum number of results to return (default: 15).
    """
    G = get_graph()
    bm25 = get_bm25_index()
    norm_type = node_type.lower().strip() if node_type else None

    exact_hits = [nid for nid, _ in find_exact_symbol_matches(query, G, top_k=limit * 4)]
    bm25_hits = [nid for nid, _ in bm25.search_nodes(query, top_k=limit * 4)]
    edge_hits = [nid for nid, _ in bm25.search_edge_endpoints(query, top_k=limit * 2)]

    fused = reciprocal_rank_fusion(
        [
            (exact_hits, 1.5),
            (bm25_hits, 1.2),
            (edge_hits, 0.8),
        ]
    )

    results: List[Dict[str, Any]] = []
    for node_id, rrf_score in fused:
        if node_id not in G:
            continue
        data = G.nodes[node_id]
        current_type = str(data.get("type", data.get("label", "")))
        if norm_type and norm_type not in current_type.lower():
            continue

        desc = str(data.get("description", ""))
        results.append({
            "id": node_id,
            "name": data.get("name", node_id),
            "type": current_type,
            "rrf_score": round(rrf_score, 4),
            "description": (desc[:200] + "...") if len(desc) > 200 else desc,
            "source_file": data.get("filepath") or data.get("source_file") or data.get("source"),
            "in_degree": G.in_degree(node_id),
            "out_degree": G.out_degree(node_id),
        })
        if len(results) >= limit:
            break

    return results


@server.tool()
def query_subgraph(
    query: str,
    top_k: int = 6,
    ppr_top_k: int = 10
) -> Dict[str, Any]:
    """
    Execute SOTA GraphRAG retrieval (Reciprocal Rank Fusion + Personalized PageRank +
    Minimum-Cost Semantic Reasoning Paths + Louvain Community Context + Symbol Code Snippets)
    for a natural language question or architectural query.

    Args:
        query: Natural language question or symbol/ticket query.
        top_k: Number of primary RRF focal seed nodes (default: 6).
        ppr_top_k: Number of Personalized PageRank expanded nodes (default: 10).
    """
    G = get_graph()
    res = retrieve_sota_subgraph(
        query,
        G,
        vectorstore=None,
        k=top_k,
        ppr_top_k=ppr_top_k,
        bm25_index=_BM25_INDEX,
    )
    return {
        "query": res.query,
        "routing_mode": res.mode,
        "focal_nodes": [
            {
                "id": nid,
                "name": G.nodes[nid].get("name", nid),
                "type": G.nodes[nid].get("type", "Node"),
                "rrf_score": round(score, 4),
                **(
                    {"updated_at": G.nodes[nid].get("updated_at") or G.nodes[nid].get("document_date")}
                    if (G.nodes[nid].get("updated_at") or G.nodes[nid].get("document_date"))
                    else {}
                ),
            }
            for nid, score in res.focal_nodes
            if nid in G
        ],
        "ppr_ranked_nodes": [
            {
                "id": nid,
                "name": G.nodes[nid].get("name", nid),
                "type": G.nodes[nid].get("type", "Node"),
                "ppr_score": round(score, 4),
                **(
                    {"updated_at": G.nodes[nid].get("updated_at") or G.nodes[nid].get("document_date")}
                    if (G.nodes[nid].get("updated_at") or G.nodes[nid].get("document_date"))
                    else {}
                ),
            }
            for nid, score in res.ppr_nodes
            if nid in G
        ],
        "reasoning_paths": res.reasoning_paths,
        "communities": res.communities,
        "formatted_context": res.formatted_context,
    }


@server.tool()
def graph_communities(max_communities: int = 8) -> List[Dict[str, Any]]:
    """
    Partition the knowledge graph into topological domain communities (Louvain clustering)
    and return each cluster's size, anchor node, and top entities/rules/tickets/classes.

    Args:
        max_communities: Maximum number of communities to return (default: 8).
    """
    G = get_graph()
    return detect_graph_communities(G, max_communities=max_communities)


@server.tool()
def get_node_details(node_id: str) -> Dict[str, Any]:
    """
    Retrieve comprehensive details, attributes, and connection summaries for a specific node ID.

    Args:
        node_id: The unique identifier of the node (e.g. 'entity:order', 'rule:doc_1', 'ticket:main:FP-101').
    """
    G = get_graph()
    if node_id not in G:
        return {"error": f"Node '{node_id}' not found in knowledge graph."}

    data = dict(G.nodes[node_id])

    # Categorize relationships
    out_rels: Dict[str, int] = {}
    for _, _, edata in G.out_edges(node_id, data=True):
        r = edata.get("relationship", "related_to")
        out_rels[r] = out_rels.get(r, 0) + 1

    in_rels: Dict[str, int] = {}
    for _, _, edata in G.in_edges(node_id, data=True):
        r = edata.get("relationship", "related_to")
        in_rels[r] = in_rels.get(r, 0) + 1

    return {
        "id": node_id,
        "attributes": data,
        "outgoing_summary": out_rels,
        "incoming_summary": in_rels,
        "total_connections": G.degree(node_id)
    }


@server.tool()
def get_neighbors(
    node_id: str,
    direction: str = "both",
    relationship: Optional[str] = None,
    limit: int = 40
) -> List[Dict[str, Any]]:
    """
    Traverse connected neighbors of a given node to inspect relationships step-by-step.

    Args:
        node_id: The focal node identifier.
        direction: One of 'outgoing', 'incoming', or 'both' (default: 'both').
        relationship: Optional relationship filter (e.g. 'calls', 'applies_to', 'modeled_by', 'has_method', 'implements').
        limit: Maximum number of neighbors to return (default: 40).
    """
    G = get_graph()
    if node_id not in G:
        return [{"error": f"Node '{node_id}' not found in knowledge graph."}]

    results = []
    norm_rel = relationship.lower().strip() if relationship else None

    # Outgoing edges
    if direction in ["outgoing", "both"]:
        for _, target, data in G.out_edges(node_id, data=True):
            r = data.get("relationship", "related_to")
            if norm_rel and norm_rel != r.lower():
                continue
            t_data = G.nodes.get(target, {})
            results.append({
                "direction": "outgoing",
                "relationship": r,
                "target_id": target,
                "target_name": t_data.get("name", target),
                "target_type": t_data.get("type", t_data.get("label", "Node")),
                "description": (t_data.get("description", "")[:120] + "...") if len(t_data.get("description", "")) > 120 else t_data.get("description", "")
            })

    # Incoming edges
    if direction in ["incoming", "both"]:
        for source, _, data in G.in_edges(node_id, data=True):
            r = data.get("relationship", "related_to")
            if norm_rel and norm_rel != r.lower():
                continue
            s_data = G.nodes.get(source, {})
            results.append({
                "direction": "incoming",
                "relationship": r,
                "source_id": source,
                "source_name": s_data.get("name", source),
                "source_type": s_data.get("type", s_data.get("label", "Node")),
                "description": (s_data.get("description", "")[:120] + "...") if len(s_data.get("description", "")) > 120 else s_data.get("description", "")
            })

    return results[:limit]


@server.tool()
def find_path(source_id: str, target_id: str, max_depth: int = 5) -> Dict[str, Any]:
    """
    Computes the minimum-cost semantic reasoning path between two nodes in the graph
    (e.g. connecting a Ticket or Requirement to a Code Method, favoring semantic edges
    and penalizing noisy high-degree hub nodes).

    Args:
        source_id: Origin node ID.
        target_id: Destination node ID.
        max_depth: Maximum allowable path hops (default: 5).
    """
    G = get_graph()
    if source_id not in G:
        return {"error": f"Source node '{source_id}' not found."}
    if target_id not in G:
        return {"error": f"Target node '{target_id}' not found."}

    sem_paths = extract_semantic_reasoning_paths(G, [source_id, target_id], max_hops=max_depth, max_paths=1)
    if not sem_paths:
        undirected_G = G.to_undirected()
        if not nx.has_path(undirected_G, source_id, target_id):
            return {"has_path": False, "message": f"No path found between '{source_id}' and '{target_id}'."}
        path = nx.shortest_path(undirected_G, source_id, target_id)
        if len(path) > max_depth + 1:
            return {
                "has_path": False,
                "message": f"Shortest path exceeds maximum depth of {max_depth} hops (length: {len(path) - 1}).",
            }
        cost = float(len(path) - 1)
    else:
        path = sem_paths[0]["nodes"]
        cost = sem_paths[0]["cost"]

    # Format reasoning sequence
    path_details = []
    for i, nid in enumerate(path):
        ndata = G.nodes[nid]
        step = {
            "step": i + 1,
            "id": nid,
            "name": ndata.get("name", nid),
            "type": ndata.get("type", ndata.get("label", "Node")),
        }
        if i > 0:
            prev_id = path[i - 1]
            # Inspect actual edge direction in directed graph
            if G.has_edge(prev_id, nid):
                step["edge_from_previous"] = f"--> [{G[prev_id][nid].get('relationship', 'related_to')}] -->"
            elif G.has_edge(nid, prev_id):
                step["edge_from_previous"] = f"<-- [{G[nid][prev_id].get('relationship', 'related_to')}] <--"
            else:
                step["edge_from_previous"] = "--- [related_to] ---"
        path_details.append(step)

    chain_repr = " <---> ".join([f"[{d['type']}] {d['name']}" for d in path_details])

    return {
        "has_path": True,
        "hops": len(path) - 1,
        "semantic_cost": cost,
        "readable_chain": chain_repr,
        "steps": path_details
    }


@server.tool()
def trace_call_hierarchy(
    symbol: str,
    direction: str = "downstream",
    max_depth: int = 3
) -> Dict[str, Any]:
    """
    Recursively trace call trees (downstream: who this function calls; upstream: who calls this function).

    Args:
        symbol: The function or method symbol name or node ID.
        direction: 'downstream' (callees) or 'upstream' (callers).
        max_depth: Depth of recursion (default: 3).
    """
    G = get_graph()

    # Locate focal node
    start_node = None
    if symbol in G:
        start_node = symbol
    else:
        # Search by name
        sym_lower = symbol.lower()
        for nid, data in G.nodes(data=True):
            if str(data.get("name", "")).lower() == sym_lower:
                start_node = nid
                break

    if not start_node:
        return {"error": f"Symbol or node '{symbol}' not found in graph."}

    lines = []
    structured_tree = []

    def dfs(current_node, depth, visited, prefix=""):
        if depth > max_depth or current_node in visited:
            return
        visited.add(current_node)

        edges = G.out_edges(current_node, data=True) if direction == "downstream" else G.in_edges(current_node, data=True)

        for u, v, data in edges:
            target = v if direction == "downstream" else u
            if data.get("relationship") == "calls":
                t_data = G.nodes.get(target, {})
                t_name = t_data.get("name", target)
                t_type = t_data.get("type", "Method")
                rel_label = "calls" if direction == "downstream" else "called_by"
                lines.append(f"{prefix}|-- {rel_label}: [{t_type}] {t_name}")
                structured_tree.append({
                    "depth": depth,
                    "relationship": rel_label,
                    "target_id": target,
                    "target_name": t_name,
                    "target_type": t_type
                })
                dfs(target, depth + 1, visited.copy(), prefix + "    ")

    root_data = G.nodes.get(start_node, {})
    lines.append(f"[{root_data.get('type', 'Method')}] {root_data.get('name', start_node)}")
    dfs(start_node, 1, set())

    return {
        "symbol": root_data.get("name", start_node),
        "node_id": start_node,
        "direction": direction,
        "max_depth": max_depth,
        "tree_view": "\n".join(lines),
        "calls_found": len(structured_tree),
        "hierarchy": structured_tree
    }


@server.tool()
def get_ticket(key: str) -> Dict[str, Any]:
    """
    Retrieve a canonical ticket by its key (e.g. 'FP-123', '#42', or 'main:FP-123')
    from the TicketStore together with its connected neighbors in the knowledge graph.

    Args:
        key: The ticket key or `<source>:<key>` uid.
    """
    from okfgraph.tickets.store import open_store

    G = get_graph()
    ticket_dict: Optional[Dict[str, Any]] = None
    node_id: Optional[str] = None

    if _PROJECT_CONFIG is not None:
        store = open_store(_PROJECT_CONFIG)
        ticket = store.get(key)
        if ticket is not None:
            ticket_dict = ticket.to_dict()
            candidate_id = f"ticket:{ticket.source}:{ticket.key}"
            if candidate_id in G:
                node_id = candidate_id

    if node_id is None:
        # Search graph nodes for matching ticket node
        key_lower = key.lower().strip()
        for nid, ndata in G.nodes(data=True):
            if ndata.get("type") == "Ticket":
                if (
                    str(nid).lower() == key_lower
                    or str(nid).lower().endswith(f":{key_lower}")
                    or str(ndata.get("ticket_key", "")).lower() == key_lower
                ):
                    node_id = nid
                    break

    if ticket_dict is None and node_id is None:
        return {"error": f"Ticket '{key}' not found in TicketStore or knowledge graph."}

    neighbors = get_neighbors(node_id, direction="both", limit=50) if (node_id and node_id in G) else []
    return {
        "key": key,
        "node_id": node_id,
        "ticket": ticket_dict,
        "graph_node": dict(G.nodes[node_id]) if (node_id and node_id in G) else None,
        "neighbors": neighbors,
    }


@server.tool()
def read_code_snippet(node_id: str, max_lines: int = 60) -> Dict[str, Any]:
    """
    Retrieve symbol-grounded source code snippet or definition directly from the source repository file.

    Args:
        node_id: Node ID possessing a source code reference or file path.
        max_lines: Maximum lines to return around the symbol definition.
    """
    G = get_graph()
    if node_id not in G:
        return {"error": f"Node '{node_id}' not found."}

    data = G.nodes[node_id]
    fpath = data.get("filepath") or data.get("source_file") or data.get("source")
    if not fpath:
        return {"error": f"Node '{node_id}' does not have a linked source file path."}

    # Resolve path relative to project folder if needed
    if not os.path.isabs(fpath) and _PROJECT_CONFIG:
        fpath = os.path.join(_PROJECT_CONFIG.project_folder, fpath)

    try:
        if is_sensitive_file(fpath):
            return {"error": f"Access denied: reading sensitive file '{os.path.basename(fpath)}' is not permitted."}
        if _PROJECT_CONFIG:
            allowed_roots = [
                r for r in (_PROJECT_CONFIG.source_code_repo, _PROJECT_CONFIG.project_folder) if r
            ]
            fpath = ensure_within_directory(fpath, allowed_roots)
    except SecurityError as sec_err:
        return {"error": str(sec_err)}

    if not os.path.exists(fpath):
        return {"error": f"File does not exist on disk: {fpath}"}

    try:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            total_lines = len(f.readlines())
        sym_name = data.get("name")
        snippet = extract_grounded_code_snippet(fpath, symbol_name=sym_name, max_lines=max_lines) or ""
        return {
            "node_id": node_id,
            "symbol": sym_name,
            "filepath": fpath,
            "total_lines": total_lines,
            "snippet_lines": min(total_lines, max_lines),
            "code": snippet
        }
    except Exception as e:
        return {"error": f"Failed reading file '{fpath}': {str(e)}"}


# ---------------------------------------------------------------------------
# Graph Creation, Ingestion, Structuring & Mutation MCP Tools
# ---------------------------------------------------------------------------

def _require_project_config(project_path: Optional[str] = None) -> ProjectConfig:
    global _PROJECT_CONFIG
    checked_path = _validate_project_path_override(project_path)
    if checked_path:
        _PROJECT_CONFIG = load_config(checked_path)
    elif _PROJECT_CONFIG is None:
        init_graph(None)
    if _PROJECT_CONFIG is None:
        raise RuntimeError(
            "No project configuration loaded. Pass `project_path` or start the MCP server with `--project <path>`."
        )
    return _PROJECT_CONFIG


@server.tool()
def sync_tickets(
    source: Optional[str] = None,
    full: bool = False,
    follow_links: Optional[bool] = None,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Synchronize tickets from configured ticket sources (Jira, GitHub, GitLab, Azure DevOps, local files)
    into the canonical TicketStore so they can be linked into the knowledge graph.

    Args:
        source: Optional specific ticket source name to sync (default: all enabled sources).
        full: Force a full sync ignoring incremental cursor state.
        follow_links: Override source `follow_links` setting to auto-fetch linked cross-project tickets.
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("sync_tickets")
        from okfgraph.tickets.sync import sync_project_tickets
        from okfgraph.tickets.store import open_store

        cfg = _require_project_config(project_path)
        rc = sync_project_tickets(
            cfg,
            source_filter=source,
            full=full,
            follow_links=follow_links,
        )
        store = open_store(cfg)
        all_tickets = store.load_all()
        components = store.load_components()
        return {
            "status": "ok" if rc == 0 else "partial_failure",
            "exit_code": rc,
            "total_tickets_in_store": len(all_tickets),
            "total_components_in_store": len(components),
        }
    except Exception as e:
        return {"error": f"Ticket sync failed: {str(e)}"}


@server.tool()
def fetch_tickets(
    keys: List[str],
    source: Optional[str] = None,
    pin: bool = False,
    follow_links: bool = False,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Fetch one or more specific (including cross-project) tickets by key on demand into TicketStore
    using an existing ticket source's credentials, without altering the main incremental sync cursor.

    Args:
        keys: List of ticket keys to fetch (e.g. ["PROJ2-123", "INFRA-45"]).
        source: Optional ticket source name to use (default: first enabled source).
        pin: If True, persist fetched keys to `extra_tickets` in project.yaml for future syncs.
        follow_links: If True, also fetch linked tickets referenced by the fetched tickets.
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("fetch_tickets")
        from okfgraph.tickets.sync import fetch_tickets_by_keys

        cfg = _require_project_config(project_path)
        return fetch_tickets_by_keys(
            cfg,
            keys=keys,
            source_filter=source,
            pin=pin,
            follow_links=follow_links,
        )
    except Exception as e:
        return {"error": f"Ticket fetch failed: {str(e)}"}


@server.tool()
def sync_documents(
    source: Optional[str] = None,
    full: bool = False,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Synchronize remote documents from configured plug-and-play document sources
    (Google Drive, OneDrive/SharePoint, Confluence, HTTP, or custom Python plugins)
    into the local business docs cache before running `extract_raw_documents`.

    Args:
        source: Optional specific document source name to sync (default: all enabled sources).
        full: Force re-downloading all documents, ignoring ETag/modified_at incremental state.
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("sync_documents")
        from okfgraph.ingestion.documents.sync import sync_project_documents

        cfg = _require_project_config(project_path)
        return sync_project_documents(cfg, source_filter=source, full=full)
    except Exception as e:
        return {"error": f"Document sync failed: {str(e)}"}


@server.tool()
def extract_raw_documents(
    max_preview_chars: int = 3000,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run deterministic text extraction on all configured project documentation (.docx, .pptx, .txt, .md)
    and return the list of extracted raw text files so the MCP Host LLM can inspect and structure them
    via `get_raw_document_text` and `submit_structured_document`.

    Args:
        max_preview_chars: Maximum characters of preview text to include per document.
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("extract_raw_documents")
        from okfgraph.ingestion.business.extractor import load_document_metadata, process_document

        cfg = _require_project_config(project_path)
        docs_list = cfg.documentation_list or []
        out_dir = cfg.extracted_text_dir
        struct_dir = cfg.structured_json_dir
        os.makedirs(out_dir, exist_ok=True)
        os.makedirs(struct_dir, exist_ok=True)

        for doc_item in docs_list:
            if os.path.isfile(doc_item):
                process_document(doc_item, out_dir)
            elif os.path.isdir(doc_item):
                for root, _, files in os.walk(doc_item):
                    for fname in sorted(files):
                        if fname.startswith(".") or fname.endswith(".remote_meta.json"):
                            continue
                        fpath = os.path.join(root, fname)
                        if os.path.isfile(fpath):
                            process_document(fpath, out_dir)

        documents = []
        if os.path.exists(out_dir):
            for fname in sorted(os.listdir(out_dir)):
                if not fname.endswith(".txt"):
                    continue
                fpath = os.path.join(out_dir, fname)
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
                stem = os.path.splitext(fname)[0]
                structured_path = os.path.join(struct_dir, f"{stem}.json")
                doc_meta = load_document_metadata(out_dir, stem)
                documents.append({
                    "filename": fname,
                    "char_length": len(text),
                    "document_date": doc_meta.get("document_date"),
                    "modified_at": doc_meta.get("modified_at"),
                    "date_source": doc_meta.get("date_source"),
                    "is_structured": os.path.exists(structured_path),
                    "structured_json_path": structured_path if os.path.exists(structured_path) else None,
                    "preview": text[:max_preview_chars],
                })

        return {
            "extracted_text_dir": out_dir,
            "structured_json_dir": struct_dir,
            "documents_count": len(documents),
            "documents": documents,
        }
    except Exception as e:
        return {"error": f"Document extraction failed: {str(e)}"}


@server.tool()
def get_raw_document_text(
    filename: str,
    offset: int = 0,
    limit: int = 30000,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Retrieve the raw extracted text of a business/technical document along with the target schema
    required by `submit_structured_document`, enabling the Host LLM to structure documents directly over MCP.

    Args:
        filename: Name of the extracted `.txt` file in `extracted_text_dir`.
        offset: Character offset to start reading from.
        limit: Maximum number of characters to return.
        project_path: Optional path to project.yaml.
    """
    try:
        cfg = _require_project_config(project_path)
        candidate = os.path.join(cfg.extracted_text_dir, filename)
        fpath = ensure_within_directory(candidate, [cfg.extracted_text_dir])
        if not os.path.exists(fpath) and not filename.endswith(".txt"):
            fpath = ensure_within_directory(f"{candidate}.txt", [cfg.extracted_text_dir])
        if is_sensitive_file(fpath):
            return {"error": f"Access denied: '{filename}' is a protected file."}
        if not os.path.exists(fpath):
            return {"error": f"Extracted document '{filename}' not found in {cfg.extracted_text_dir}."}

        from okfgraph.ingestion.business.extractor import load_document_metadata

        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            full_text = f.read()

        doc_meta = load_document_metadata(cfg.extracted_text_dir, os.path.basename(fpath))
        slice_text = full_text[offset : offset + limit]
        return {
            "filename": os.path.basename(fpath),
            "document_metadata": doc_meta,
            "business_context": cfg.business_context,
            "total_chars": len(full_text),
            "offset": offset,
            "returned_chars": len(slice_text),
            "text": slice_text,
            "target_schema": {
                "document_title": "<clear English title>",
                "summary": "<3-5 sentence English summary>",
                "business_rules": [
                    {
                        "category": "<Supply Chain | Architecture | Constraints | Production Planning | General>",
                        "rule_description": "<full English description of the rule>",
                        "context": "<when / where this rule applies>",
                        "effective_date": "<optional YYYY-MM-DD if explicitly stated in text>",
                    }
                ],
                "key_entities": [
                    {
                        "name": "<entity name>",
                        "description": "<English description>",
                    }
                ],
                "processes": [
                    {
                        "name": "<process name>",
                        "steps": ["<step 1>", "<step 2>"],
                    }
                ],
                "related_ticket_keywords": ["<keyword1>", "<keyword2>"],
            },
        }
    except Exception as e:
        return {"error": f"Failed reading document '{filename}': {str(e)}"}


@server.tool()
def submit_structured_document(
    filename: str,
    document_title: str,
    summary: str,
    business_rules: List[Dict[str, str]],
    key_entities: List[Dict[str, str]],
    processes: Optional[List[Dict[str, Any]]] = None,
    related_ticket_keywords: Optional[List[str]] = None,
    document_date: Optional[str] = None,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Save LLM-structured business rules, key entities, and processes for a document directly into
    `structured_json_dir`, link related tickets from TicketStore, and update the structured knowledge base.

    Args:
        filename: Source filename or stem (e.g. 'spec.txt' or 'spec').
        document_title: Clear English title of the document.
        summary: 3-5 sentence summary of the document.
        business_rules: List of dicts with `category`, `rule_description`, `context`, and optional `effective_date`.
        key_entities: List of dicts with `name` and `description`.
        processes: Optional list of dicts with `name` and `steps`.
        related_ticket_keywords: Optional keywords used to match related tickets in TicketStore.
        document_date: Optional ISO date string; auto-populated from extracted document metadata if omitted.
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("submit_structured_document")
        from okfgraph.ingestion.business.extractor import load_document_metadata
        from okfgraph.tickets.store import open_store
        from okfgraph.tickets.search import find_related_tickets

        cfg = _require_project_config(project_path)
        os.makedirs(cfg.structured_json_dir, exist_ok=True)

        stem = os.path.splitext(os.path.basename(filename))[0]
        if not stem or stem in (".", ".."):
            return {"error": f"Invalid document filename '{filename}'."}
        out_json_path = ensure_within_directory(
            os.path.join(cfg.structured_json_dir, f"{stem}.json"),
            [cfg.structured_json_dir],
        )

        doc_meta = load_document_metadata(cfg.extracted_text_dir, stem)
        resolved_date = document_date or doc_meta.get("document_date")

        keywords = related_ticket_keywords or [e.get("name", "") for e in key_entities if e.get("name")]
        store = open_store(cfg)
        related_tickets = find_related_tickets(store, [k for k in keywords if k], max_results=5)

        payload: Dict[str, Any] = {
            "source_file": filename,
            "document_title": document_title,
            "summary": summary,
            "business_rules": business_rules,
            "key_entities": key_entities,
            "processes": processes or [],
            "related_ticket_keywords": keywords,
            "related_tickets": related_tickets,
            "related_jira_tasks": related_tickets,
        }
        if resolved_date:
            payload["document_date"] = resolved_date
        if doc_meta:
            payload["document_metadata"] = doc_meta
            for field in ("created_at", "modified_at", "date_source", "author", "revision"):
                if doc_meta.get(field):
                    payload[field] = doc_meta[field]

        with open(out_json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

        return {
            "status": "saved",
            "output_json": out_json_path,
            "document_date": resolved_date,
            "rules_saved": len(business_rules),
            "entities_saved": len(key_entities),
            "related_tickets_matched": len(related_tickets),
        }
    except Exception as e:
        return {"error": f"Failed saving structured document '{filename}': {str(e)}"}


@server.tool()
def extract_code_ast(
    project_path: Optional[str] = None,
    extractor_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run deterministic source code AST extraction via the registered CodeExtractor plugin
    (built-in `python` / `graphify`, or any installed `okfgraph.code_extractors` plugin)
    and merge extracted classes, methods, functions, and edges into the knowledge graph.

    Args:
        project_path: Optional path to project.yaml.
        extractor_name: Optional explicit extractor plugin name (auto-detected from file_extensions if omitted).
    """
    try:
        _check_mutation_allowed("extract_code_ast")
        cfg = _require_project_config(project_path)
        if not cfg.source_code_repo or not os.path.exists(cfg.source_code_repo):
            return {"error": f"Source code repository not configured or does not exist: {cfg.source_code_repo}"}

        from okfgraph.ingestion.code.registry import resolve_code_extractor

        out_file = cfg.knowledge_graph_json
        os.makedirs(os.path.dirname(os.path.abspath(out_file)), exist_ok=True)
        extractor = resolve_code_extractor(
            getattr(cfg, "file_extensions", None),
            preferred_name=extractor_name,
        )

        if extractor.name == "graphify":
            from okfgraph.ingestion.code.graphify_importer import import_graphify_graph

            graphify_json = os.path.join(cfg.extracted_code_dir, "graph.json")
            existing = None
            if os.path.exists(out_file):
                with open(out_file, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            merged = import_graphify_graph(graphify_json, existing_graph=existing)
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2)

            init_graph(cfg.project_yaml_path if hasattr(cfg, "project_yaml_path") else project_path)
            return {
                "extractor": "graphify",
                "total_nodes": len(merged.get("nodes", [])),
                "total_edges": len(merged.get("edges", [])),
                "knowledge_graph_json": out_file,
            }

        code_graph = extractor.extract(cfg.source_code_repo, cfg)
        if os.path.exists(out_file):
            with open(out_file, "r", encoding="utf-8") as f:
                existing = json.load(f)
        else:
            existing = {"metadata": {}, "nodes": [], "edges": []}

        existing_nodes = {n["id"]: n for n in existing.get("nodes", []) if "id" in n}
        added_nodes = 0
        for n in code_graph.get("nodes", []):
            nid = n.get("id")
            if nid and nid not in existing_nodes:
                existing.setdefault("nodes", []).append(n)
                existing_nodes[nid] = n
                added_nodes += 1

        existing_edges = {
            (e.get("source"), e.get("target"), e.get("relationship", e.get("type", "related_to")))
            for e in existing.get("edges", [])
        }
        added_edges = 0
        for e in code_graph.get("edges", []):
            key = (e.get("source"), e.get("target"), e.get("relationship", e.get("type", "related_to")))
            if key not in existing_edges:
                existing.setdefault("edges", []).append(e)
                existing_edges.add(key)
                added_edges += 1

        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2)

        init_graph(cfg.project_yaml_path if hasattr(cfg, "project_yaml_path") else project_path)
        return {
            "extractor": extractor.name,
            "code_nodes_extracted": len(code_graph.get("nodes", [])),
            "code_edges_extracted": len(code_graph.get("edges", [])),
            "new_nodes_merged": added_nodes,
            "new_edges_merged": added_edges,
            "knowledge_graph_json": out_file,
        }
    except Exception as e:
        return {"error": f"Code AST extraction failed: {str(e)}"}


@server.tool()
def upsert_graph_knowledge(
    nodes: Optional[List[Dict[str, Any]]] = None,
    edges: Optional[List[Dict[str, Any]]] = None,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Directly create or update nodes (`Entity`, `BusinessRule`, `Concept`, `Ticket`, `CodeClass`, `CodeMethod`, etc.)
    and semantic edges (`implements`, `applies_to`, `references_concept`, `calls`, `relates_to`, etc.)
    in `knowledge_graph.json` and hot-reload the in-memory graph and BM25 index.

    Args:
        nodes: List of node dicts (each must contain at least `id`, `type`, and `name`).
        edges: List of edge dicts (each must contain `source`, `target`, and `relationship`).
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("upsert_graph_knowledge")
        cfg = _require_project_config(project_path)
        kg_file = cfg.knowledge_graph_json
        os.makedirs(os.path.dirname(kg_file), exist_ok=True)

        if os.path.exists(kg_file):
            with open(kg_file, "r", encoding="utf-8") as f:
                graph_data = json.load(f)
        else:
            graph_data = {"metadata": {}, "nodes": [], "edges": []}

        existing_nodes = {n["id"]: n for n in graph_data.get("nodes", []) if "id" in n}
        nodes_upserted = 0
        for n in nodes or []:
            nid = n.get("id")
            if not nid:
                continue
            if nid in existing_nodes:
                existing_nodes[nid].update(n)
            else:
                existing_nodes[nid] = n
            nodes_upserted += 1

        graph_data["nodes"] = list(existing_nodes.values())

        existing_edges = {
            (e.get("source"), e.get("target"), e.get("relationship", e.get("type", "related_to")))
            for e in graph_data.get("edges", [])
        }
        edges_added = 0
        for e in edges or []:
            u = e.get("source")
            v = e.get("target")
            rel = e.get("relationship") or e.get("type") or "related_to"
            if not u or not v:
                continue
            key = (u, v, rel)
            if key not in existing_edges:
                graph_data.setdefault("edges", []).append({
                    "source": u,
                    "target": v,
                    "relationship": rel,
                })
                existing_edges.add(key)
                edges_added += 1

        graph_data.setdefault("metadata", {})["nodes_count"] = len(graph_data["nodes"])
        graph_data["metadata"]["edges_count"] = len(graph_data["edges"])

        with open(kg_file, "w", encoding="utf-8") as f:
            json.dump(graph_data, f, indent=2, ensure_ascii=False)

        init_graph(project_path)
        return {
            "status": "updated",
            "nodes_upserted": nodes_upserted,
            "edges_added": edges_added,
            "total_nodes": len(graph_data["nodes"]),
            "total_edges": len(graph_data["edges"]),
            "knowledge_graph_json": kg_file,
        }
    except Exception as e:
        return {"error": f"Failed upserting graph knowledge: {str(e)}"}


@server.tool()
def build_and_reload_graph(
    extract_code: bool = True,
    link_entities: bool = True,
    project_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Assemble the complete OKFGraph Knowledge Graph from structured business documents, concepts,
    TicketStore tickets/components, and code AST nodes, run cross-domain entity/ticket/commit linking,
    and hot-reload the in-memory graph and SOTA BM25 index.

    Args:
        extract_code: Whether to also run deterministic code AST extraction if `source_code_repo` is configured.
        link_entities: Whether to run cross-domain linking (`okfgraph.graph.linker`) connecting business rules & tickets to code.
        project_path: Optional path to project.yaml.
    """
    try:
        _check_mutation_allowed("build_and_reload_graph")
        from okfgraph.graph.builder import build_knowledge_graph
        from okfgraph.graph.linker import link_business_to_code

        cfg = _require_project_config(project_path)
        graph_json, _ = build_knowledge_graph(cfg)

        code_result = None
        if extract_code and cfg.source_code_repo and os.path.exists(cfg.source_code_repo):
            code_result = extract_code_ast(project_path=project_path)

        new_links = 0
        if link_entities and os.path.exists(cfg.knowledge_graph_json):
            with open(cfg.knowledge_graph_json, "r", encoding="utf-8") as f:
                current_graph = json.load(f)
            updated_graph, new_links = link_business_to_code(current_graph, cfg=cfg)
            with open(cfg.knowledge_graph_json, "w", encoding="utf-8") as f:
                json.dump(updated_graph, f, indent=2, ensure_ascii=False)

        init_graph(project_path)
        stats = graph_summary()
        return {
            "status": "built_and_reloaded",
            "cross_domain_links_created": new_links,
            "code_extraction": code_result,
            "graph_stats": stats,
        }
    except Exception as e:
        return {"error": f"Graph build failed: {str(e)}"}


@server.tool()
def migrate_project_config(
    project_path: Optional[str] = None,
    dry_run: bool = False,
    no_backup: bool = False,
) -> Dict[str, Any]:
    """
    Inspect or migrate project.yaml to the latest schema version (schema_version: 2).
    Converts legacy 'jira' and 'inputs.user_stories' blocks to modern 'tickets.sources',
    consolidates 'repository_path', and reloads the active configuration into memory.

    Args:
        project_path: Optional path to project.yaml (default: auto-detected from candidate paths).
        dry_run: If True, previews migration changes without modifying files on disk.
        no_backup: If True, skips creating a .bak backup file when saving.
    """
    try:
        if not dry_run:
            _check_mutation_allowed("migrate_project_config")
        _validate_project_path_override(project_path)
        import yaml
        from okfgraph.core.config import (
            CURRENT_SCHEMA_VERSION,
            migrate_project_config_dict,
            migrate_project_config_file,
        )

        cfg_file = project_path
        if not cfg_file:
            candidates = ["project.yaml", "okfgraph.yaml", ".okfgraph.yaml"]
            for c in candidates:
                if os.path.exists(c):
                    cfg_file = os.path.abspath(c)
                    break
            if not cfg_file and _PROJECT_CONFIG:
                cfg_file = _PROJECT_CONFIG.yaml_path

        if not cfg_file or not os.path.exists(cfg_file):
            return {"error": f"Project configuration file not found: {cfg_file or 'None'}."}

        with open(cfg_file, "r", encoding="utf-8") as f:
            raw_data = yaml.safe_load(f) or {}

        current_v = int(raw_data.get("schema_version", 1))
        if current_v >= CURRENT_SCHEMA_VERSION:
            return {
                "status": "already_up_to_date",
                "project_file": cfg_file,
                "schema_version": current_v,
                "message": f"'{cfg_file}' is already at the latest schema_version ({current_v}).",
            }

        if dry_run:
            migrated, changes = migrate_project_config_dict(raw_data)
            return {
                "status": "dry_run",
                "project_file": cfg_file,
                "current_schema_version": current_v,
                "target_schema_version": CURRENT_SCHEMA_VERSION,
                "changes": changes,
                "message": "Dry run complete. No files were modified on disk.",
            }

        changes, backup_file = migrate_project_config_file(cfg_file, backup=not no_backup)
        # Hot-reload in-memory configuration
        init_graph(cfg_file)

        return {
            "status": "migrated",
            "project_file": cfg_file,
            "previous_schema_version": current_v,
            "schema_version": CURRENT_SCHEMA_VERSION,
            "backup_file": backup_file,
            "changes": changes,
            "config_warnings": _PROJECT_CONFIG.config_warnings if _PROJECT_CONFIG else [],
        }
    except Exception as e:
        return {"error": f"Configuration migration failed: {str(e)}"}



_LOADED_MCP_PLUGINS: List[Dict[str, Any]] = []


@server.tool()
def list_plugins() -> Dict[str, Any]:
    """List installed OKFGraph code extractors and loaded MCP server plugins."""
    from okfgraph.ingestion.code.registry import list_code_extractors

    extractors = {
        name: {
            "extensions": list(cls.extensions),
            "description": cls.description,
            "priority": getattr(cls, "priority", 50),
        }
        for name, cls in list_code_extractors().items()
    }
    return {
        "code_extractors": extractors,
        "mcp_plugins": list(_LOADED_MCP_PLUGINS),
    }


def _build_plugin_context():
    from okfgraph.query.mcp_plugins import MCPPluginContext

    return MCPPluginContext(
        get_graph=lambda: _GRAPH,
        get_retriever=lambda: _RETRIEVER,
        get_config=lambda: _PROJECT_CONFIG,
        is_read_only=lambda: bool(_READ_ONLY_MODE or os.environ.get("OKFGRAPH_MCP_READ_ONLY") == "1"),
        reload_graph=init_graph,
    )


def main():
    import argparse
    import builtins
    import sys

    parser = argparse.ArgumentParser(description="OKFGraph MCP Server")
    parser.add_argument("--project", default=None, help="Path to project.yaml")
    parser.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"], help="MCP transport protocol (default: stdio)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host for SSE / HTTP transport (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port for SSE / HTTP transport")
    parser.add_argument("--read-only", action="store_true", help="Disable all graph/config mutation and remote sync tools")
    parser.add_argument("--allow-dynamic-project", action="store_true", help="Allow tool calls to switch project_path at runtime")
    parser.add_argument("--disable-plugins", action="store_true", help="Disable loading external okfgraph.mcp_plugins entry points")
    args = parser.parse_args()

    if args.read_only:
        set_read_only_mode(True)

    if args.transport == "stdio":
        # Protect JSON-RPC stdout wire from diagnostic print() calls in downstream modules
        _orig_print = builtins.print

        def _stderr_print(*p_args, **p_kwargs):
            if p_kwargs.get("file") is None:
                p_kwargs["file"] = sys.stderr
            return _orig_print(*p_args, **p_kwargs)

        builtins.print = _stderr_print
    else:
        loopback_hosts = {"127.0.0.1", "localhost", "::1"}
        if args.host not in loopback_hosts and not os.environ.get("OKFGRAPH_MCP_AUTH_TOKEN"):
            print(
                f"[!] Refusing to bind MCP {args.transport} server to non-loopback host '{args.host}' "
                "without OKFGRAPH_MCP_AUTH_TOKEN set.",
                file=sys.stderr,
                flush=True,
            )
            sys.exit(1)

    init_graph(args.project)
    if _PROJECT_CONFIG and not args.allow_dynamic_project:
        lock_project_config(_PROJECT_CONFIG.yaml_path)

    from okfgraph.query.mcp_plugins import load_mcp_plugins

    global _LOADED_MCP_PLUGINS
    _LOADED_MCP_PLUGINS = load_mcp_plugins(
        server,
        _build_plugin_context(),
        disabled=bool(args.disable_plugins),
    )

    mode_label = "read-only" if (_READ_ONLY_MODE or os.environ.get("OKFGRAPH_MCP_READ_ONLY") == "1") else "read-write"
    print(f"[*] Starting OKFGraph MCP Server ({args.transport}, {mode_label})...", file=sys.stderr, flush=True)

    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        run_sig = inspect.signature(server.run)
        run_kwargs: Dict[str, Any] = {"transport": args.transport, "port": args.port}
        if "host" in run_sig.parameters:
            run_kwargs["host"] = args.host
        elif hasattr(server, "settings") and hasattr(server.settings, "host"):
            server.settings.host = args.host
        server.run(**run_kwargs)


if __name__ == "__main__":
    main()
