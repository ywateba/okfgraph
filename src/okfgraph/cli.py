"""
cli.py
Unified Command Line Interface for OKFGraph Knowledge Base & GraphRAG Platform.
"""

import json
import os
import re
import sys
import argparse
import subprocess
import http.server
import socketserver


def find_default_project():
    """Finds a project configuration file in the current working directory or parent/sub directories."""
    # 1. Check current directory root
    root_candidates = [
        "project.yaml",
        "okfgraph.yaml",
        ".okfgraph.yaml",
    ]
    for name in root_candidates:
        if os.path.exists(name):
            return os.path.abspath(name)

    # 2. Check projects/ subdirectory (for multi-project repositories)
    if os.path.exists("projects"):
        for sub in os.listdir("projects"):
            candidate = os.path.join("projects", sub, "project.yaml")
            if os.path.exists(candidate):
                return os.path.abspath(candidate)
    return None


def cmd_init(args):
    """Initializes a starter project.yaml, llm_config.json, and .env configuration."""
    target_file = args.path or "project.yaml"
    project_dir = os.path.dirname(os.path.abspath(target_file))
    project_name = args.name or os.path.basename(os.getcwd()).replace("-", " ").title()

    os.makedirs(project_dir, exist_ok=True)

    # 1. Create project.yaml
    if os.path.exists(target_file) and not args.force:
        print(f"[!] File already exists: {target_file}. (Use --force to overwrite)")
    else:
        template = f"""# Project Configuration for {project_name}
schema_version: 2
project_name: "{project_name}"
project_folder: "."
use_graphify: true

# Ticket Systems Integration (Optional — uncomment one or more sources to enable)
tickets:
  output_dir: "inputs/tickets"
  scan_git_log: false
  sources: []
  #   - name: main
  #     type: jira
  #     options:
  #       url: "https://your-domain.atlassian.net"
  #       project_key: "PROJ"
  #     auth:
  #       email: "${{JIRA_EMAIL}}"
  #       token: "${{JIRA_API_TOKEN}}"
  #
  #   - name: github_issues
  #     type: github
  #     options:
  #       owner: "your-org"
  #       repo: "your-repo"
  #     auth:
  #       token: "${{GITHUB_TOKEN}}"
  #
  #   - name: csv_export
  #     type: file
  #     options:
  #       path: "inputs/tickets_export.csv"
  #       format: csv

inputs:
  business:
    business_docs_dir: "inputs/business_docs"
    business_context: "You are an expert software architect and business analyst."
  source_code: 
    repository_path: "."
    file_extensions: [".js", ".jsx", ".ts", ".tsx", ".py"]
    branches: [
      {{
        "name": "main",
        "description": "the primary branch"
      }}
    ]
  documentation: [
    "README.md"
  ]

artifacts:
  extracted_text_dir: "artifacts/extracted_text"
  structured_json_dir: "artifacts/structured_json"
  markdown_docs_dir: "artifacts/markdown_docs"
  markdown_features_dir: "artifacts/markdown_features"
  markdown_concepts_dir: "artifacts/markdown_concepts"
  knowledge_base_json: "artifacts/knowledge_base.json"
  knowledge_graph_json: "artifacts/knowledge_graph_nodes_edges.json"
  html_site_dir: "artifacts/htmldoc"
"""
        with open(target_file, "w", encoding="utf-8") as f:
            f.write(template)
        print(f"[+] Created project configuration: {target_file}")

    # 2. Create default llm_config.json
    llm_config_file = os.path.join(project_dir, "llm_config.json")
    if os.path.exists(llm_config_file) and not args.force:
        print(f"[!] File already exists: {llm_config_file}. (Use --force to overwrite)")
    else:
        llm_config_template = """{
  "active_provider": "gemini",
  "embedding_provider": "ollama",
  "providers": {
    "gemini": {
      "chat_model": "gemini-2.5-flash",
      "embedding_model": "gemini-embedding-2",
      "api_key_param": "GEMINI_API_KEY",
      "active": true
    },
    "openai": {
      "chat_model": "gpt-4o-mini",
      "embedding_model": "text-embedding-3-small",
      "api_key_param": "OPENAI_API_KEY",
      "active": true
    },
    "deepseek": {
      "chat_model": "deepseek-chat",
      "base_url": "https://api.deepseek.com",
      "api_key_param": "deepseek_api_key",
      "active": true
    },
    "anthropic": {
      "chat_model": "claude-3-5-sonnet-20241022",
      "api_key_param": "ANTHROPIC_API_KEY",
      "active": true
    },
    "ollama": {
      "chat_model": "llama3.1",
      "embedding_model": "nomic-embed-text",
      "base_url": "http://localhost:11434",
      "active": false
    }
  }
}
"""
        with open(llm_config_file, "w", encoding="utf-8") as f:
            f.write(llm_config_template)
        print(f"[+] Created default LLM configuration: {llm_config_file}")

    # 3. Create starter .env / .env.example
    env_example_file = os.path.join(project_dir, ".env.example")
    env_file = os.path.join(project_dir, ".env")
    env_template = """# Ticket system credentials referenced via ${VAR} in project.yaml (optional)
JIRA_EMAIL=your-email@example.com
JIRA_API_TOKEN=your-jira-token
GITHUB_TOKEN=
GITLAB_TOKEN=
AZURE_DEVOPS_PAT=

# LLM API Keys (fill the one for your active_provider in llm_config.json)
GEMINI_API_KEY=
OPENAI_API_KEY=
deepseek_api_key=
ANTHROPIC_API_KEY=
"""
    if not os.path.exists(env_example_file) or args.force:
        with open(env_example_file, "w", encoding="utf-8") as f:
            f.write(env_template)
        print(f"[+] Created environment template: {env_example_file}")

    if not os.path.exists(env_file):
        with open(env_file, "w", encoding="utf-8") as f:
            f.write(env_template)
        print(f"[+] Created local environment file: {env_file}")

    # 4. Ensure .gitignore protects secrets, backups, and synced caches
    gitignore_file = os.path.join(project_dir, ".gitignore")
    required_ignores = [
        ".env",
        ".env.*",
        "!.env.example",
        "*.bak",
        "inputs/tickets/",
        "inputs/business_docs/_remote/",
        "**/_remote/",
        "artifacts/",
    ]
    existing_gitignore = ""
    if os.path.exists(gitignore_file):
        with open(gitignore_file, "r", encoding="utf-8", errors="ignore") as f:
            existing_gitignore = f.read()
    existing_lines = {ln.strip() for ln in existing_gitignore.splitlines()}
    missing_ignores = [rule for rule in required_ignores if rule not in existing_lines]
    if missing_ignores:
        prefix = "\n" if (existing_gitignore and not existing_gitignore.endswith("\n")) else ""
        header = "# OKFGraph secrets & local caches\n" if "# OKFGraph" not in existing_gitignore else ""
        with open(gitignore_file, "a", encoding="utf-8") as f:
            f.write(f"{prefix}{header}" + "\n".join(missing_ignores) + "\n")
        print(f"[+] Updated .gitignore with secret and cache exclusions: {gitignore_file}")

    print(f"\n[*] Initialization complete! Set your API keys in .env and run 'okfgraph build'.")
    return 0


def cmd_migrate_config(args):
    """Migrates a project.yaml file to the latest schema version (v2)."""
    import yaml
    from okfgraph.core.config import (
        CURRENT_SCHEMA_VERSION,
        migrate_project_config_dict,
        migrate_project_config_file,
    )

    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.", file=sys.stderr)
        return 1

    with open(project_file, "r", encoding="utf-8") as f:
        raw_data = yaml.safe_load(f) or {}

    current_v = int(raw_data.get("schema_version", 1))
    if current_v >= CURRENT_SCHEMA_VERSION:
        print(f"[+] '{project_file}' is already up-to-date (schema_version: {current_v}).")
        return 0

    print(f"[*] Migrating '{project_file}' from schema_version {current_v} to {CURRENT_SCHEMA_VERSION}...")

    if args.dry_run:
        migrated, changes = migrate_project_config_dict(raw_data)
        print("\n[Dry Run] Changes that would be applied:")
        for c in changes:
            print(f"  - {c}")
        return 0

    changes, backup_file = migrate_project_config_file(project_file, backup=not args.no_backup)
    if backup_file:
        print(f"[+] Created backup copy at: {backup_file}")
    print("[+] Successfully migrated configuration:")
    for c in changes:
        print(f"  - {c}")
    print(f"[+] '{project_file}' is now at schema_version {CURRENT_SCHEMA_VERSION}.")
    return 0


def cmd_build(args):
    """Runs the knowledge base extraction and graph building pipeline."""
    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.")
        print("    Specify --project <path/to/project.yaml> or run 'okfgraph init'.")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "okfgraph.pipeline.orchestrator",
        "--project", project_file,
        "--start", str(args.start),
        "--stop", str(args.stop)
    ]
    if getattr(args, "structuring_mode", None):
        cmd.extend(["--structuring-mode", args.structuring_mode])
    return subprocess.call(cmd)


def cmd_chat(args):
    """Queries the knowledge graph using Multi-Hop GraphRAG."""
    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.")
        print("    Specify --project <path/to/project.yaml>.")
        return 1

    if not args.query:
        print("[!] Please specify a question to ask.")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "okfgraph.query.graph_rag",
        "--project", project_file
    ] + args.query
    return subprocess.call(cmd)


def cmd_trace(args):
    """Traces function call chains and impact analysis."""
    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.")
        print("    Specify --project <path/to/project.yaml>.")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "okfgraph.query.graph_rag",
        "--project", project_file,
        "--trace", args.symbol,
        "--depth", str(args.depth)
    ]
    if args.upstream:
        cmd.append("--upstream")

    return subprocess.call(cmd)


def cmd_export(args):
    """Exports generated Markdown documentation into linked HTML and Word (.docx) formats."""
    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.")
        print("    Specify --project <path/to/project.yaml>.")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "okfgraph.docs.export.orchestrator",
        "--project", project_file,
        "--format", args.format
    ]
    if args.version:
        cmd.extend(["--version", args.version])
    if args.html_out:
        cmd.extend(["--html-out", args.html_out])
    if args.docx_out:
        cmd.extend(["--docx-out", args.docx_out])

    return subprocess.call(cmd)


def cmd_serve(args):
    """Serves the generated HTML documentation site locally."""
    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.")
        return 1

    try:
        from okfgraph.core.config import load_config
    except ImportError:
        from src.config import load_config
    cfg = load_config(project_file)

    # Check exported_html_dir first, then legacy html_site_dir
    site_dir = None
    if getattr(cfg, "exported_html_dir", None) and os.path.exists(cfg.exported_html_dir):
        site_dir = cfg.exported_html_dir
    elif getattr(cfg, "html_site_dir", None) and os.path.exists(cfg.html_site_dir):
        site_dir = cfg.html_site_dir

    if not site_dir or not os.path.exists(site_dir):
        print(f"[!] HTML site directory not found at: {cfg.exported_html_dir or cfg.html_site_dir}")
        print("    Run 'okfgraph export --format html' or 'okfgraph build' first.")
        return 1

    os.chdir(site_dir)
    host = getattr(args, "host", None) or "127.0.0.1"
    port = args.port

    if host == "0.0.0.0":
        print("[!] Warning: binding documentation server to 0.0.0.0 exposes the portal on all network interfaces.", file=sys.stderr)

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # Keep terminal clean

    with socketserver.TCPServer((host, port), QuietHandler) as httpd:
        display_host = "localhost" if host == "127.0.0.1" else host
        print(f"\n============================================================")
        print(f"[+] Documentation Portal running at: http://{display_host}:{port}")
        print(f"[*] Serving files from: {site_dir}")
        print(f"[*] Press Ctrl+C to stop the server.")
        print(f"============================================================\n")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[*] Server stopped.")
    return 0


def cmd_mcp(args):
    """Launches the OKFGraph Model Context Protocol (MCP) server for interactive LLM tool use."""
    project_file = args.project or find_default_project()
    if not project_file or not os.path.exists(project_file):
        print(f"[!] Project configuration file not found: {project_file or 'None'}.")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "okfgraph.query.mcp_server",
        "--project", project_file,
        "--transport", args.transport
    ]
    if getattr(args, "host", None):
        cmd.extend(["--host", str(args.host)])
    if args.port:
        cmd.extend(["--port", str(args.port)])
    if getattr(args, "read_only", False):
        cmd.append("--read-only")
    if getattr(args, "allow_dynamic_project", False):
        cmd.append("--allow-dynamic-project")

    return subprocess.call(cmd)


def cmd_tickets(args):
    """Manage, test, sync, and scaffold pluggable ticket-system connectors."""
    from okfgraph.core.config import load_config
    from okfgraph.tickets.registry import get_connector, list_connectors
    from okfgraph.tickets.sync import fetch_tickets_by_keys, sync_project_tickets

    sub = getattr(args, "tickets_command", None)
    if sub == "list-connectors":
        connectors = list_connectors()
        print("Available Ticket Connectors:")
        print("=" * 60)
        for name, cls in connectors.items():
            schema = cls.config_schema()
            req = ", ".join(schema.get("required_options") or []) or "none"
            opt = ", ".join(schema.get("optional_options") or []) or "none"
            auth = ", ".join(schema.get("auth") or []) or "none"
            desc = schema.get("description") or ""
            print(f"- {name}")
            if desc:
                print(f"    Description      : {desc}")
            print(f"    Required options : {req}")
            print(f"    Optional options : {opt}")
            print(f"    Auth keys        : {auth}")
        print("- python")
        print("    Description      : Load a custom TicketConnector subclass via 'package.module:ClassName'.")
        print("    Required options : class")
        return 0

    if sub == "test":
        project_file = args.project or find_default_project()
        if not project_file or not os.path.exists(project_file):
            print(f"[!] Project configuration file not found: {project_file or 'None'}.", file=sys.stderr)
            return 1
        cfg = load_config(project_file)
        sources = [s for s in cfg.ticket_sources if s.enabled]
        if args.source:
            sources = [s for s in sources if s.name == args.source]
        if not sources:
            print("[!] No matching enabled ticket sources found to test.", file=sys.stderr)
            return 1

        rc = 0
        for src in sources:
            print(f"[*] Testing source '{src.name}' (type: {src.type})...")
            try:
                conn = get_connector(src, project_folder=cfg.project_folder)
                conn.test_connection()
                sample = next(conn.iter_tickets(since=None), None)
                print(f"[+] Connection test passed for '{src.name}'.")
                if sample is not None:
                    print("    Sample canonical ticket:")
                    print(json.dumps(sample.to_dict(), indent=2, ensure_ascii=False))
                else:
                    print("    (Source connected successfully but yielded 0 tickets.)")
            except Exception as exc:
                print(f"[!] Test failed for source '{src.name}': {exc}", file=sys.stderr)
                rc = 1
        return rc

    if sub == "sync":
        project_file = args.project or find_default_project()
        if not project_file or not os.path.exists(project_file):
            print(f"[!] Project configuration file not found: {project_file or 'None'}.", file=sys.stderr)
            return 1
        cfg = load_config(project_file)
        follow_override = True if getattr(args, "follow_links", False) else None
        return sync_project_tickets(
            cfg,
            source_filter=args.source,
            full=args.full,
            follow_links=follow_override,
        )

    if sub == "fetch":
        project_file = args.project or find_default_project()
        if not project_file or not os.path.exists(project_file):
            print(f"[!] Project configuration file not found: {project_file or 'None'}.", file=sys.stderr)
            return 1
        cfg = load_config(project_file)
        res = fetch_tickets_by_keys(
            cfg,
            args.keys,
            source_filter=args.source,
            pin=getattr(args, "pin", False),
            follow_links=getattr(args, "follow_links", False),
        )
        if res.get("error"):
            print(f"[!] {res['error']}", file=sys.stderr)
            return 1
        return 1 if res.get("status") == "error" else 0

    if sub == "new-connector":
        raw_name = str(args.name).strip()
        slug = re.sub(r"[^a-z0-9_]", "_", raw_name.lower()).strip("_") or "custom"
        class_prefix = "".join(part.capitalize() for part in slug.split("_") if part)
        class_name = f"{class_prefix}Connector"
        out_dir = os.path.abspath(args.dir or ".")
        os.makedirs(out_dir, exist_ok=True)

        connector_file = os.path.join(out_dir, f"{slug}_connector.py")
        test_file = os.path.join(out_dir, f"test_{slug}_connector.py")

        connector_code = f'''"""
Custom {class_name} ticket connector for OKFGraph.

Usage in project.yaml:
tickets:
  sources:
    - name: my_{slug}
      type: python
      options:
        class: "{slug}_connector:{class_name}"
        url: "https://{slug}.example.com"
      auth:
        token: "${{{slug.upper()}_TOKEN}}"
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, ClassVar, Iterator

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping
from okfgraph.tickets.model import Component, Ticket, parse_datetime


class {class_name}(TicketConnector, HttpMixin):
    """Custom connector for {class_prefix} ticket system."""

    type_name: ClassVar[str] = "{slug}"
    key_pattern: ClassVar[str | None] = r"[A-Z]+-\\d+"

    def __init__(
        self,
        source_name: str,
        options: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
        mapping: FieldMapping | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(source_name, options, auth, mapping)
        self._init_http(self.options)
        self.base_url = str(self.options.get("url") or "").rstrip("/")

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return {{
            "type": cls.type_name,
            "required_options": ["url"],
            "optional_options": [],
            "auth": ["token"],
            "description": "Custom {class_prefix} ticket connector.",
        }}

    def test_connection(self) -> None:
        if not self.base_url:
            raise ConnectorError(f"{class_name} '{{self.source_name}}' requires 'options.url'.")

    def iter_tickets(self, since: datetime | None = None) -> Iterator[Ticket]:
        # Replace this sample yield with API calls via self.get_with_retry(...)
        sample_updated = parse_datetime("2025-01-01T12:00:00Z")
        if since is not None and sample_updated is not None and sample_updated < since:
            return
        yield Ticket(
            source=self.source_name,
            system=self.type_name,
            key=f"{slug.upper()}-1",
            title="Sample ticket from {class_name}",
            description="Replace with real ticket description in Markdown.",
            type=self.mapping.normalize_type("story"),
            raw_type="story",
            status=self.mapping.normalize_status("open"),
            raw_status="open",
            updated=sample_updated,
        )

    def list_components(self) -> list[Component]:
        return []
'''

        test_code = f'''"""
Contract test for {class_name}.
"""

from {slug}_connector import {class_name}
from okfgraph.tickets.model import ALLOWED_TICKET_STATUSES, ALLOWED_TICKET_TYPES, Ticket


def test_{slug}_connector_contract():
    conn = {class_name}(
        source_name="test_{slug}",
        options={{"url": "https://{slug}.example.com"}},
        auth={{"token": "dummy"}},
    )
    conn.test_connection()
    tickets = list(conn.iter_tickets())
    assert len(tickets) >= 1
    for t in tickets:
        assert isinstance(t, Ticket)
        assert t.key
        assert t.type in ALLOWED_TICKET_TYPES
        assert t.status in ALLOWED_TICKET_STATUSES
        assert Ticket.from_dict(t.to_dict()) == t
'''

        with open(connector_file, "w", encoding="utf-8") as f:
            f.write(connector_code)
        with open(test_file, "w", encoding="utf-8") as f:
            f.write(test_code)

        print(f"[+] Scaffolded custom connector: {connector_file}")
        print(f"[+] Scaffolded connector test  : {test_file}")
        return 0

    print("[!] Please specify a subcommand: list-connectors | test | sync | fetch | new-connector", file=sys.stderr)
    return 1


def cmd_docs(args):
    """Manage, test, sync, and scaffold plug-and-play remote document connectors."""
    from okfgraph.core.config import load_config
    from okfgraph.ingestion.documents.registry import (
        get_document_connector,
        list_document_connectors,
    )
    from okfgraph.ingestion.documents.sync import sync_project_documents

    sub = getattr(args, "docs_command", None)
    if sub == "list-connectors":
        connectors = list_document_connectors()
        print("Available Document Connectors:")
        print("=" * 60)
        for name, cls in connectors.items():
            schema = cls.config_schema()
            req = ", ".join(schema.get("required_options") or []) or "none"
            opt = ", ".join(schema.get("optional_options") or []) or "none"
            auth = ", ".join(schema.get("auth") or []) or "none"
            desc = schema.get("description") or ""
            print(f"- {name}")
            if desc:
                print(f"    Description      : {desc}")
            print(f"    Required options : {req}")
            print(f"    Optional options : {opt}")
            print(f"    Auth keys        : {auth}")
        print("- python")
        print("    Description      : Load a custom DocumentConnector subclass via 'package.module:ClassName'.")
        print("    Required options : class")
        return 0

    if sub == "test":
        project_file = args.project or find_default_project()
        if not project_file or not os.path.exists(project_file):
            print(f"[!] Project configuration file not found: {project_file or 'None'}.", file=sys.stderr)
            return 1
        cfg = load_config(project_file)
        sources = [s for s in cfg.document_sources if s.enabled]
        if args.source:
            sources = [s for s in sources if s.name == args.source]
        if not sources:
            print("[!] No matching enabled document sources found to test.", file=sys.stderr)
            return 1

        rc = 0
        for src in sources:
            print(f"[*] Testing document source '{src.name}' (type: {src.type})...")
            try:
                conn = get_document_connector(src)
                conn.test_connection()
                sample = next(conn.iter_documents(since=None), None)
                print(f"[+] Connection test passed for '{src.name}'.")
                if sample is not None:
                    print(f"    Sample document: {sample.name} (modified={sample.modified_at}, url={sample.web_url})")
                else:
                    print("    (Source connected successfully but yielded 0 documents.)")
            except Exception as exc:
                print(f"[!] Test failed for document source '{src.name}': {exc}", file=sys.stderr)
                rc = 1
        return rc

    if sub == "sync":
        project_file = args.project or find_default_project()
        if not project_file or not os.path.exists(project_file):
            print(f"[!] Project configuration file not found: {project_file or 'None'}.", file=sys.stderr)
            return 1
        cfg = load_config(project_file)
        res = sync_project_documents(cfg, source_filter=args.source, full=args.full)
        if res.get("error"):
            print(f"[!] {res['error']}", file=sys.stderr)
            return 1
        return 0 if res.get("status") == "ok" else 1

    if sub == "new-connector":
        raw_name = str(args.name).strip()
        slug = re.sub(r"[^a-z0-9_]", "_", raw_name.lower()).strip("_") or "custom"
        class_prefix = "".join(part.capitalize() for part in slug.split("_") if part)
        class_name = f"{class_prefix}DocumentConnector"
        out_dir = os.path.abspath(args.dir or ".")
        os.makedirs(out_dir, exist_ok=True)

        connector_file = os.path.join(out_dir, f"{slug}_doc_connector.py")
        connector_code = f'''"""
Custom {class_name} document connector for OKFGraph.

Usage in project.yaml:
inputs:
  business:
    sources:
      - name: my_{slug}
        type: python
        options:
          class: "{slug}_doc_connector:{class_name}"
          url: "https://{slug}.example.com"
        auth:
          token: "${{{slug.upper()}_TOKEN}}"
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import ClassVar, Iterator

from okfgraph.ingestion.documents.base import (
    DocumentConnector,
    DocumentConnectorError,
    RemoteDocument,
)


class {class_name}(DocumentConnector):
    """Custom remote document connector for {class_prefix}."""

    type_name: ClassVar[str] = "{slug}"

    def test_connection(self) -> None:
        if not self.options.get("url"):
            raise DocumentConnectorError(f"{class_name} requires 'options.url'.")

    def iter_documents(self, since: datetime | None = None) -> Iterator[RemoteDocument]:
        # Replace with API listing calls via self.get_with_retry(...)
        yield RemoteDocument(
            id="sample-1",
            name="sample.md",
            source=self.source_name,
            system=self.type_name,
            modified_at="2026-01-01T00:00:00Z",
        )

    def download(self, doc: RemoteDocument, dest_path: str) -> str:
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        with open(dest_path, "w", encoding="utf-8") as f:
            f.write(f"# {{doc.name}}\\n\\nDownloaded from {class_prefix}.\\n")
        return dest_path
'''
        with open(connector_file, "w", encoding="utf-8") as f:
            f.write(connector_code)
        print(f"[+] Scaffolded custom document connector: {connector_file}")
        return 0

    print("[!] Please specify a subcommand: list-connectors | test | sync | new-connector", file=sys.stderr)
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="okfgraph",
        description="OKFGraph: Multi-Hop GraphRAG & Code-to-Requirement Intelligence Platform"
    )
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # init
    p_init = subparsers.add_parser("init", help="Initialize a new project.yaml configuration")
    p_init.add_argument("--name", help="Name of the project")
    p_init.add_argument("--path", help="Path to save project.yaml (default: ./project.yaml)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing project.yaml")

    # migrate-config
    p_mig = subparsers.add_parser(
        "migrate-config",
        help="Migrate a project.yaml file to the latest schema version (v2)"
    )
    p_mig.add_argument("project", nargs="?", help="Path to project.yaml (default: auto-detected)")
    p_mig.add_argument("--dry-run", action="store_true", help="Print changes without modifying the file")
    p_mig.add_argument("--no-backup", action="store_true", help="Do not create a .bak backup file")

    # build
    p_build = subparsers.add_parser("build", help="Run the knowledge base extraction & graph builder pipeline")
    p_build.add_argument("--project", "-p", help="Path to project.yaml")
    p_build.add_argument("--start", type=int, default=1, help="Phase to start at (1-6)")
    p_build.add_argument("--stop", type=int, default=6, help="Phase to stop at (1-6)")
    p_build.add_argument(
        "--structuring-mode",
        choices=["llm", "deterministic", "hybrid"],
        default=None,
        help="Override inputs.business.structuring_mode (llm | deterministic | hybrid)",
    )
    p_build.add_argument("--allow-plugins", action="store_true", help="Allow executing custom 'type: python' connectors")

    # export
    p_export = subparsers.add_parser("export", help="Export Markdown documentation to linked HTML and Word (.docx)")
    p_export.add_argument("--project", "-p", help="Path to project.yaml")
    p_export.add_argument("--format", "-f", choices=["html", "docx", "all"], default="all", help="Format to export (default: all)")
    p_export.add_argument("--version", "-v", help="Documentation version tag (e.g. 1.0.0)")
    p_export.add_argument("--html-out", help="Custom output directory for HTML portal")
    p_export.add_argument("--docx-out", help="Custom output directory for Word (.docx) files")

    # chat
    p_chat = subparsers.add_parser("chat", help="Query the knowledge base using Multi-Hop GraphRAG")
    p_chat.add_argument("query", nargs="*", help="Natural language question to ask")
    p_chat.add_argument("--project", "-p", help="Path to project.yaml")

    # trace
    p_trace = subparsers.add_parser("trace", help="Trace function call chains and impact analysis")
    p_trace.add_argument("symbol", help="Method or function name to trace")
    p_trace.add_argument("--project", "-p", help="Path to project.yaml")
    p_trace.add_argument("--upstream", action="store_true", help="Trace upstream callers instead of downstream calls")
    p_trace.add_argument("--depth", type=int, default=3, help="Max recursion depth (default: 3)")

    # serve
    p_serve = subparsers.add_parser("serve", help="Launch a local HTTP server to view the generated HTML portal")
    p_serve.add_argument("--project", "-p", help="Path to project.yaml")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8080, help="Port to serve on (default: 8080)")

    # mcp
    p_mcp = subparsers.add_parser(
        "mcp",
        help="Launch the Model Context Protocol (MCP) server for interactive LLM graph exploration"
    )
    p_mcp.add_argument("--project", "-p", help="Path to project.yaml")
    p_mcp.add_argument("--transport", "-t", choices=["stdio", "sse", "streamable-http"], default="stdio", help="MCP transport protocol (default: stdio)")
    p_mcp.add_argument("--host", default="127.0.0.1", help="Bind host for SSE / HTTP transport (default: 127.0.0.1)")
    p_mcp.add_argument("--port", type=int, default=8000, help="Port for SSE / HTTP transport (default: 8000)")
    p_mcp.add_argument("--read-only", action="store_true", help="Disable all graph/config mutation and remote sync tools")
    p_mcp.add_argument("--allow-dynamic-project", action="store_true", help="Allow tool calls to switch project_path at runtime")

    # tickets
    p_tickets = subparsers.add_parser(
        "tickets",
        help="Manage, test, sync, and scaffold pluggable ticket-system connectors"
    )
    t_sub = p_tickets.add_subparsers(dest="tickets_command", help="Ticket connector operations")

    t_sub.add_parser("list-connectors", help="List built-in and installed ticket connectors with their config schemas")

    p_ttest = t_sub.add_parser("test", help="Test connection and fetch 1 sample ticket from configured sources")
    p_ttest.add_argument("--project", "-p", help="Path to project.yaml")
    p_ttest.add_argument("--source", "-s", help="Test only the named ticket source")
    p_ttest.add_argument("--allow-plugins", action="store_true", help="Allow executing custom 'type: python' connectors")

    p_tsync = t_sub.add_parser("sync", help="Synchronize tickets from configured sources into the TicketStore")
    p_tsync.add_argument("--project", "-p", help="Path to project.yaml")
    p_tsync.add_argument("--source", "-s", help="Sync only the named ticket source")
    p_tsync.add_argument("--full", action="store_true", help="Ignore incremental cursor and fetch all tickets")
    p_tsync.add_argument(
        "--follow-links",
        action="store_true",
        help="Automatically fetch linked cross-project tickets missing from TicketStore",
    )
    p_tsync.add_argument("--allow-plugins", action="store_true", help="Allow executing custom 'type: python' connectors")

    p_tfetch = t_sub.add_parser(
        "fetch",
        help="Fetch specific (including cross-project) ticket keys on demand into TicketStore",
    )
    p_tfetch.add_argument("keys", nargs="+", help="One or more ticket keys (e.g. PROJ2-123 INFRA-45)")
    p_tfetch.add_argument("--project", "-p", help="Path to project.yaml")
    p_tfetch.add_argument("--source", "-s", help="Ticket source name whose credentials/URL to use (default: first enabled)")
    p_tfetch.add_argument(
        "--pin",
        action="store_true",
        help="Pin fetched ticket keys into extra_tickets in project.yaml for future syncs",
    )
    p_tfetch.add_argument(
        "--follow-links",
        action="store_true",
        help="Also fetch tickets linked from the fetched ticket(s)",
    )
    p_tfetch.add_argument("--allow-plugins", action="store_true", help="Allow executing custom 'type: python' connectors")

    p_tnew = t_sub.add_parser("new-connector", help="Scaffold a custom TicketConnector class and contract test")
    p_tnew.add_argument("name", help="Name of the new connector (e.g. redmine, linear, shortcut)")
    p_tnew.add_argument("--dir", default=".", help="Output directory for scaffolded files (default: .)")

    # docs (plug-and-play remote document connectors)
    p_docs = subparsers.add_parser(
        "docs",
        help="Manage, test, sync, and scaffold plug-and-play remote document connectors (Google Drive, OneDrive, Confluence, HTTP)"
    )
    d_sub = p_docs.add_subparsers(dest="docs_command", help="Remote document connector operations")

    d_sub.add_parser("list-connectors", help="List built-in and installed remote document connectors")

    p_dtest = d_sub.add_parser("test", help="Test connection and preview 1 document from configured remote sources")
    p_dtest.add_argument("--project", "-p", help="Path to project.yaml")
    p_dtest.add_argument("--source", "-s", help="Test only the named document source")
    p_dtest.add_argument("--allow-plugins", action="store_true", help="Allow executing custom 'type: python' connectors")

    p_dsync = d_sub.add_parser("sync", help="Synchronize remote documents into the local business docs cache")
    p_dsync.add_argument("--project", "-p", help="Path to project.yaml")
    p_dsync.add_argument("--source", "-s", help="Sync only the named document source")
    p_dsync.add_argument("--full", action="store_true", help="Ignore incremental state and re-download all documents")
    p_dsync.add_argument("--allow-plugins", action="store_true", help="Allow executing custom 'type: python' connectors")

    p_dnew = d_sub.add_parser("new-connector", help="Scaffold a custom DocumentConnector plugin")
    p_dnew.add_argument("name", help="Name of the new document connector (e.g. s3, dropbox, box)")
    p_dnew.add_argument("--dir", default=".", help="Output directory for scaffolded file (default: .)")

    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    commands = {
        "init": cmd_init,
        "migrate-config": cmd_migrate_config,
        "build": cmd_build,
        "export": cmd_export,
        "chat": cmd_chat,
        "trace": cmd_trace,
        "serve": cmd_serve,
        "mcp": cmd_mcp,
        "tickets": cmd_tickets,
        "docs": cmd_docs,
    }

    if getattr(args, "allow_plugins", False):
        os.environ["OKFGRAPH_ALLOW_PYTHON_CONNECTORS"] = "1"

    handler = commands.get(args.command)
    if handler:
        res = handler(args)
        if argv is None:
            sys.exit(res)
        return res
    else:
        parser.print_help()
        return 0


if __name__ == "__main__":
    main()
