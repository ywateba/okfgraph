from okfgraph.docs.features import generate_doc_for_epic, group_by_epic, load_tasks
from okfgraph.ingestion.business.structurer import build_summary_section
from okfgraph.ingestion.business.summary import build_section
from okfgraph.tickets.model import Ticket
from okfgraph.tickets.search import find_related_tickets
from okfgraph.tickets.store import TicketStore


def test_features_grouping_and_doc_generation(tmp_path):
    store = TicketStore(str(tmp_path / "tickets"))
    epic = Ticket(
        source="main",
        system="jira",
        key="FP-1",
        title="Slaughter House Optimization",
        description="Optimize daily line capacity.",
        type="epic",
        status="in_progress",
    )
    child1 = Ticket(
        source="main",
        system="jira",
        key="FP-2",
        title="Max birds per hour constraint",
        description="Enforce 12,000 birds/hour limit.",
        type="story",
        raw_status="In Progress",
        status="in_progress",
        parent_key="FP-1",
    )
    comp_task = Ticket(
        source="main",
        system="jira",
        key="FP-3",
        title="Hot cutting buffer",
        description="Buffer between chilling and cutting.",
        type="task",
        status="done",
        components=["Hot Cutting"],
    )
    orphan = Ticket(
        source="main",
        system="jira",
        key="FP-4",
        title="Standalone cleanup",
        description="Cleanup unused tables.",
        type="task",
        status="todo",
    )

    store.save_many([epic, child1, comp_task, orphan])
    loaded = load_tasks(store)
    groups = group_by_epic(loaded)

    assert "Epic_FP-1" in groups
    assert [t.key for t in groups["Epic_FP-1"]] == ["FP-2"]
    assert "Component_Hot_Cutting" in groups
    assert "Standalone_Batch_1" in groups

    md = generate_doc_for_epic("Epic_FP-1", loaded.get("FP-1"), groups["Epic_FP-1"])
    assert "# Feature: Slaughter House Optimization" in md
    assert "Optimize daily line capacity." in md
    assert "| FP-2 | Max birds per hour constraint | In Progress |" in md


def test_find_related_tickets_and_business_summaries(tmp_path):
    store = TicketStore(str(tmp_path / "tickets"))
    store.save_many(
        [
            Ticket(
                source="main",
                system="github",
                key="GH-10",
                title="Safety stock fair share calculation",
                description="Fair share across hubs.",
                status="done",
                raw_status="Closed",
                url="https://github.com/org/repo/issues/10",
            )
        ]
    )

    hits = find_related_tickets(store, ["fair share"])
    assert len(hits) == 1
    assert hits[0]["key"] == "GH-10"

    doc_data = {
        "document_title": "Inventory Policy",
        "summary": "Rules for safety stock.",
        "business_rules": [
            {
                "category": "Supply Chain",
                "rule_description": "Maintain 2 days safety stock.",
                "context": "All hubs",
            }
        ],
        "related_jira_keywords": ["fair share"],
    }

    md_struct = build_summary_section(doc_data, hits)
    assert "### Related Tickets" in md_struct
    assert "[GH-10](https://github.com/org/repo/issues/10)" in md_struct

    md_sum = build_section(doc_data, store)
    assert "### Related Tickets" in md_sum
    assert "[GH-10](https://github.com/org/repo/issues/10)" in md_sum
