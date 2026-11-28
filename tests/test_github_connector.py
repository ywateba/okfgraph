from unittest.mock import MagicMock
from okfgraph.tickets.connectors.github import GitHubConnector
from tests.connector_contract import assert_connector_contract


def test_github_connector_contract_and_features():
    def make_conn():
        conn = GitHubConnector(
            source_name="gh",
            options={
                "owner": "acme",
                "repo": "planner",
                "qualify_keys": False,
                "labels_as_type": {"enhancement": "story"},
            },
            auth={"token": "ghp_test"},
        )

        page1_issues = [
            {
                "number": 10,
                "title": "PR should be skipped",
                "state": "open",
                "pull_request": {"url": "https://api.github.com/repos/acme/planner/pulls/10"},
                "updated_at": "2025-03-01T10:00:00Z",
            },
            {
                "number": 11,
                "title": "Add fair share calculation",
                "body": "Implement fair share logic.",
                "state": "closed",
                "labels": [{"name": "enhancement"}, {"name": "component:Fair Share"}],
                "assignee": {"login": "alice"},
                "user": {"login": "bob"},
                "milestone": {"title": "v2.0"},
                "parent_issue_url": "https://api.github.com/repos/acme/planner/issues/1",
                "comments": 1,
                "comments_url": "https://api.github.com/repos/acme/planner/issues/11/comments",
                "html_url": "https://github.com/acme/planner/issues/11",
                "created_at": "2025-03-01T09:00:00Z",
                "updated_at": "2025-03-02T12:00:00Z",
            },
        ]
        page2_issues = [
            {
                "number": 12,
                "title": "Won't fix bug",
                "body": "Out of scope.",
                "state": "closed",
                "state_reason": "not_planned",
                "labels": [{"name": "bug"}],
                "comments": 0,
                "created_at": "2025-03-04T09:00:00Z",
                "updated_at": "2025-03-05T15:00:00Z",
            }
        ]

        def fake_request(method, url, **kwargs):
            if url.endswith("/comments"):
                return MagicMock(
                    status_code=200,
                    headers={},
                    json=lambda: [
                        {
                            "user": {"login": "charlie"},
                            "created_at": "2025-03-02T11:00:00Z",
                            "body": "LGTM",
                        }
                    ],
                )
            if "page=2" in url:
                return MagicMock(status_code=200, headers={}, json=lambda: page2_issues)
            return MagicMock(
                status_code=200,
                headers={"Link": '<https://api.github.com/repos/acme/planner/issues?page=2>; rel="next"'},
                json=lambda: page1_issues,
            )

        conn.session.request = MagicMock(side_effect=fake_request)
        return conn

    tickets = assert_connector_contract(make_conn, expected_min_count=2)
    assert [t.key for t in tickets] == ["#11", "#12"]
    t11 = tickets[0]
    assert t11.type == "story"
    assert t11.status == "done"
    assert t11.parent_key == "#1"
    assert t11.components == ["Fair Share"]
    assert t11.fix_versions == ["v2.0"]
    assert len(t11.comments) == 1
    assert t11.comments[0].author == "charlie"

    t12 = tickets[1]
    assert t12.type == "bug"
    assert t12.status == "cancelled"
