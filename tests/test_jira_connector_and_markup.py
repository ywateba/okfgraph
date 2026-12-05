from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from okfgraph.tickets.base import ConnectorError
from okfgraph.tickets.connectors.jira import JiraConnector, jira_issue_to_ticket
from okfgraph.tickets.markup import adf_to_markdown, html_to_markdown


def test_adf_and_html_to_markdown():
    adf = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "heading",
                "attrs": {"level": 2},
                "content": [{"type": "text", "text": "Acceptance Criteria"}],
            },
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "Must call "},
                    {
                        "type": "text",
                        "text": "GetSafetyStock",
                        "marks": [{"type": "code"}],
                    },
                    {"type": "text", "text": " with "},
                    {
                        "type": "text",
                        "text": "bold",
                        "marks": [{"type": "strong"}],
                    },
                    {"type": "text", "text": " and "},
                    {
                        "type": "text",
                        "text": "link",
                        "marks": [{"type": "link", "attrs": {"href": "https://example.com"}}],
                    },
                    {"type": "hardBreak"},
                    {"type": "mention", "attrs": {"text": "@marco"}},
                ],
            },
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": "First bullet"}],
                            }
                        ],
                    },
                    {
                        "type": "listItem",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": "Second bullet"}],
                            }
                        ],
                    },
                ],
            },
            {
                "type": "codeBlock",
                "attrs": {"language": "python"},
                "content": [{"type": "text", "text": "print(42)"}],
            },
            {
                "type": "panel",
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "Important note"}],
                    }
                ],
            },
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableHeader",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": "Plant"}],
                                    }
                                ],
                            },
                            {
                                "type": "tableHeader",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": "Target"}],
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableCell",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": "Cesena"}],
                                    }
                                ],
                            },
                            {
                                "type": "tableCell",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [{"type": "text", "text": "100%"}],
                                    }
                                ],
                            },
                        ],
                    },
                ],
            },
        ],
    }

    md = adf_to_markdown(adf)
    assert "## Acceptance Criteria" in md
    assert "`GetSafetyStock`" in md
    assert "**bold**" in md
    assert "[link](https://example.com)" in md
    assert "@marco" in md
    assert "- First bullet" in md
    assert "```python\nprint(42)\n```" in md
    assert "> Important note" in md
    assert "| Plant | Target |" in md
    assert "| Cesena | 100% |" in md

    html = "<h3>Header</h3><p>Some <strong>bold</strong> and <a href='https://x.io'>link</a></p><ul><li>One</li><li>Two</li></ul>"
    hmd = html_to_markdown(html)
    assert "### Header" in hmd
    assert "**bold**" in hmd
    assert "[link](https://x.io)" in hmd
    assert "- One" in hmd


def test_three_jira_fixtures_epic_story_bug():
    raw_epic = {
        "key": "FP-100",
        "fields": {
            "summary": "Core Scheduling Stream",
            "description": "End-to-end scheduling optimization.",
            "issuetype": {"name": "Epic"},
            "status": {"name": "In Progress"},
            "priority": {"name": "Highest"},
            "assignee": {"displayName": "Elena Verdi"},
            "reporter": {"displayName": "PM Lead"},
            "labels": ["scheduling", "optimizer"],
            "components": [{"name": "Capacity Plan"}],
            "created": "2025-01-01T08:00:00.000+0100",
            "updated": "2025-01-05T12:00:00.000+0100",
        },
    }
    raw_story = {
        "key": "FP-101",
        "fields": {
            "summary": "Hot cutting capacity constraint",
            "description": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "Enforce line max capacity."}],
                    }
                ],
            },
            "issuetype": {"name": "Story"},
            "status": {"name": "Released"},
            "priority": {"name": "High"},
            "parent": {"key": "FP-100"},
            "components": [{"name": "Hot cutting"}],
            "issuelinks": [
                {
                    "type": {"name": "Blocks", "outward": "blocks"},
                    "outwardIssue": {"key": "FP-102"},
                }
            ],
            "comment": {
                "comments": [
                    {
                        "author": {"displayName": "Dev One"},
                        "created": "2025-01-03T10:00:00.000+0100",
                        "body": {
                            "type": "doc",
                            "version": 1,
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": "Added to domain model."}],
                                }
                            ],
                        },
                    }
                ]
            },
            "fixVersions": [{"name": "2025.Q1"}],
            "resolution": {"name": "Done"},
            "timetracking": {"originalEstimate": "2d"},
            "created": "2025-01-02T09:00:00.000+0100",
            "updated": "2025-01-04T16:30:00.000+0100",
        },
    }
    raw_bug = {
        "key": "FP-102",
        "fields": {
            "summary": "Negative safety stock on holidays",
            "description": None,
            "issuetype": {"name": "Bug"},
            "status": {"name": "To Do"},
            "customfield_10014": "FP-100",
            "created": "2025-01-03T11:00:00.000+0100",
            "updated": "2025-01-03T11:30:00.000+0100",
        },
        "renderedFields": {
            "description": "<p>Occurs when <code>holiday_factor = 0</code>.</p>",
        },
    }

    from okfgraph.core.config import load_config

    base_url = load_config("project.yaml").base_url
    t_epic = jira_issue_to_ticket(raw_epic, source="main", base_url=base_url)
    assert t_epic.type == "epic"
    assert t_epic.status == "in_progress"
    assert t_epic.url == f"{base_url}/browse/FP-100"

    t_story = jira_issue_to_ticket(raw_story, source="main", base_url=base_url)
    assert t_story.type == "story"
    assert t_story.status == "done"
    assert t_story.parent_key == "FP-100"
    assert t_story.description == "Enforce line max capacity."
    assert len(t_story.links) == 1
    assert t_story.links[0].type == "blocks"
    assert t_story.links[0].target_key == "FP-102"
    assert len(t_story.comments) == 1
    assert t_story.comments[0].body == "Added to domain model."
    assert t_story.fix_versions == ["2025.Q1"]
    assert t_story.resolution == "Done"
    assert t_story.extra["timetracking"] == {"originalEstimate": "2d"}

    t_bug = jira_issue_to_ticket(raw_bug, source="main", base_url=base_url)
    assert t_bug.type == "bug"
    assert t_bug.status == "todo"
    assert t_bug.parent_key == "FP-100"
    assert "`holiday_factor = 0`" in t_bug.description


def test_jira_connector_http_cloud_and_server():
    conn = JiraConnector(
        source_name="main",
        options={
            "url": "https://jira.example.com",
            "project_key": "FP",
            "request_delay": 0,
        },
        auth={"email": "bot@example.com", "token": "tok"},
    )

    search_resp = MagicMock(
        status_code=200,
        json=lambda: {"issues": [{"key": "FP-1"}], "nextPageToken": None},
    )
    issue_resp = MagicMock(
        status_code=200,
        json=lambda: {
            "key": "FP-1",
            "fields": {
                "summary": "Cloud issue",
                "issuetype": {"name": "Task"},
                "status": {"name": "Done"},
                "comment": {"total": 2, "comments": [{"author": {"displayName": "A"}, "body": "c1"}]},
                "updated": "2025-02-01T10:00:00.000+0000",
            },
        },
    )
    more_comments_resp = MagicMock(
        status_code=200,
        json=lambda: {"comments": [{"author": {"displayName": "B"}, "body": "c2"}]},
    )
    comps_resp = MagicMock(
        status_code=200,
        json=lambda: [{"id": "10", "name": "Planner", "description": "Core", "lead": {"displayName": "Lead"}}],
    )

    conn.session.request = MagicMock(side_effect=[search_resp, issue_resp, more_comments_resp, comps_resp])

    tickets = list(conn.iter_tickets(since=datetime(2025, 1, 1, tzinfo=timezone.utc)))
    assert len(tickets) == 1
    assert tickets[0].key == "FP-1"
    assert [c.body for c in tickets[0].comments] == ["c1", "c2"]

    comps = conn.list_components()
    assert len(comps) == 1
    assert comps[0].name == "Planner"

    # Server PAT Bearer auth
    server_conn = JiraConnector(
        source_name="dc",
        options={"url": "https://jira-dc.internal", "project_key": "DC", "deployment": "server"},
        auth={"token": "pat_token"},
    )
    headers = server_conn._headers()
    assert headers["Authorization"] == "Bearer pat_token"

    with pytest.raises(ConnectorError):
        bad = JiraConnector("bad", options={"url": "https://x", "project_key": "P"}, auth={})
        bad._headers()
