"""
Incremental remote document synchronization runner for OKFGraph.

Downloads new/updated documents from configured DocumentConnector sources into
`<business_docs_dir>/_remote/<source_name>/` alongside `<stem>.remote_meta.json` sidecars
so the downstream extractor, structurer, and knowledge graph preserve remote timestamps and URLs.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from typing import Any

from okfgraph.core.config import DocumentSourceConfig, ProjectConfig
from okfgraph.core.security import redact_url
from okfgraph.ingestion.documents.registry import get_document_connector
from okfgraph.tickets.model import format_datetime, parse_datetime


def _state_path(cache_root: str) -> str:
    return os.path.join(cache_root, ".sync_state.json")


def _load_sync_state(cache_root: str) -> dict[str, Any]:
    path = _state_path(cache_root)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_sync_state(cache_root: str, state: dict[str, Any]) -> None:
    os.makedirs(cache_root, exist_ok=True)
    with open(_state_path(cache_root), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def sync_document_source(
    src_cfg: DocumentSourceConfig,
    cache_root: str,
    *,
    full: bool = False,
) -> dict[str, Any]:
    """
    Sync a single DocumentSourceConfig into `<cache_root>/<src_cfg.name>/`.
    Returns a summary dict with `downloaded`, `skipped`, `errors`, and `output_dir`.
    """
    connector = get_document_connector(src_cfg)
    all_state = _load_sync_state(cache_root)
    src_state = {} if full else dict(all_state.get(src_cfg.name) or {})
    prev_files: dict[str, Any] = dict(src_state.get("files") or {})
    since_dt = None if full else parse_datetime(src_state.get("last_modified"))

    source_dir = os.path.join(cache_root, src_cfg.name)
    os.makedirs(source_dir, exist_ok=True)

    print(
        f"[*] Syncing document source '{src_cfg.name}' (type: {src_cfg.type})"
        + (f" since {since_dt.isoformat()}" if since_dt else " (full sync)")
    )

    downloaded: list[str] = []
    skipped: list[str] = []
    errors: list[dict[str, str]] = []
    max_modified: datetime | None = since_dt

    for doc in connector.iter_documents(since=since_dt):
        dest_path = os.path.join(source_dir, doc.name)
        prev = prev_files.get(doc.id) or {}

        # Skip unchanged files on incremental sync
        if not full and os.path.exists(dest_path):
            same_etag = bool(doc.etag and prev.get("etag") == doc.etag)
            same_mod = bool(doc.modified_at and prev.get("modified_at") == doc.modified_at)
            if same_etag or same_mod:
                skipped.append(doc.name)
                continue

        try:
            written_path = connector.download(doc, dest_path)
        except Exception as exc:
            print(f"  [!] Failed downloading {doc.name}: {exc}", file=sys.stderr)
            errors.append({"id": doc.id, "name": doc.name, "error": str(exc)})
            continue

        # Write remote metadata sidecar right next to the cached file
        stem = os.path.splitext(os.path.basename(written_path))[0]
        remote_meta_path = os.path.join(os.path.dirname(written_path), f"{stem}.remote_meta.json")
        remote_meta = {
            "source_file": os.path.basename(written_path),
            "remote_source": src_cfg.name,
            "remote_system": doc.system,
            "remote_id": doc.id,
            "web_url": redact_url(doc.web_url),
            "created_at": doc.created_at,
            "modified_at": doc.modified_at,
            "author": doc.author,
            "etag": doc.etag,
            "mime_type": doc.mime_type,
        }
        with open(remote_meta_path, "w", encoding="utf-8") as f:
            json.dump(remote_meta, f, indent=2, ensure_ascii=False)

        prev_files[doc.id] = {
            "name": os.path.basename(written_path),
            "local_path": written_path,
            "etag": doc.etag,
            "modified_at": doc.modified_at,
        }
        downloaded.append(os.path.basename(written_path))
        print(f"  [+] {os.path.basename(written_path)} ... downloaded")

        mod_dt = parse_datetime(doc.modified_at)
        if mod_dt is not None and (max_modified is None or mod_dt > max_modified):
            max_modified = mod_dt

    all_state[src_cfg.name] = {
        "last_modified": format_datetime(max_modified) or src_state.get("last_modified"),
        "last_sync": format_datetime(datetime.now(timezone.utc)),
        "files": prev_files,
    }
    _save_sync_state(cache_root, all_state)

    print(
        f"[+] Document source '{src_cfg.name}' sync complete "
        f"({len(downloaded)} downloaded, {len(skipped)} unchanged)."
    )
    return {
        "source": src_cfg.name,
        "type": src_cfg.type,
        "output_dir": source_dir,
        "downloaded": downloaded,
        "skipped": skipped,
        "errors": errors,
    }


def sync_project_documents(
    cfg: ProjectConfig,
    *,
    source_filter: str | None = None,
    full: bool = False,
) -> dict[str, Any]:
    """
    Synchronize all enabled remote document sources in `cfg` into `cfg.remote_docs_dir`.
    Returns a structured summary dict.
    """
    sources = [s for s in cfg.document_sources if s.enabled]
    if source_filter:
        sources = [s for s in sources if s.name == source_filter]
        if not sources:
            return {
                "status": "error",
                "error": f"No enabled document source named '{source_filter}' found in configuration.",
                "sources": [],
            }

    if not sources:
        print("[*] No enabled remote document sources configured.")
        return {"status": "ok", "sources": [], "total_downloaded": 0, "total_skipped": 0}

    cache_root = cfg.remote_docs_dir
    os.makedirs(cache_root, exist_ok=True)

    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for src in sources:
        try:
            res = sync_document_source(src, cache_root, full=full)
            results.append(res)
            if res["errors"]:
                failures.append({"source": src.name, "error": f"{len(res['errors'])} file download error(s)"})
        except Exception as exc:
            print(f"[!] Failed syncing document source '{src.name}' ({src.type}): {exc}", file=sys.stderr)
            failures.append({"source": src.name, "error": str(exc)})

    total_dl = sum(len(r["downloaded"]) for r in results)
    total_sk = sum(len(r["skipped"]) for r in results)
    status = "ok" if not failures else ("partial_failure" if results else "error")
    return {
        "status": status,
        "cache_root": cache_root,
        "total_downloaded": total_dl,
        "total_skipped": total_sk,
        "sources": results,
        "failures": failures,
    }
