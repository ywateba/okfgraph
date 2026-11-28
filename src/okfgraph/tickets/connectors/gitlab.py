"""
GitLab Issues connector for OKFGraph (GitLab.com and self-managed GitLab REST API v4).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator
from urllib.parse import quote

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.model import (
    Comment,
    Component,
    Ticket,
    parse_datetime,
)


class GitLabConnector(TicketConnector, HttpMixin):
    """Connector for GitLab Issues (REST API v4)."""

    type_name: ClassVar[str] = "gitlab"
    key_pattern: ClassVar[str | None] = r"#\d+"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
        mapping: FieldMapping | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth, mapping)
        self._init_http(self.options)
        self.base_url = str(self.options.get("url") or "https://gitlab.com").rstrip("/")
        self.project = str(self.options.get("project") or "").strip()
        self.state = str(self.options.get("state") or "all").strip()
        self.qualify_keys = bool(self.options.get("qualify_keys", False))

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["project"],
            "optional_options": ["url", "state", "qualify_keys"],
            "auth": ["token"],
            "description": "GitLab Issues connector (GitLab.com and self-managed GitLab API v4).",
        }

    @property
    def _encoded_project(self) -> str:
        return quote(self.project, safe="")

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        token = str(self.auth.get("token") or "").strip()
        if token:
            headers["PRIVATE-TOKEN"] = token
        return headers

    def _format_key(self, iid: int | str) -> str:
        if self.qualify_keys and self.project:
            return f"{self.project}#{iid}"
        return f"#{iid}"

    def ticket_url(self, key: str) -> str | None:
        iid = str(key).split("#")[-1]
        if not self.project or not iid.isdigit():
            return None
        return f"{self.base_url}/{self.project}/-/issues/{iid}"

    def test_connection(self) -> None:
        if not self.project:
            raise ConnectorError(f"GitLab connector '{self.source_name}' requires 'options.project'.")
        url = f"{self.base_url}/api/v4/projects/{self._encoded_project}"
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code != 200:
            raise ConnectorError(
                f"GitLab connection test failed for '{self.source_name}' ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )

    def _fetch_notes(self, iid: int | str) -> list[Comment]:
        url = f"{self.base_url}/api/v4/projects/{self._encoded_project}/issues/{iid}/notes"
        headers = self._headers()
        page = 1
        out: list[Comment] = []

        while True:
            resp = self.get_with_retry(
                url,
                headers=headers,
                params={"per_page": 100, "page": page, "sort": "asc", "order_by": "created_at"},
            )
            if resp.status_code != 200:
                break
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            for note in batch:
                if not isinstance(note, dict):
                    continue
                if note.get("system") is True:
                    continue
                author_obj = note.get("author") or {}
                author = (
                    author_obj.get("name") or author_obj.get("username")
                    if isinstance(author_obj, dict)
                    else None
                )
                created = parse_datetime(note.get("created_at") or note.get("updated_at"))
                body = str(note.get("body") or "").strip()
                if body:
                    out.append(Comment(author=author, created=created, body=body))

            next_page = resp.headers.get("x-next-page") or resp.headers.get("X-Next-Page") or ""
            if not str(next_page).strip():
                break
            page = int(next_page)

        return out

    def _issue_to_ticket(self, raw: dict[str, Any]) -> Ticket:
        iid = raw.get("iid") or raw.get("id")
        key = self._format_key(iid)
        title = str(raw.get("title") or "").strip()
        desc = str(raw.get("description") or "").strip()

        raw_labels = raw.get("labels") or []
        labels: list[str] = []
        components: list[str] = []
        scoped_type: str | None = None
        scoped_status: str | None = None

        for lbl in raw_labels:
            lname = lbl.get("name") if isinstance(lbl, dict) else str(lbl)
            if not lname:
                continue
            labels.append(str(lname))
            llower = str(lname).lower().strip()
            if "::" in llower:
                prefix, val = [p.strip() for p in str(lname).split("::", 1)]
                plower = prefix.lower()
                if plower in ("type", "kind", "issue") and not scoped_type:
                    scoped_type = val
                elif plower in ("component", "area", "module", "stream"):
                    components.append(val)
                elif plower in ("status", "workflow", "stage") and not scoped_status:
                    scoped_status = val
            elif not scoped_type and self.mapping.normalize_type(llower) != "other":
                scoped_type = str(lname)

        raw_type = scoped_type or str(raw.get("issue_type") or "issue")
        norm_type = self.mapping.normalize_type(raw_type)

        raw_state = scoped_status or str(raw.get("state") or "opened")
        if raw_state.lower() == "opened":
            norm_status = self.mapping.normalize_status("open")
        else:
            norm_status = self.mapping.normalize_status(raw_state)

        assignee_obj = raw.get("assignee")
        if not assignee_obj and isinstance(raw.get("assignees"), list) and raw["assignees"]:
            assignee_obj = raw["assignees"][0]
        assignee = (
            assignee_obj.get("name") or assignee_obj.get("username")
            if isinstance(assignee_obj, dict)
            else None
        )

        author_obj = raw.get("author")
        reporter = (
            author_obj.get("name") or author_obj.get("username")
            if isinstance(author_obj, dict)
            else None
        )

        # Parent epic
        parent_key: str | None = None
        epic_obj = raw.get("epic")
        if isinstance(epic_obj, dict) and epic_obj.get("iid") is not None:
            parent_key = f"&{epic_obj['iid']}"
        elif raw.get("epic_iid") is not None:
            parent_key = f"&{raw['epic_iid']}"
        else:
            mapped_parent = self.mapping.extract_field(raw, "parent_key")
            if mapped_parent:
                parent_key = str(mapped_parent)

        milestone = raw.get("milestone")
        fix_versions: list[str] = []
        if isinstance(milestone, dict) and milestone.get("title"):
            fix_versions.append(str(milestone["title"]))

        user_notes_count = int(raw.get("user_notes_count") or 0)
        comments: list[Comment] = []
        if user_notes_count > 0 and iid is not None:
            comments = self._fetch_notes(iid)

        created = parse_datetime(raw.get("created_at"))
        updated = parse_datetime(raw.get("updated_at"))
        url = raw.get("web_url") or self.ticket_url(key)

        return Ticket(
            source=self.source_name,
            system="gitlab",
            key=key,
            title=title,
            description=desc,
            type=norm_type,  # type: ignore[arg-type]
            raw_type=raw_type,
            status=norm_status,  # type: ignore[arg-type]
            raw_status=raw_state,
            priority=str(raw.get("severity")) if raw.get("severity") else None,
            assignee=assignee,
            reporter=reporter,
            labels=labels,
            components=components,
            parent_key=parent_key,
            links=[],
            comments=comments,
            url=url,
            created=created,
            updated=updated,
            resolution=None,
            fix_versions=fix_versions,
            extra=self.mapping.extract_extra(raw),
        )

    def fetch_ticket(self, key: str) -> Ticket | None:
        raw_key = str(key).strip()
        if not raw_key:
            return None

        target_project = self.project
        cross_project = False
        if "#" in raw_key:
            prefix, iid_part = raw_key.rsplit("#", 1)
            prefix = prefix.strip()
            if prefix:
                target_project = prefix
                cross_project = target_project != self.project
        else:
            iid_part = raw_key

        iid_part = iid_part.strip()
        if not iid_part.isdigit():
            return None
        if not target_project:
            raise ConnectorError(f"GitLab connector '{self.source_name}' requires 'options.project'.")

        encoded_proj = quote(target_project, safe="")
        url = f"{self.base_url}/api/v4/projects/{encoded_proj}/issues/{iid_part}"
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise ConnectorError(
                f"GitLab issue fetch failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )
        raw = resp.json()
        if not isinstance(raw, dict):
            return None
        prev_project = self.project
        try:
            self.project = target_project
            ticket = self._issue_to_ticket(raw)
        finally:
            self.project = prev_project
        if cross_project:
            ticket.key = f"{target_project}#{iid_part}"
        return ticket

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        if not self.project:
            raise ConnectorError(f"GitLab connector '{self.source_name}' requires 'options.project'.")

        url = f"{self.base_url}/api/v4/projects/{self._encoded_project}/issues"
        headers = self._headers()
        page = 1

        while True:
            params: dict[str, Any] = {
                "state": self.state,
                "per_page": 100,
                "page": page,
                "order_by": "updated_at",
                "sort": "asc",
            }
            if since is not None:
                since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
                params["updated_after"] = since_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

            resp = self.get_with_retry(url, headers=headers, params=params)
            if resp.status_code != 200:
                raise ConnectorError(
                    f"GitLab issues fetch failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                )
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break

            for raw in batch:
                if not isinstance(raw, dict):
                    continue
                ticket = self._issue_to_ticket(raw)
                if since is not None and ticket.updated is not None and ticket.updated < since:
                    continue
                yield ticket

            next_page = resp.headers.get("x-next-page") or resp.headers.get("X-Next-Page") or ""
            if not str(next_page).strip():
                break
            page = int(next_page)

    def list_components(self) -> list[Component]:
        seen: set[str] = set()
        out: list[Component] = []
        for t in self.iter_tickets():
            for c in t.components:
                if c not in seen:
                    seen.add(c)
                    out.append(Component(source=self.source_name, id=c, name=c))
        return out
