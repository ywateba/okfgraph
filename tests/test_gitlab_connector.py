from unittest.mock import MagicMock
from okfgraph.tickets.connectors.gitlab import GitLabConnector
from tests.connector_contract import assert_connector_contract


def test_gitlab_connector_contract_and_scoped_labels():
    def make_conn():
        conn = GitLabConnector(
            source_name="gl",
            options={"url": "https://gitlab.example.com", "project": "supply/planner"},
            auth={"token": "glpat-123"},
        )

        issues = [
            {
                "iid": 5,
                "title": "Fix line capacity rounding",
                "description": "Details in issue.",
                "state": "opened",
                "labels": ["type::bug", "component::Hot Cutting", "workflow::In Progress"],
                "assignee": {"name": "Marco"},
                "author": {"name": "Elena"},
                "epic": {"iid": 2},
                "milestone": {"title": "Sprint 4"},
                "user_notes_count": 2,
                "web_url": "https://gitlab.example.com/supply/planner/-/issues/5",
                "created_at": "2025-03-01T08:00:00Z",
                "updated_at": "2025-03-02T10:00:00Z",
            },
            {
                "iid": 6,
                "title": "Export report to DOCX",
                "description": "Support tables.",
                "state": "closed",
                "labels": ["type::story"],
                "user_notes_count": 0,
                "created_at": "2025-03-03T08:00:00Z",
                "updated_at": "2025-03-04T10:00:00Z",
            },
        ]

        notes = [
            {
                "system": True,
                "body": "assigned to @marco",
                "created_at": "2025-03-01T08:05:00Z",
            },
            {
                "system": False,
                "author": {"name": "Marco"},
                "body": "Fixed in branch fix/rounding.",
                "created_at": "2025-03-02T09:30:00Z",
            },
        ]

        def fake_request(method, url, **kwargs):
            if url.endswith("/notes"):
                return MagicMock(status_code=200, headers={"x-next-page": ""}, json=lambda: notes)
            return MagicMock(status_code=200, headers={"x-next-page": ""}, json=lambda: issues)

        conn.session.request = MagicMock(side_effect=fake_request)
        return conn

    tickets = assert_connector_contract(make_conn, expected_min_count=2)
    t5 = tickets[0]
    assert t5.key == "#5"
    assert t5.type == "bug"
    assert t5.status == "in_progress"
    assert t5.components == ["Hot Cutting"]
    assert t5.parent_key == "&2"
    assert len(t5.comments) == 1
    assert t5.comments[0].body == "Fixed in branch fix/rounding."
