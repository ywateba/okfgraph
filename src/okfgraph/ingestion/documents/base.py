"""
Base classes and canonical data model for pluggable document connectors.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Iterator

from okfgraph.tickets.base import ConnectorError, HttpMixin


class DocumentConnectorError(ConnectorError):
    """Raised when a document connector encounters a configuration, auth, or API error."""


def sanitize_doc_filename(name: str, default_ext: str = "") -> str:
    """Sanitize a remote document title/filename into a safe filesystem filename."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "document").strip())
    clean = re.sub(r"\s+", "_", clean).strip("._") or "document"
    if default_ext and not clean.lower().endswith(default_ext.lower()):
        clean = f"{clean}{default_ext}"
    return clean


@dataclass
class RemoteDocument:
    """Canonical descriptor for a remote document discovered by a DocumentConnector."""

    id: str
    name: str
    source: str
    system: str
    modified_at: str | None = None
    created_at: str | None = None
    etag: str | None = None
    author: str | None = None
    web_url: str | None = None
    mime_type: str | None = None
    download_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class DocumentConnector(ABC, HttpMixin):
    """
    Plug-and-play base class for remote document sources.

    To add a new provider:
    1. Subclass `DocumentConnector` and set `type_name = "my_provider"`.
    2. Implement `iter_documents(since)` and `download(doc, dest_path)`.
    3. Register via `register_document_connector`, `okfgraph.document_connectors` entry_point,
       or reference directly via `type: python` in `project.yaml`.
    """

    type_name: ClassVar[str] = "base"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
    ) -> None:
        self.source_name = source_name
        self.options: dict[str, Any] = dict(options or {})
        self.auth: dict[str, Any] = dict(auth or {})
        max_mb = float(self.options.get("max_file_size_mb", 50.0))
        self.max_file_size_bytes: int = max(1024, int(max_mb * 1024 * 1024))
        self._init_http(self.options)

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        """Return metadata about required/optional options and auth keys."""
        return {
            "type": cls.type_name,
            "required_options": [],
            "optional_options": [],
            "auth": [],
            "description": (cls.__doc__ or "").strip(),
        }

    def test_connection(self) -> None:
        """Verify credentials and connectivity; raise DocumentConnectorError on failure."""
        return None

    @abstractmethod
    def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
        """Yield RemoteDocument descriptors, optionally filtered to those modified on/after `since`."""

    @abstractmethod
    def download(self, doc: RemoteDocument, dest_path: str) -> str:
        """Download or export `doc` to `dest_path` and return the final written file path."""
