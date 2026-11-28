"""
GitHub Issues connector for OKFGraph (GitHub.com and GitHub Enterprise Server).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.model import (
    Comment,
    Component,
    Ticket,
    parse_datetime,
)

_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


def _parse_next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    m = _LINK_NEXT_RE.search(link_header)
    return m.group(1) if m else None


class GitHubConnector(TicketConnector, HttpMixin):
    """Connector for GitHub Issues (REST API v3)."""

    type_name: ClassVar[str] = "github"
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
        self.owner = str(self.options.get("owner") or "").strip()
        self.repo = str(self.options.get("repo") or "").strip()
        if "/" in self.repo and not self.owner:
            self.owner, self.repo = self.repo.split("/", 1)
        self.api_url = str(self.options.get("api_url") or "https://api.github.com").rstrip("/")
        self.state = str(self.options.get("state") or "all").strip()
        self.qualify_keys = bool(self.options.get("qualify_keys", False))
        self.labels_as_type: dict[str, str] = {
            str(k).lower(): str(v).lower()
            for k, v in (self.options.get("labels_as_type") or {}).items()
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["owner", "repo"],
            "optional_options": ["api_url", "state", "qualify_keys", "labels_as_type"],
            "auth": ["token"],
            "description": "GitHub Issues connector (supports GitHub.com and GitHub Enterprise).",
        }

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = str(self.auth.get("token") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _format_key(self, number: int | str) -> str:
        if self.qualify_keys and self.repo:
            return f"{self.repo}#{number}"
        return f"#{number}"

    def ticket_url(self, key: str) -> str | None:
        num = str(key).split("#")[-1]
        if not self.owner or not self.repo or not num.isdigit():
            return None
        base_web = "https://github.com" if self.api_url == "https://api.github.com" else self.api_url.split("/api")[0]
        return f"{base_web}/{self.owner}/{self.repo}/issues/{num}"

    def test_connection(self) -> None:
        if not self.owner or not self.repo:
            raise ConnectorError(
                f"GitHub connector '{self.source_name}' requires 'options.owner' and 'options.repo'."
            )
        url = f"{self.api_url}/repos/{self.owner}/{self.repo}"
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code != 200:
            raise ConnectorError(
                f"GitHub connection test failed for '{self.source_name}' ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )

    def _fetch_comments(self, issue_number: int | str, comments_url: str | None) -> list[Comment]:
        url: str | None = comments_url or f"{self.api_url}/repos/{self.owner}/{self.repo}/issues/{issue_number}/comments"
        headers = self._headers()
        out: list[Comment] = []

        while url:
            resp = self.get_with_retry(url, headers=headers, params={"per_page": 100} if "?" not in url else None)
            if resp.status_code != 200:
                break
            batch = resp.json()
            if not isinstance(batch, list):
                break
            for c in batch:
                if not isinstance(c, dict):
                    continue
                user = c.get("user") or {}
                author = user.get("login") if isinstance(user, dict) else None
                created = parse_datetime(c.get("created_at") or c.get("updated_at"))
                body = str(c.get("body") or "").strip()
                out.append(Comment(author=author, created=created, body=body))
            url = _parse_next_link(resp.headers.get("Link"))

        return out

    def _issue_to_ticket(self, raw: dict[str, Any]) -> Ticket:
        number = raw.get("number") or raw.get("id")
        key = self._format_key(number)
        title = str(raw.get("title") or "").strip()
        desc = str(raw.get("body") or "").strip()

        raw_labels = raw.get("labels") or []
        labels: list[str] = []
        components: list[str] = []
        inferred_raw_type: str | None = None

        for lbl in raw_labels:
            lname = lbl.get("name") if isinstance(lbl, dict) else str(lbl)
            if not lname:
                continue
            labels.append(str(lname))
            llower = str(lname).lower().strip()
            if llower in self.labels_as_type and not inferred_raw_type:
                inferred_raw_type = self.labels_as_type[llower]
            elif llower.startswith("component:") or llower.startswith("area:"):
                comp_val = str(lname).split(":", 1)[1].strip()
                if comp_val:
                    components.append(comp_val)
            elif not inferred_raw_type and self.mapping.normalize_type(llower) != "other":
                inferred_raw_type = str(lname)

        issue_type_obj = raw.get("type")
        if isinstance(issue_type_obj, dict) and issue_type_obj.get("name"):
            inferred_raw_type = str(issue_type_obj["name"])

        raw_type = inferred_raw_type or "issue"
        norm_type = self.mapping.normalize_type(raw_type)

        raw_state = str(raw.get("state") or "open")
        state_reason = str(raw.get("state_reason") or "").lower()
        if raw_state.lower() == "closed" and state_reason == "not_planned":
            norm_status = "cancelled"
        else:
            norm_status = self.mapping.normalize_status(raw_state)

        assignee_obj = raw.get("assignee")
        assignee = assignee_obj.get("login") if isinstance(assignee_obj, dict) else None

        user_obj = raw.get("user")
        reporter = user_obj.get("login") if isinstance(user_obj, dict) else None

        parent_key: str | None = None
        parent_val = self.mapping.extract_field(
            raw,
            "parent_key",
            ["parent.number", "parent_issue.number", "sub_issues_parent.number"],
        )
        if parent_val is not None and str(parent_val).strip():
            p_str = str(parent_val).strip()
            parent_key = self._format_key(p_str) if p_str.isdigit() else p_str
        elif isinstance(raw.get("parent_issue_url"), str):
            m = re.search(r"/issues/(\d+)$", raw["parent_issue_url"])
            if m:
                parent_key = self._format_key(m.group(1))

        milestone = raw.get("milestone")
        fix_versions: list[str] = []
        if isinstance(milestone, dict) and milestone.get("title"):
            fix_versions.append(str(milestone["title"]))

        comments_count = int(raw.get("comments") or 0)
        comments: list[Comment] = []
        if comments_count > 0 and number is not None:
            comments = self._fetch_comments(number, raw.get("comments_url"))

        created = parse_datetime(raw.get("created_at"))
        updated = parse_datetime(raw.get("updated_at"))
        url = raw.get("html_url") or self.ticket_url(key)

        extra = self.mapping.extract_extra(raw)
        if raw.get("sub_issues_summary"):
            extra["sub_issues_summary"] = raw["sub_issues_summary"]

        return Ticket(
            source=self.source_name,
            system="github",
            key=key,
            title=title,
            description=desc,
            type=norm_type,  # type: ignore[arg-type]
            raw_type=raw_type,
            status=norm_status,  # type: ignore[arg-type]
            raw_status=raw_state,
            priority=None,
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
            resolution=state_reason or None,
            fix_versions=fix_versions,
            extra=extra,
        )

    def fetch_ticket(self, key: str) -> Ticket | None:
        raw_key = str(key).strip()
        if not raw_key:
            return None

        target_owner = self.owner
        target_repo = self.repo
        cross_repo = False

        if "#" in raw_key:
            prefix, num_part = raw_key.rsplit("#", 1)
            prefix = prefix.strip()
            if prefix:
                if "/" in prefix:
                    target_owner, target_repo = prefix.split("/", 1)
                else:
                    target_repo = prefix
                cross_repo = (target_owner != self.owner) or (target_repo != self.repo)
        else:
            num_part = raw_key

        num_part = num_part.strip()
        if not num_part.isdigit():
            return None
        if not target_owner or not target_repo:
            raise ConnectorError(
                f"GitHub connector '{self.source_name}' requires 'options.owner' and 'options.repo'."
            )

        url = f"{self.api_url}/repos/{target_owner}/{target_repo}/issues/{num_part}"
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise ConnectorError(
                f"GitHub issue fetch failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )
        raw = resp.json()
        if not isinstance(raw, dict) or "pull_request" in raw:
            return None
        ticket = self._issue_to_ticket(raw)
        if cross_repo:
            ticket.key = f"{target_owner}/{target_repo}#{num_part}" if target_owner != self.owner else f"{target_repo}#{num_part}"
        return ticket

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        if not self.owner or not self.repo:
            raise ConnectorError(
                f"GitHub connector '{self.source_name}' requires 'options.owner' and 'options.repo'."
            )

        url: str | None = f"{self.api_url}/repos/{self.owner}/{self.repo}/issues"
        params: dict[str, Any] | None = {
            "state": self.state,
            "per_page": 100,
            "sort": "updated",
            "direction": "asc",
        }
        if since is not None:
            since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
            params["since"] = since_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        headers = self._headers()
        while url:
            resp = self.get_with_retry(url, headers=headers, params=params)
            params = None  # subsequent pages encode query params in Link URL
            if resp.status_code != 200:
                raise ConnectorError(
                    f"GitHub issues fetch failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                )
            batch = resp.json()
            if not isinstance(batch, list):
                break
            for raw in batch:
                if not isinstance(raw, dict):
                    continue
                if "pull_request" in raw:
                    continue
                ticket = self._issue_to_ticket(raw)
                if since is not None and ticket.updated is not None and ticket.updated < since:
                    continue
                yield ticket

            url = _parse_next_link(resp.headers.get("Link"))

    def list_components(self) -> list[Component]:
        seen: set[str] = set()
        out: list[Component] = []
        for t in self.iter_tickets():
            for c in t.components:
                if c not in seen:
                    seen.add(c)
                    out.append(Component(source=self.source_name, id=c, name=c))
        return out
