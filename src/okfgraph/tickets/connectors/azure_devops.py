"""
Azure DevOps Boards (Work Items) connector for OKFGraph.
"""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.markup import html_to_markdown
from okfgraph.tickets.model import (
    Comment,
    Component,
    Ticket,
    TicketLink,
    parse_datetime,
)


def _extract_ado_user(user_val: Any) -> str | None:
    if not user_val:
        return None
    if isinstance(user_val, str):
        return user_val.split("<")[0].strip() or user_val
    if isinstance(user_val, dict):
        return user_val.get("displayName") or user_val.get("uniqueName")
    return None


class AzureDevOpsConnector(TicketConnector, HttpMixin):
    """Connector for Azure DevOps Boards (REST API v7.0)."""

    type_name: ClassVar[str] = "azure_devops"
    key_pattern: ClassVar[str | None] = r"AB#\d+"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
        mapping: FieldMapping | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth, mapping)
        self._init_http(self.options)
        self.base_url = str(self.options.get("url") or "https://dev.azure.com").rstrip("/")
        self.organization = str(self.options.get("organization") or "").strip()
        self.project = str(self.options.get("project") or "").strip()
        self.extra_wiql = str(self.options.get("wiql") or "").strip()
        self.key_prefix = str(self.options.get("key_prefix", "AB#"))

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["organization", "project"],
            "optional_options": ["url", "wiql", "key_prefix"],
            "auth": ["token (PAT)"],
            "description": "Azure DevOps Boards work items connector (WIQL + workitemsbatch API).",
        }

    def _headers(self) -> dict[str, str]:
        token = str(self.auth.get("token") or self.auth.get("pat") or "").strip()
        if not token:
            raise ConnectorError(
                f"Azure DevOps connector '{self.source_name}' requires 'auth.token' (Personal Access Token)."
            )
        encoded = base64.b64encode(f":{token}".encode("utf-8")).decode("ascii")
        return {
            "Authorization": f"Basic {encoded}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _format_key(self, work_item_id: int | str) -> str:
        return f"{self.key_prefix}{work_item_id}"

    def ticket_url(self, key: str) -> str | None:
        raw_id = str(key)
        if self.key_prefix and raw_id.startswith(self.key_prefix):
            raw_id = raw_id[len(self.key_prefix) :]
        if not self.organization or not self.project or not raw_id.isdigit():
            return None
        return f"{self.base_url}/{self.organization}/{self.project}/_workitems/edit/{raw_id}"

    def test_connection(self) -> None:
        if not self.organization or not self.project:
            raise ConnectorError(
                f"Azure DevOps connector '{self.source_name}' requires 'options.organization' and 'options.project'."
            )
        url = f"{self.base_url}/{self.organization}/_apis/projects/{self.project}?api-version=7.0"
        resp = self.get_with_retry(url, headers=self._headers())
        if resp.status_code != 200:
            raise ConnectorError(
                f"Azure DevOps connection test failed for '{self.source_name}' ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )

    def _build_wiql(self, since: datetime | None) -> str:
        clauses = ["[System.TeamProject] = @project"]
        if self.extra_wiql:
            clauses.append(f"({self.extra_wiql})")
        if since is not None:
            since_utc = since.astimezone(timezone.utc) if since.tzinfo else since.replace(tzinfo=timezone.utc)
            clauses.append(f"[System.ChangedDate] >= '{since_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}'")
        where_expr = " AND ".join(clauses)
        return f"SELECT [System.Id] FROM WorkItems WHERE {where_expr} ORDER BY [System.ChangedDate] ASC"

    def _query_ids(self, headers: dict[str, str], since: datetime | None) -> list[int]:
        url = f"{self.base_url}/{self.organization}/{self.project}/_apis/wit/wiql?api-version=7.0"
        query = self._build_wiql(since)
        resp = self.post_with_retry(url, headers=headers, json_body={"query": query})
        if resp.status_code != 200:
            raise ConnectorError(
                f"Azure DevOps WIQL query failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )
        data = resp.json()
        items = data.get("workItems") or []
        return [int(item["id"]) for item in items if isinstance(item, dict) and "id" in item]

    def _fetch_comments(self, headers: dict[str, str], work_item_id: int) -> list[Comment]:
        url = (
            f"{self.base_url}/{self.organization}/{self.project}"
            f"/_apis/wit/workItems/{work_item_id}/comments?api-version=7.0-preview.3"
        )
        resp = self.get_with_retry(url, headers=headers)
        if resp.status_code != 200:
            return []
        data = resp.json()
        raw_comments = data.get("comments") or []
        out: list[Comment] = []
        for c in raw_comments:
            if not isinstance(c, dict):
                continue
            author = _extract_ado_user(c.get("createdBy") or c.get("modifiedBy"))
            created = parse_datetime(c.get("createdDate") or c.get("modifiedDate"))
            text = html_to_markdown(str(c.get("text") or ""))
            if text:
                out.append(Comment(author=author, created=created, body=text))
        return out

    def _work_item_to_ticket(self, raw: dict[str, Any], headers: dict[str, str]) -> Ticket:
        wid = int(raw.get("id") or 0)
        key = self._format_key(wid)
        fields: dict[str, Any] = raw.get("fields") or {}

        title = str(fields.get("System.Title") or "").strip()
        raw_desc = fields.get("System.Description") or ""
        desc = html_to_markdown(str(raw_desc))

        raw_type = str(fields.get("System.WorkItemType") or "Work Item")
        norm_type = self.mapping.normalize_type(raw_type)

        raw_state = str(fields.get("System.State") or "New")
        norm_status = self.mapping.normalize_status(raw_state)

        priority_val = fields.get("Microsoft.VSTS.Common.Priority")
        priority = str(priority_val) if priority_val is not None else None

        assignee = _extract_ado_user(fields.get("System.AssignedTo"))
        reporter = _extract_ado_user(fields.get("System.CreatedBy"))

        raw_tags = str(fields.get("System.Tags") or "")
        labels = [t.strip() for t in re.split(r"[;,]", raw_tags) if t.strip()]

        components: list[str] = []
        area_path = str(fields.get("System.AreaPath") or "").strip()
        if area_path:
            leaf_area = area_path.split("\\")[-1].strip()
            if leaf_area and leaf_area.lower() != self.project.lower():
                components.append(leaf_area)

        parent_key: str | None = None
        if fields.get("System.Parent") is not None:
            parent_key = self._format_key(fields["System.Parent"])

        links: list[TicketLink] = []
        for rel in raw.get("relations") or []:
            if not isinstance(rel, dict):
                continue
            rel_type = str(rel.get("rel") or "")
            rel_url = str(rel.get("url") or "")
            m = re.search(r"/workItems/(\d+)$", rel_url, re.IGNORECASE)
            if not m:
                continue
            target_id = m.group(1)
            target_key = self._format_key(target_id)
            if rel_type == "System.LinkTypes.Hierarchy-Reverse":
                if not parent_key:
                    parent_key = target_key
            elif rel_type == "System.LinkTypes.Hierarchy-Forward":
                links.append(TicketLink(type="has_subtask", target_key=target_key))
            elif "Dependency-Forward" in rel_type:
                links.append(TicketLink(type="blocks", target_key=target_key))
            else:
                attrs = rel.get("attributes") or {}
                lname = attrs.get("name") or "relates_to"
                links.append(TicketLink(type=str(lname), target_key=target_key))

        comment_count = int(fields.get("System.CommentCount") or 0)
        comments = self._fetch_comments(headers, wid) if (comment_count > 0 and wid > 0) else []

        iteration = str(fields.get("System.IterationPath") or "").strip()
        fix_versions = [iteration.split("\\")[-1]] if iteration else []

        resolution = fields.get("Microsoft.VSTS.Common.ResolvedReason")
        created = parse_datetime(fields.get("System.CreatedDate"))
        updated = parse_datetime(fields.get("System.ChangedDate"))
        url = self.ticket_url(key)

        return Ticket(
            source=self.source_name,
            system="azure_devops",
            key=key,
            title=title,
            description=desc,
            type=norm_type,  # type: ignore[arg-type]
            raw_type=raw_type,
            status=norm_status,  # type: ignore[arg-type]
            raw_status=raw_state,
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
            resolution=str(resolution) if resolution else None,
            fix_versions=fix_versions,
            extra=self.mapping.extract_extra(raw),
        )

    def fetch_ticket(self, key: str) -> Ticket | None:
        if not self.organization:
            raise ConnectorError(
                f"Azure DevOps connector '{self.source_name}' requires 'options.organization'."
            )
        raw_id = str(key).strip()
        if self.key_prefix and raw_id.startswith(self.key_prefix):
            raw_id = raw_id[len(self.key_prefix):]
        elif raw_id.startswith("#"):
            raw_id = raw_id[1:]
        if not raw_id.isdigit():
            return None

        headers = self._headers()
        url = f"{self.base_url}/{self.organization}/_apis/wit/workitems/{raw_id}?$expand=relations&api-version=7.0"
        resp = self.get_with_retry(url, headers=headers)
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise ConnectorError(
                f"Azure DevOps work item fetch failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )
        raw = resp.json()
        if not isinstance(raw, dict):
            return None
        return self._work_item_to_ticket(raw, headers)

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        if not self.organization or not self.project:
            raise ConnectorError(
                f"Azure DevOps connector '{self.source_name}' requires 'options.organization' and 'options.project'."
            )
        headers = self._headers()
        ids = self._query_ids(headers, since)
        if not ids:
            return

        batch_url = (
            f"{self.base_url}/{self.organization}/{self.project}"
            f"/_apis/wit/workitemsbatch?api-version=7.0"
        )
        batch_size = 200
        for start in range(0, len(ids), batch_size):
            chunk = ids[start : start + batch_size]
            payload = {
                "ids": chunk,
                "$expand": "relations",
            }
            resp = self.post_with_retry(batch_url, headers=headers, json_body=payload)
            if resp.status_code != 200:
                raise ConnectorError(
                    f"Azure DevOps workitemsbatch failed ({batch_url}): HTTP {resp.status_code} {resp.text[:200]}"
                )
            data = resp.json()
            for raw_item in data.get("value") or []:
                if not isinstance(raw_item, dict):
                    continue
                ticket = self._work_item_to_ticket(raw_item, headers)
                if since is not None and ticket.updated is not None and ticket.updated < since:
                    continue
                yield ticket

    def list_components(self) -> list[Component]:
        seen: set[str] = set()
        out: list[Component] = []
        for t in self.iter_tickets():
            for c in t.components:
                if c not in seen:
                    seen.add(c)
                    out.append(Component(source=self.source_name, id=c, name=c))
        return out
