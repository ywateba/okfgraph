"""
Replace the code layer of a knowledge graph with a fresh CodeExtractor result.
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

CODE_ORIGIN = "code_extractor"
_NON_CODE_TYPES = {"BusinessRule", "Entity", "Concept", "Feature", "Ticket", "Component", "Commit", "Document"}


def _edge_key(edge: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    return (edge.get("source"), edge.get("target"), edge.get("relationship", edge.get("type", "related_to")))


def merge_code_graph(existing: Dict[str, Any], code_graph: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, int]]:
    """Merge `code_graph` into `existing`, dropping code nodes and edges that are no longer extracted.

    Previous code nodes are those tagged with `origin: code_extractor`, or (for graphs written
    before tagging) any node whose type the extractor produces. Edges between two code nodes
    are replaced by the new extraction; edges from business nodes survive only while their
    code endpoint still exists.
    """
    new_nodes = [dict(n, origin=CODE_ORIGIN) for n in code_graph.get("nodes", []) if n.get("id")]
    new_ids = {n["id"] for n in new_nodes}
    code_types = {n.get("type") for n in new_nodes} - _NON_CODE_TYPES

    previous_code_ids = {
        n.get("id")
        for n in existing.get("nodes", [])
        if n.get("origin") == CODE_ORIGIN or n.get("type") in code_types
    }
    code_ids = previous_code_ids | new_ids

    nodes = [n for n in existing.get("nodes", []) if n.get("id") and n["id"] not in code_ids]
    nodes.extend(new_nodes)
    node_ids = {n["id"] for n in nodes}

    edges = []
    seen = set()
    kept_existing = 0
    for e in existing.get("edges", []):
        source, target = e.get("source"), e.get("target")
        if source in code_ids and target in code_ids:
            continue
        if source not in node_ids or target not in node_ids:
            continue
        key = _edge_key(e)
        if key not in seen:
            seen.add(key)
            edges.append(e)
            kept_existing += 1
    for e in code_graph.get("edges", []):
        if e.get("source") not in node_ids or e.get("target") not in node_ids:
            continue
        key = _edge_key(e)
        if key not in seen:
            seen.add(key)
            edges.append(e)

    merged = dict(existing)
    merged["nodes"] = nodes
    merged["edges"] = edges
    merged.setdefault("metadata", {})
    merged["metadata"] = dict(merged["metadata"], nodes_count=len(nodes), edges_count=len(edges))
    stats = {
        "code_nodes_removed": len(previous_code_ids - new_ids),
        "code_nodes_added": len(new_ids - previous_code_ids),
        "code_nodes_total": len(new_ids),
        "existing_edges_kept": kept_existing,
        "total_nodes": len(nodes),
        "total_edges": len(edges),
    }
    return merged, stats
