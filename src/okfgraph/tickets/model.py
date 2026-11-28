"""
Canonical ticket data model for OKFGraph.

All downstream consumers (feature doc generator, business structurer/summary,
knowledge graph builder, cross-domain linker, MCP server) operate exclusively
on these canonical types rather than system-specific payloads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

TicketType = Literal["epic", "story", "task", "bug", "subtask", "other"]
TicketStatus = Literal["todo", "in_progress", "done", "cancelled", "other"]

ALLOWED_TICKET_TYPES: set[str] = {"epic", "story", "task", "bug", "subtask", "other"}
ALLOWED_TICKET_STATUSES: set[str] = {"todo", "in_progress", "done", "cancelled", "other"}

SCHEMA_VERSION = 1


def parse_datetime(value: datetime | str | None) -> datetime | None:
    """Parse an ISO-8601 or common datetime string into a timezone-aware datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    text = str(value).strip()
    if not text:
        return None

    # Normalize trailing Z
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"

    # Normalize Jira-style timezone offset without colon, e.g. +0100 -> +01:00
    m = re.search(r"([+-]\d{2})(\d{2})$", text)
    if m:
        text = text[: m.start()] + f"{m.group(1)}:{m.group(2)}"

    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        pass

    # Fallback common date formats
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
    ):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    return None


def format_datetime(dt: datetime | None) -> str | None:
    """Format a datetime as an ISO-8601 string with timezone."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


@dataclass
class Comment:
    author: str | None
    created: datetime | None
    body: str

    def __post_init__(self) -> None:
        self.created = parse_datetime(self.created)
        self.body = "" if self.body is None else str(self.body)

    def to_dict(self) -> dict[str, Any]:
        return {
            "author": self.author,
            "created": format_datetime(self.created),
            "body": self.body,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | str) -> "Comment":
        if isinstance(d, str):
            return cls(author=None, created=None, body=d)
        return cls(
            author=d.get("author"),
            created=parse_datetime(d.get("created")),
            body=d.get("body", ""),
        )


@dataclass
class TicketLink:
    type: str
    target_key: str

    def __post_init__(self) -> None:
        norm = re.sub(r"[^a-zA-Z0-9]+", "_", (self.type or "relates_to").strip().lower()).strip("_")
        self.type = norm or "relates_to"
        self.target_key = str(self.target_key).strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "target_key": self.target_key,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TicketLink":
        return cls(
            type=d.get("type", "relates_to"),
            target_key=d.get("target_key", ""),
        )


@dataclass
class Component:
    source: str
    id: str
    name: str
    description: str = ""
    lead: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "id": str(self.id),
            "name": self.name,
            "description": self.description or "",
            "lead": self.lead,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Component":
        return cls(
            source=d.get("source", "main"),
            id=str(d.get("id", d.get("name", ""))),
            name=d.get("name", ""),
            description=d.get("description") or "",
            lead=d.get("lead"),
        )


_KNOWN_TICKET_FIELDS = {
    "schema_version",
    "source",
    "system",
    "key",
    "title",
    "description",
    "type",
    "raw_type",
    "status",
    "raw_status",
    "priority",
    "assignee",
    "reporter",
    "labels",
    "components",
    "parent_key",
    "links",
    "comments",
    "url",
    "created",
    "updated",
    "resolution",
    "fix_versions",
    "extra",
}


@dataclass
class Ticket:
    source: str
    system: str
    key: str
    title: str
    description: str = ""
    type: TicketType = "other"
    raw_type: str | None = None
    status: TicketStatus = "other"
    raw_status: str | None = None
    priority: str | None = None
    assignee: str | None = None
    reporter: str | None = None
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    parent_key: str | None = None
    links: list[TicketLink] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    url: str | None = None
    created: datetime | None = None
    updated: datetime | None = None
    resolution: str | None = None
    fix_versions: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.created = parse_datetime(self.created)
        self.updated = parse_datetime(self.updated)
        self.description = "" if self.description is None else str(self.description)
        self.title = "" if self.title is None else str(self.title)
        if self.type not in ALLOWED_TICKET_TYPES:
            self.type = "other"
        if self.status not in ALLOWED_TICKET_STATUSES:
            self.status = "other"

    @property
    def uid(self) -> str:
        """Globally unique identifier across configured ticket sources."""
        return f"{self.source}:{self.key}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "source": self.source,
            "system": self.system,
            "key": self.key,
            "title": self.title,
            "description": self.description,
            "type": self.type,
            "raw_type": self.raw_type,
            "status": self.status,
            "raw_status": self.raw_status,
            "priority": self.priority,
            "assignee": self.assignee,
            "reporter": self.reporter,
            "labels": list(self.labels),
            "components": list(self.components),
            "parent_key": self.parent_key,
            "links": [lnk.to_dict() for lnk in self.links],
            "comments": [c.to_dict() for c in self.comments],
            "url": self.url,
            "created": format_datetime(self.created),
            "updated": format_datetime(self.updated),
            "resolution": self.resolution,
            "fix_versions": list(self.fix_versions),
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Ticket":
        extra = dict(d.get("extra") or {})
        for k, v in d.items():
            if k not in _KNOWN_TICKET_FIELDS:
                extra[k] = v

        raw_links = d.get("links") or []
        links = [
            lnk if isinstance(lnk, TicketLink) else TicketLink.from_dict(lnk)
            for lnk in raw_links
        ]
        raw_comments = d.get("comments") or []
        comments = [
            c if isinstance(c, Comment) else Comment.from_dict(c)
            for c in raw_comments
        ]

        t_type = d.get("type", "other")
        if t_type not in ALLOWED_TICKET_TYPES:
            t_type = "other"

        t_status = d.get("status", "other")
        if t_status not in ALLOWED_TICKET_STATUSES:
            t_status = "other"

        return cls(
            source=d.get("source", "main"),
            system=d.get("system", "unknown"),
            key=str(d.get("key", "")),
            title=d.get("title") or d.get("summary") or "",
            description=d.get("description") or "",
            type=t_type,  # type: ignore[arg-type]
            raw_type=d.get("raw_type"),
            status=t_status,  # type: ignore[arg-type]
            raw_status=d.get("raw_status"),
            priority=d.get("priority"),
            assignee=d.get("assignee"),
            reporter=d.get("reporter"),
            labels=list(d.get("labels") or []),
            components=list(d.get("components") or []),
            parent_key=d.get("parent_key"),
            links=links,
            comments=comments,
            url=d.get("url"),
            created=parse_datetime(d.get("created")),
            updated=parse_datetime(d.get("updated")),
            resolution=d.get("resolution"),
            fix_versions=list(d.get("fix_versions") or []),
            extra=extra,
        )

    def to_prompt_dict(self, max_comments: int = 20) -> dict[str, Any]:
        """Compact representation suitable for LLM prompts and feature doc synthesis."""
        return {
            "key": self.key,
            "summary": self.title,
            "title": self.title,
            "type": self.raw_type or self.type,
            "status": self.raw_status or self.status,
            "description": self.description,
            "components": list(self.components),
            "parent_key": self.parent_key,
            "comments": [c.body for c in self.comments[:max_comments] if c.body],
        }
