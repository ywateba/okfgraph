from datetime import datetime, timezone, timedelta
from okfgraph.core.config import load_config
from okfgraph.tickets.model import (
    Comment,
    Component,
    Ticket,
    TicketLink,
    parse_datetime,
)


def test_ticket_round_trip():
    base_url = load_config("project.yaml").base_url
    tz_plus_1 = timezone(timedelta(hours=1))
    created = datetime(2025, 3, 15, 10, 30, 0, tzinfo=tz_plus_1)
    updated = datetime(2025, 3, 16, 14, 45, 0, tzinfo=timezone.utc)

    t = Ticket(
        source="main",
        system="jira",
        key="FP-123",
        title="Calculate safety stock fair share",
        description="Ensure fair share distribution across stocking points.",
        type="story",
        raw_type="User Story",
        status="done",
        raw_status="Released",
        priority="High",
        assignee="Alice Rossi",
        reporter="Marco Bianchi",
        labels=["fair-share", "inventory"],
        components=["Cutting Plan", "Fair Share"],
        parent_key="FP-100",
        links=[TicketLink(type="Blocks", target_key="FP-124")],
        comments=[
            Comment(
                author="Alice Rossi",
                created="2025-03-15T12:00:00+0100",
                body="Implemented in `GetSafetyStockFairShare`.",
            )
        ],
        url=f"{base_url}/browse/FP-123",
        created=created,
        updated=updated,
        resolution="Done",
        fix_versions=["v1.2"],
        extra={"story_points": 5},
    )

    assert t.uid == "main:FP-123"
    assert t.links[0].type == "blocks"
    assert t.comments[0].created is not None
    assert t.comments[0].created.tzinfo is not None

    serialized = t.to_dict()
    assert serialized["schema_version"] == 1
    restored = Ticket.from_dict(serialized)
    assert restored == t


def test_unknown_fields_captured_in_extra():
    raw = {
        "source": "legacy",
        "system": "file",
        "key": "RED-42",
        "title": "Import Redmine issue",
        "type": "bug",
        "status": "in_progress",
        "custom_tracker_id": 99,
        "estimated_hours": 12.5,
    }
    t = Ticket.from_dict(raw)
    assert t.extra["custom_tracker_id"] == 99
    assert t.extra["estimated_hours"] == 12.5
    assert t.created is None
    assert t.updated is None


def test_naive_datetime_becomes_timezone_aware():
    dt = parse_datetime("2025-01-10 08:15:00")
    assert dt is not None
    assert dt.tzinfo == timezone.utc


def test_component_and_prompt_dict():
    comp = Component(source="main", id="10", name="Slaughter House", description="Primary", lead="Lead")
    assert Component.from_dict(comp.to_dict()) == comp

    t = Ticket(
        source="main",
        system="github",
        key="#42",
        title="Fix batching",
        description="Details here",
        comments=[Comment(author="dev", created=None, body=f"c{i}") for i in range(5)],
    )
    prompt_d = t.to_prompt_dict(max_comments=2)
    assert prompt_d["key"] == "#42"
    assert prompt_d["summary"] == "Fix batching"
    assert prompt_d["comments"] == ["c0", "c1"]
