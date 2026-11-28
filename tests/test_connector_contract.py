import os
from unittest.mock import MagicMock

from okfgraph.tickets.connectors.file import FileConnector
from okfgraph.tickets.connectors.jira import JiraConnector
from tests.connector_contract import assert_connector_contract


def test_file_connector_satisfies_contract():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    csv_path = os.path.join(repo_root, "examples", "tickets", "sample.csv")

    def make_conn():
        return FileConnector(
            source_name="csv_contract",
            options={"path": csv_path, "comment_separator": "||"},
        )

    assert_connector_contract(make_conn, expected_min_count=3)


def test_jira_connector_satisfies_contract():
    def make_conn():
        conn = JiraConnector(
            source_name="jira_contract",
            options={"url": "https://jira.example.com", "project_key": "FP", "request_delay": 0},
            auth={"email": "a@b.com", "token": "tok"},
        )

        def fake_request(method, url, **kwargs):
            if "search" in url:
                jql = (kwargs.get("json") or {}).get("jql", "")
                if "updated >=" in jql:
                    return MagicMock(status_code=200, json=lambda: {"issues": [{"key": "FP-2"}]})
                return MagicMock(
                    status_code=200,
                    json=lambda: {"issues": [{"key": "FP-1"}, {"key": "FP-2"}]},
                )
            if url.endswith("/FP-1"):
                return MagicMock(
                    status_code=200,
                    json=lambda: {
                        "key": "FP-1",
                        "fields": {
                            "summary": "Older issue",
                            "issuetype": {"name": "Task"},
                            "status": {"name": "Done"},
                            "updated": "2025-01-01T10:00:00.000+0000",
                        },
                    },
                )
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "key": "FP-2",
                    "fields": {
                        "summary": "Newer issue",
                        "issuetype": {"name": "Story"},
                        "status": {"name": "In Progress"},
                        "updated": "2025-02-01T10:00:00.000+0000",
                    },
                },
            )

        conn.session.request = MagicMock(side_effect=fake_request)
        return conn

    assert_connector_contract(make_conn, expected_min_count=2)
