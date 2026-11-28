# Security Policy & Hardening Guide

## Reporting a Vulnerability

If you discover a security vulnerability in **OKFGraph**, please report it privately to the maintainers rather than opening a public issue. Include:
- Affected component (`mcp_server`, `tickets`, `documents`, `docs/export`, `cli`, etc.)
- Steps or minimal reproduction configuration (`project.yaml` snippet)
- Potential impact

---

## Local-First & MCP Trust Model

1. **All Data Stays Local**:
   - Tickets (`inputs/tickets/`), synced remote documents (`inputs/business_docs/_remote/`), extracted text, and compiled knowledge graphs (`artifacts/`) are stored exclusively on your local filesystem.
   - Ensure `.env`, `.env.*`, `inputs/tickets/`, `**/_remote/`, `*.bak`, and `artifacts/` remain in `.gitignore` (`okfgraph init` configures these exclusions automatically).

2. **MCP Server Path Confinement & Read-Only Mode**:
   - File-reading tools (`read_code_snippet`, `get_raw_document_text`) enforce strict `realpath` confinement to your project workspace and block sensitive files (`.env*`, SSH keys, `.git/`, `.bak`, `.pem`).
   - Starting `okfgraph mcp --project project.yaml` locks the server to that `project.yaml` (preventing runtime `project_path` hijacking unless `--allow-dynamic-project` is passed).
   - **Recommended for untrusted external issues/docs**: Launch query-only sessions with `--read-only` (or `OKFGRAPH_MCP_READ_ONLY=1`) so indirect prompt injections inside external ticket comments or shared documents cannot call graph/config mutation tools:
     ```bash
     okfgraph mcp --project project.yaml --read-only
     ```

3. **Network Binding**:
   - `okfgraph serve` and `okfgraph mcp --transport sse|streamable-http` bind to loopback (`127.0.0.1`) by default.
   - Non-loopback HTTP/SSE MCP binding is refused unless `OKFGRAPH_MCP_AUTH_TOKEN` is configured.

4. **Custom Python Connector Plugins (`type: python`)**:
   - Loading arbitrary Python connector classes (`options.class`) is **disabled by default** to make inspecting third-party repositories safe.
   - Enable explicitly only for trusted projects via `--allow-plugins` on the CLI or `OKFGRAPH_ALLOW_PYTHON_CONNECTORS=1`.

---

## Least-Privilege Connector Token Scopes

Always provision **read-only** credentials stored in `.env` and referenced via `${ENV_VAR}` in `project.yaml`:

| Connector | Recommended Credential Type | Minimum Required Scopes / Permissions |
|---|---|---|
| **Jira Cloud / Server** | Scoped API Token / PAT | `read:jira-work` (Browse Projects & Read Issues only; never Admin) |
| **Confluence** | Scoped API Token / PAT | `read:confluence-content.all`, `read:confluence-space.summary` |
| **GitHub** | Fine-grained Personal Access Token | Repository scope limited to target repo(s); `Issues: Read-only`, `Metadata: Read-only` |
| **GitLab** | Project / Group Access Token | Role: `Reporter` or `Guest`; scope: `read_api` |
| **Azure DevOps** | Personal Access Token (PAT) | `Work Items: Read` only |
| **Google Drive** | OAuth Token or Service Account | `https://www.googleapis.com/auth/drive.readonly` (share **only** the specific target folder with the service account) |
| **OneDrive / SharePoint** | Azure AD App Registration or Token | `Files.Read` or `Sites.Selected` (avoid tenant-wide `Sites.ReadWrite.All`) |
| **HTTP / HTTPS** | Bearer / Basic / API-Key | Read-only endpoint credentials over `https://` (`http://` with credentials is blocked by default; private/IMDS IPs are blocked by default unless `allow_private_ips: true`) |

---

## Connector Transport & Resource Controls (`options`)

All HTTP-based ticket and document connectors support the following optional hardening parameters under `options:` in `project.yaml`:

- `max_file_size_mb` *(default: `50`)* — Maximum download size per remote document before aborting.
- `allow_insecure_http` *(default: `false`)* — Rejects sending auth headers over plain `http://` unless explicitly enabled for local testing.
- `allow_private_ips` *(default: `false` for `http` document connector; `true` for self-hosted enterprise trackers)* — Blocks loopback (`127.0.0.0/8`), RFC1918 private networks, and cloud metadata endpoints (`169.254.169.254`) when `false`.
