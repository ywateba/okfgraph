"""
Base contract for pluggable OKFGraph Code Extractors (`okfgraph.code_extractors`).

External packages can register custom language/AST extractors by implementing
`CodeExtractor` and declaring an entry point in their `pyproject.toml`:

    [project.entry-points."okfgraph.code_extractors"]
    my_lang = "okfgraph_my_lang:MyLangExtractor"
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Iterable


class CodeExtractor(ABC):
    """Abstract base class for deterministic source-code Knowledge Graph extractors."""

    name: str = ""
    extensions: tuple[str, ...] = ()
    description: str = ""
    priority: int = 50  # Higher priority wins when multiple extractors match an extension

    @classmethod
    def supports_extensions(cls, file_extensions: Iterable[str]) -> bool:
        """Return True if this extractor handles any extension in `file_extensions`."""
        wanted = {str(e).lower().lstrip(".") for e in (file_extensions or []) if e}
        supported = {str(e).lower().lstrip(".") for e in cls.extensions if e}
        return bool(wanted and supported and (wanted & supported))

    @abstractmethod
    def extract(self, repo_path: str, cfg: Any = None) -> dict[str, Any]:
        """
        Parse `repo_path` and return a Knowledge Graph dict:
            {
                "nodes": [{"id": ..., "type": ..., "name": ..., "source": ..., ...}, ...],
                "edges": [{"source": ..., "target": ..., "type": ...}, ...],
            }
        """
