import json
import os
import pytest
from okfgraph.tickets.model import Component, Ticket
from okfgraph.tickets.store import TicketStore, safe_key


def test_safe_key():
    assert safe_key("#42") == "_42"
    assert safe_key("FP-101") == "FP-101"
    assert safe_key("AB#1001/sub") == "AB_1001_sub"


def test_store_save_load_state_and_components(tmp_path):
    store = TicketStore(str(tmp_path / "tickets"))
    t1 = Ticket(
        source="github",
        system="github",
        key="#42",
        title="Add batching",
        description="Support batching in export.",
        type="story",
        status="done",
    )
    t2 = Ticket(
        source="github",
        system="github",
        key="#43",
        title="Fix null pointer",
        type="bug",
        status="in_progress",
    )

    saved_path = store.save(t1)
    assert os.path.exists(saved_path)
    assert saved_path.endswith("_42.json")

    store.save_many([t2])
    loaded = store.load_all()
    assert set(loaded.keys()) == {"#42", "#43"}
    assert loaded["#42"] == t1
    assert store.get("#42") == t1
    assert store.get("github:#43") == t2

    # Components
    comps = [Component(source="github", id="1", name="Core", description="Core engine", lead="dev")]
    store.save_components("github", comps)
    assert store.load_components("github") == comps

    # Sync cursor state
    state = {"last_updated": "2025-05-01T12:00:00+00:00", "last_sync": "2025-05-01T12:05:00+00:00"}
    store.set_state("github", state)
    assert store.get_state("github") == state


def test_store_key_collision_Across_sources(tmp_path, caplog):
    store = TicketStore(str(tmp_path / "tickets"))
    t_a = Ticket(source="src_a", system="jira", key="T-1", title="From A")
    t_b = Ticket(source="src_b", system="jira", key="T-1", title="From B")
    store.save_many([t_a, t_b])

    all_t = store.load_all()
    assert "src_a:T-1" in all_t
    assert "src_b:T-1" in all_t
    assert "T-1" not in all_t


def test_legacy_jira_dir_fallback(tmp_path):
    legacy_dir = tmp_path / "jira_tasks"
    legacy_dir.mkdir()
    raw_issue = {
        "key": "FP-10",
        "fields": {
            "summary": "Hot cutting yield rule",
            "description": {
                "type": "doc",
                "version": 1,
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "Cut within 2h of slaughter."}],
                    }
                ],
            },
            "issuetype": {"name": "Story"},
            "status": {"name": "Released"},
            "priority": {"name": "High"},
            "components": [{"name": "Hot cutting"}],
            "parent": {"key": "FP-1"},
            "comment": {
                "comments": [
                    {
                        "author": {"displayName": "Luca"},
                        "created": "2024-11-02T09:15:00.000+0100",
                        "body": "Confirmed by plant manager.",
                    }
                ]
            },
            "created": "2024-11-01T08:00:00.000+0100",
            "updated": "2024-11-02T10:00:00.000+0100",
        },
    }
    (legacy_dir / "FP-10.json").write_text(json.dumps(raw_issue), encoding="utf-8")

    from okfgraph.core.config import load_config

    base_url = load_config("project.yaml").base_url
    store = TicketStore.from_legacy_jira_dir(
        str(legacy_dir),
        source="main",
        base_url=base_url,
    )
    loaded = store.load_all()
    assert "FP-10" in loaded
    t = loaded["FP-10"]
    assert t.title == "Hot cutting yield rule"
    assert t.description == "Cut within 2h of slaughter."
    assert t.type == "story"
    assert t.status == "done"
    assert t.parent_key == "FP-1"
    assert t.components == ["Hot cutting"]
    assert t.url == f"{base_url}/browse/FP-10"
    assert len(t.comments) == 1
    assert t.comments[0].author == "Luca"
