"""
SOTA GraphRAG Retrieval Engine for OKFGraph.

Combines best practices from modern GraphRAG literature:
1. Sparse BM25Okapi + Code-Aware Tokenizer (camelCase, snake_case, Ticket keys)
2. Dual-Level Node + Edge Triplet Indexing (LightRAG-style entity & relation retrieval)
3. Reciprocal Rank Fusion (RRF) across Exact Symbol, Sparse BM25, Edge Triplets, and Dense Vectors
4. Personalized PageRank (HippoRAG-style PPR) with semantic relation weights & hub dampening
5. Degree-Penalized Semantic Shortest Paths (Steiner-like multi-hop reasoning chains)
6. Louvain Topological Community Summaries for global / architectural queries (MS GraphRAG-style)
7. Symbol-Scoped AST Code Snippet Grounding (locates method definition instead of file header)
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

import networkx as nx

QueryMode = Literal["local", "global", "path", "hybrid"]

# Semantic importance weights for graph traversal (higher = stronger semantic coupling)
SEMANTIC_EDGE_WEIGHTS: dict[str, float] = {
    "implements": 3.0,
    "implemented_by": 3.0,
    "modeled_by": 2.8,
    "has_calculation": 2.5,
    "applies_to": 2.4,
    "mentions_entity": 2.3,
    "references_concept": 2.2,
    "references_ticket": 2.2,
    "blocks": 2.2,
    "child_of": 2.0,
    "has_subtask": 2.0,
    "belongs_to": 1.8,
    "calls": 1.8,
    "has_method": 1.6,
    "inherits": 2.2,
    "inherits_from": 2.2,
    "relates_to": 1.4,
    "has_attribute": 1.2,
    "contains": 1.0,
    "imports": 1.4,
}

_STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "from", "into", "what", "which",
    "where", "when", "how", "does", "are", "was", "were", "can", "could", "should",
    "would", "will", "about", "all", "any", "each", "between", "across", "show",
    "tell", "explain", "list", "give", "find",
}


def tokenize_code_and_text(text: str) -> list[str]:
    """
    Tokenize natural language, code identifiers (camelCase, PascalCase, snake_case),
    and ticket keys (e.g. FP-101, AB#1001, #42) into normalized lowercase tokens.
    """
    if not text:
        return []

    tokens: list[str] = []

    # 1. Preserve explicit ticket keys (e.g. fp-101, ab#1001, #42)
    for m in re.finditer(r"(?:[A-Za-z][A-Za-z0-9]+-\d+|AB#\d+|#\d+)", text):
        tokens.append(m.group(0).lower())

    # 2. Extract word/identifier chunks
    for raw_word in re.findall(r"[A-Za-z0-9_]+", text):
        w_lower = raw_word.lower()
        if len(w_lower) > 1 and w_lower not in _STOPWORDS:
            tokens.append(w_lower)

        # Split camelCase / PascalCase / snake_case into sub-tokens
        sub_parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z0-9]|\b)", raw_word)
        if len(sub_parts) > 1:
            for sp in sub_parts:
                sp_low = sp.lower()
                if len(sp_low) > 2 and sp_low not in _STOPWORDS:
                    tokens.append(sp_low)

    return tokens


def classify_query_mode(query: str) -> QueryMode:
    """Classify a user query into local, global, path, or hybrid GraphRAG mode."""
    q_low = query.lower().strip()

    # Path / connection intent
    if any(
        phrase in q_low
        for phrase in (
            "connect",
            "path between",
            "link between",
            "how is ",
            "related to",
            "trace from",
            "bridge between",
        )
    ):
        return "path"

    # Global / architectural summary intent
    if any(
        phrase in q_low
        for phrase in (
            "overview",
            "architecture",
            "all features",
            "all modules",
            "main components",
            "high level",
            "high-level",
            "summarize the project",
            "summary of the",
            "domains",
            "streams",
        )
    ):
        return "global"

    # Specific symbol or ticket key -> local + hybrid
    if re.search(r"(?:[A-Z][A-Z0-9]+-\d+|AB#\d+|#\d+|[a-z]+[A-Z][A-Za-z0-9]*)", query):
        return "local"

    return "hybrid"


class BM25GraphIndex:
    """
    Zero-dependency Okapi BM25 index over both Graph Nodes and Edge Triplets
    (LightRAG dual-level entity + relationship indexing).
    """

    def __init__(self, graph: nx.DiGraph, k1: float = 1.5, b: float = 0.75) -> None:
        self.graph = graph
        self.k1 = k1
        self.b = b

        self.node_ids: list[str] = []
        self.node_doc_freqs: list[Counter[str]] = []
        self.node_doc_lens: list[int] = []
        self.node_norm_lens: list[float] = []
        self.node_postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.node_idf: dict[str, float] = {}
        self.avg_node_len: float = 1.0

        # Edge triplets: (u, v, rel)
        self.edge_keys: list[tuple[str, str, str]] = []
        self.edge_doc_freqs: list[Counter[str]] = []
        self.edge_doc_lens: list[int] = []
        self.edge_norm_lens: list[float] = []
        self.edge_postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.edge_idf: dict[str, float] = {}
        self.avg_edge_len: float = 1.0

        self._build()

    def _build(self) -> None:
        df_nodes: Counter[str] = Counter()
        for idx, (nid, data) in enumerate(self.graph.nodes(data=True)):
            name = str(data.get("name", nid))
            ntype = str(data.get("type", data.get("label", "")))
            desc = str(data.get("description", ""))
            ctx = str(data.get("context", ""))
            cat = str(data.get("category", ""))
            tkey = str(data.get("ticket_key", ""))
            # Boost name and ticket_key by repeating them
            full_text = f"{nid} {name} {name} {tkey} {tkey} {ntype} {cat} {desc} {ctx}"
            toks = tokenize_code_and_text(full_text)
            tf = Counter(toks)
            self.node_ids.append(nid)
            self.node_doc_freqs.append(tf)
            self.node_doc_lens.append(len(toks))
            for tok, freq in tf.items():
                df_nodes[tok] += 1
                self.node_postings[tok].append((idx, freq))

        n_docs = len(self.node_ids)
        self.avg_node_len = (sum(self.node_doc_lens) / n_docs) if n_docs > 0 else 1.0
        avg_n = max(1.0, self.avg_node_len)
        self.node_norm_lens = [self.k1 * (1.0 - self.b + self.b * (dlen / avg_n)) for dlen in self.node_doc_lens]
        for tok, df in df_nodes.items():
            self.node_idf[tok] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

        # Index edges (source name + relationship + target name)
        df_edges: Counter[str] = Counter()
        for idx, (u, v, edata) in enumerate(self.graph.edges(data=True)):
            rel = str(edata.get("relationship", edata.get("type", "related_to")))
            u_name = str(self.graph.nodes[u].get("name", u))
            v_name = str(self.graph.nodes[v].get("name", v))
            rel_words = rel.replace("_", " ")
            edge_text = f"{u_name} {rel} {rel_words} {v_name}"
            toks = tokenize_code_and_text(edge_text)
            tf = Counter(toks)
            self.edge_keys.append((u, v, rel))
            self.edge_doc_freqs.append(tf)
            self.edge_doc_lens.append(len(toks))
            for tok, freq in tf.items():
                df_edges[tok] += 1
                self.edge_postings[tok].append((idx, freq))

        n_edges = len(self.edge_keys)
        self.avg_edge_len = (sum(self.edge_doc_lens) / n_edges) if n_edges > 0 else 1.0
        avg_e = max(1.0, self.avg_edge_len)
        self.edge_norm_lens = [self.k1 * (1.0 - self.b + self.b * (dlen / avg_e)) for dlen in self.edge_doc_lens]
        for tok, df in df_edges.items():
            self.edge_idf[tok] = math.log(1.0 + (n_edges - df + 0.5) / (df + 0.5))

    def search_nodes(self, query: str, top_k: int = 15) -> list[tuple[str, float]]:
        q_toks = tokenize_code_and_text(query)
        if not q_toks or not self.node_ids:
            return []

        k1_plus_1 = self.k1 + 1.0
        norm_lens = self.node_norm_lens
        doc_scores: dict[int, float] = defaultdict(float)

        for tok, q_mult in Counter(q_toks).items():
            postings = self.node_postings.get(tok)
            if not postings:
                continue
            idf = self.node_idf.get(tok, 0.0)
            if idf <= 0.0:
                continue
            weight = idf * q_mult
            for idx, freq in postings:
                doc_scores[idx] += weight * ((freq * k1_plus_1) / (freq + norm_lens[idx]))

        if not doc_scores:
            return []
        ranked = sorted(
            ((self.node_ids[idx], sc) for idx, sc in doc_scores.items()),
            key=lambda x: x[1],
            reverse=True,
        )
        return ranked[:top_k]

    def search_edge_endpoints(self, query: str, top_k: int = 15) -> list[tuple[str, float]]:
        """Retrieve node endpoints participating in the highest-scoring edge triplets via inverted postings."""
        q_toks = tokenize_code_and_text(query)
        if not q_toks or not self.edge_keys:
            return []

        k1_plus_1 = self.k1 + 1.0
        norm_lens = self.edge_norm_lens
        edge_scores: dict[int, float] = defaultdict(float)

        for tok, q_mult in Counter(q_toks).items():
            postings = self.edge_postings.get(tok)
            if not postings:
                continue
            idf = self.edge_idf.get(tok, 0.0)
            if idf <= 0.0:
                continue
            weight = idf * q_mult
            for idx, freq in postings:
                edge_scores[idx] += weight * ((freq * k1_plus_1) / (freq + norm_lens[idx]))

        if not edge_scores:
            return []
        endpoint_scores: dict[str, float] = defaultdict(float)
        edge_keys = self.edge_keys
        for idx, score in edge_scores.items():
            u, v, _ = edge_keys[idx]
            if score > endpoint_scores[u]:
                endpoint_scores[u] = score
            if score > endpoint_scores[v]:
                endpoint_scores[v] = score

        ranked = sorted(endpoint_scores.items(), key=lambda x: x[1], reverse=True)
        return ranked[:top_k]


_EXACT_MATCH_IGNORE = {
    "code", "method", "methods", "class", "classes", "function", "functions",
    "rule", "rules", "ticket", "tickets", "entity", "entities", "component",
    "components", "file", "files", "system", "policy", "change", "changes",
    "affected", "impacted", "current", "updated", "enforces", "enforced",
    "prevent", "requires", "introduced", "tracks", "upstream", "downstream",
}


def find_exact_symbol_matches(query: str, graph: nx.DiGraph, top_k: int = 10) -> list[tuple[str, float]]:
    """High-precision exact identifier match for code symbols, entities, and ticket keys."""
    raw_matches = re.findall(r"[A-Za-z0-9_#-]+", query)
    q_lower = query.lower().strip()
    # Keep ticket keys, code-like identifiers (snake_case, CamelCase, dot/dash), or rare tokens
    ident_tokens: list[tuple[str, bool]] = []
    for raw in raw_matches:
        tok = raw.lower()
        if len(tok) <= 1 or tok in _STOPWORDS or tok in _EXACT_MATCH_IGNORE:
            continue
        is_code_ident = ("_" in raw) or ("-" in raw and any(c.isdigit() for c in raw)) or any(c.isupper() for c in raw[1:])
        ident_tokens.append((tok, is_code_ident))

    scored: list[tuple[str, float]] = []

    for node_id, data in graph.nodes(data=True):
        name = str(data.get("name", "")).lower()
        tkey = str(data.get("ticket_key", "")).lower()
        nid_lower = str(node_id).lower()
        nid_leaf = nid_lower.rsplit(":", 1)[-1]
        name_leaf = name.rsplit(".", 1)[-1]
        score = 0.0

        if q_lower and (q_lower == name or q_lower == nid_lower or (tkey and q_lower == tkey)):
            score += 50.0

        for tok, is_code_ident in ident_tokens:
            if tkey and tok == tkey:
                score += 45.0
            elif tok == name or tok == nid_leaf or tok == name_leaf or nid_leaf.endswith(f".{tok}"):
                score += 30.0 if is_code_ident else 18.0

        if score > 0:
            scored.append((node_id, score))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:top_k]


def reciprocal_rank_fusion(
    ranked_lists: list[tuple[list[str], float]],
    rrf_k: int = 60,
) -> list[tuple[str, float]]:
    """
    Weighted Reciprocal Rank Fusion (RRF):
      score(d) = sum_i weight_i / (rrf_k + rank_i(d))
    """
    fused: dict[str, float] = defaultdict(float)
    for items, weight in ranked_lists:
        for rank_idx, doc_id in enumerate(items, start=1):
            fused[doc_id] += weight / (rrf_k + rank_idx)

    return sorted(fused.items(), key=lambda x: x[1], reverse=True)


def _get_cached_semantic_projection(
    graph: nx.DiGraph,
) -> tuple[nx.Graph, dict[str, list[tuple[str, float]]]]:
    """
    Build and cache the undirected weighted semantic projection (`ug` with `weight` & `cost`)
    and normalized transition adjacency (`adj`) on `graph.graph` so PPR and Dijkstra path
    search avoid rebuilding O(|V|+|E|) structures on every query.
    """
    sig = (graph.number_of_nodes(), graph.number_of_edges())
    cached = graph.graph.get("_okf_semantic_proj")
    if cached and cached[0] == sig:
        return cached[1], cached[2]

    ug = nx.Graph()
    for n in graph.nodes():
        ug.add_node(n)

    degrees = dict(graph.degree())
    for u, v, data in graph.edges(data=True):
        rel = str(data.get("relationship", data.get("type", "related_to")))
        base_w = SEMANTIC_EDGE_WEIGHTS.get(rel, 1.0)
        max_deg = max(degrees.get(u, 1), degrees.get(v, 1))
        deg_penalty = 1.0 / (1.0 + 0.15 * math.log1p(max_deg))
        w = base_w * deg_penalty
        cost = (1.0 / base_w) + 0.1 * math.log1p(max_deg)
        if ug.has_edge(u, v):
            if w > ug[u][v]["weight"]:
                ug[u][v]["weight"] = w
            if cost < ug[u][v]["cost"]:
                ug[u][v]["cost"] = cost
                ug[u][v]["relationship"] = rel
        else:
            ug.add_edge(u, v, weight=w, cost=cost, relationship=rel)

    adj: dict[str, list[tuple[str, float]]] = {}
    for n in ug.nodes():
        nbrs = [(nbr, float(edata.get("weight", 1.0))) for nbr, edata in ug[n].items()]
        total_w = sum(w for _, w in nbrs)
        adj[n] = [(nbr, w / total_w) for nbr, w in nbrs] if total_w > 0 else []

    graph.graph["_okf_semantic_proj"] = (sig, ug, adj)
    return ug, adj


def run_personalized_pagerank(
    graph: nx.DiGraph,
    seed_weights: dict[str, float],
    alpha: float = 0.50,
    top_k: int = 15,
) -> list[tuple[str, float]]:
    """
    HippoRAG-inspired Personalized PageRank over a cached undirected semantic projection
    of the knowledge graph. On large graphs (>800 nodes), automatically runs on the
    2-hop localized ego-subgraph around seeds for sub-50ms query latency.
    """
    if graph.number_of_nodes() == 0 or not seed_weights:
        return []

    valid_seeds = {n: max(1e-6, float(w)) for n, w in seed_weights.items() if n in graph}
    if not valid_seeds:
        return []

    _, full_adj = _get_cached_semantic_projection(graph)

    # Localize to 2-hop ego-subgraph on large graphs so PPR stays fast (<50ms) at 10k+ nodes
    if graph.number_of_nodes() > 800:
        active_set: set[str] = set(valid_seeds.keys())
        frontier = list(valid_seeds.keys())
        for _ in range(2):
            next_frontier: list[str] = []
            for u in frontier:
                for nbr, _ in full_adj.get(u, ()):
                    if nbr not in active_set:
                        active_set.add(nbr)
                        next_frontier.append(nbr)
                        if len(active_set) >= 1200:
                            break
                if len(active_set) >= 1200:
                    break
            frontier = next_frontier
            if not frontier or len(active_set) >= 1200:
                break
        nodes_list = list(active_set)
        adj: dict[str, list[tuple[str, float]]] = {}
        for u in nodes_list:
            sub_nbrs = [(v, p) for v, p in full_adj.get(u, ()) if v in active_set]
            tot = sum(p for _, p in sub_nbrs)
            adj[u] = [(v, p / tot) for v, p in sub_nbrs] if tot > 0 else []
    else:
        nodes_list = list(full_adj.keys())
        adj = full_adj

    n_nodes = len(nodes_list)
    seed_total = sum(valid_seeds.values())
    pers = {n: valid_seeds.get(n, 0.0) / seed_total for n in nodes_list}

    ppr_scores: dict[str, float] = dict(pers)
    max_iters = 30 if alpha <= 0.65 else 50
    for _ in range(max_iters):
        next_scores: dict[str, float] = {n: (1.0 - alpha) * pers[n] for n in nodes_list}
        dangling_mass = 0.0
        for n in nodes_list:
            cur_p = ppr_scores[n]
            if not cur_p:
                continue
            transitions = adj[n]
            if not transitions:
                dangling_mass += cur_p
            else:
                for nbr, prob in transitions:
                    next_scores[nbr] += alpha * cur_p * prob
        if dangling_mass > 0:
            for n in valid_seeds:
                next_scores[n] += alpha * dangling_mass * pers[n]
        diff = sum(abs(next_scores[n] - ppr_scores[n]) for n in nodes_list)
        ppr_scores = next_scores
        if diff < 1e-5 * n_nodes:
            break

    ranked = sorted(ppr_scores.items(), key=lambda x: x[1], reverse=True)
    return ranked[:top_k]


def extract_semantic_reasoning_paths(
    graph: nx.DiGraph,
    seed_nodes: list[str],
    max_hops: int = 5,
    max_paths: int = 5,
) -> list[dict[str, Any]]:
    """
    Find minimum-cost semantic reasoning paths between pairs of seed nodes using
    Dijkstra's algorithm over the cached weighted semantic projection.
    """
    if len(seed_nodes) < 2:
        return []

    ug, _ = _get_cached_semantic_projection(graph)

    paths: list[tuple[float, list[str]]] = []
    # Bound Dijkstra cutoff to avoid scanning 10k-node components for distant pairs
    max_cost_cutoff = float(max_hops) * 2.5
    for i in range(len(seed_nodes)):
        u = seed_nodes[i]
        if u not in ug:
            continue
        try:
            lengths, spaths = nx.single_source_dijkstra(ug, u, cutoff=max_cost_cutoff, weight="cost")
        except Exception:
            continue
        for j in range(i + 1, len(seed_nodes)):
            v = seed_nodes[j]
            if v in spaths:
                path = spaths[v]
                if 1 < len(path) <= max_hops + 1:
                    paths.append((float(lengths[v]), path))

    paths.sort(key=lambda x: x[0])
    formatted_paths: list[dict[str, Any]] = []

    for cost, path in paths[:max_paths]:
        hops_repr: list[str] = []
        for idx, nid in enumerate(path):
            ndata = graph.nodes[nid]
            ntype = ndata.get("type", ndata.get("label", "Node"))
            nname = ndata.get("name", nid)
            if idx == 0:
                hops_repr.append(f"[{ntype}] {nname}")
            else:
                prev = path[idx - 1]
                if graph.has_edge(prev, nid):
                    rel = graph[prev][nid].get("relationship", "related_to")
                    arrow = f"--({rel})-->"
                elif graph.has_edge(nid, prev):
                    rel = graph[nid][prev].get("relationship", "related_to")
                    arrow = f"<--({rel})--"
                else:
                    arrow = "<--->"
                hops_repr.append(f"{arrow} [{ntype}] {nname}")

        formatted_paths.append(
            {
                "nodes": path,
                "hops": len(path) - 1,
                "cost": round(cost, 3),
                "readable": " ".join(hops_repr),
            }
        )

    return formatted_paths


def detect_graph_communities(graph: nx.DiGraph, max_communities: int = 8) -> list[dict[str, Any]]:
    """
    Partition the knowledge graph into topological domain communities using
    Louvain community detection (cached on `graph.graph`) and summarize each community.
    """
    if graph.number_of_nodes() == 0:
        return []

    sig = (graph.number_of_nodes(), graph.number_of_edges(), max_communities)
    cached = graph.graph.get("_okf_louvain_cache")
    if cached and cached[0] == sig:
        return cached[1]

    ug = graph.to_undirected()
    try:
        raw_comms = list(nx.community.louvain_communities(ug, seed=42))
    except Exception:
        raw_comms = [set(ug.nodes())]

    # Sort communities by size descending
    raw_comms.sort(key=len, reverse=True)
    summaries: list[dict[str, Any]] = []

    for idx, comm in enumerate(raw_comms[:max_communities], start=1):
        if not comm:
            continue
        sub = graph.subgraph(comm)
        deg_sorted = sorted(comm, key=lambda n: sub.degree(n), reverse=True)

        by_type: dict[str, list[str]] = defaultdict(list)
        for nid in deg_sorted:
            ndata = graph.nodes[nid]
            ntype = str(ndata.get("type", ndata.get("label", "Node")))
            nname = str(ndata.get("name", nid))
            if len(by_type[ntype]) < 5:
                by_type[ntype].append(nname)

        top_hub_name = str(graph.nodes[deg_sorted[0]].get("name", deg_sorted[0]))
        summaries.append(
            {
                "community_id": idx,
                "size": len(comm),
                "Anchor": top_hub_name,
                "highlights_by_type": dict(by_type),
            }
        )

    graph.graph["_okf_louvain_cache"] = (sig, summaries)
    return summaries


def extract_grounded_code_snippet(
    filepath: str,
    symbol_name: str | None = None,
    max_lines: int = 55,
) -> str | None:
    """
    Extract a grounded code snippet from `filepath`.
    Unlike naive `lines[:50]`, if `symbol_name` is given (e.g. a method or class name),
    this function locates the symbol definition inside the file
    and extracts the window around it with line numbers.
    """
    if not filepath or not os.path.exists(filepath):
        return None

    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
    except Exception:
        return None

    if not lines:
        return None

    start_idx = 0
    if symbol_name:
        # Clean class prefix if e.g. "InventoryService.GetSafetyStock"
        clean_sym = symbol_name.split(".")[-1].split(":")[-1].strip()
        if clean_sym:
            patterns = [
                re.compile(rf"\b(?:Method|StaticMethod|Function|def|class|function)\s+{re.escape(clean_sym)}\b"),
                re.compile(rf"\b{re.escape(clean_sym)}\s*\("),
                re.compile(rf"\bTextBody:\s*\[\*"),
            ]
            found = False
            for pat in patterns:
                for i, line in enumerate(lines):
                    if pat.search(line):
                        start_idx = max(0, i - 2)
                        found = True
                        break
                if found:
                    break

    end_idx = min(len(lines), start_idx + max_lines)
    numbered = [f"{line_no:4d} | {lines[line_no - 1].rstrip()}" for line_no in range(start_idx + 1, end_idx + 1)]
    if end_idx < len(lines):
        numbered.append(f"     | ... ({len(lines) - end_idx} more lines)")
    return "\n".join(numbered)


def compute_graph_fingerprint(graph: nx.DiGraph) -> str:
    """Compute a deterministic SHA-256 fingerprint of a graph's nodes and edges."""
    h = hashlib.sha256()
    for nid in sorted(graph.nodes()):
        ndata = graph.nodes[nid]
        h.update(f"N:{nid}:{ndata.get('name','')}:{ndata.get('description','')[:120]}\n".encode("utf-8"))
    for u, v, edata in sorted(graph.edges(data=True), key=lambda x: (x[0], x[1])):
        h.update(f"E:{u}->{v}:{edata.get('relationship','')}\n".encode("utf-8"))
    return h.hexdigest()


@dataclass
class SOTARetrievalResult:
    query: str
    mode: QueryMode
    focal_nodes: list[tuple[str, float]] = field(default_factory=list)
    ppr_nodes: list[tuple[str, float]] = field(default_factory=list)
    reasoning_paths: list[dict[str, Any]] = field(default_factory=list)
    communities: list[dict[str, Any]] = field(default_factory=list)
    call_chains: list[str] = field(default_factory=list)
    code_snippets: list[tuple[str, str]] = field(default_factory=list)
    formatted_context: str = ""
