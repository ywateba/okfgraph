"""
Plug-and-play registry for OKFGraph document connectors.

Supports:
1. Built-in connectors (`google_drive`, `onedrive`, `sharepoint`, `confluence`, `http`).
2. Runtime registration via `register_document_connector(name, cls)`.
3. Third-party pip plugins via `importlib.metadata.entry_points(group="okfgraph.document_connectors")`.
4. Dynamic project-local Python classes via `type: python` with `options.class: "module.path:ClassName"`.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import os
from typing import Any

from okfgraph.ingestion.documents.base import DocumentConnector, DocumentConnectorError
from okfgraph.ingestion.documents.connectors import (
    ConfluenceConnector,
    GoogleDriveConnector,
    HttpDocumentConnector,
    OneDriveConnector,
)

_REGISTRY: dict[str, type[DocumentConnector]] = {
    "google_drive": GoogleDriveConnector,
    "gdrive": GoogleDriveConnector,
    "onedrive": OneDriveConnector,
    "sharepoint": OneDriveConnector,
    "confluence": ConfluenceConnector,
    "http": HttpDocumentConnector,
    "https": HttpDocumentConnector,
}

_ENTRY_POINTS_LOADED = False


def _load_entry_points() -> None:
    global _ENTRY_POINTS_LOADED
    if _ENTRY_POINTS_LOADED:
        return
    _ENTRY_POINTS_LOADED = True
    try:
        eps = importlib.metadata.entry_points(group="okfgraph.document_connectors")
        for ep in eps:
            try:
                cls = ep.load()
                if isinstance(cls, type) and issubclass(cls, DocumentConnector):
                    _REGISTRY[ep.name.lower()] = cls
            except Exception:
                continue
    except Exception:
        pass


def register_document_connector(name: str, cls: type[DocumentConnector]) -> None:
    """Register a custom DocumentConnector subclass under `name`."""
    if not (isinstance(cls, type) and issubclass(cls, DocumentConnector)):
        raise TypeError("cls must be a subclass of DocumentConnector")
    _REGISTRY[name.strip().lower()] = cls


def list_document_connectors() -> dict[str, type[DocumentConnector]]:
    """Return canonical map of available document connector types (excluding aliases)."""
    _load_entry_points()
    canonical: dict[str, type[DocumentConnector]] = {}
    seen_cls: set[type[DocumentConnector]] = set()
    for name, cls in _REGISTRY.items():
        if cls in seen_cls:
            continue
        seen_cls.add(cls)
        canonical[cls.type_name or name] = cls
    return canonical


def _load_python_connector_class(class_path: str) -> type[DocumentConnector]:
    if ":" not in class_path:
        raise DocumentConnectorError(
            f"Invalid python connector class path '{class_path}'. Expected 'package.module:ClassName'."
        )
    mod_name, cls_name = class_path.split(":", 1)
    try:
        mod = importlib.import_module(mod_name.strip())
        cls = getattr(mod, cls_name.strip())
    except Exception as exc:
        raise DocumentConnectorError(
            f"Could not import custom document connector '{class_path}': {exc}"
        ) from exc
    if not (isinstance(cls, type) and issubclass(cls, DocumentConnector)):
        raise DocumentConnectorError(
            f"Custom class '{class_path}' must subclass DocumentConnector."
        )
    return cls


def get_document_connector(src_cfg: Any, *, allow_python_plugins: bool = False) -> DocumentConnector:
    """Instantiate a DocumentConnector from a DocumentSourceConfig (or compatible object/dict)."""
    _load_entry_points()

    if isinstance(src_cfg, dict):
        s_name = str(src_cfg.get("name") or "default")
        s_type = str(src_cfg.get("type") or "").strip().lower()
        s_options = dict(src_cfg.get("options") or {})
        s_auth = dict(src_cfg.get("auth") or {})
    else:
        s_name = str(getattr(src_cfg, "name", "default"))
        s_type = str(getattr(src_cfg, "type", "")).strip().lower()
        s_options = dict(getattr(src_cfg, "options", {}) or {})
        s_auth = dict(getattr(src_cfg, "auth", {}) or {})

    if s_type == "python":
        if not (allow_python_plugins or os.environ.get("OKFGRAPH_ALLOW_PYTHON_CONNECTORS") == "1"):
            raise DocumentConnectorError(
                f"Document source '{s_name}' uses 'type: python', which executes custom code and is disabled by default. "
                "Pass '--allow-plugins' on the CLI or set OKFGRAPH_ALLOW_PYTHON_CONNECTORS=1 for trusted projects."
            )
        class_path = str(s_options.get("class") or "").strip()
        if not class_path:
            raise DocumentConnectorError(
                f"Document source '{s_name}' with type 'python' requires 'options.class'."
            )
        cls = _load_python_connector_class(class_path)
    else:
        cls = _REGISTRY.get(s_type)
        if cls is None:
            available = ", ".join(sorted(list_document_connectors().keys()))
            raise DocumentConnectorError(
                f"Unknown document connector type '{s_type}' for source '{s_name}'. "
                f"Available types: {available}, python."
            )

    return cls(source_name=s_name, options=s_options, auth=s_auth)
