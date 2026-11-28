"""
Field, status, and ticket type normalization and dot-path extraction helpers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from okfgraph.tickets.model import (
    ALLOWED_TICKET_STATUSES,
    ALLOWED_TICKET_TYPES,
    TicketStatus,
    TicketType,
)

DEFAULT_STATUS_MAP: dict[TicketStatus, set[str]] = {
    "done": {
        "done",
        "closed",
        "resolved",
        "released",
        "completed",
        "complete",
        "verified",
        "merged",
        "shipped",
        "fixed",
    },
    "in_progress": {
        "in progress",
        "in_progress",
        "in-progress",
        "in review",
        "in test",
        "in testing",
        "in dev",
        "in development",
        "active",
        "doing",
        "started",
        "code review",
        "qa",
        "testing",
        "review",
    },
    "todo": {
        "to do",
        "todo",
        "open",
        "backlog",
        "new",
        "ready",
        "reopened",
        "selected for development",
        "triaged",
        "planned",
        "pending",
    },
    "cancelled": {
        "cancelled",
        "canceled",
        "won't do",
        "wont do",
        "won't fix",
        "wontfix",
        "rejected",
        "duplicate",
        "invalid",
        "declined",
        "abandoned",
        "obsolete",
    },
}

DEFAULT_TYPE_MAP: dict[TicketType, set[str]] = {
    "epic": {"epic", "feature", "initiative", "theme", "milestone"},
    "story": {"story", "user story", "user_story", "requirement", "enhancement", "feature request"},
    "task": {"task", "chore", "improvement", "technical task", "refactoring", "spike", "documentation", "issue"},
    "bug": {"bug", "defect", "incident", "problem", "error", "fault", "hotfix"},
    "subtask": {"subtask", "sub-task", "sub_task", "child task"},
}


def get_path(obj: Any, path: str | None, default: Any = None) -> Any:
    """Resolve a dot-separated path (e.g. 'fields.status.name' or 'a.b.0.c') on nested dicts/lists."""
    if obj is None or not path:
        return default

    # Fast check if the exact key with dots exists at top level (e.g. CSV header)
    if isinstance(obj, dict) and path in obj:
        return obj[path]

    current: Any = obj
    for part in str(path).split("."):
        if current is None:
            return default
        if isinstance(current, dict):
            if part in current:
                current = current[part]
            else:
                # Case-insensitive fallback for dict keys
                lower_part = part.lower()
                matched = next((v for k, v in current.items() if str(k).lower() == lower_part), None)
                if matched is None:
                    return default
                current = matched
        elif isinstance(current, (list, tuple)):
            try:
                idx = int(part)
                current = current[idx]
            except (ValueError, IndexError):
                return default
        else:
            return default
    return current


@dataclass
class FieldMapping:
    """User-configurable status, type, and field path mapping."""

    status: dict[str, list[str]] = field(default_factory=dict)
    type: dict[str, list[str]] = field(default_factory=dict)
    fields: dict[str, str] = field(default_factory=dict)
    extra: dict[str, str] = field(default_factory=dict)

    _status_lookup: dict[str, TicketStatus] = field(default_factory=dict, init=False, repr=False)
    _type_lookup: dict[str, TicketType] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._status_lookup = {}
        for target_status, raw_names in (self.status or {}).items():
            norm_target = str(target_status).lower().strip()
            if norm_target in ALLOWED_TICKET_STATUSES:
                for raw in raw_names or []:
                    self._status_lookup[str(raw).lower().strip()] = norm_target  # type: ignore[assignment]

        self._type_lookup = {}
        for target_type, raw_names in (self.type or {}).items():
            norm_target = str(target_type).lower().strip()
            if norm_target in ALLOWED_TICKET_TYPES:
                for raw in raw_names or []:
                    self._type_lookup[str(raw).lower().strip()] = norm_target  # type: ignore[assignment]

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "FieldMapping":
        if not d or not isinstance(d, dict):
            return cls()
        return cls(
            status=dict(d.get('status') or {}),
            type=dict(d.get('type') or {}),
            fields=dict(d.get('fields') or {}),
            extra=dict(d.get('extra') or {}),
        )

    def normalize_status(self, raw: str | None) -> TicketStatus:
        return normalize_status(raw, self._status_lookup)

    def normalize_type(self, raw: str | None) -> TicketType:
        return normalize_type(raw, self._type_lookup)

    def extract_field(self, obj: Any, canonical_name: str, default_paths: list[str] | None = None) -> Any:
        """Extract a field using the user's explicit mapping first, then fallback paths."""
        if canonical_name in self.fields:
            val = get_path(obj, self.fields[canonical_name])
            if val is not None and val != "":
                return val
        for candidate in default_paths or []:
            val = get_path(obj, candidate)
            if val is not None and val != "":
                return val
        return None

    def extract_extra(self, obj: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, path in (self.extra or {}).items():
            val = get_path(obj, path)
            if val is not None:
                out[name] = val
        return out


def normalize_status(
    raw: str | None,
    custom_lookup: dict[str, TicketStatus] | None = None,
) -> TicketStatus:
    """Normalize a raw status label to one of todo | in_progress | done | cancelled | other."""
    if not raw:
        return "other"
    norm = str(raw).strip().lower()
    if custom_lookup and norm in custom_lookup:
        return custom_lookup[norm]
    for target, candidates in DEFAULT_STATUS_MAP.items():
        if norm in candidates:
            return target
    if norm in ALLOWED_TICKET_STATUSES:
        return norm  # type: ignore[return-value]
    return "other"


def normalize_type(
    raw: str | None,
    custom_lookup: dict[str, TicketType] | None = None,
) -> TicketType:
    """Normalize a raw ticket type label to one of epic | story | task | bug | subtask | other."""
    if not raw:
        return "other"
    norm = str(raw).strip().lower()
    if custom_lookup and norm in custom_lookup:
        return custom_lookup[norm]
    for target, candidates in DEFAULT_TYPE_MAP.items():
        if norm in candidates:
            return target
    if norm in ALLOWED_TICKET_TYPES:
        return norm  # type: ignore[return-value]
    return "other"
