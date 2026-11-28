"""
Deterministic, zero-dependency Python AST Knowledge Graph Extractor for OKFGraph.

Builds a LocAgent/RepoGraph-style 4-edge heterogeneous code graph using Python's stdlib `ast`:
- Nodes: `File`, `CodeClass`, `CodeMethod`, `Function`
- Edges: `contains` (File -> Class/Func, Class -> Method), `imports` (File -> File),
         `inherits` (CodeClass -> CodeClass), `calls` (Method/Func -> Method/Func)
- Rich Search Metadata: indexes docstrings, parameter signatures, and unique body identifiers
  (attributes, exceptions, called helpers) so docstring-less methods are fully retrievable.
"""

from __future__ import annotations

import ast
import os
from typing import Any

_IGNORED_BODY_IDENTS = {
    "self", "cls", "args", "kwargs", "none", "true", "false", "len", "str", "int",
    "float", "bool", "dict", "list", "set", "tuple", "type", "super", "isinstance",
    "getattr", "setattr", "hasattr", "append", "extend", "update", "items", "keys",
    "values", "get", "pop", "join", "split", "strip", "format", "range", "enumerate",
    "zip", "any", "all", "min", "max", "sum", "sorted", "reversed", "print", "open",
    "Exception", "ValueError", "TypeError", "KeyError", "AttributeError", "RuntimeError",
}


def _extract_signature(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = func_node.args
    names = [a.arg for a in args.posonlyargs] + [a.arg for a in args.args]
    if args.vararg:
        names.append(f"*{args.vararg.arg}")
    names.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        names.append(f"**{args.kwarg.arg}")
    return f"({', '.join(names[:12])})"


def _extract_body_identifiers(node: ast.AST, max_idents: int = 24) -> list[str]:
    """Extract informative attribute/call/exception identifiers from a function/method body."""
    seen: set[str] = set()
    idents: list[str] = []

    def _add(tok: str) -> None:
        if not tok or len(tok) < 3 or tok.startswith("__"):
            return
        if tok in _IGNORED_BODY_IDENTS or tok.lower() in _IGNORED_BODY_IDENTS:
            return
        if tok not in seen:
            seen.add(tok)
            idents.append(tok)

    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute):
            _add(sub.attr)
        elif isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Attribute):
                _add(sub.func.attr)
            elif isinstance(sub.func, ast.Name):
                _add(sub.func.id)
        elif isinstance(sub, ast.Raise) and isinstance(sub.exc, ast.Call) and isinstance(sub.exc.func, ast.Name):
            _add(sub.exc.func.id)
        if len(idents) >= max_idents:
            break
    return idents


def _extract_base_names(cls_node: ast.ClassDef) -> list[str]:
    bases: list[str] = []
    for base in cls_node.bases:
        if isinstance(base, ast.Name):
            bases.append(base.id)
        elif isinstance(base, ast.Attribute):
            bases.append(base.attr)
    return bases


def _module_name_from_rel_path(rel_path: str) -> str:
    no_ext = rel_path[:-3] if rel_path.endswith(".py") else rel_path
    parts = [p for p in no_ext.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def extract_python_ast_graph(
    src_dir: str,
    graph_data: dict[str, Any] | None = None,
    *,
    include_tests: bool = False,
) -> dict[str, Any]:
    """
    Walk `src_dir` and merge Python `File`, `CodeClass`, `CodeMethod`, `Function` nodes
    plus `contains`, `imports`, `inherits`, and `calls` edges into `graph_data`.
    """
    out = graph_data if graph_data is not None else {"metadata": {}, "nodes": [], "edges": []}
    nodes_by_id: dict[str, dict[str, Any]] = {n["id"]: n for n in out.get("nodes", []) if "id" in n}
    edges: list[dict[str, Any]] = list(out.get("edges", []))
    edge_set = {(e["source"], e["target"], e.get("relationship", "related_to")) for e in edges}

    def _add_edge(u: str, v: str, rel: str) -> None:
        if not u or not v or u == v:
            return
        key = (u, v, rel)
        if key not in edge_set:
            edge_set.add(key)
            edges.append({"source": u, "target": v, "relationship": rel})

    module_to_file_id: dict[str, str] = {}
    class_name_to_ids: dict[str, list[str]] = {}
    method_name_to_ids: dict[str, list[str]] = {}

    pending_imports: list[tuple[str, str, list[str], int]] = []  # (src_file_id, src_mod, imported_mods, level)
    pending_inherits: list[tuple[str, list[str]]] = []
    pending_calls: list[tuple[str, str]] = []

    for root, dirs, files in os.walk(src_dir):
        if not include_tests:
            dirs[:] = [
                d for d in dirs
                if d not in ("__pycache__", ".git", "node_modules", ".venv", "venv", "tests", "test")
            ]
        else:
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", "node_modules", ".venv", "venv")]

        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue
            fpath = os.path.join(root, fname)
            rel_path = os.path.relpath(fpath, src_dir).replace("\\", "/")
            mod_name = _module_name_from_rel_path(rel_path)

            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                source = f.read()
            try:
                tree = ast.parse(source, filename=fpath)
            except SyntaxError:
                continue

            file_id = f"code:file:{rel_path}"
            if mod_name:
                module_to_file_id[mod_name] = file_id
                # Also index leaf module name if unique-ish
                leaf_mod = mod_name.rsplit(".", 1)[-1]
                module_to_file_id.setdefault(leaf_mod, file_id)

            top_symbols: list[str] = []
            for node in tree.body:
                if isinstance(node, ast.Import):
                    imported = [alias.name for alias in node.names if alias.name]
                    if imported:
                        pending_imports.append((file_id, mod_name, imported, 0))
                elif isinstance(node, ast.ImportFrom):
                    base_mod = node.module or ""
                    targets = []
                    if base_mod:
                        targets.append(base_mod)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            targets.append(f"{base_mod}.{alias.name}" if base_mod else alias.name)
                    if targets:
                        pending_imports.append((file_id, mod_name, targets, int(node.level or 0)))

                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name.startswith("__"):
                        continue
                    top_symbols.append(node.name)
                    fn_id = f"code:func:{rel_path}:{node.name}"
                    fn_doc = (ast.get_docstring(node) or "")[:300]
                    sig = _extract_signature(node)
                    body_idents = _extract_body_identifiers(node)
                    desc_parts = [f"def {node.name}{sig}"]
                    if fn_doc:
                        desc_parts.append(fn_doc)
                    if body_idents:
                        desc_parts.append("uses: " + " ".join(body_idents))
                    nodes_by_id[fn_id] = {
                        "id": fn_id,
                        "type": "Function",
                        "name": node.name,
                        "signature": sig,
                        "description": " | ".join(desc_parts),
                        "filepath": fpath,
                        "source": rel_path,
                    }
                    _add_edge(file_id, fn_id, "contains")
                    method_name_to_ids.setdefault(node.name, []).append(fn_id)
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Call):
                            callee = (
                                sub.func.attr
                                if isinstance(sub.func, ast.Attribute)
                                else (sub.func.id if isinstance(sub.func, ast.Name) else None)
                            )
                            if callee:
                                pending_calls.append((fn_id, callee))

                elif isinstance(node, ast.ClassDef):
                    top_symbols.append(node.name)
                    cls_id = f"code:class:{rel_path}:{node.name}"
                    cls_doc = (ast.get_docstring(node) or "")[:300]
                    bases = _extract_base_names(node)
                    cls_desc_parts = []
                    if bases:
                        cls_desc_parts.append(f"inherits: {', '.join(bases)}")
                    if cls_doc:
                        cls_desc_parts.append(cls_doc)
                    nodes_by_id[cls_id] = {
                        "id": cls_id,
                        "type": "CodeClass",
                        "name": node.name,
                        "description": " | ".join(cls_desc_parts),
                        "filepath": fpath,
                        "source": rel_path,
                    }
                    _add_edge(file_id, cls_id, "contains")
                    class_name_to_ids.setdefault(node.name, []).append(cls_id)
                    if bases:
                        pending_inherits.append((cls_id, bases))

                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            if item.name.startswith("__"):
                                continue
                            meth_id = f"code:method:{rel_path}:{node.name}.{item.name}"
                            meth_doc = (ast.get_docstring(item) or "")[:300]
                            sig = _extract_signature(item)
                            body_idents = _extract_body_identifiers(item)
                            desc_parts = [f"def {node.name}.{item.name}{sig}"]
                            if meth_doc:
                                desc_parts.append(meth_doc)
                            if body_idents:
                                desc_parts.append("uses: " + " ".join(body_idents))
                            nodes_by_id[meth_id] = {
                                "id": meth_id,
                                "type": "CodeMethod",
                                "name": f"{node.name}.{item.name}",
                                "signature": sig,
                                "description": " | ".join(desc_parts),
                                "filepath": fpath,
                                "source": rel_path,
                            }
                            _add_edge(cls_id, meth_id, "contains")
                            method_name_to_ids.setdefault(item.name, []).append(meth_id)
                            for sub in ast.walk(item):
                                if isinstance(sub, ast.Call):
                                    callee = (
                                        sub.func.attr
                                        if isinstance(sub.func, ast.Attribute)
                                        else (sub.func.id if isinstance(sub.func, ast.Name) else None)
                                    )
                                    if callee:
                                        pending_calls.append((meth_id, callee))

            file_doc = (ast.get_docstring(tree) or "")[:250]
            file_desc_parts = []
            if file_doc:
                file_desc_parts.append(file_doc)
            if top_symbols:
                file_desc_parts.append("defines: " + ", ".join(top_symbols[:20]))
            nodes_by_id[file_id] = {
                "id": file_id,
                "type": "File",
                "name": rel_path,
                "description": " | ".join(file_desc_parts),
                "filepath": fpath,
                "source": rel_path,
            }

    # Resolve imports edges (File -> File)
    for src_file_id, src_mod, imported_mods, level in pending_imports:
        pkg_parts = src_mod.split(".")[:-1] if src_mod else []
        for imp in imported_mods:
            candidates = [imp]
            if level > 0 and pkg_parts:
                prefix = ".".join(pkg_parts[: max(0, len(pkg_parts) - (level - 1))])
                candidates.insert(0, f"{prefix}.{imp}" if prefix else imp)
            # Also try stripping leading repo package prefix (e.g. 'django.db.models' -> 'db.models')
            if "." in imp:
                candidates.append(imp.split(".", 1)[1])
            for cand in candidates:
                target_fid = module_to_file_id.get(cand)
                if target_fid:
                    _add_edge(src_file_id, target_fid, "imports")
                    break

    # Resolve inherits edges (CodeClass -> CodeClass)
    for child_id, base_names in pending_inherits:
        for bname in base_names:
            targets = class_name_to_ids.get(bname, [])
            if 0 < len(targets) <= 6:
                for base_id in targets:
                    _add_edge(child_id, base_id, "inherits")

    # Resolve calls edges (bounded fan-out to skip generic names like 'get'/'append')
    for caller_id, callee_name in pending_calls:
        targets = method_name_to_ids.get(callee_name, [])
        if 0 < len(targets) <= 8:
            for target_id in targets:
                _add_edge(caller_id, target_id, "calls")

    out["nodes"] = list(nodes_by_id.values())
    out["edges"] = edges
    out.setdefault("metadata", {})["nodes_count"] = len(out["nodes"])
    out["metadata"]["edges_count"] = len(out["edges"])
    return out


# Backward-compatible alias
extract_python_repo_graph = extract_python_ast_graph
