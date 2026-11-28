"""Built-in plug-and-play remote document connectors."""

from okfgraph.ingestion.documents.connectors.confluence import ConfluenceConnector
from okfgraph.ingestion.documents.connectors.google_drive import GoogleDriveConnector
from okfgraph.ingestion.documents.connectors.http import HttpDocumentConnector
from okfgraph.ingestion.documents.connectors.onedrive import OneDriveConnector

__all__ = [
    "GoogleDriveConnector",
    "OneDriveConnector",
    "ConfluenceConnector",
    "HttpDocumentConnector",
]
