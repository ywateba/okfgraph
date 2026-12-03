# Implementation Plan: Pluggable Ticket-System Connectors

> **Goal:** Remove the hard dependency on Jira. Any project must be able to plug in its own
> ticket system (Jira, GitHub, GitLab, Azure DevOps, Linear, Redmine, a CSV export, a custom API…)
> by configuration or by writing a small connector class.
>
> **Baseline commit:** `91e887a`
> **Status legend:** `[ ]` todo · `[/]` in progress · `[x]` done

---

## 0. Context for the implementer (read first)

### Current Jira coupling

| Layer | File | Coupling |
|---|---|---|
| Config | `src/okfgraph/core/config.py` (L22-47) | `jira.url`, `jira.project_key`, `inputs.user_stories.tasks_dir/components_dir` → `cfg.jira_*` attributes |
| Env | `src/okfgraph/cli.py` (`cmd_init`, L137-139) | Hardcoded `JIRA_EMAIL` / `JIRA_API_TOKEN` |
| Ingestion | `src/okfgraph/ingestion/jira/sync.py`, `components.py` | Jira REST v3, writes **raw** Jira issue JSON to `inputs/jira_tasks/<KEY>.json` |
| Consumers | `src/okfgraph/docs/features.py` (L21-77) | Reads `t["key"]`, `fields.parent`, `fields.components`, `fields.issuetype`, `fields.status`, `fields.description`, `fields.comment.comments` |
| Consumers | `src/okfgraph/ingestion/business/structurer.py` (L80-104, L149, L170-221) | `find_related_tasks()` reads `fields.summary`, `renderedFields.description`, `fields.status.name`; prompt key `related_jira_keywords` |
| Consumers | `src/okfgraph/ingestion/business/summary.py` (L7-105) | Duplicate `find_related_tasks()` with same Jira fields |
| Orchestration | `src/okfgraph/pipeline/orchestrator.py` (L39-58) | Phase 1 and Phase 3 gated on `cfg.jira_url and cfg.jira_project_key` |
| Graph | `src/okfgraph/graph/builder.py` | Tickets are **not** graph nodes at all |
| Docs | `src/okfgraph/docs/portal.py` (L257), `README.md` | Text says "extracted directly from Jira" |

### Ground rules
- **Behaviour must not regress** for the existing default project (`project.yaml` with legacy `jira:` block).
- New code imports config via `from okfgraph.core.config import load_config` (not the flat `from config import …` shim).
- Keep pipeline modules runnable via `python -m okfgraph.<module> --project <yaml>` (the orchestrator calls them as subprocesses).
- Python ≥ 3.10, standard library `dataclasses` (no pydantic dependency unless already present in `pyproject.toml`).
- Preserve existing comments/docstrings unrelated to the change.
- Add tests under `tests/` using `pytest` (add `pytest` to optional `[project.optional-dependencies] dev` in `pyproject.toml`). No network in tests — use fixtures / `requests` mocking via `unittest.mock`.
- One commit per task (conventional commit messages, e.g. `feat(tickets): add canonical Ticket model`).

### Target architecture

```
ticket system ──► Connector (plugin) ──► canonical Ticket JSON (inputs/tickets/<source>/<key>.json)
                                                    │
                       features.py / structurer.py / summary.py / builder.py / linker.py
                       (only ever read canonical tickets via TicketStore)
```

New package layout:

```
src/okfgraph/tickets/
    __init__.py          # re-exports Ticket, Comment, TicketLink, Component, TicketStore, get_connector
    model.py             # T1
    store.py             # T2
    base.py              # T4  (TicketConnector ABC + HttpMixin with retry)
    registry.py          # T5
    mapping.py           # T4  (status/type normalisation + field mapping helpers)
    markup.py            # T6  (ADF / HTML -> Markdown)
    sync.py              # T7  (python -m okfgraph.tickets.sync --project ...)
    connectors/
        __init__.py
        jira.py          # T6
        file.py          # T8
        github.py        # T12
        gitlab.py        # T13
        azure_devops.py  # T14
```

---

## Phase A — Decouple consumers from Jira (no behaviour change)

### [x] T1. Canonical ticket model — `src/okfgraph/tickets/model.py`
Create dataclasses:

```python
TicketType   = Literal["epic", "story", "task", "bug", "subtask", "other"]
TicketStatus = Literal["todo", "in_progress", "done", "cancelled", "other"]

@dataclass
class Comment:
    author: str | None
    created: datetime | None
    body: str                      # Markdown

@dataclass
class TicketLink:
    type: str                      # "blocks", "relates_to", "duplicates", "clones", ... (lower_snake)
    target_key: str

@dataclass
class Component:
    source: str
    id: str
    name: str
    description: str = ""
    lead: str | None = None

@dataclass
class Ticket:
    source: str                    # source name from config, e.g. "main"
    system: str                    # connector type, e.g. "jira", "github", "file"
    key: str                       # human key: "FP-123", "#42", "AB#1001"
    title: str
    description: str = ""          # Markdown
    type: TicketType = "other"
    raw_type: str | None = None
    status: TicketStatus = "other"
    raw_status: str | None = None
    priority: str | None = None
    assignee: str | None = None
    reporter: str | None = None
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    parent_key: str | None = None
    links: list[TicketLink] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    url: str | None = None
    created: datetime | None = None
    updated: datetime | None = None
    resolution: str | None = None
    fix_versions: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def uid(self) -> str: ...      # f"{self.source}:{self.key}" — globally unique across sources
    def to_dict(self) -> dict: ... # ISO-8601 datetimes, schema_version: 1
    @classmethod
    def from_dict(cls, d) -> "Ticket": ...
    def to_prompt_dict(self, max_comments: int = 20) -> dict: ...  # compact form for LLM prompts
```

**Acceptance:** `Ticket.from_dict(t.to_dict()) == t` round-trip test; datetimes timezone-aware; unknown keys in `from_dict` go to `extra` (forward compatible).

### [x] T2. Ticket store — `src/okfgraph/tickets/store.py`
`TicketStore(root_dir)`:
- Layout: `<root>/<source_name>/tickets/<safe_key>.json`, `<root>/<source_name>/components.json`, `<root>/<source_name>/.state.json`.
- `save(ticket)`, `save_many(iter)`, `load_all(source: str | None = None) -> dict[str, Ticket]` (keyed by `key`; if two sources share a key, key by `uid` and log a warning), `get(key)`, `save_components(source, list[Component])`, `load_components(source=None)`.
- `get_state(source) / set_state(source, dict)` — holds `{"last_updated": iso, "last_sync": iso}` cursor for incremental sync (replaces scanning files in `sync.get_latest_updated_date`).
- `safe_key`: replace chars not in `[A-Za-z0-9_.-]` with `_` (GitHub `#42` → `_42`).
- Writes are atomic (write `*.tmp`, then `os.replace`).
- **Legacy read path:** `TicketStore.from_legacy_jira_dir(tasks_dir, source="main")` that loads raw Jira JSON files and converts them with the Jira mapper from T6 (until T6 exists, implement the conversion function `jira_issue_to_ticket(raw, source, base_url)` in `connectors/jira.py` first — it is pure and has no network dependency).

**Acceptance:** unit tests for save/load/state/atomicity; loading `inputs/jira_tasks` sample fixture yields correct `Ticket`s.

### [x] T3. Refactor consumers to use `TicketStore`
- Add `cfg.tickets_dir` (default `inputs/tickets`) — final config shape comes in T5; for now a helper `okfgraph.tickets.store.open_store(cfg)` that returns a store reading the new dir if it exists, else falls back to `from_legacy_jira_dir(cfg.jira_tasks_dir)`.
- `docs/features.py`: replace `load_tasks`, `group_by_epic`, `extract_essential_info` to work on `Ticket` (`parent_key`, `components`, `type`, `status`, `description`, `comments`). Group label: `Epic_<parent_key>` → keep naming but rename prefix to `Parent_` only if no existing output depends on it (check `artifacts/markdown_features` consumers: `graph/knowledge_base.py`, `docs/portal.py`). If unsure, keep `Epic_`.
- `ingestion/business/structurer.py` + `summary.py`: extract the duplicated `find_related_tasks()` into **one** function `okfgraph.tickets.search.find_related_tickets(store, keywords, max_results)` and use it from both. Rename output heading "Related Jira Tasks" → "Related Tickets". In the LLM prompt rename `related_jira_keywords` → `related_ticket_keywords`, but read both keys (`data.get("related_ticket_keywords") or data.get("related_jira_keywords")`) so existing structured JSON artifacts still work.
- `docs/portal.py` L257: "extracted directly from Jira" → "extracted from the ticket system(s)".

**Acceptance:** `grep -rn '"fields"\|renderedFields\|issuetype' src/okfgraph --include=*.py` returns hits **only** inside `src/okfgraph/tickets/connectors/jira.py` and the legacy `ingestion/jira/` package. Running phases 2–3 on the existing project produces equivalent Markdown (diff the `artifacts/markdown_features` output before/after; only the heading rename may differ).

---

## Phase B — Connector framework

### [x] T4. Connector base class + mapping helpers — `tickets/base.py`, `tickets/mapping.py`

```python
class TicketConnector(ABC):
    type_name: ClassVar[str]                 # "jira", "github", "file", ...
    def __init__(self, source_name: str, options: dict, auth: dict, mapping: "FieldMapping"): ...
    @classmethod
    def config_schema(cls) -> dict: ...      # required/optional option keys, for validation + `tickets test`
    def test_connection(self) -> None: ...   # raise ConnectorError with a helpful message
    @abstractmethod
    def iter_tickets(self, since: datetime | None) -> Iterator[Ticket]: ...
    def list_components(self) -> list[Component]: return []
    def ticket_url(self, key: str) -> str | None: return None
    key_pattern: ClassVar[str | None] = None # default regex for detecting keys in text, overridable in config
```

- `HttpMixin`: shared `requests.Session`, `get/post_with_retry` (port logic from `ingestion/jira/sync.py:get_with_retry`: 429 + `Retry-After`, 5xx exponential back-off, max retries, configurable `request_delay`), and a generic `paginate()` helper.
- `ConnectorError(Exception)`.
- `mapping.py`:
  - `FieldMapping` built from the `mapping:` config block: `status: {done: [...], in_progress: [...], ...}`, `type: {epic: [...], bug: [...]}`, `fields: {canonical_name: source_path}` (dot-path, e.g. `fields.customfield_10014`), `extra: {name: source_path}`.
  - `normalize_status(raw) / normalize_type(raw)`: case-insensitive lookup in user mapping first, then sensible built-in defaults (e.g. "Done/Closed/Resolved/Released" → done; "In Progress/In Review/In Test" → in_progress; "To Do/Open/Backlog/New" → todo; "Won't Do/Rejected" → cancelled).
  - `get_path(obj, "a.b.0.c")` helper.

**Acceptance:** unit tests for normalisation defaults + overrides and `get_path`.

### [x] T5. Config + registry — `core/config.py`, `tickets/registry.py`
New YAML shape (documented in README in T11):

```yaml
tickets:
  output_dir: "inputs/tickets"
  sources:
    - name: main
      type: jira
      enabled: true
      options: { url: "https://x.atlassian.net", project_key: "FP", jql: "" }
      auth:    { email: "${JIRA_EMAIL}", token: "${JIRA_API_TOKEN}" }
      key_pattern: "[A-Z][A-Z0-9]+-\\d+"
      mapping:
        status: { done: [Closed, Released] }
        fields: { parent_key: "fields.customfield_10014" }
```

- `ProjectConfig`:
  - `self.tickets_dir`, `self.ticket_sources: list[TicketSourceConfig]` (dataclass: `name, type, enabled, options, auth, mapping, key_pattern`).
  - `${VAR}` / `${VAR:-default}` interpolation in `options` and `auth` from `self.env` then `os.environ`. Missing var → keep empty string and record a warning (don't crash at config load; the connector's `test_connection` reports it).
  - **Backward compatibility:** if `tickets:` is absent and legacy `jira:` is present, synthesize one source `{name: "main", type: "jira", options: {url, project_key}, auth: {email: "${JIRA_EMAIL}", token: "${JIRA_API_TOKEN}"}}` and set `tickets_dir` to the new default. Keep `cfg.jira_url`, `cfg.jira_project_key`, `cfg.jira_tasks_dir`, `cfg.jira_components_dir` attributes working (deprecated) so nothing else breaks.
  - `self.has_tickets` property → `any(s.enabled for s in self.ticket_sources)`.
- `registry.py`:
  - Built-ins registered by type name (`jira`, `file`, later `github`, `gitlab`, `azure_devops`).
  - Third-party discovery via `importlib.metadata.entry_points(group="okfgraph.ticket_connectors")`.
  - Local class via `type: python` + `options.class: "package.module:ClassName"` (import with `importlib`, project folder added to `sys.path`).
  - `get_connector(source_cfg) -> TicketConnector`, `list_connectors() -> dict[str, type]`.
  - Clear error listing available types when a type is unknown.

**Acceptance:** tests for interpolation, legacy synthesis, unknown type error, entry-point discovery (mock `entry_points`), `type: python` loading a class from a temp dir.

### [x] T6. Jira connector — `tickets/connectors/jira.py`, `tickets/markup.py`
- Port `ingestion/jira/sync.py` + `components.py` into `JiraConnector(TicketConnector, HttpMixin)`:
  - Auth: Cloud (`email` + `token` → Basic) **and** Server/Data Center (`token` only → `Bearer` PAT). Choose by `options.deployment: cloud|server` (default cloud).
  - `iter_tickets(since)`: JQL `project = "<key>"` (+ optional `options.jql` AND-ed) + `updated >= since`, `nextPageToken` pagination, then full issue fetch incl. paginated comments (existing logic). Use `/rest/api/3` for cloud, `/rest/api/2` for server.
  - `list_components()`.
  - `jira_issue_to_ticket(raw, source, base_url, mapping)` — pure function: maps summary, ADF/rendered description → Markdown, issuetype, status, priority, assignee/reporter `displayName`, labels, components names, `parent.key` (or `fields.customfield_10014` epic link fallback / mapping override), `issuelinks` → `TicketLink` (`outwardIssue`/`inwardIssue`, type name lower_snake), comments, fixVersions, resolution, created/updated, `url = f"{base_url}/browse/{key}"`. Put `timetracking` and unmapped custom fields listed in `mapping.extra` into `extra`.
- `markup.py`: `adf_to_markdown(adf: dict) -> str` (paragraph, heading, bulletList, orderedList, listItem, codeBlock, blockquote, text marks strong/em/code/link, hardBreak, mention, table → simple Markdown table, panel → blockquote; unknown nodes → recurse into content) and `html_to_markdown(html) -> str` (lightweight; stdlib `html.parser`, no new heavy dependency).
- Turn `ingestion/jira/sync.py` and `components.py` into thin deprecated wrappers that call `okfgraph.tickets.sync` for the legacy source (print a deprecation notice).

**Acceptance:** fixture-based tests: 3 real-shaped raw Jira issues (epic, story with parent + ADF description + comments + issuelinks, bug) → expected `Ticket`s. ADF converter tests. HTTP layer tested with mocked `requests.Session`.

### [x] T7. Generic sync command — `tickets/sync.py`
`python -m okfgraph.tickets.sync --project project.yaml [--source NAME] [--full]`:
- For each enabled source: build connector, read `.state.json` cursor (unless `--full`), stream `iter_tickets(since)` into `TicketStore`, save components, update cursor to max `updated` seen. Print progress like the existing scripts (`[idx] KEY ... saved (N comments)`).
- Failure of one source must not abort others; non-zero exit code if any source failed.
- `orchestrator.py`: Phase 1 → run `okfgraph.tickets.sync` if `cfg.has_tickets`; Phase 3 gate → `cfg.has_tickets` (or tickets dir non-empty). Update skip messages ("No ticket sources configured").

**Acceptance:** end-to-end test with a fake in-memory connector registered in the registry; existing project Phase 1 still downloads (manual check by the user — document the command in the PR/commit message).

### [x] T8. File connector (zero-code integration) — `tickets/connectors/file.py`
`type: file`, options:
- `path` (file or directory / glob), `format: csv | json | jsonl | markdown` (auto-detect by extension if omitted), `encoding` (default `utf-8-sig`), `delimiter` (csv), `list_separator` (default `,` for labels/components in CSV), `date_format` (optional, else ISO / `dateutil`-free best-effort parsing with `datetime.fromisoformat` + a few common formats).
- `mapping.fields` maps canonical fields → column names / JSON dot-paths. Sensible default column names (case-insensitive): `key|id`, `title|summary|subject`, `description|body`, `type|issue type|tracker`, `status|state`, `priority`, `assignee`, `reporter|author`, `labels|tags`, `components|component|area`, `parent|parent key|epic`, `created`, `updated`, `url`.
- `markdown` format: one `.md` per ticket with YAML front-matter for fields; body = description.
- Comments: optional `mapping.fields.comments` pointing to a JSON array, or a CSV column with comments separated by `options.comment_separator`.
- `since` filtering on `updated` when available; otherwise full reload each time.
- Ship examples: `examples/tickets/sample.csv`, `sample.jsonl`, `sample_md/TCK-1.md` + matching YAML snippets.

**Acceptance:** tests for each format + custom mapping + missing optional columns.

---

## Phase C — Make tickets first-class in the knowledge graph

### [x] T9. Ticket nodes & edges — `graph/builder.py`
- Load tickets via `TicketStore`. Emit nodes `ticket:<source>:<key>` with `type: "Ticket"`, `name: "<key> <title>"`, `description` (truncate to ~2000 chars), `ticket_type`, `status`, `url`, `source`.
- Emit `component:<source>:<name>` nodes (`type: "Component"`).
- Edges: `child_of` (ticket → parent ticket), `belongs_to` (ticket → component), link edges using `TicketLink.type` as relationship, `references_concept` (same matching rule already used for BusinessRule ↔ Concept, applied to title + description), `mentions_entity` against existing `entity:` nodes by name match (len > 4).
- Include tickets in the JSON-LD output (`@type: "Ticket"`, `url`).
- Make sure `query/graph_rag.py` and `query/mcp_server.py` handle the new node type (check any hardcoded type lists / filters; add `Ticket` where node types are enumerated). Add MCP tool `get_ticket(key)` returning the canonical ticket JSON + its graph neighbours.

### [x] T10. Ticket ↔ code linking — `graph/linker.py`
- Build a combined regex from each source's `key_pattern` (fallback to connector default; Jira default `[A-Z][A-Z0-9]+-\d+`, GitHub `#\d+` **only** when prefixed by repo-qualified context or in commit messages, to avoid false positives).
- Scan: code node descriptions / docstrings / source comments available in the knowledge graph, and (optional, `tickets.scan_git_log: true`) `git log --format=%H%x1f%s%x1f%b` of `inputs.source_code.repository_path` for each configured branch → edges `implements` (code file/class/method node → ticket) and `commit:<sha>` nodes if commits are scanned. Touched files match code nodes by repository-relative path (file names only when unique). Every linker edge carries `origin: linker`, `confidence` and `evidence`, and re-running the linker replaces its previous output.
- Only link keys that exist in the store.

**Acceptance:** tests with a small synthetic graph + fake git log output.

---

## Phase D — DX, docs, more connectors

### [x] T11. CLI, init template, docs
- `okfgraph tickets list-connectors` — built-ins + entry-point plugins with their option schema.
- `okfgraph tickets test [--source NAME]` — runs `test_connection()` and fetches 1 ticket, prints the canonical JSON.
- `okfgraph tickets sync [--source NAME] [--full]` — wraps `okfgraph.tickets.sync`.
- `okfgraph tickets new-connector NAME [--dir .]` — scaffolds a connector class + test file from a template.
- `cmd_init` template: replace the `jira:` block and `inputs.user_stories` with a commented `tickets:` block showing `jira`, `github`, and `file` examples (all commented out, so a fresh project has no ticket source until the user enables one); `.env` template: generic comment "Ticket system credentials referenced via ${VAR} in project.yaml" with Jira/GitHub examples.
- README: new section "Ticket systems" — canonical model, config reference, built-in connectors table, file connector mapping, writing a custom connector (local `type: python` and pip entry point example):
  ```toml
  [project.entry-points."okfgraph.ticket_connectors"]
  redmine = "okfgraph_redmine:RedmineConnector"
  ```
- Update the root `project.yaml` **only if** the user agrees — legacy block keeps working, so leave it untouched by default.

### [x] T12. GitHub Issues connector — `connectors/github.py`
Options `owner`, `repo`, `api_url` (default `https://api.github.com`, supports GHE), `state: all`, `labels_as_type` map. Auth `token` (Bearer). Use `GET /repos/{o}/{r}/issues?since=&state=all&per_page=100` (skip items with `pull_request`), comments endpoint, `Link` header pagination. Key `#<number>` (or `<repo>#<number>` when `options.qualify_keys: true`). Parent via sub-issues API if available, else `extra`. Milestone → `fix_versions`.

### [x] T13. GitLab Issues connector — `connectors/gitlab.py`
Options `url` (default `https://gitlab.com`), `project` (id or path), auth `token` (`PRIVATE-TOKEN` header). `/api/v4/projects/:id/issues?updated_after=`, notes for comments (skip `system: true`), epics → `parent_key` when available, labels with scoped `type::bug` convention → type.

### [x] T14. Azure DevOps Boards connector — `connectors/azure_devops.py`
Options `organization`, `project`, `wiql` (optional extra filter). Auth PAT (Basic with empty user). WIQL query for IDs updated since cursor → batch `workitemsbatch` (200 per call), `System.*` fields mapping, `System.Parent`/`Hierarchy-Reverse` relation → `parent_key`, comments API, HTML description → Markdown via `markup.html_to_markdown`. Key `AB#<id>` style configurable.

### [x] T15. Connector contract test kit — `tests/connector_contract.py`
Reusable pytest helper `assert_connector_contract(connector, fixtures)` checking: yields `Ticket` instances, keys unique, `source`/`system` set, datetimes tz-aware, statuses/types within the allowed literals, description is a `str`, `since` filtering honoured. Apply to all built-in connectors and use it in the `new-connector` scaffold.

---

## Definition of done (whole feature)
- [x] Existing `project.yaml` runs the full pipeline unchanged (legacy `jira:` block) with equivalent outputs.
- [x] A project with **only** a CSV ticket export (no Jira) runs the full pipeline, and tickets appear as `Ticket` nodes in `knowledge_graph_nodes_edges.json`.
- [x] No module outside `okfgraph/tickets/connectors/jira.py` (and the deprecated `ingestion/jira` wrappers) reads raw Jira fields.
- [x] `pytest` green, no network access needed.
- [x] README documents configuration and custom connector authoring.

## Suggested execution order
T1 → T2 → T6 (pure mapper part only) → T3 → T4 → T5 → T6 (network part) → T7 → T8 → T9 → T10 → T11 → T15 → T12 → T13 → T14
