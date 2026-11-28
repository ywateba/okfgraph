"""
Filesystem-backed canonical TicketStore with atomic writes, sync cursor state,
and transparent fallback to legacy raw Jira directories.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Iterable

from okfgraph.tickets.connectors.jira import is_raw_jira_issue, jira_issue_to_ticket
from okfgraph.tickets.model import Component, Ticket

logger = logging.getLogger(__name__)


def safe_key(key: str) -> str:
    """Sanitize a ticket key into a filesystem-safe filename stem."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", str(key).strip())
    return cleaned or "unknown"


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


class TicketStore:
    """
    Canonical ticket store on disk.

    Directory layout:
      <root>/<source_name>/tickets/<safe_key>.json
      <root>/<source_name>/components.json
      <root>/<source_name>/.state.json
    """

    def __init__(
        self,
        root_dir: str | None,
        *,
        legacy_jira_dir: str | None = None,
        legacy_source: str = "main",
        legacy_base_url: str | None = None,
        legacy_components_dir: str | None = None,
    ) -> None:
        self.root_dir = os.path.abspath(root_dir) if root_dir else None
        self._legacy_jira_dir = os.path.abspath(legacy_jira_dir) if legacy_jira_dir else None
        self._legacy_source = legacy_source
        self._legacy_base_url = legacy_base_url
        self._legacy_components_dir = (
            os.path.abspath(legacy_components_dir) if legacy_components_dir else None
        )

    @classmethod
    def from_legacy_jira_dir(
        cls,
        tasks_dir: str | None,
        source: str = "main",
        base_url: str | None = None,
        components_dir: str | None = None,
    ) -> "TicketStore":
        """Create a read-compatible TicketStore backed by a legacy raw Jira tasks directory."""
        return cls(
            root_dir=None,
            legacy_jira_dir=tasks_dir,
            legacy_source=source,
            legacy_base_url=base_url,
            legacy_components_dir=components_dir,
        )

    # ── Paths ──────────────────────────────────────────────────────────────────

    def _source_dir(self, source: str) -> str:
        if not self.root_dir:
            raise ValueError("TicketStore has no root_dir configured for writing.")
        return os.path.join(self.root_dir, safe_key(source))

    def _tickets_dir(self, source: str) -> str:
        return os.path.join(self._source_dir(source), "tickets")

    def _components_path(self, source: str) -> str:
        return os.path.join(self._source_dir(source), "components.json")

    def _state_path(self, source: str) -> str:
        return os.path.join(self._source_dir(source), ".state.json")

    # ── Write API ──────────────────────────────────────────────────────────────

    def save(self, ticket: Ticket) -> str:
        """Atomically persist a single canonical Ticket to disk."""
        tdir = self._tickets_dir(ticket.source)
        out_path = os.path.join(tdir, f"{safe_key(ticket.key)}.json")
        _atomic_write_json(out_path, ticket.to_dict())
        return out_path

    def save_many(self, tickets: Iterable[Ticket]) -> int:
        count = 0
        for t in tickets:
            self.save(t)
            count += 1
        return count

    def save_components(self, source: str, components: Iterable[Component]) -> str:
        path = self._components_path(source)
        payload = [c.to_dict() for c in components]
        _atomic_write_json(path, payload)
        return path

    def get_state(self, source: str) -> dict[str, Any]:
        if not self.root_dir:
            return {}
        path = self._state_path(source)
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def set_state(self, source: str, state: dict[str, Any]) -> str:
        path = self._state_path(source)
        _atomic_write_json(path, state)
        return path

    # ── Read API ───────────────────────────────────────────────────────────────

    def _iter_canonical_sources(self, source: str | None = None) -> list[str]:
        if not self.root_dir or not os.path.exists(self.root_dir):
            return []
        if source:
            cand = os.path.join(self.root_dir, safe_key(source))
            return [cand] if os.path.isdir(cand) else []
        out: list[str] = []
        for entry in sorted(os.listdir(self.root_dir)):
            full = os.path.join(self.root_dir, entry)
            if os.path.isdir(full) and not entry.startswith("."):
                out.append(full)
        return out

    def _has_canonical_tickets(self) -> bool:
        for sdir in self._iter_canonical_sources():
            tdir = os.path.join(sdir, "tickets")
            if os.path.isdir(tdir):
                for fname in os.listdir(tdir):
                    if fname.endswith(".json"):
                        return True
        return False

    def load_all(self, source: str | None = None) -> dict[str, Ticket]:
        """
        Load all tickets (optionally restricted to `source`).
        Returns a dict keyed by `ticket.key`. If two sources share the same key,
        the colliding entries are re-keyed by `ticket.uid` (`<source>:<key>`) and
        a warning is logged.
        """
        tickets_list: list[Ticket] = []

        if self._has_canonical_tickets():
            for sdir in self._iter_canonical_sources(source):
                tdir = os.path.join(sdir, "tickets")
                if not os.path.isdir(tdir):
                    continue
                for fname in sorted(os.listdir(tdir)):
                    if not fname.endswith(".json"):
                        continue
                    fpath = os.path.join(tdir, fname)
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            raw = json.load(f)
                        if isinstance(raw, dict):
                            tickets_list.append(Ticket.from_dict(raw))
                    except Exception as exc:
                        logger.warning("Failed to load ticket JSON %s: %s", fpath, exc)
        elif self._legacy_jira_dir and os.path.isdir(self._legacy_jira_dir):
            if source is None or source == self._legacy_source:
                for fname in sorted(os.listdir(self._legacy_jira_dir)):
                    if not fname.endswith(".json"):
                        continue
                    fpath = os.path.join(self._legacy_jira_dir, fname)
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            raw = json.load(f)
                        if is_raw_jira_issue(raw):
                            if "key" not in raw:
                                raw["key"] = os.path.splitext(fname)[0]
                            t = jira_issue_to_ticket(
                                raw,
                                source=self._legacy_source,
                                base_url=self._legacy_base_url,
                            )
                            tickets_list.append(t)
                    except Exception as exc:
                        logger.warning("Failed to parse legacy Jira task %s: %s", fpath, exc)

        result: dict[str, Ticket] = {}
        collided_keys: set[str] = set()

        for t in tickets_list:
            if t.key in collided_keys:
                result[t.uid] = t
            elif t.key in result:
                prev = result.pop(t.key)
                collided_keys.add(t.key)
                logger.warning(
                    "Ticket key collision on '%s' between sources '%s' and '%s'; re-keying by uid.",
                    t.key,
                    prev.source,
                    t.source,
                )
                result[prev.uid] = prev
                result[t.uid] = t
            else:
                result[t.key] = t

        return result

    def get(self, key: str, source: str | None = None) -> Ticket | None:
        """Fetch a single ticket by key (or `<source>:<key>` uid)."""
        if ":" in key and source is None:
            maybe_source, maybe_key = key.split(":", 1)
            direct = self._get_from_source(maybe_source, maybe_key)
            if direct is not None:
                return direct

        if source and self.root_dir:
            direct = self._get_from_source(source, key)
            if direct is not None:
                return direct

        all_tickets = self.load_all(source=source)
        if key in all_tickets:
            return all_tickets[key]
        for t in all_tickets.values():
            if t.key.lower() == key.lower() or t.uid.lower() == key.lower():
                return t
        return None

    def _get_from_source(self, source: str, key: str) -> Ticket | None:
        if not self.root_dir:
            return None
        fpath = os.path.join(self._tickets_dir(source), f"{safe_key(key)}.json")
        if os.path.exists(fpath):
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    return Ticket.from_dict(json.load(f))
            except Exception:
                return None
        return None

    def load_components(self, source: str | None = None) -> list[Component]:
        out: list[Component] = []
        if self.root_dir and os.path.exists(self.root_dir):
            for sdir in self._iter_canonical_sources(source):
                cpath = os.path.join(sdir, "components.json")
                if not os.path.exists(cpath):
                    continue
                try:
                    with open(cpath, "r", encoding="utf-8") as f:
                        raw_list = json.load(f)
                    if isinstance(raw_list, list):
                        for item in raw_list:
                            if isinstance(item, dict):
                                out.append(Component.from_dict(item))
                except Exception as exc:
                    logger.warning("Failed to load components %s: %s", cpath, exc)
        if not out and self._legacy_components_dir and os.path.isdir(self._legacy_components_dir):
            cpath = os.path.join(self._legacy_components_dir, "components.json")
            if os.path.exists(cpath):
                for enc in ("utf-8", "utf-8-sig", "utf-16", "latin1"):
                    try:
                        with open(cpath, "r", encoding=enc) as f:
                            raw_list = json.load(f)
                        if isinstance(raw_list, list):
                            for item in raw_list:
                                if isinstance(item, dict):
                                    lead_obj = item.get("lead") or item.get("realAssignee") or item.get("assignee")
                                    lead = lead_obj.get("displayName") if isinstance(lead_obj, dict) else None
                                    out.append(
                                        Component(
                                            source=self._legacy_source,
                                            id=str(item.get("id") or item.get("name") or ""),
                                            name=str(item.get("name") or ""),
                                            description=str(item.get("description") or ""),
                                            lead=lead,
                                        )
                                    )
                        break
                    except Exception:
                        continue
        return out


def open_store(cfg: Any) -> TicketStore:
    """
    Open a TicketStore from a ProjectConfig instance, falling back to legacy
    `cfg.jira_tasks_dir` if the canonical `tickets_dir` has no saved tickets yet.
    """
    tickets_dir = getattr(cfg, "tickets_dir", None)
    if not tickets_dir and hasattr(cfg, "project_folder"):
        tickets_dir = os.path.join(cfg.project_folder, "inputs", "tickets")
    legacy_dir = getattr(cfg, "jira_tasks_dir", None)
    legacy_url = getattr(cfg, "jira_url", None)
    legacy_comps = getattr(cfg, "jira_components_dir", None)

    return TicketStore(
        root_dir=tickets_dir,
        legacy_jira_dir=legacy_dir,
        legacy_source="main",
        legacy_base_url=legacy_url,
        legacy_components_dir=legacy_comps,
    )
