"""
Ticket ingestion, normalization, and storage subsystem for OKFGraph.
"""

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping, get_path, normalize_status, normalize_type
from okfgraph.tickets.model import (
    ALLOWED_TICKET_STATUSES,
    ALLOWED_TICKET_TYPES,
    SCHEMA_VERSION,
    Comment,
    Component,
    Ticket,
    TicketLink,
    TicketStatus,
    TicketType,
    format_datetime,
    parse_datetime,
)
from okfgraph.tickets.registry import (
    get_connector,
    list_connectors,
    register_connector,
    unregister_connector,
)
from okfgraph.tickets.store import TicketStore, open_store, safe_key

__all__ = [
    "ALLOWED_TICKET_STATUSES",
    "ALLOWED_TICKET_TYPES",
    "SCHEMA_VERSION",
    "Comment",
    "Component",
    "ConnectorError",
    "FieldMapping",
    "HttpMixin",
    "Ticket",
    "TicketConnector",
    "TicketLink",
    "TicketStatus",
    "TicketStore",
    "TicketType",
    "format_datetime",
    "get_connector",
    "get_path",
    "list_connectors",
    "normalize_status",
    "normalize_type",
    "open_store",
    "parse_datetime",
    "register_connector",
    "safe_key",
    "unregister_connector",
]
