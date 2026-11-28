"""
Jira Cloud and Jira Server / Data Center ticket connector.
"""

from __future__ import annotations

import base64
import re
import time
from datetime import datetime
from typing import Any, ClassVar, Iterator

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.markup import adf_to_markdown, html_to_markdown
from okfgraph.tickets.model import (
    Comment,
    Component,
    Ticket,
    TicketLink,
    parse_datetime,
)


def _extract_jira_text(raw_field: Any, rendered_field: Any = None) -> str:
    """Convert a Jira description or comment body (ADF dict, HTML, or plain text) to Markdown."""
    if isinstance(raw_field, dict) and raw_field.get("type") == "doc":
        md = adf_to_markdown(raw_field)
        if md:
            return md
    if isinstance(raw_field, str) and raw_field.strip():
        return raw_field.strip()
    if isinstance(rendered_field, str) and rendered_field.strip():
        return html_to_markdown(rendered_field)
    if isinstance(raw_field, dict):
        return adf_to_markdown(raw_field)
    return ""


def _extract_user_name(user_obj: Any) -> str | None:
    if not user_obj:
        return None
    if isinstance(user_obj, str):
        return user_obj
    if isinstance(user_obj, dict):
        return (
            user_obj.get("displayName")
            or user_obj.get("name")
            or user_obj.get("emailAddress")
            or user_obj.get("accountId")
        )
    return None


def is_raw_jira_issue(raw: Any) -> bool:
    """Return True if a dict looks like a raw Jira REST API issue payload."""
    return isinstance(raw, dict) and ("key" in raw or "fields" in raw)


def jira_issue_to_ticket(
    raw: dict[str, Any],
    source: str = "main",
    base_url: str | None = None,
    mapping: FieldMapping | dict[str, Any] | None = None,
) -> Ticket:
    """Pure conversion of a raw Jira REST API issue JSON dict into a canonical Ticket."""
    # If already a canonical ticket dict (has schema_version or no 'fields' block), delegate to Ticket.from_dict
    if "fields" not in raw and ("schema_version" in raw or "title" in raw):
        return Ticket.from_dict(raw)

    fm = mapping if isinstance(mapping, FieldMapping) else FieldMapping.from_dict(mapping)
    fields: dict[str, Any] = raw.get("fields") or {}
    rendered: dict[str, Any] = raw.get("renderedFields") or {}

    key = str(raw.get("key") or raw.get("id") or "")
    title = str(fm.extract_field(raw, "title", ["fields.summary", "summary"]) or "")

    raw_desc = fm.extract_field(raw, "description", ["fields.description"])
    rendered_desc = rendered.get("description")
    description = _extract_jira_text(raw_desc, rendered_desc)

    raw_type = fm.extract_field(raw, "type", ["fields.issuetype.name"])
    raw_type_str = str(raw_type) if raw_type else None
    norm_type = fm.normalize_type(raw_type_str)

    raw_status = fm.extract_field(raw, "status", ["fields.status.name"])
    raw_status_str = str(raw_status) if raw_status else None
    norm_status = fm.normalize_status(raw_status_str)

    priority_val = fm.extract_field(raw, "priority", ["fields.priority.name"])
    priority = str(priority_val) if priority_val else None

    assignee = _extract_user_name(fm.extract_field(raw, "assignee", ["fields.assignee"]))
    reporter = _extract_user_name(fm.extract_field(raw, "reporter", ["fields.reporter"]))

    labels_raw = fm.extract_field(raw, "labels", ["fields.labels"]) or []
    labels = [str(lbl) for lbl in labels_raw if lbl] if isinstance(labels_raw, list) else []

    comps_raw = fields.get("components") or []
    components: list[str] = []
    for c in comps_raw:
        if isinstance(c, dict) and c.get("name"):
            components.append(str(c["name"]))
        elif isinstance(c, str):
            components.append(c)

    # Parent key: explicit mapping -> fields.parent.key -> customfield_10014 (Epic Link)
    parent_val = fm.extract_field(
        raw,
        "parent_key",
        ["fields.parent.key", "fields.customfield_10014", "fields.epic.key"],
    )
    if isinstance(parent_val, dict):
        parent_key = str(parent_val.get("key") or "") or None
    elif isinstance(parent_val, str) and parent_val.strip():
        parent_key = parent_val.strip()
    else:
        parent_key = None

    # Issue links & subtasks
    links: list[TicketLink] = []
    for link_obj in fields.get("issuelinks") or []:
        if not isinstance(link_obj, dict):
            continue
        ltype = link_obj.get("type") or {}
        if "outwardIssue" in link_obj and isinstance(link_obj["outwardIssue"], dict):
            target = link_obj["outwardIssue"].get("key")
            rel_name = ltype.get("outward") or ltype.get("name") or "relates_to"
            if target:
                links.append(TicketLink(type=str(rel_name), target_key=str(target)))
        elif "inwardIssue" in link_obj and isinstance(link_obj["inwardIssue"], dict):
            target = link_obj["inwardIssue"].get("key")
            rel_name = ltype.get("inward") or ltype.get("name") or "relates_to"
            if target:
                links.append(TicketLink(type=str(rel_name), target_key=str(target)))

    for sub in fields.get("subtasks") or []:
        if isinstance(sub, dict) and sub.get("key"):
            links.append(TicketLink(type="has_subtask", target_key=str(sub["key"])))

    # Comments
    comment_block = fields.get("comment")
    raw_comments: list[Any] = []
    if isinstance(comment_block, dict):
        raw_comments = comment_block.get("comments") or []
    elif isinstance(comment_block, list):
        raw_comments = comment_block

    rendered_comment_block = rendered.get("comment")
    rendered_comments: list[Any] = []
    if isinstance(rendered_comment_block, dict):
        rendered_comments = rendered_comment_block.get("comments") or []

    comments: list[Comment] = []
    for idx, c in enumerate(raw_comments):
        if not isinstance(c, dict):
            continue
        c_author = _extract_user_name(c.get("author") or c.get("updateAuthor"))
        c_created = parse_datetime(c.get("created") or c.get("updated"))
        rendered_body = None
        if idx < len(rendered_comments) and isinstance(rendered_comments[idx], dict):
            rendered_body = rendered_comments[idx].get("body")
        c_body = _extract_jira_text(c.get("body"), rendered_body)
        comments.append(Comment(author=c_author, created=c_created, body=c_body))

    # Fix versions & resolution
    fix_versions: list[str] = []
    for fv in fields.get("fixVersions") or []:
        if isinstance(fv, dict) and fv.get("name"):
            fix_versions.append(str(fv["name"]))
        elif isinstance(fv, str):
            fix_versions.append(fv)

    res_obj = fields.get("resolution")
    if isinstance(res_obj, dict):
        resolution = res_obj.get("name")
    elif isinstance(res_obj, str):
        resolution = res_obj
    else:
        resolution = None

    created = parse_datetime(fields.get("created"))
    updated = parse_datetime(fields.get("updated"))

    # URL construction
    clean_base = (base_url or "").rstrip("/")
    if not clean_base and isinstance(raw.get("self"), str):
        m = re.match(r"^(https?://[^/]+)", raw["self"])
        if m:
            clean_base = m.group(1)
    url = f"{clean_base}/browse/{key}" if (clean_base and key) else None

    extra = fm.extract_extra(raw)
    if fields.get("timetracking"):
        extra["timetracking"] = fields["timetracking"]

    return Ticket(
        source=source,
        system="jira",
        key=key,
        title=title,
        description=description,
        type=norm_type,
        raw_type=raw_type_str,
        status=norm_status,
        raw_status=raw_status_str,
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


class JiraConnector(TicketConnector, HttpMixin):
    """Connector for Jira Cloud (/rest/api/3) and Jira Server/Data Center (/rest/api/2)."""

    type_name: ClassVar[str] = "jira"
    key_pattern: ClassVar[str | None] = r"[A-Z][A-Z0-9]+-\d+"
    request_delay: float = 0.4

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
        mapping: FieldMapping | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth, mapping)
        self._init_http(self.options)
        self.base_url = str(self.options.get("url") or "").rstrip("/")
        self.project_key = str(self.options.get("project_key") or "").strip()
        self.deployment = str(self.options.get("deployment") or "cloud").lower().strip()
        self.extra_jql = str(self.options.get("jql") or "").strip()
        self.api_version = "2" if self.deployment in ("server", "datacenter", "dc") else "3"

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "required_options": ["url", "project_key"],
            "optional_options": ["deployment", "jql", "request_delay", "timeout", "max_retries"],
            "auth": ["email (Cloud)", "token"],
            "description": "Atlassian Jira Cloud (/rest/api/3) and Server/Data Center (/rest/api/2) connector.",
        }

    def _headers(self) -> dict[str, str]:
        email = str(self.auth.get("email") or "").strip()
        token = str(self.auth.get("token") or self.auth.get("api_token") or "").strip()

        if not token:
            raise ConnectorError(
                f"Jira connector '{self.source_name}' is missing 'auth.token' (e.g. JIRA_API_TOKEN)."
            )

        if self.deployment in ("server", "datacenter", "dc") and not email:
            auth_header = f"Bearer {token}"
        else:
            if not email:
                raise ConnectorError(
                    f"Jira Cloud connector '{self.source_name}' requires both 'auth.email' and 'auth.token'."
                )
            encoded = base64.b64encode(f"{email}:{token}".encode("utf-8")).decode("ascii")
            auth_header = f"Basic {encoded}"

        return {
            "Authorization": auth_header,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def ticket_url(self, key: str) -> str | None:
        if not self.base_url or not key:
            return None
        return f"{self.base_url}/browse/{key}"

    def test_connection(self) -> None:
        if not self.base_url or not self.project_key:
            raise ConnectorError(
                f"Jira connector '{self.source_name}' requires 'options.url' and 'options.project_key'."
            )
        headers = self._headers()
        url = f"{self.base_url}/rest/api/{self.api_version}/project/{self.project_key}"
        resp = self.get_with_retry(url, headers=headers)
        if resp.status_code != 200:
            raise ConnectorError(
                f"Jira connection test failed for '{self.source_name}' ({url}): HTTP {resp.status_code} {resp.text[:200]}"
            )

    def _build_jql(self, since: datetime | None) -> str:
        clauses = [f'project = "{self.project_key}"']
        if self.extra_jql:
            clauses.append(f"({self.extra_jql})")
        if since is not None:
            jql_date = since.strftime("%Y/%m/%d %H:%M")
            clauses.append(f'updated >= "{jql_date}"')
        return " AND ".join(clauses) + " ORDER BY updated ASC"

    def _fetch_updated_keys(self, headers: dict[str, str], since: datetime | None) -> list[str]:
        jql = self._build_jql(since)
        keys: list[str] = []

        if self.api_version == "3":
            url = f"{self.base_url}/rest/api/3/search/jql"
            next_page_token: str | None = None
            while True:
                payload: dict[str, Any] = {
                    "jql": jql,
                    "maxResults": 100,
                    "fields": ["summary", "updated"],
                }
                if next_page_token:
                    payload["nextPageToken"] = next_page_token
                resp = self.post_with_retry(url, headers=headers, json_body=payload)
                if resp.status_code != 200:
                    raise ConnectorError(
                        f"Jira JQL search failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                    )
                data = resp.json()
                batch = data.get("issues") or []
                for iss in batch:
                    if iss.get("key"):
                        keys.append(str(iss["key"]))
                next_page_token = data.get("nextPageToken")
                if not batch or not next_page_token:
                    break
        else:
            # Jira Server / Data Center v2 uses startAt pagination
            url = f"{self.base_url}/rest/api/2/search"
            start_at = 0
            while True:
                payload = {
                    "jql": jql,
                    "startAt": start_at,
                    "maxResults": 100,
                    "fields": ["summary", "updated"],
                }
                resp = self.post_with_retry(url, headers=headers, json_body=payload)
                if resp.status_code != 200:
                    raise ConnectorError(
                        f"Jira Server search failed ({url}): HTTP {resp.status_code} {resp.text[:200]}"
                    )
                data = resp.json()
                batch = data.get("issues") or []
                for iss in batch:
                    if iss.get("key"):
                        keys.append(str(iss["key"]))
                start_at += len(batch)
                total = int(data.get("total") or 0)
                if not batch or start_at >= total:
                    break

        return list(dict.fromkeys(keys))

    def fetch_raw_issue(self, headers: dict[str, str], issue_key: str) -> dict[str, Any] | None:
        url = f"{self.base_url}/rest/api/{self.api_version}/issue/{issue_key}"
        extra_fields = list(self.mapping.fields.values()) + list(self.mapping.extra.values())
        custom_field_names = [
            f.split(".")[1]
            for f in extra_fields
            if isinstance(f, str) and f.startswith("fields.") and len(f.split(".")) >= 2
        ]
        base_fields = [
            "summary",
            "description",
            "components",
            "status",
            "issuetype",
            "priority",
            "assignee",
            "reporter",
            "comment",
            "created",
            "updated",
            "labels",
            "parent",
            "subtasks",
            "issuelinks",
            "fixVersions",
            "resolution",
            "timetracking",
            "customfield_10014",
        ]
        all_field_names = list(dict.fromkeys(base_fields + custom_field_names))
        params = {
            "fields": ",".join(all_field_names),
            "expand": "renderedFields",
        }
        resp = self.get_with_retry(url, headers=headers, params=params)
        if resp.status_code != 200:
            return None
        issue: dict[str, Any] = resp.json()

        comment_block = issue.get("fields", {}).get("comment", {})
        total_comments = comment_block.get("total", 0) if isinstance(comment_block, dict) else 0
        returned_comments = len(comment_block.get("comments", [])) if isinstance(comment_block, dict) else 0

        if total_comments > returned_comments:
            all_comments = list(comment_block.get("comments", []))
            start_at = returned_comments
            while True:
                if self.request_delay > 0:
                    time.sleep(self.request_delay)
                cr = self.get_with_retry(
                    f"{self.base_url}/rest/api/{self.api_version}/issue/{issue_key}/comment",
                    headers=headers,
                    params={"startAt": start_at, "maxResults": 100, "orderBy": "created"},
                )
                if cr.status_code != 200:
                    break
                cdata = cr.json()
                batch = cdata.get("comments") or []
                all_comments.extend(batch)
                start_at += len(batch)
                if start_at >= total_comments or not batch:
                    break
            issue["fields"]["comment"]["comments"] = all_comments

        return issue

    def fetch_ticket(self, key: str) -> Ticket | None:
        if not self.base_url:
            raise ConnectorError(
                f"Jira connector '{self.source_name}' requires 'options.url'."
            )
        issue_key = str(key).strip()
        if not issue_key:
            return None
        headers = self._headers()
        raw = self.fetch_raw_issue(headers, issue_key)
        if raw is None:
            return None
        return jira_issue_to_ticket(
            raw,
            source=self.source_name,
            base_url=self.base_url,
            mapping=self.mapping,
        )

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        if not self.base_url or not self.project_key:
            raise ConnectorError(
                f"Jira connector '{self.source_name}' requires 'options.url' and 'options.project_key'."
            )
        headers = self._headers()
        keys = self._fetch_updated_keys(headers, since)
        for idx, key in enumerate(keys):
            raw = self.fetch_raw_issue(headers, key)
            if raw is not None:
                yield jira_issue_to_ticket(
                    raw,
                    source=self.source_name,
                    base_url=self.base_url,
                    mapping=self.mapping,
                )
            if self.request_delay > 0 and idx + 1 < len(keys):
                time.sleep(self.request_delay)

    def list_components(self) -> list[Component]:
        if not self.base_url or not self.project_key:
            return []
        headers = self._headers()
        url = f"{self.base_url}/rest/api/{self.api_version}/project/{self.project_key}/components"
        resp = self.get_with_retry(url, headers=headers)
        if resp.status_code != 200:
            return []
        raw_comps = resp.json()
        if not isinstance(raw_comps, list):
            return []
        out: list[Component] = []
        for comp in raw_comps:
            if not isinstance(comp, dict):
                continue
            lead_obj = comp.get("lead") or comp.get("realAssignee") or comp.get("assignee")
            lead = _extract_user_name(lead_obj)
            out.append(
                Component(
                    source=self.source_name,
                    id=str(comp.get("id") or comp.get("name") or ""),
                    name=str(comp.get("name") or ""),
                    description=str(comp.get("description") or ""),
                    lead=lead,
                )
            )
        return out
