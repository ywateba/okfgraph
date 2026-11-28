"""
Reusable contract verification helper for OKFGraph TicketConnector implementations.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from okfgraph.tickets.base import TicketConnector
from okfgraph.tickets.model import (
    ALLOWED_TICKET_STATUSES,
    ALLOWED_TICKET_TYPES,
    Ticket,
)


def assert_connector_contract(
    connector_or_factory: TicketConnector | Callable[[], TicketConnector],
    *,
    expected_min_count: int = 1,
    since_cutoff: datetime | None = None,
) -> list[Ticket]:
    """
    Validate that a TicketConnector implementation satisfies the OKFGraph connector contract:
    1. Yields `Ticket` instances (at least `expected_min_count`).
    2. Keys are non-empty and unique within a single `iter_tickets()` stream.
    3. `source` and `system` are non-empty strings.
    4. `created` / `updated` (and comment `created`) datetimes, when set, are timezone-aware.
    5. `status` and `type` belong to the canonical allowed literals.
    6. `title` and `description` are `str`.
    7. Every yielded ticket round-trips through `Ticket.from_dict(t.to_dict())`.
    8. When `since_cutoff` is given (or when yielded tickets span multiple `updated` timestamps),
       `iter_tickets(since=...)` returns only tickets with `updated >= since` (or `updated is None`).
    """
    conn = connector_or_factory() if callable(connector_or_factory) else connector_or_factory
    tickets = list(conn.iter_tickets(since=None))
    assert len(tickets) >= expected_min_count, (
        f"Expected at least {expected_min_count} tickets from {conn.__class__.__name__}, got {len(tickets)}"
    )

    seen_keys: set[str] = set()
    updated_dates: list[datetime] = []

    for t in tickets:
        assert isinstance(t, Ticket), f"Expected Ticket instance, got {type(t)}"
        assert isinstance(t.key, str) and t.key.strip(), "Ticket.key must be a non-empty string"
        assert t.key not in seen_keys, f"Duplicate ticket key yielded: {t.key}"
        seen_keys.add(t.key)

        assert isinstance(t.source, str) and t.source.strip(), "Ticket.source must be non-empty"
        assert isinstance(t.system, str) and t.system.strip(), "Ticket.system must be non-empty"
        assert isinstance(t.title, str), "Ticket.title must be a str"
        assert isinstance(t.description, str), "Ticket.description must be a str"
        assert t.type in ALLOWED_TICKET_TYPES, f"Invalid Ticket.type: {t.type}"
        assert t.status in ALLOWED_TICKET_STATUSES, f"Invalid Ticket.status: {t.status}"

        if t.created is not None:
            assert t.created.tzinfo is not None, f"Ticket {t.key} created datetime must be tz-aware"
        if t.updated is not None:
            assert t.updated.tzinfo is not None, f"Ticket {t.key} updated datetime must be tz-aware"
            updated_dates.append(t.updated)

        for c in t.comments:
            assert isinstance(c.body, str), "Comment.body must be a str"
            if c.created is not None:
                assert c.created.tzinfo is not None, "Comment.created must be tz-aware"

        assert Ticket.from_dict(t.to_dict()) == t, f"Round-trip failed for ticket {t.key}"

    # Verify `since` filtering if applicable
    cutoff = since_cutoff
    if cutoff is None and len(set(updated_dates)) >= 2:
        cutoff = max(updated_dates)

    if cutoff is not None:
        conn_since = connector_or_factory() if callable(connector_or_factory) else connector_or_factory
        filtered = list(conn_since.iter_tickets(since=cutoff))
        for ft in filtered:
            if ft.updated is not None:
                assert ft.updated >= cutoff, (
                    f"Connector {conn_since.__class__.__name__} yielded ticket {ft.key} "
                    f"with updated={ft.updated} older than since={cutoff}"
                )

    return tickets
