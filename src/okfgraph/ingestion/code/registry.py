"""
Registry & entry-point discovery for OKFGraph Code Extractors (`okfgraph.code_extractors`).

Built-in extractors:
  - `python`   : Deterministic 4-edge Python AST extractor (`python_ast.py`)
  - `graphify` : Multi-language AST extractor via Graphify (`graphify_importer.py`)

External plugins are discovered automatically via Python entry points in group
`okfgraph.code_extractors`.
"""

from __future__ import annotations

import importlib.metadata
import os
from typing import Any, Iterable

from okfgraph.ingestion.code.base import CodeExtractor

ENTRY_POINT_GROUP = "okfgraph.code_extractors"


class PythonASTExtractor(CodeExtractor):
    name = "python"
    extensions = (".py",)
    description = "Built-in deterministic 4-edge Python AST extractor (File, imports, inherits, contains, calls)."
    priority = 60

    def extract(self, repo_path: str, cfg: Any = None) -> dict[str, Any]:
        from okfgraph.ingestion.code.python_ast import extract_python_repo_graph

        return extract_python_repo_graph(repo_path)


class GraphifyCodeExtractor(CodeExtractor):
    name = "graphify"
    extensions = (".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs", ".cs", ".c", ".cpp")
    description = "Multi-language AST extractor via Graphify."
    priority = 40

    def extract(self, repo_path: str, cfg: Any = None) -> dict[str, Any]:
        from okfgraph.ingestion.code.graphify_importer import import_graphify_graph

        extracted_dir = getattr(cfg, "extracted_code_dir", None) if cfg is not None else None
        graphify_json = os.path.join(extracted_dir or repo_path, "graph.json")
        return import_graphify_graph(graphify_json)


_BUILTIN_EXTRACTORS: dict[str, type[CodeExtractor]] = {
    PythonASTExtractor.name: PythonASTExtractor,
    GraphifyCodeExtractor.name: GraphifyCodeExtractor,
}

_CUSTOM_EXTRACTORS: dict[str, type[CodeExtractor]] = {}


def register_code_extractor(cls: type[CodeExtractor]) -> None:
    """Programmatically register a `CodeExtractor` subclass (useful in plugins and tests)."""
    if not isinstance(cls, type) or not issubclass(cls, CodeExtractor):
        raise TypeError("Extractor must be a subclass of CodeExtractor.")
    if not cls.name:
        raise ValueError("CodeExtractor subclass must define a non-empty `name`.")
    _CUSTOM_EXTRACTORS[cls.name.lower()] = cls


def unregister_code_extractor(name: str) -> None:
    """Remove a programmatically registered extractor by name."""
    _CUSTOM_EXTRACTORS.pop(name.lower(), None)


def _discover_entry_point_extractors() -> dict[str, type[CodeExtractor]]:
    found: dict[str, type[CodeExtractor]] = {}
    try:
        eps = importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)
    except Exception:
        return found
    for ep in eps:
        try:
            loaded = ep.load()
            if isinstance(loaded, type) and issubclass(loaded, CodeExtractor):
                key = (loaded.name or ep.name).lower()
                found[key] = loaded
        except Exception:
            continue
    return found


def list_code_extractors() -> dict[str, type[CodeExtractor]]:
    """Return all available code extractors (built-ins + installed entry points + custom)."""
    all_ext: dict[str, type[CodeExtractor]] = {}
    all_ext.update(_BUILTIN_EXTRACTORS)
    all_ext.update(_discover_entry_point_extractors())
    all_ext.update(_CUSTOM_EXTRACTORS)
    return all_ext


def get_code_extractor(name: str) -> CodeExtractor:
    """Instantiate a registered code extractor by name."""
    available = list_code_extractors()
    cls = available.get(name.strip().lower())
    if cls is None:
        raise KeyError(
            f"Unknown code extractor {name!r}. Available: {sorted(available.keys())}"
        )
    return cls()


def resolve_code_extractor(
    file_extensions: Iterable[str] | None = None,
    *,
    preferred_name: str | None = None,
) -> CodeExtractor:
    """
    Resolve the best `CodeExtractor` for a project:
      1. If `preferred_name` is given, return that extractor directly.
      2. Match installed extractors against `file_extensions` (highest `priority` wins,
         so specialized external plugins like `okfgraph-rust` take precedence
         for their extensions automatically).
      3. Fall back to `graphify`.
    """
    if preferred_name:
        return get_code_extractor(preferred_name)

    available = list_code_extractors()
    exts = [str(e) for e in (file_extensions or []) if e]
    matches = [
        cls for cls in available.values()
        if cls.supports_extensions(exts)
    ]
    if matches:
        matches.sort(key=lambda c: getattr(c, "priority", 50), reverse=True)
        return matches[0]()

    return GraphifyCodeExtractor()
