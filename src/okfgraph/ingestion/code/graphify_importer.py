"""
import_graphify.py
Reads the Graphify-generated graph.json and converts it into our pipeline's
knowledge_graph_nodes_edges.json format.

Graphify Schema (actual):
  Nodes: {id, label, file_type, source_file, source_location, _origin, _callable, _callable_class, confidence}
    file_type: "code" | "concept"
  Edges: {source, target, relation, context, confidence, source_file, source_location, weight, _origin}
    relation: "contains" | "imports_from" | "calls" | "imports" | "indirect_call" | "extends" | "dynamic_import" | "method"
    confidence: "EXTRACTED" | "INFERRED"
"""
import os
import sys
import json
import re
import argparse


def _node_id(prefix: str, name: str) -> str:
    """Generate a stable node ID from prefix + name."""
    clean = re.sub(r"[^a-zA-Z0-9_.]", "_", name)
    return f"{prefix}_{clean}"


# Mapping from Graphify edge relations to our edge relationship names
GRAPHIFY_EDGE_MAP = {
    "contains": "contains",
    "imports_from": "imports",
    "imports": "imports",
    "calls": "calls",
    "indirect_call": "calls",
    "extends": "inherits",
    "dynamic_import": "imports",
    "method": "has_method",
}


def import_graphify_graph(graphify_json_path: str, existing_graph: dict = None) -> dict:
    """
    Read Graphify's graph.json and convert to our pipeline's node/edge format.
    """
    if not os.path.exists(graphify_json_path):
        print(f"[!] Graphify graph.json not found: {graphify_json_path}")
        return existing_graph or {"nodes": [], "edges": []}

    with open(graphify_json_path, "r", encoding="utf-8") as f:
        graphify_data = json.load(f)

    graphify_nodes = graphify_data.get("nodes", [])
    graphify_edges = graphify_data.get("edges", [])

    print(f"[*] Graphify graph loaded: {len(graphify_nodes)} nodes, {len(graphify_edges)} edges")

    # Initialize or use existing graph
    if existing_graph:
        graph = existing_graph
    else:
        graph = {"nodes": [], "edges": []}

    existing_node_ids = {n["id"]: n for n in graph["nodes"]}
    existing_edge_keys = {(e["source"], e["target"], e["relationship"]) for e in graph["edges"]}

    new_nodes = 0
    new_edges = 0

    # ── Convert Nodes ─────────────────────────────────────────────────────────
    for gnode in graphify_nodes:
        g_id = gnode.get("id", "")
        g_label = gnode.get("label", g_id)
        g_file_type = gnode.get("file_type", "code")
        g_source_file = gnode.get("source_file", "")
        g_callable = gnode.get("_callable", False)
        g_callable_class = gnode.get("_callable_class", "")

        # Determine our node type based on Graphify's metadata
        if g_file_type == "concept":
            our_type = "CodeConcept"
        elif g_callable and g_callable_class:
            our_type = "CodeMethod"
        elif g_callable:
            our_type = "CodeMethod"
        elif g_source_file and not g_callable:
            # A file-level node
            our_type = "CodeModule"
        else:
            our_type = "CodeModule"

        # Use the Graphify ID directly to preserve edge references
        our_id = g_id

        if our_id not in existing_node_ids:
            node = {
                "id": our_id,
                "type": our_type,
                "name": g_label,
                "source_file": g_source_file,
                "description": "",  # Will be enriched by LLM in Phase 5B
                "origin": "graphify",
                "confidence": gnode.get("confidence", "EXTRACTED"),
            }

            graph["nodes"].append(node)
            existing_node_ids[our_id] = node
            new_nodes += 1

    # ── Convert Edges ─────────────────────────────────────────────────────────
    for gedge in graphify_edges:
        g_source = gedge.get("source", "")
        g_target = gedge.get("target", "")
        g_relation = gedge.get("relation", "references")
        g_confidence = gedge.get("confidence", "EXTRACTED")

        # Only import edges where both nodes exist
        if g_source not in existing_node_ids or g_target not in existing_node_ids:
            continue

        our_rel = GRAPHIFY_EDGE_MAP.get(g_relation, "references")
        edge_key = (g_source, g_target, our_rel)

        if edge_key not in existing_edge_keys:
            edge = {
                "source": g_source,
                "target": g_target,
                "relationship": our_rel,
                "confidence": g_confidence,
                "origin": "graphify",
                "description": gedge.get("context", ""),
            }
            graph["edges"].append(edge)
            existing_edge_keys.add(edge_key)
            new_edges += 1

    print(f"[+] Imported from Graphify: {new_nodes} new nodes, {new_edges} new edges")
    
    # Print breakdown
    type_counts = {}
    for n in graph["nodes"]:
        t = n.get("type", "?")
        type_counts[t] = type_counts.get(t, 0) + 1
    print(f"    Node types: {type_counts}")
    
    rel_counts = {}
    for e in graph["edges"]:
        r = e.get("relationship", "?")
        rel_counts[r] = rel_counts.get(r, 0) + 1
    print(f"    Edge types: {rel_counts}")
    
    return graph


def main():
    parser = argparse.ArgumentParser(description="Import Graphify graph into pipeline knowledge graph")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from config import load_config
    cfg = load_config(args.project)

    graphify_json = os.path.join(cfg.graphify_output_dir, "graph.json")

    # Load existing graph if it exists (from business knowledge phases)
    existing_graph = None
    if os.path.exists(cfg.knowledge_graph_json):
        with open(cfg.knowledge_graph_json, "r", encoding="utf-8") as f:
            existing_graph = json.load(f)
        print(f"[*] Loaded existing graph: {len(existing_graph.get('nodes', []))} nodes, {len(existing_graph.get('edges', []))} edges")

    # Import and merge
    merged_graph = import_graphify_graph(graphify_json, existing_graph)

    # Save
    os.makedirs(os.path.dirname(cfg.knowledge_graph_json), exist_ok=True)
    with open(cfg.knowledge_graph_json, "w", encoding="utf-8") as f:
        json.dump(merged_graph, f, indent=2, ensure_ascii=False)

    print(f"[+] Merged graph saved: {len(merged_graph['nodes'])} total nodes, {len(merged_graph['edges'])} total edges")
    print(f"[+] Output: {cfg.knowledge_graph_json}")

    # Delete stale chroma vector DB if it exists (force re-index on next chat)
    chroma_dir = os.path.join(os.path.dirname(cfg.knowledge_graph_json), "chroma_graph_db")
    if os.path.isdir(chroma_dir):
        import shutil
        shutil.rmtree(chroma_dir)
        print(f"[*] Deleted stale ChromaDB index at {chroma_dir} (will rebuild on next chat)")


if __name__ == "__main__":
    main()
