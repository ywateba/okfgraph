"""
Pluggable remote document connectors for OKFGraph.
"""

from okfgraph.ingestion.documents.base import (
    DocumentConnector,
    DocumentConnectorError,
    RemoteDocument,
)
from okfgraph.ingestion.documents.registry import (
    get_document_connector,
    list_document_connectors,
    register_document_connector,
)

__all__ = [
    "DocumentConnector",
    "DocumentConnectorError",
    "RemoteDocument",
    "get_document_connector",
    "list_document_connectors",
    "register_document_connector",
]
