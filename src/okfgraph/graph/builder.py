import os
import json
import glob
import re
import argparse
from datetime import datetime, timezone
from okfgraph.core.config import load_config
from okfgraph.tickets.store import TicketStore, open_store


def sanitize_id(text):
    if not text:
        return "unknown"
    return re.sub(r'[^a-zA-Z0-9_]', '_', text.strip().replace(" ", "_")).lower()


def build_knowledge_graph(cfg):
    DATA_DIR = cfg.structured_json_dir
    OUTPUT_DIR = os.path.dirname(cfg.knowledge_graph_json)

    nodes_dict = {}
    edges = []

    # 1. Parse Structured JSON Data
    structured_dir = DATA_DIR
    if structured_dir and os.path.exists(structured_dir):
        for json_file in glob.glob(os.path.join(structured_dir, "*.json")):
            with open(json_file, 'r', encoding='utf-8') as f:
                try:
                    data = json.load(f)
                except Exception as e:
                    print(f"[!] Failed to parse {json_file}: {e}")
                    continue

                source_doc = os.path.basename(json_file)
                doc_date = data.get("document_date") or data.get("modified_at") or data.get("created_at")
                doc_date_source = data.get("date_source")

                # Extract Entities (Deduplicate; keep newest document_date if updated)
                for entity in data.get("key_entities", []):
                    if not entity.get("name"):
                        continue
                    ent_id = f"entity:{sanitize_id(entity.get('name'))}"
                    if ent_id not in nodes_dict:
                        ent_node = {
                            "id": ent_id,
                            "type": "Entity",
                            "name": entity.get("name"),
                            "description": entity.get("description", ""),
                            "source": source_doc,
                        }
                        if doc_date:
                            ent_node["document_date"] = doc_date
                            ent_node["updated_at"] = doc_date
                        nodes_dict[ent_id] = ent_node
                    elif doc_date:
                        prev_date = nodes_dict[ent_id].get("updated_at") or ""
                        if str(doc_date) > str(prev_date):
                            nodes_dict[ent_id]["document_date"] = doc_date
                            nodes_dict[ent_id]["updated_at"] = doc_date

                # Extract Rules
                rules_list = data.get("rules", []) or data.get("business_rules", [])
                for i, rule in enumerate(rules_list):
                    rule_desc = rule.get("rule_description")
                    if not rule_desc:
                        continue

                    # Truncate for ID if no title exists
                    title = rule.get("title") or (rule_desc[:30] + "...")
                    rule_id = f"rule:{sanitize_id(source_doc)}_{i}"
                    effective_date = rule.get("effective_date") or doc_date

                    rule_node = {
                        "id": rule_id,
                        "type": "BusinessRule",
                        "name": title,
                        "description": rule_desc,
                        "category": rule.get("category", ""),
                        "context": rule.get("context", ""),
                        "source": source_doc,
                    }
                    if doc_date:
                        rule_node["document_date"] = doc_date
                    if effective_date:
                        rule_node["effective_date"] = effective_date
                        rule_node["updated_at"] = effective_date
                    if doc_date_source:
                        rule_node["date_source"] = doc_date_source
                    nodes_dict[rule_id] = rule_node

                    # Link ALL entities defined in this document to the rules in this document
                    for entity in data.get("key_entities", []):
                        if entity.get("name"):
                            edges.append({
                                "source": rule_id,
                                "target": f"entity:{sanitize_id(entity.get('name'))}",
                                "relationship": "applies_to"
                            })

    print(f"DEBUG: Edges after structured JSON: {len(edges)}")

    # 2. Parse Concept Markdown Files
    concepts_dir = cfg.markdown_concepts_dir
    concept_names = []
    if concepts_dir and os.path.exists(concepts_dir):
        for md_file in glob.glob(os.path.join(concepts_dir, "*.md")):
            name = os.path.basename(md_file).replace(".md", "")
            concept_names.append(name)
            concept_id = f"concept:{sanitize_id(name)}"

            nodes_dict[concept_id] = {
                "id": concept_id,
                "type": "Concept",
                "name": name,
                "source": os.path.basename(md_file)
            }

    # 3. Create semantic edges between Rules and Concepts
    for node in list(nodes_dict.values()):
        if node["type"] == "BusinessRule":
            desc = node.get("description", "").lower()
            for concept in concept_names:
                # Basic string matching for semantic linking (check original and spaced)
                c_original = concept.lower()
                c_spaced = concept.lower().replace("_", " ")

                # Special cases or short concepts might over-match, but this is a prototype
                if len(concept) > 4 and (c_original in desc or c_spaced in desc):
                    edges.append({
                        "source": node["id"],
                        "target": f"concept:{sanitize_id(concept)}",
                        "relationship": "references_concept"
                    })

    # 4. Ingest Canonical Tickets & Components via TicketStore
    store: TicketStore = open_store(cfg)
    tickets_map = store.load_all()
    stored_components = store.load_components()

    for comp in stored_components:
        comp_id = f"component:{comp.source}:{comp.name}"
        if comp_id not in nodes_dict:
            nodes_dict[comp_id] = {
                "id": comp_id,
                "type": "Component",
                "name": comp.name,
                "description": comp.description or "",
                "source": comp.source,
            }

    entity_nodes = [n for n in nodes_dict.values() if n["type"] == "Entity" and n.get("name")]

    for t in tickets_map.values():
        t_node_id = f"ticket:{t.source}:{t.key}"
        desc_truncated = (t.description or "")[:2000]
        t_node = {
            "id": t_node_id,
            "type": "Ticket",
            "name": f"{t.key} {t.title}".strip(),
            "ticket_key": t.key,
            "description": desc_truncated,
            "ticket_type": t.type,
            "status": t.status,
            "url": t.url,
            "source": t.source,
        }
        if t.created:
            t_node["created_at"] = t.created.isoformat()
        if t.updated:
            t_node["updated_at"] = t.updated.isoformat()
        nodes_dict[t_node_id] = t_node

        # Parent edge
        if t.parent_key:
            parent_node_id = f"ticket:{t.source}:{t.parent_key}"
            edges.append({
                "source": t_node_id,
                "target": parent_node_id,
                "relationship": "child_of",
            })

        # Component nodes & edges
        for comp_name in t.components:
            comp_id = f"component:{t.source}:{comp_name}"
            if comp_id not in nodes_dict:
                nodes_dict[comp_id] = {
                    "id": comp_id,
                    "type": "Component",
                    "name": comp_name,
                    "description": "",
                    "source": t.source,
                }
            edges.append({
                "source": t_node_id,
                "target": comp_id,
                "relationship": "belongs_to",
            })

        # TicketLink edges
        for lnk in t.links:
            if lnk.target_key:
                target_ticket_id = f"ticket:{t.source}:{lnk.target_key}"
                edges.append({
                    "source": t_node_id,
                    "target": target_ticket_id,
                    "relationship": lnk.type,
                })

        combined_text = f"{t.title} {t.description}".lower()

        # Concept matching on ticket title + description
        for concept in concept_names:
            c_original = concept.lower()
            c_spaced = concept.lower().replace("_", " ")
            if len(concept) > 4 and (c_original in combined_text or c_spaced in combined_text):
                edges.append({
                    "source": t_node_id,
                    "target": f"concept:{sanitize_id(concept)}",
                    "relationship": "references_concept",
                })

        # Entity matching on ticket title + description
        for ent_node in entity_nodes:
            ent_name = str(ent_node.get("name", "")).strip()
            if len(ent_name) > 4 and ent_name.lower() in combined_text:
                edges.append({
                    "source": t_node_id,
                    "target": ent_node["id"],
                    "relationship": "mentions_entity",
                })

    nodes = list(nodes_dict.values())

    # Generate JSON-LD (Schema.org / Custom vocabulary)
    json_ld = {
        "@context": "https://schema.org",
        "@graph": []
    }

    for node in nodes:
        ld_node = {
            "@id": f"okf:{node['id']}",
            "@type": node["type"],
            "name": node["name"],
        }
        if "description" in node:
            ld_node["description"] = node["description"]
        if "category" in node:
            ld_node["category"] = node["category"]
        if node.get("url"):
            ld_node["url"] = node["url"]
        if "source" in node:
            ld_node["subjectOf"] = {"@type": "CreativeWork", "name": node["source"]}

        # Attach edges
        related = []
        for edge in edges:
            if edge["source"] == node["id"]:
                related.append({
                    "@type": "LinkRole",
                    "linkRelationship": edge["relationship"],
                    "target": f"okf:{edge['target']}"
                })
        if related:
            ld_node["relatedTo"] = related

        json_ld["@graph"].append(ld_node)

    # 5. Save Outputs
    graph_json = {
        "metadata": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "nodes_count": len(nodes),
            "edges_count": len(edges)
        },
        "nodes": nodes,
        "edges": edges
    }

    out_file = cfg.knowledge_graph_json
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_ld = os.path.join(OUTPUT_DIR, "knowledge_graph.jsonld")

    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(graph_json, f, indent=2)

    with open(out_ld, "w", encoding="utf-8") as f:
        json.dump(json_ld, f, indent=2)

    print(f"[*] Successfully generated Knowledge Graph!")
    print(f"    - Found {len(nodes)} nodes")
    print(f"    - Generated {len(edges)} semantic edges")
    print(f"    - Saved to {out_file}")
    print(f"[*] Saved to {out_ld}")
    return graph_json, json_ld


def main():
    parser = argparse.ArgumentParser(description="Build OKF.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)
    build_knowledge_graph(cfg)


if __name__ == "__main__":
    main()
