# Implementation Plan: Security Hardening (`S1`–`S11`)

> **Goal:** Eliminate path-traversal, secret-leakage, unsafe transport/redirect, resource-exhaustion,
> network-exposure, plugin code-execution, and stored-XSS risks across OKFGraph's MCP server,
> CLI, connectors, ingestion pipeline, and HTML exporter.
>
> **Baseline commit:** `3504f19`
> **Status legend:** `[ ]` todo · `[/]` in progress · `[x]` done

---

## 0. Vulnerability Inventory & Context (read first)

| ID | Layer | File & Lines | Finding | Severity |
|---|---|---|---|---|
| F1 | MCP File Tools | `src/okfgraph/query/mcp_server.py` (L541–579, L808–817, L887–967) | `get_raw_document_text` allows `../` path traversal; `read_code_snippet` reads arbitrary paths stored on nodes (chainable with `upsert_graph_knowledge` to exfiltrate `.env` or SSH keys); mutation tools accept unrestricted `project_path` / `dataset_path` overrides. | **High** |
| F2 | Local Servers | `src/okfgraph/cli.py` (L351), `src/okfgraph/query/mcp_server.py` (L1296–1299) | `okfgraph serve` binds `""` (`0.0.0.0`, all LAN interfaces); MCP `sse` / `streamable-http` binds without bearer auth or `Origin` validation while exposing write/mutation tools. | **High** |
| F3 | Plugin Loader | `src/okfgraph/tickets/registry.py` (L84–110), `src/okfgraph/ingestion/documents/registry.py` (L74–91) | `type: python` connectors prepend `project_folder` to `sys.path` and import arbitrary classes without an explicit opt-in flag. | **High** |
| F4 | MCP Prompt Injection Surface | `src/okfgraph/query/mcp_server.py` (L654–1265) | Read/query tools and write/mutation tools are always active together; untrusted external ticket/doc content can attempt indirect prompt injection to mutate graph or config. | **Medium–High** |
| F5 | Outbound HTTP & Redirects | `src/okfgraph/tickets/base.py` (L38–84), `connectors/*.py` | Plain `http://` is permitted even when auth tokens are attached; custom headers (`PRIVATE-TOKEN`, `X-API-Key`) are forwarded across cross-origin `302` redirects. | **Medium–High** |
| F6 | Secret Leakage in Cache & Git | `.gitignore` (L17–48), `documents/sync.py` (L97–108), `connectors/http.py` | Presigned query-string secrets (`?token=...`, `?sig=...`) are persisted in `.remote_meta.json` and `.sync_state.json`; `.gitignore` misses `inputs/tickets/`, `**/_remote/`, `.env.*`, and `*.bak`. | **Medium–High** |
| F7 | DoS / Zip Bombs / SSRF | `documents/connectors/*.py`, `ingestion/business/extractor.py` (L242–275) | Downloads buffer full `resp.content` in RAM with no byte cap; `.docx`/`.pptx` ZIP containers are opened without uncompressed size/ratio checks; `HttpDocumentConnector` allows loopback/link-local/metadata IPs (`169.254.169.254`). | **Medium** |
| F8 | HTML Portal XSS | `src/okfgraph/docs/export/html.py` (L256, L311, L1122) | `replace_link` explicitly allows `javascript:` URLs; `markdown.markdown` renders raw inline `<script>` / `on*=` event handlers from markdown sources; Mermaid lacks `securityLevel: 'strict'`. | **Medium** |

### Ground rules
- **Zero regressions** on the existing 64 `pytest` tests (`pytest -q` must pass after every task).
- **Stdlib-first** (`urllib.parse`, `ipaddress`, `socket`, `zipfile`, `os.path.realpath`, `os.path.commonpath`, `html.parser`) — avoid adding heavy third-party dependencies.
- Keep default local developer workflows frictionless (e.g., `stdio` MCP and built-in connectors continue working out-of-the-box; only risky operations like `type: python`, non-loopback binding, or plain `http://` with auth require explicit opt-in).
- One conventional commit per task (e.g., `fix(security): confine MCP file paths and lock project config (S2)`).

---

## Phase 1 — P0: Core Security Primitives, Boundaries & Secret Leak Prevention

### [x] S1. Shared security primitives module — `src/okfgraph/core/security.py`
Create a zero-dependency security utility module used across MCP, CLI, connectors, and extractors:

- `ensure_within_directory(path: str, allowed_roots: list[str]) -> str`
  - Resolves `os.path.realpath(path)` and `os.path.realpath(root)` for each root; verifies containment via `os.path.commonpath` (handles Windows drive-letter `ValueError` safely) and raises `PermissionError` on escape or symlink traversal outside roots.
- `is_sensitive_file(path: str) -> bool`
  - Blocks `.env`, `.env.*` (except `.env.example`), `*.pem`, `*.key`, `id_rsa*`, `.netrc`, `.git/config`, `.sync_state.json`, and `*.bak`.
- `redact_url(url: str | None) -> str | None`
  - Strips userinfo (`user:pass@`) and either strips query strings or redacts sensitive query keys (`token`, `access_token`, `api_key`, `key`, `sig`, `signature`, `x-amz-signature`, `sp`, `sv`, `code`, `password`, `secret`) to `REDACTED`.
- `validate_outbound_url(url: str, *, has_auth: bool = False, allow_insecure_http: bool = False, allow_private_ips: bool = False) -> None`
  - Rejects schemes other than `http` / `https`.
  - Rejects `http://` when `has_auth=True` and `not allow_insecure_http`.
  - Resolves hostname via `socket.getaddrinfo` (when `not allow_private_ips`) and blocks loopback (`127.0.0.0/8`, `::1`), link-local / cloud metadata (`169.254.0.0/16`, `fe80::/10`), multicast, unspecified, and RFC1918 private ranges.
- `check_zip_archive_safety(file_path: str, *, max_uncompressed_bytes: int = 100 * 1024 * 1024, max_ratio: float = 100.0, max_entries: int = 5000) -> None`
  - Inspects `zipfile.ZipFile.infolist()` before `.docx`/`.pptx` parsing to block zip bombs and zip-slip entries.

**Tests (`tests/test_security_primitives.py`):**
- `../` traversal, Windows drive mismatch, `.env` / `.env.local` blocking, presigned URL redaction, `http://` with auth rejection, `169.254.169.254` / `127.0.0.1` SSRF blocking, synthetic high-ratio zip-bomb rejection.

---

### [x] S2. Confine MCP file access & lock project configuration — `src/okfgraph/query/mcp_server.py`
Fix **F1**:

1. **`get_raw_document_text`**:
   - Strip directory components or enforce `ensure_within_directory(fpath, [cfg.extracted_text_dir])` and reject `is_sensitive_file(fpath)`.
2. **`submit_structured_document`**:
   - Enforce `ensure_within_directory(out_json_path, [cfg.structured_json_dir])`.
3. **`read_code_snippet`**:
   - Enforce `ensure_within_directory(fpath, allowed_roots)` where `allowed_roots` contains `cfg.source_code_repo` (and `cfg.project_folder` only for non-sensitive source extensions), explicitly rejecting `is_sensitive_file(fpath)`.
4. **Lock `_PROJECT_CONFIG` against runtime hijacking**:
   - When the MCP server is started with `--project <path>`, disallow switching to a different `project_path` argument in tool calls unless `--allow-dynamic-project` (or `OKFGRAPH_ALLOW_DYNAMIC_PROJECT=1`) is explicitly enabled.
   - In `diagnose_plan`, restrict `dataset_path` to `cfg.project_folder` (unless dynamic paths are explicitly enabled) and remove hardcoded local machine paths.

**Tests (`tests/test_mcp_security.py`):**
- `get_raw_document_text("../../.env")` returns an error without reading `.env`.
- Upserting a malicious node with `filepath: ".env"` or outside `source_code_repo` and calling `read_code_snippet` is denied.
- Calling `sync_tickets(project_path="/other/project.yaml")` when locked is rejected.

---

### [x] S3. Update `.gitignore` and `okfgraph init` secret/cache rules — `.gitignore`, `src/okfgraph/cli.py`
Fix **F6** (Git hygiene):

1. Update root `.gitignore` to ignore:
   - `.env`, `.env.*`, `!.env.example`
   - `inputs/tickets/`, `inputs/business_docs/_remote/`, `**/_remote/`, `**/.sync_state.json`, `**/*.remote_meta.json`
   - `*.bak` (created by `migrate-config`)
   - `artifacts/`
2. Update `cmd_init` in `src/okfgraph/cli.py` so initializing a new target project appends/creates a `.gitignore` entry covering `.env`, `.env.*` (`!.env.example`), `inputs/tickets/`, `inputs/business_docs/_remote/`, `artifacts/`, and `*.bak`.

**Tests:**
- Verify `okfgraph init` in a temp directory creates/updates `.gitignore` with secret and remote-cache exclusions while keeping `.env.example` unignored.

---

### [x] S4. Secure local servers (`serve` & HTTP/SSE MCP) and add `--read-only` MCP mode — `src/okfgraph/cli.py`, `src/okfgraph/query/mcp_server.py`
Fix **F2** and **F4**:

1. **`okfgraph serve` (`src/okfgraph/cli.py`)**:
   - Bind to `127.0.0.1` by default instead of `""` (`0.0.0.0`).
   - Add `--host` (default `127.0.0.1`) and print a clear warning if the user explicitly passes `0.0.0.0`.
2. **MCP `--read-only` mode (`src/okfgraph/query/mcp_server.py`, `src/okfgraph/cli.py`)**:
   - Add `--read-only` flag (and `OKFGRAPH_MCP_READ_ONLY=1` env var) to `okfgraph mcp` and `okfgraph.query.mcp_server`.
   - When active, block/omit all mutation & network-triggering tools (`sync_tickets`, `fetch_tickets`, `sync_documents`, `extract_raw_documents`, `submit_structured_document`, `extract_code_ast`, `upsert_graph_knowledge`, `build_and_reload_graph`, `migrate_project_config`), keeping only query/inspection tools active.
3. **MCP HTTP/SSE transport protection**:
   - Add `--host` (default `127.0.0.1`) to `mcp_server.py` and `okfgraph mcp`.
   - Refuse binding `sse` / `streamable-http` to a non-loopback address unless `OKFGRAPH_MCP_AUTH_TOKEN` is set (and validate `Authorization: Bearer <token>` middleware/check when set).

**Tests:**
- Verify `--read-only` blocks mutation tools while allowing `query_subgraph`, `search_nodes`, `get_ticket`, etc.
- Verify `serve` parser defaults `--host` to `127.0.0.1`.

---

## Phase 2 — P1: Connector Transport, Redirect, Size Limit & Plugin Hardening

### [x] S5. Enforce HTTPS, safe redirects, and error URL redaction in `HttpMixin` — `src/okfgraph/tickets/base.py`, connectors
Fix **F5** and **F6** (logs/errors):

1. In `HttpMixin.request_with_retry`:
   - Detect whether auth headers (`Authorization`, `PRIVATE-TOKEN`, `X-API-Key`, or connector-configured `api_key_header`) are present.
   - Call `validate_outbound_url(url, has_auth=has_auth, allow_insecure_http=self.allow_insecure_http, allow_private_ips=self.allow_private_ips)` (where `allow_private_ips` defaults to `True` for enterprise Jira/GitLab/Confluence self-hosted servers, and `False` for `HttpDocumentConnector` unless opted in — see S10).
   - Handle redirects manually (`allow_redirects=False` loop up to 5 hops): if a `301/302/303/307/308` `Location` changes scheme (`https` → `http`) or host (`netloc`), strip **all** auth headers (`Authorization`, `PRIVATE-TOKEN`, `X-API-Key`, custom `api_key_header`) and re-validate the redirect target URL!
   - Redact URLs via `redact_url(url)` in all raised `ConnectorError` / `DocumentConnectorError` messages.

**Tests:**
- `http://` URL with Bearer/Basic/API-Key raises `ConnectorError` unless `allow_insecure_http: true`.
- Cross-host `302` redirect strips `X-API-Key` and `PRIVATE-TOKEN` before following.
- Error messages never echo `?token=secret`.

---

### [x] S6. Redact secrets from persisted document metadata & sync state — `src/okfgraph/ingestion/documents/sync.py`, `connectors/http.py`
Fix **F6** (disk persistence):

1. In `HttpDocumentConnector.iter_documents` and `sync_document_source`:
   - Keep the raw signed URL in memory (`doc.download_url`) **only** for the duration of `download()`, and store `redact_url(url)` in `doc.web_url`.
   - Never persist `download_url` or unredacted query tokens in `<stem>.remote_meta.json`, `.sync_state.json`, or `structured_json/*.json`.

**Tests:**
- Syncing `https://storage.example.com/spec.docx?X-Amz-Signature=SUPERSECRET&token=123` downloads using the full URL, while `.remote_meta.json` and `.sync_state.json` contain zero occurrences of `SUPERSECRET` or `123`.

---

### [x] S7. Streaming download byte caps & `.docx`/`.pptx` zip-bomb protection — `documents/connectors/*.py`, `ingestion/business/extractor.py`
Fix **F7** (resource exhaustion):

1. Add `stream_download_to_file(resp, dest_path, max_bytes)` helper in `src/okfgraph/core/security.py` (using atomic `.tmp` write + chunked `iter_content(chunk_size=65536)` + `Content-Length` pre-check).
2. Update `GoogleDriveConnector.download`, `OneDriveConnector.download`, and `HttpDocumentConnector.download` to stream responses with `options.max_file_size_mb` (default `50` MB), aborting and deleting partial `.tmp` files if exceeded.
3. In `src/okfgraph/ingestion/business/extractor.py` (`process_document`, `extract_text_from_docx`, `extract_text_from_pptx`):
   - Call `check_zip_archive_safety(file_path)` before opening `.docx` or `.pptx` files.

**Tests:**
- Simulated oversized stream (> `max_file_size_mb`) raises `DocumentConnectorError` and leaves no partial file behind.
- Crafted high-expansion `.docx` zip archive is rejected before `python-docx` parses it.

---

### [x] S8. Gate `type: python` custom connectors behind explicit opt-in — `tickets/registry.py`, `documents/registry.py`, `cli.py`
Fix **F3**:

1. In both `src/okfgraph/tickets/registry.py` and `src/okfgraph/ingestion/documents/registry.py`:
   - Refuse loading `type: python` (`options.class`) unless `os.environ.get("OKFGRAPH_ALLOW_PYTHON_CONNECTORS") == "1"` or `allow_python_plugins=True` is passed explicitly.
   - Raise a clear `ConnectorError` explaining how to enable it (`--allow-plugins` on CLI or `OKFGRAPH_ALLOW_PYTHON_CONNECTORS=1`).
2. Add `--allow-plugins` flag to `okfgraph build`, `okfgraph tickets {test,sync,fetch}`, and `okfgraph docs {test,sync}` (setting the flag for that invocation).

**Tests:**
- Loading a `type: python` source fails closed by default with a clear message, and succeeds when `OKFGRAPH_ALLOW_PYTHON_CONNECTORS=1` or `--allow-plugins` is supplied.

---

## Phase 3 — P2: HTML XSS Sanitization, SSRF Hardening & Security Governance

### [x] S9. Sanitize HTML portal output & Mermaid config — `src/okfgraph/docs/export/html.py`
Fix **F8**:

1. In `process_images_and_links`:
   - Remove `javascript:` from allowed link schemes; explicitly neutralize `javascript:`, `vbscript:`, and `data:` links in hyperlinks (rewrite target to `#` or plain text).
   - Restrict image `data:` URIs strictly to `data:image/(png|jpeg|gif|webp|svg\+xml);base64,` (or disallow `svg+xml` data URIs).
2. Add a lightweight stdlib `html.parser` sanitizer (`sanitize_rendered_html(html_str)`) run right after `markdown.markdown(...)`:
   - Strip dangerous tags (`<script>`, `<iframe>`, `<object>`, `<embed>`, `<form>`, `<base>`, `<meta>`) while preserving safe documentation tags and `<div class="mermaid-diagram-card">` / `<div class="mermaid">` blocks.
   - Strip all `on*` event-handler attributes (`onerror`, `onload`, `onclick`, etc.) and `javascript:` `href`/`src` attributes on user-rendered content.
3. Ensure Mermaid initialization in the page template sets `securityLevel: 'strict'`.
4. Escape `</script>` (`<\/script>`) when serializing `window.SEARCH_INDEX`.

**Tests:**
- Markdown containing `<script>alert(1)</script>`, `<img src=x onerror=alert(1)>`, and `[click](javascript:alert(1))` exports to HTML with all three payloads neutralized while normal formatting, tables, code blocks, and Mermaid diagrams render intact.

---

### [x] S10. SSRF IP-range protection in `HttpDocumentConnector` — `src/okfgraph/ingestion/documents/connectors/http.py`
Fix **F7** (SSRF):

1. Default `allow_private_ips = bool(self.options.get("allow_private_ips", False))` on `HttpDocumentConnector`.
2. Validate both the initial URL and every redirect hop with `validate_outbound_url(..., allow_private_ips=self.allow_private_ips)`, blocking `127.0.0.0/8`, `::1`, `169.254.0.0/16` (AWS/GCP/Azure IMDS), and RFC1918 addresses unless `options.allow_private_ips: true` is explicitly configured for internal corporate intranets.

**Tests:**
- `HttpDocumentConnector` blocks `http://169.254.169.254/latest/meta-data/` and `https://127.0.0.1/secret.txt` by default, and allows internal hosts only when `allow_private_ips: true` is set.

---

### [x] S11. Add `SECURITY.md` & update schema/README documentation — `SECURITY.md`, `schemas/project.v2.json`
Governance & operator guidance:

1. Create `SECURITY.md` at repository root covering:
   - Supported versions & vulnerability reporting instructions.
   - Local-first data storage model & MCP trust model (`--read-only` recommendation when querying untrusted public issues).
   - **Least-privilege token scopes table** for every built-in connector:
     - **Jira**: `read:jira-work` (never admin)
     - **Confluence**: `read:confluence-content.all`, `read:confluence-space.summary`
     - **GitHub**: Fine-grained PAT with `Issues: Read-only`, `Metadata: Read-only`
     - **GitLab**: `read_api` (or `read_repository` / `read_issue` guest token)
     - **Azure DevOps**: PAT with `Work Items (Read)` only
     - **Google Drive**: OAuth / Service Account with `https://www.googleapis.com/auth/drive.readonly` (shared only on target folder)
     - **OneDrive / SharePoint**: `Files.Read` or `Sites.Selected` (rather than tenant-wide `Sites.ReadWrite.All`)
2. Document new optional security settings (`allow_insecure_http`, `allow_private_ips`, `max_file_size_mb`) in `schemas/project.v2.json` and `src/okfgraph/core/schemas/project.v2.json`.
