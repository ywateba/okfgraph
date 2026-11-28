from datetime import datetime, timezone
import json
import os

from okfgraph.tickets.connectors.file import FileConnector


def test_file_connector_csv_with_examples():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    csv_path = os.path.join(repo_root, "examples", "tickets", "sample.csv")

    conn = FileConnector(
        source_name="csv_src",
        options={"path": csv_path, "comment_separator": "||"},
        mapping={
            "status": {"in_progress": ["In Dev"]},
            "fields": {
                "key": "Issue ID",
                "title": "Subject",
                "type": "Tracker",
                "parent_key": "Parent task",
            },
        },
    )
    tickets = list(conn.iter_tickets())
    assert len(tickets) == 3
    t101 = next(t for t in tickets if t.key == "TCK-101")
    assert t101.title == "Safety Stock Fair Share"
    assert t101.type == "story"
    assert t101.status == "done"
    assert t101.parent_key == "TCK-100"
    assert t101.components == ["Fair Share"]
    assert len(t101.comments) == 2

    # Incremental filtering via `since`
    recent = list(conn.iter_tickets(since=datetime(2025, 2, 11, 0, 0, tzinfo=timezone.utc)))
    assert [t.key for t in recent] == ["TCK-102"]


def test_file_connector_jsonl_and_markdown_examples():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    jsonl_path = os.path.join(repo_root, "examples", "tickets", "sample.jsonl")
    md_path = os.path.join(repo_root, "examples", "tickets", "sample_md", "TCK-1.md")

    c_jsonl = FileConnector(source_name="jsonl_src", options={"path": jsonl_path})
    j_tickets = list(c_jsonl.iter_tickets())
    assert len(j_tickets) == 2
    assert j_tickets[1].key == "JS-2"
    assert j_tickets[1].parent_key == "JS-1"
    assert j_tickets[1].comments[0].author == "Alice"

    c_md = FileConnector(source_name="md_src", options={"path": md_path})
    m_tickets = list(c_md.iter_tickets())
    assert len(m_tickets) == 1
    assert m_tickets[0].key == "TCK-1"
    assert m_tickets[0].type == "story"
    assert m_tickets[0].status == "done"
    assert "daily line capacity" in m_tickets[0].description


def test_file_connector_json_and_missing_optional_columns(tmp_path):
    json_file = tmp_path / "minimal.json"
    json_file.write_text(
        json.dumps(
            {
                "issues": [
                    {"id": "MIN-1", "summary": "Only id and summary"},
                    {"id": "MIN-2", "summary": "With links", "links": "blocks:MIN-1, relates_to:MIN-3"},
                ]
            }
        ),
        encoding="utf-8",
    )
    conn = FileConnector(source_name="min", options={"path": str(json_file)})
    items = list(conn.iter_tickets())
    assert len(items) == 2
    assert items[0].key == "MIN-1"
    assert items[0].title == "Only id and summary"
    assert items[0].description == ""
    assert items[0].type == "other"
    assert items[0].status == "other"
    assert len(items[1].links) == 2
    assert items[1].links[0].type == "blocks"
    assert items[1].links[0].target_key == "MIN-1"
