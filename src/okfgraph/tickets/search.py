"""
Shared keyword-based ticket lookup used by business document structuration and summary builders.
"""

from __future__ import annotations

from typing import Any

from okfgraph.tickets.model import Ticket
from okfgraph.tickets.store import TicketStore


def find_related_tickets(
    store: TicketStore | dict[str, Ticket] | None,
    keywords: list[str] | None,
    max_results: int = 5,
) -> list[dict[str, Any]]:
    """
    Scan canonical tickets for keyword matches in title or description and return top hits.
    """
    if store is None or not keywords:
        return []

    kws_lower = [str(k).strip().lower() for k in keywords if str(k).strip()]
    if not kws_lower:
        return []

    tickets_map = store.load_all() if isinstance(store, TicketStore) else store
    hits: list[dict[str, Any]] = []

    for key in sorted(tickets_map.keys()):
        t = tickets_map[key]
        combined = f"{t.title} {t.description}".lower()
        if any(kw in combined for kw in kws_lower):
            hits.append(
                {
                    "key": t.key,
                    "summary": t.title,
                    "title": t.title,
                    "status": t.raw_status or t.status,
                    "url": t.url or "",
                }
            )
            if len(hits) >= max_results:
                break

    return hits
