"""
Tests for cross-project ticket fetching, pinning (`extra_tickets`), and link-following (`follow_links`).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterator
from unittest.mock import MagicMock

import yaml

from okfgraph.cli import main as cli_main
from okfgraph.core.config import ProjectConfig, TicketSourceConfig, load_config
from okfgraph.query import mcp_server
from okfgraph.tickets.base import TicketConnector
from okfgraph.tickets.connectors.github import GitHubConnector
from okfgraph.tickets.connectors.jira import JiraConnector
from okfgraph.tickets.model import Ticket, TicketLink
from okfgraph.tickets.store import TicketStore
from okfgraph.tickets.sync import fetch_tickets_by_keys, sync_source


class _FakeCrossProjectConnector(TicketConnector):
    """In-memory connector with Project A tickets in iter_tickets and Project B/C tickets via fetch_ticket."""

    type_name = "fake_cross"

    def __init__(self, source_name: str, options=None, auth=None, mapping=None):
        super().__init__(source_name, options, auth, mapping)
        self.remote_db: dict[str, Ticket] = {
            "PROJA-1": Ticket(
                source=source_name,
                system="jira",
                key="PROJA-1",
                title="Main project ticket",
                description="Depends on PROJB-10 and BLOCKED-99",
                type="story",
                status="in_progress",
                links=[
                    TicketLink(type="blocks", target_key="PROJB-10"),
                    TicketLink(type="relates_to", target_key="BLOCKED-99"),
                ],
                updated=datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc),
            ),
            "PROJB-10": Ticket(
                source=source_name,
                system="jira",
                key="PROJB-10",
                title="Cross-project dependency",
                description="Shared service change",
                type="task",
                status="done",
                parent_key="PROJB-1",
                updated=datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc),
            ),
            "PROJB-1": Ticket(
                source=source_name,
                system="jira",
                key="PROJB-1",
                title="Cross-project Epic",
                description="Hop-2 epic",
                type="epic",
                status="in_progress",
                updated=datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc),
            ),
            "BLOCKED-99": Ticket(
                source=source_name,
                system="jira",
                key="BLOCKED-99",
                title="Disallowed project ticket",
                description="Should be filtered by allowed_external_projects",
                type="bug",
                status="open",
                updated=datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc),
            ),
        }

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        t = self.remote_db["PROJA-1"]
        if since is None or (t.updated and t.updated >= since):
            yield t

    def fetch_ticket(self, key: str) -> Ticket | None:
        return self.remote_db.get(key.upper())


def test_jira_connector_fetch_ticket_cross_project():
    conn = JiraConnector(
        source_name="main",
        options={"url": "https://example.atlassian.net", "project_key": "PROJA"},
        auth={"email": "dev@example.com", "token": "secret"},
    )
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "key": "PROJB-42",
        "fields": {
            "summary": "External platform fix",
            "description": "Plain text body",
            "issuetype": {"name": "Bug"},
            "status": {"name": "Done"},
            "comment": {"total": 0, "comments": []},
        },
    }
    conn.get_with_retry = MagicMock(return_value=fake_resp)

    ticket = conn.fetch_ticket("PROJB-42")
    assert ticket is not None
    assert ticket.key == "PROJB-42"
    assert ticket.title == "External platform fix"
    assert ticket.url == "https://example.atlassian.net/browse/PROJB-42"
    called_url = conn.get_with_retry.call_args[0][0]
    assert called_url.endswith("/rest/api/3/issue/PROJB-42")


def test_github_connector_fetch_ticket_cross_repo():
    conn = GitHubConnector(
        source_name="gh",
        options={"owner": "acme", "repo": "app-a"},
        auth={"token": "tok"},
    )
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "number": 77,
        "title": "Shared library issue",
        "body": "Details",
        "state": "open",
        "labels": [],
        "comments": 0,
        "html_url": "https://github.com/otherorg/shared-lib/issues/77",
    }
    conn.get_with_retry = MagicMock(return_value=fake_resp)

    ticket = conn.fetch_ticket("otherorg/shared-lib#77")
    assert ticket is not None
    assert ticket.key == "otherorg/shared-lib#77"
    assert ticket.title == "Shared library issue"
    called_url = conn.get_with_retry.call_args[0][0]
    assert called_url.endswith("/repos/otherorg/shared-lib/issues/77")


def test_sync_source_extra_tickets_and_follow_links_with_allowlist(tmp_path, monkeypatch):
    fake_conn = _FakeCrossProjectConnector("main")
    monkeypatch.setattr("okfgraph.tickets.sync.get_connector", lambda src, project_folder=None: fake_conn)

    store = TicketStore(root_dir=str(tmp_path / "tickets"))
    src_cfg = TicketSourceConfig(
        name="main",
        type="jira",
        enabled=True,
        follow_links=True,
        follow_links_depth=1,
        allowed_external_projects=["PROJB"],
    )

    saved, _ = sync_source(src_cfg, store, full=True)
    assert saved == 2  # PROJA-1 + linked PROJB-10 (hop 1); BLOCKED-99 filtered; PROJB-1 is hop 2
    keys = set(store.load_all().keys())
    assert keys == {"PROJA-1", "PROJB-10"}

    # Main cursor must reflect PROJA-1 (May 1), NOT PROJB-10 (June 1)
    state = store.get_state("main")
    assert state["last_updated"].startswith("2026-05-01")


def test_fetch_tickets_pin_and_cli_and_mcp(tmp_path, monkeypatch):
    fake_conn = _FakeCrossProjectConnector("main")
    monkeypatch.setattr("okfgraph.tickets.sync.get_connector", lambda src, project_folder=None: fake_conn)

    project_yaml = tmp_path / "project.yaml"
    config_data: dict[str, Any] = {
        "schema_version": 2,
        "project_name": "CrossProjTest",
        "project_folder": ".",
        "tickets": {
            "output_dir": "inputs/tickets",
            "sources": [
                {
                    "name": "main",
                    "type": "jira",
                    "enabled": True,
                    "options": {"url": "https://example.atlassian.net", "project_key": "PROJA"},
                    "auth": {"email": "dev@example.com", "token": "tok"},
                }
            ],
        },
    }
    project_yaml.write_text(yaml.safe_dump(config_data, sort_keys=False), encoding="utf-8")

    # Pre-seed sync state so we verify fetch_tickets does NOT alter last_updated
    cfg = load_config(str(project_yaml))
    store = TicketStore(root_dir=cfg.tickets_dir)
    store.set_state("main", {"last_updated": "2026-04-01T00:00:00Z", "tickets_synced": 1})

    # 1. CLI fetch with --pin and --follow-links
    rc = cli_main([
        "tickets",
        "fetch",
        "PROJB-10",
        "MISSING-999",
        "--project",
        str(project_yaml),
        "--source",
        "main",
        "--pin",
        "--follow-links",
    ])
    assert rc == 0

    # Verify tickets saved (PROJB-10 + its parent PROJB-1)
    saved_keys = set(store.load_all().keys())
    assert "PROJB-10" in saved_keys
    assert "PROJB-1" in saved_keys

    # Verify cursor untouched
    assert store.get_state("main")["last_updated"] == "2026-04-01T00:00:00Z"

    # Verify PROJB-10 was pinned in project.yaml (and MISSING-999 was NOT pinned)
    reloaded_cfg = ProjectConfig(str(project_yaml))
    assert reloaded_cfg.ticket_sources[0].extra_tickets == ["PROJB-10"]

    # 2. MCP tool fetch_tickets
    mcp_res = mcp_server.fetch_tickets(
        keys=["PROJB-10"],
        source="main",
        pin=True,
        project_path=str(project_yaml),
    )
    assert mcp_res["status"] == "ok"
    assert mcp_res["fetched"] == ["PROJB-10"]
    assert mcp_res["pinned"] == []  # already pinned, no duplicate
