"""
Connector discovery and instantiation registry.

Supports:
1. Built-in connectors (jira, file, github, gitlab, azure_devops)
2. Runtime registration via `register_connector(name, cls)`
3. Third-party pip packages declaring entry points in group `okfgraph.ticket_connectors`
4. Project-local Python classes via `type: python` and `options.class: "pkg.mod:ClassName"`
"""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import sys
from typing import Any

from okfgraph.core.config import TicketSourceConfig
from okfgraph.tickets.base import ConnectorError, TicketConnector

_CUSTOM_REGISTRY: dict[str, type[TicketConnector]] = {}

_BUILTIN_MODULES: dict[str, tuple[str, str]] = {
    "jira": ("okfgraph.tickets.connectors.jira", "JiraConnector"),
    "file": ("okfgraph.tickets.connectors.file", "FileConnector"),
    "github": ("okfgraph.tickets.connectors.github", "GitHubConnector"),
    "gitlab": ("okfgraph.tickets.connectors.gitlab", "GitLabConnector"),
    "azure_devops": ("okfgraph.tickets.connectors.azure_devops", "AzureDevOpsConnector"),
}


def register_connector(type_name: str, cls: type[TicketConnector]) -> None:
    """Register a TicketConnector subclass at runtime."""
    _CUSTOM_REGISTRY[type_name.strip().lower()] = cls


def unregister_connector(type_name: str) -> None:
    """Remove a runtime-registered connector (primarily for tests)."""
    _CUSTOM_REGISTRY.pop(type_name.strip().lower(), None)


def _load_builtin_connectors() -> dict[str, type[TicketConnector]]:
    found: dict[str, type[TicketConnector]] = {}
    for name, (mod_name, cls_name) in _BUILTIN_MODULES.items():
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name, None)
            if isinstance(cls, type) and issubclass(cls, TicketConnector):
                found[name] = cls
        except ImportError:
            continue
    return found


def _load_entrypoint_connectors() -> dict[str, type[TicketConnector]]:
    found: dict[str, type[TicketConnector]] = {}
    try:
        eps = importlib.metadata.entry_points(group="okfgraph.ticket_connectors")
    except TypeError:
        # Older fallback if needed
        all_eps = importlib.metadata.entry_points()
        eps = all_eps.get("okfgraph.ticket_connectors", [])  # type: ignore[arg-type]

    for ep in eps:
        try:
            loaded = ep.load()
            if isinstance(loaded, type) and issubclass(loaded, TicketConnector):
                found[ep.name.strip().lower()] = loaded
        except Exception:
            continue
    return found


def list_connectors() -> dict[str, type[TicketConnector]]:
    """Return all available connectors keyed by lowercase type name."""
    connectors: dict[str, type[TicketConnector]] = {}
    connectors.update(_load_builtin_connectors())
    connectors.update(_load_entrypoint_connectors())
    connectors.update(_CUSTOM_REGISTRY)
    return dict(sorted(connectors.items()))


def _load_python_class(class_spec: str, project_folder: str | None = None) -> type[TicketConnector]:
    if not class_spec or (":" not in class_spec and "." not in class_spec):
        raise ConnectorError(
            "Connector with type 'python' requires 'options.class' in 'package.module:ClassName' format."
        )

    if project_folder:
        abs_folder = os.path.abspath(project_folder)
        if os.path.isdir(abs_folder) and abs_folder not in sys.path:
            sys.path.insert(0, abs_folder)

    if ":" in class_spec:
        mod_name, cls_name = class_spec.split(":", 1)
    else:
        mod_name, cls_name = class_spec.rsplit(".", 1)

    try:
        mod = importlib.import_module(mod_name.strip())
    except Exception as exc:
        raise ConnectorError(f"Could not import module '{mod_name}' for python connector: {exc}") from exc

    cls = getattr(mod, cls_name.strip(), None)
    if not isinstance(cls, type) or not issubclass(cls, TicketConnector):
        raise ConnectorError(
            f"Class '{class_spec}' must exist and inherit from okfgraph.tickets.base.TicketConnector."
        )
    return cls


def get_connector(
    source_cfg: TicketSourceConfig | dict[str, Any],
    project_folder: str | None = None,
    *,
    allow_python_plugins: bool = False,
) -> TicketConnector:
    """Instantiate a TicketConnector from a TicketSourceConfig or raw config dict."""
    if isinstance(source_cfg, dict):
        cfg = TicketSourceConfig(
            name=str(source_cfg.get("name") or "main"),
            type=str(source_cfg.get("type") or "").strip().lower(),
            enabled=bool(source_cfg.get("enabled", True)),
            options=dict(source_cfg.get("options") or {}),
            auth=dict(source_cfg.get("auth") or {}),
            mapping=dict(source_cfg.get("mapping") or {}),
            key_pattern=source_cfg.get("key_pattern"),
            project_folder=project_folder or source_cfg.get("project_folder"),
        )
    else:
        cfg = source_cfg

    eff_folder = project_folder or cfg.project_folder
    ctype = (cfg.type or "").strip().lower()

    if ctype == "python":
        if not (allow_python_plugins or os.environ.get("OKFGRAPH_ALLOW_PYTHON_CONNECTORS") == "1"):
            raise ConnectorError(
                f"Ticket source '{cfg.name}' uses 'type: python', which executes custom code and is disabled by default. "
                "Pass '--allow-plugins' on the CLI or set OKFGRAPH_ALLOW_PYTHON_CONNECTORS=1 for trusted projects."
            )
        class_spec = str(cfg.options.get("class") or "").strip()
        cls = _load_python_class(class_spec, eff_folder)
        return cls(
            source_name=cfg.name,
            options=cfg.options,
            auth=cfg.auth,
            mapping=cfg.mapping,
        )

    available = list_connectors()
    if ctype not in available:
        avail_names = ", ".join(sorted(list(available.keys()) + ["python"]))
        raise ConnectorError(
            f"Unknown ticket connector type '{cfg.type}' for source '{cfg.name}'. "
            f"Available connector types: {avail_names}"
        )

    cls = available[ctype]
    return cls(
        source_name=cfg.name,
        options=cfg.options,
        auth=cfg.auth,
        mapping=cfg.mapping,
    )
