"""
Zero-code file ticket connector supporting CSV, JSON, JSONL, and Markdown (with YAML front-matter).
"""

from __future__ import annotations

import csv
import glob
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator

import yaml

from okfgraph.tickets.base import ConnectorError, TicketConnector
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.model import (
    Comment,
    Component,
    Ticket,
    TicketLink,
    parse_datetime,
)

DEFAULT_FIELD_CANDIDATES: dict[str, list[str]] = {
    "key": ["key", "id", "issue id", "issue_id", "ticket id", "ticket_id", "number", "code"],
    "title": ["title", "summary", "subject", "name", "headline"],
    "description": ["description", "body", "details", "content"],
    "type": ["type", "issue type", "issuetype", "issue_type", "tracker", "kind"],
    "status": ["status", "state", "stage"],
    "priority": ["priority", "severity"],
    "assignee": ["assignee", "assigned to", "assigned_to", "owner"],
    "reporter": ["reporter", "author", "created by", "created_by"],
    "labels": ["labels", "tags", "keywords"],
    "components": ["components", "component", "area", "module", "subsystem"],
    "parent_key": ["parent_key", "parent", "parent key", "parent task", "epic", "epic link", "epic_key"],
    "created": ["created", "created_at", "created date", "date_created"],
    "updated": ["updated", "updated_at", "updated date", "modified", "last_updated"],
    "url": ["url", "link", "web_url", "html_url"],
    "resolution": ["resolution"],
    "fix_versions": ["fix_versions", "fix version", "fixversion", "milestone", "version"],
    "comments": ["comments", "comment", "notes"],
    "links": ["links", "issuelinks", "related"],
}


def _parse_custom_date(val: Any, date_format: str | None) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if date_format:
        try:
            dt = datetime.strptime(str(val).strip(), date_format)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return parse_datetime(val)


def _split_list(val: Any, sep: str = ",") -> list[str]:
    if val is None or val == "":
        return []
    if isinstance(val, list):
        out: list[str] = []
        for item in val:
            if isinstance(item, dict):
                name = item.get("name") or item.get("title") or item.get("label") or item.get("id")
                if name:
                    out.append(str(name).strip())
            elif item is not None and str(item).strip():
                out.append(str(item).strip())
        return out
    if isinstance(val, str):
        return [part.strip() for part in val.split(sep) if part.strip()]
    return [str(val).strip()]


def _parse_comments(val: Any, comment_sep: str, date_format: str | None) -> list[Comment]:
    if not val:
        return []
    out: list[Comment] = []
    if isinstance(val, list):
        for item in val:
            if isinstance(item, str) and item.strip():
                out.append(Comment(author=None, created=None, body=item.strip()))
            elif isinstance(item, dict):
                body = item.get("body") or item.get("text") or item.get("comment") or ""
                author = item.get("author") or item.get("user")
                if isinstance(author, dict):
                    author = author.get("name") or author.get("displayName") or author.get("login")
                created = _parse_custom_date(item.get("created") or item.get("created_at"), date_format)
                if body:
                    out.append(Comment(author=str(author) if author else None, created=created, body=str(body)))
    elif isinstance(val, str) and val.strip():
        parts = val.split(comment_sep) if comment_sep else [val]
        for p in parts:
            if p.strip():
                out.append(Comment(author=None, created=None, body=p.strip()))
    return out


def _parse_links(val: Any, sep: str = ",") -> list[TicketLink]:
    if not val:
        return []
    out: list[TicketLink] = []
    if isinstance(val, list):
        for item in val:
            if isinstance(item, dict):
                target = item.get("target_key") or item.get("target") or item.get("key")
                ltype = item.get("type") or "relates_to"
                if target:
                    out.append(TicketLink(type=str(ltype), target_key=str(target)))
            elif isinstance(item, str) and item.strip():
                if ":" in item:
                    ltype, target = item.split(":", 1)
                    out.append(TicketLink(type=ltype, target_key=target))
                else:
                    out.append(TicketLink(type="relates_to", target_key=item.strip()))
    elif isinstance(val, str):
        for token in val.split(sep):
            tok = token.strip()
            if not tok:
                continue
            if ":" in tok:
                ltype, target = tok.split(":", 1)
                out.append(TicketLink(type=ltype, target_key=target))
            else:
                out.append(TicketLink(type="relates_to", target_key=tok))
    return out


class FileConnector(TicketConnector):
    """
    Zero-code ticket connector reading CSV, JSON, JSONL, or Markdown files from disk.
    """

    type_name: ClassVar[str] = "file"
    key_pattern: ClassVar[str | None] = r"[A-Z][A-Z0-9]+-\d+"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
        mapping: FieldMapping | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth, mapping)
        self.path_spec = str(self.options.get("path") or "").strip()
        self.format = str(self.options.get("format") or "").strip().lower()
        self.encoding = str(self.options.get("encoding") or "utf-8-sig")
        self.delimiter = str(self.options.get("delimiter") or ",")
        self.list_separator = str(self.options.get("list_separator") or ",")
        self.comment_separator = str(self.options.get("comment_separator") or "||")
        self.date_format: str | None = self.options.get("date_format")
        self.records_path: str | None = self.options.get("records_path")

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["path"],
            "optional_options": [
                "format (csv|json|jsonl|markdown)",
                "encoding",
                "delimiter",
                "list_separator",
                "comment_separator",
                "date_format",
                "records_path",
            ],
            "auth": [],
            "description": "Local file/directory ticket importer supporting CSV, JSON, JSONL, and Markdown.",
        }

    def _resolve_files(self) -> list[str]:
        if not self.path_spec:
            raise ConnectorError(f"FileConnector '{self.source_name}' requires 'options.path'.")

        if os.path.isdir(self.path_spec):
            files: list[str] = []
            for entry in sorted(os.listdir(self.path_spec)):
                full = os.path.join(self.path_spec, entry)
                if os.path.isfile(full) and not entry.startswith("."):
                    files.append(full)
            return files

        matched = sorted(glob.glob(self.path_spec, recursive=True))
        if matched:
            return [m for m in matched if os.path.isfile(m)]

        if os.path.isfile(self.path_spec):
            return [self.path_spec]

        raise ConnectorError(
            f"FileConnector '{self.source_name}': no files found matching path '{self.path_spec}'."
        )

    def _detect_format(self, file_path: str) -> str:
        if self.format in ("csv", "json", "jsonl", "markdown", "md"):
            return "markdown" if self.format == "md" else self.format
        ext = os.path.splitext(file_path)[1].lower()
        if ext == ".csv":
            return "csv"
        if ext == ".tsv":
            return "csv"
        if ext == ".json":
            return "json"
        if ext in (".jsonl", ".ndjson"):
            return "jsonl"
        if ext in (".md", ".markdown"):
            return "markdown"
        raise ConnectorError(
            f"Cannot auto-detect ticket format for '{file_path}'. Specify 'options.format' (csv|json|jsonl|markdown)."
        )

    def test_connection(self) -> None:
        files = self._resolve_files()
        if not files:
            raise ConnectorError(f"No readable ticket files found for '{self.source_name}'.")

    def _record_to_ticket(self, record: dict[str, Any], default_key: str) -> Ticket:
        def _extract(canonical: str) -> Any:
            return self.mapping.extract_field(
                record,
                canonical,
                DEFAULT_FIELD_CANDIDATES.get(canonical, [canonical]),
            )

        key_val = _extract("key")
        key = str(key_val).strip() if (key_val is not None and str(key_val).strip()) else default_key
        title = str(_extract("title") or key).strip()
        desc = str(_extract("description") or "").strip()

        raw_type_val = _extract("type")
        raw_type = str(raw_type_val).strip() if raw_type_val else None
        norm_type = self.mapping.normalize_type(raw_type)

        raw_status_val = _extract("status")
        raw_status = str(raw_status_val).strip() if raw_status_val else None
        norm_status = self.mapping.normalize_status(raw_status)

        priority_val = _extract("priority")
        priority = str(priority_val).strip() if priority_val else None

        assignee_val = _extract("assignee")
        if isinstance(assignee_val, dict):
            assignee = assignee_val.get("name") or assignee_val.get("displayName")
        else:
            assignee = str(assignee_val).strip() if assignee_val else None

        reporter_val = _extract("reporter")
        if isinstance(reporter_val, dict):
            reporter = reporter_val.get("name") or reporter_val.get("displayName")
        else:
            reporter = str(reporter_val).strip() if reporter_val else None

        labels = _split_list(_extract("labels"), self.list_separator)
        components = _split_list(_extract("components"), self.list_separator)

        parent_val = _extract("parent_key")
        if isinstance(parent_val, dict):
            parent_key = str(parent_val.get("key") or parent_val.get("id") or "").strip() or None
        else:
            parent_key = str(parent_val).strip() if (parent_val is not None and str(parent_val).strip()) else None

        created = _parse_custom_date(_extract("created"), self.date_format)
        updated = _parse_custom_date(_extract("updated"), self.date_format)

        url_val = _extract("url")
        url = str(url_val).strip() if url_val else None

        res_val = _extract("resolution")
        resolution = str(res_val).strip() if res_val else None

        fix_versions = _split_list(_extract("fix_versions"), self.list_separator)
        comments = _parse_comments(_extract("comments"), self.comment_separator, self.date_format)
        links = _parse_links(_extract("links"), self.list_separator)
        extra = self.mapping.extract_extra(record)

        return Ticket(
            source=self.source_name,
            system="file",
            key=key,
            title=title,
            description=desc,
            type=norm_type,
            raw_type=raw_type,
            status=norm_status,
            raw_status=raw_status,
            priority=priority,
            assignee=assignee,
            reporter=reporter,
            labels=labels,
            components=components,
            parent_key=parent_key,
            links=links,
            comments=comments,
            url=url,
            created=created,
            updated=updated,
            resolution=resolution,
            fix_versions=fix_versions,
            extra=extra,
        )

    def _iter_csv(self, file_path: str) -> Iterator[Ticket]:
        with open(file_path, "r", encoding=self.encoding, newline="") as f:
            reader = csv.DictReader(f, delimiter=self.delimiter)
            for idx, row in enumerate(reader, 1):
                clean_row = {str(k).strip(): v for k, v in row.items() if k is not None}
                yield self._record_to_ticket(clean_row, default_key=f"ROW-{idx}")

    def _iter_json(self, file_path: str) -> Iterator[Ticket]:
        with open(file_path, "r", encoding=self.encoding) as f:
            data = json.load(f)

        records: list[Any]
        if self.records_path:
            from okfgraph.tickets.mapping import get_path
            extracted = get_path(data, self.records_path, [])
            records = extracted if isinstance(extracted, list) else []
        elif isinstance(data, list):
            records = data
        elif isinstance(data, dict):
            if "tickets" in data and isinstance(data["tickets"], list):
                records = data["tickets"]
            elif "issues" in data and isinstance(data["issues"], list):
                records = data["issues"]
            elif "items" in data and isinstance(data["items"], list):
                records = data["items"]
            else:
                records = [data]
        else:
            records = []

        stem = os.path.splitext(os.path.basename(file_path))[0]
        for idx, rec in enumerate(records, 1):
            if isinstance(rec, dict):
                default_key = stem if len(records) == 1 else f"{stem}-{idx}"
                yield self._record_to_ticket(rec, default_key=default_key)

    def _iter_jsonl(self, file_path: str) -> Iterator[Ticket]:
        with open(file_path, "r", encoding=self.encoding) as f:
            for idx, line in enumerate(f, 1):
                stripped = line.strip()
                if not stripped:
                    continue
                rec = json.loads(stripped)
                if isinstance(rec, dict):
                    yield self._record_to_ticket(rec, default_key=f"LINE-{idx}")

    def _iter_markdown(self, file_path: str) -> Iterator[Ticket]:
        with open(file_path, "r", encoding=self.encoding) as f:
            text = f.read()

        stem = os.path.splitext(os.path.basename(file_path))[0]
        meta: dict[str, Any] = {}
        body = text

        m = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", text, flags=re.DOTALL)
        if m:
            front_matter, body = m.group(1), m.group(2)
            loaded = yaml.safe_load(front_matter)
            if isinstance(loaded, dict):
                meta = dict(loaded)

        if "description" not in meta and "body" not in meta:
            meta["description"] = body.strip()
        if "key" not in meta and "id" not in meta:
            meta["key"] = stem

        yield self._record_to_ticket(meta, default_key=stem)

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        files = self._resolve_files()
        for fpath in files:
            fmt = self._detect_format(fpath)
            if fmt == "csv":
                gen = self._iter_csv(fpath)
            elif fmt == "json":
                gen = self._iter_json(fpath)
            elif fmt == "jsonl":
                gen = self._iter_jsonl(fpath)
            elif fmt == "markdown":
                gen = self._iter_markdown(fpath)
            else:
                continue

            for ticket in gen:
                if since is not None and ticket.updated is not None:
                    if ticket.updated < since:
                        continue
                yield ticket

    def list_components(self) -> list[Component]:
        seen: set[str] = set()
        comps: list[Component] = []
        for t in self.iter_tickets():
            for c_name in t.components:
                if c_name not in seen:
                    seen.add(c_name)
                    comps.append(Component(source=self.source_name, id=c_name, name=c_name))
        return comps
