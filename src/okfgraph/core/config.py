from dataclasses import dataclass, field
import os
import re
import sys
import shutil
from typing import Any
import yaml

CURRENT_SCHEMA_VERSION = 2


class UnsupportedSchemaVersionError(ValueError):
    """Raised when project.yaml specifies a schema_version higher than supported."""


def migrate_project_config_dict(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """
    Migrate a project configuration dictionary to CURRENT_SCHEMA_VERSION (v2).
    Returns a tuple of (migrated_dict, list_of_change_descriptions).
    """
    migrated = dict(data)
    changes: list[str] = []

    raw_version = migrated.get("schema_version")
    version = int(raw_version) if raw_version is not None else 1

    if version > CURRENT_SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"Schema version {version} is newer than supported version {CURRENT_SCHEMA_VERSION}."
        )

    if version == 1:
        # 1. Migrate legacy root 'jira' block to 'tickets.sources'
        jira_block = migrated.get("jira")
        tickets_block = migrated.get("tickets")

        if isinstance(jira_block, dict) and jira_block.get("url"):
            if not tickets_block:
                jira_url = jira_block.get("url", "")
                jira_proj = jira_block.get("project_key", "PROJ")
                migrated["tickets"] = {
                    "output_dir": "inputs/tickets",
                    "scan_git_log": False,
                    "sources": [
                        {
                            "name": "main",
                            "type": "jira",
                            "enabled": True,
                            "options": {
                                "url": jira_url,
                                "project_key": jira_proj,
                                "deployment": "cloud",
                            },
                            "auth": {
                                "email": "${JIRA_EMAIL}",
                                "token": "${JIRA_API_TOKEN}",
                            },
                            "key_pattern": f"{jira_proj}-\\d+",
                        }
                    ],
                }
                changes.append("Migrated root 'jira' block into modern 'tickets.sources' (source: 'main').")
            else:
                changes.append("Removed deprecated root 'jira' block in favor of existing 'tickets.sources'.")
            migrated.pop("jira", None)

        # 2. Migrate legacy 'inputs.user_stories'
        inputs = migrated.get("inputs")
        if isinstance(inputs, dict) and "user_stories" in inputs:
            inputs.pop("user_stories", None)
            if "tickets" not in migrated:
                migrated["tickets"] = {
                    "output_dir": "inputs/tickets",
                    "sources": [],
                }
            changes.append("Removed legacy 'inputs.user_stories' (handled by 'tickets.output_dir').")

        # 3. Consolidate 'inputs.source_code.repository' -> 'repository_path'
        if isinstance(inputs, dict):
            src_code = inputs.get("source_code")
            if isinstance(src_code, dict):
                if "repository" in src_code and "repository_path" not in src_code:
                    src_code["repository_path"] = src_code.pop("repository")
                    changes.append("Consolidated 'inputs.source_code.repository' into 'repository_path'.")
                elif "repository" in src_code and "repository_path" in src_code:
                    src_code.pop("repository", None)
                    changes.append("Removed redundant 'inputs.source_code.repository'.")

        migrated["schema_version"] = CURRENT_SCHEMA_VERSION
        changes.append(f"Set 'schema_version: {CURRENT_SCHEMA_VERSION}'.")

    # Ensure schema_version is first key for clean YAML rendering
    ordered: dict[str, Any] = {"schema_version": CURRENT_SCHEMA_VERSION}
    for k, v in migrated.items():
        if k != "schema_version":
            ordered[k] = v

    return ordered, changes


def migrate_project_config_file(yaml_path: str, backup: bool = True) -> tuple[list[str], str | None]:
    """
    Migrates a project.yaml file on disk to CURRENT_SCHEMA_VERSION.
    Creates a backup copy ({yaml_path}.bak) before overwriting unless backup=False.
    Returns (list_of_changes, backup_path_or_None).
    """
    with open(yaml_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    migrated, changes = migrate_project_config_dict(data)

    backup_path = None
    if backup:
        backup_path = f"{yaml_path}.bak"
        shutil.copy2(yaml_path, backup_path)

    with open(yaml_path, "w", encoding="utf-8") as f:
        yaml.dump(migrated, f, sort_keys=False, indent=2, allow_unicode=True)

    return changes, backup_path



_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def interpolate_env(
    value: Any,
    env_map: dict[str, str],
    warnings: list[str] | None = None,
) -> Any:
    """
    Recursively interpolate `${VAR}` and `${VAR:-default}` placeholders in strings,
    dicts, and lists using `env_map` first, then `os.environ`.
    Missing variables without defaults resolve to `""` and append a warning.
    """
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2)
            if var_name in env_map and env_map[var_name] != "":
                return str(env_map[var_name])
            if var_name in os.environ and os.environ[var_name] != "":
                return os.environ[var_name]
            if default_val is not None:
                return default_val
            if warnings is not None:
                msg = f"Environment variable '${{{var_name}}}' is not set."
                if msg not in warnings:
                    warnings.append(msg)
            return ""

        return _ENV_PATTERN.sub(_replace, value)

    if isinstance(value, dict):
        return {k: interpolate_env(v, env_map, warnings) for k, v in value.items()}

    if isinstance(value, list):
        return [interpolate_env(item, env_map, warnings) for item in value]

    return value


@dataclass
class DocumentInput:
    name: str
    path: str
    description: str = ""
    structuring_mode: str = "deterministic"  # deterministic | hybrid | llm | none
    enabled: bool = True


@dataclass
class DocumentSourceConfig:
    name: str
    type: str
    enabled: bool = True
    options: dict[str, Any] = field(default_factory=dict)
    auth: dict[str, Any] = field(default_factory=dict)
    project_folder: str | None = None


@dataclass
class TicketSourceConfig:
    name: str
    type: str
    enabled: bool = True
    options: dict[str, Any] = field(default_factory=dict)
    auth: dict[str, Any] = field(default_factory=dict)
    mapping: dict[str, Any] = field(default_factory=dict)
    key_pattern: str | None = None
    project_folder: str | None = None
    extra_tickets: list[str] = field(default_factory=list)
    follow_links: bool = False
    follow_links_depth: int = 1
    allowed_external_projects: list[str] = field(default_factory=list)


class ProjectConfig:
    def __init__(self, yaml_path):
        self.yaml_path = os.path.abspath(yaml_path)
        self.project_dir = os.path.dirname(self.yaml_path)

        with open(self.yaml_path, 'r', encoding='utf-8') as f:
            raw_data = yaml.safe_load(f) or {}

        self.project_name = raw_data.get("project_name", "Unknown Project")

        project_folder = raw_data.get("project_folder")
        if project_folder:
            project_folder = os.path.abspath(os.path.join(self.project_dir, project_folder))
        self.project_folder = project_folder if project_folder and os.path.isdir(project_folder) else self.project_dir

        self.env = self._load_env()
        self.config_warnings: list[str] = []

        # Schema versioning & automatic in-memory migration
        raw_version = raw_data.get("schema_version")
        self.raw_schema_version: int = int(raw_version) if raw_version is not None else 1
        self.is_legacy_schema: bool = self.raw_schema_version < CURRENT_SCHEMA_VERSION

        if self.raw_schema_version > CURRENT_SCHEMA_VERSION:
            raise UnsupportedSchemaVersionError(
                f"Configuration file '{self.yaml_path}' specifies schema_version {self.raw_schema_version}, "
                f"but this okfgraph installation only supports up to schema_version {CURRENT_SCHEMA_VERSION}. "
                f"Please update okfgraph: pip install --upgrade okfgraph"
            )

        # Jira (legacy attributes preserved for backward compatibility before migration)
        jira_block = raw_data.get("jira") or {}
        self.jira_url = jira_block.get("url") if isinstance(jira_block, dict) else None
        self.jira_project_key = jira_block.get("project_key") if isinstance(jira_block, dict) else None

        # User stories (legacy attributes preserved for backward compatibility before migration)
        user_stories_inputs = (raw_data.get("inputs") or {}).get("user_stories") or {}
        self.jira_tasks_dir = self._resolve(user_stories_inputs.get("tasks_dir"))
        self.jira_components_dir = self._resolve(user_stories_inputs.get("components_dir"))

        if self.is_legacy_schema:
            self.data, migration_notes = migrate_project_config_dict(raw_data)
            if migration_notes:
                self.config_warnings.append(
                    f"Configuration file '{os.path.basename(self.yaml_path)}' is using schema_version 1 (legacy). "
                    f"In-memory upgrade applied: {'; '.join(migration_notes)}. "
                    f"Run 'okfgraph migrate-config' to permanently upgrade your project file."
                )
        else:
            self.data = raw_data

        self.schema_version: int = int(self.data.get("schema_version", CURRENT_SCHEMA_VERSION))

        # Root settings
        self.use_graphify = self.data.get("use_graphify", True)

        # Inputs
        inputs = self.data.get("inputs", {}) or {}

        # Inputs -> Business (legacy single-folder input, kept for full backward compatibility)
        business_inputs = inputs.get("business", {}) or {}
        self.business_docs_dir = self._resolve(business_inputs.get("business_docs_dir"))
        self.business_context = business_inputs.get("business_context", "You are an expert business analyst and software architect.")
        raw_mode = str(business_inputs.get("structuring_mode", "llm")).strip().lower()
        if raw_mode not in ("llm", "deterministic", "hybrid", "none"):
            self.config_warnings.append(
                f"Unknown inputs.business.structuring_mode '{raw_mode}'; falling back to 'llm'."
            )
            raw_mode = "llm"
        self.structuring_mode = raw_mode
        self.use_embeddings_for_structuring = bool(business_inputs.get("use_embeddings_for_structuring", True))

        # Inputs -> Documents (flexible 0..N document inputs with per-input path, description, structuring_mode)
        self.document_inputs: list[DocumentInput] = []
        raw_doc_inputs = inputs.get("documents")
        if isinstance(raw_doc_inputs, list):
            for idx, entry in enumerate(raw_doc_inputs):
                if not isinstance(entry, dict):
                    continue
                raw_path = entry.get("path")
                if not raw_path:
                    continue
                resolved_path = self._resolve(str(raw_path))
                if not resolved_path:
                    continue
                d_name = str(entry.get("name") or f"doc_input_{idx + 1}").strip()
                d_desc = str(entry.get("description") or "").strip()
                d_mode = str(entry.get("structuring_mode", "deterministic")).strip().lower()
                if d_mode not in ("llm", "deterministic", "hybrid", "none"):
                    self.config_warnings.append(
                        f"Unknown structuring_mode '{d_mode}' on inputs.documents[{idx}] ('{d_name}'); falling back to 'deterministic'."
                    )
                    d_mode = "deterministic"
                d_enabled = bool(entry.get("enabled", True))
                self.document_inputs.append(
                    DocumentInput(
                        name=d_name,
                        path=resolved_path,
                        description=d_desc,
                        structuring_mode=d_mode,
                        enabled=d_enabled,
                    )
                )
        elif self.business_docs_dir:
            # Backward-compatible synthesis from legacy inputs.business
            self.document_inputs.append(
                DocumentInput(
                    name="business",
                    path=self.business_docs_dir,
                    description=self.business_context,
                    structuring_mode=self.structuring_mode,
                    enabled=True,
                )
            )

        # If inputs.business didn't explicitly set structuring_mode, inherit from inputs.documents (default deterministic)
        if "structuring_mode" not in business_inputs:
            enabled_docs = [d for d in self.document_inputs if d.enabled]
            if enabled_docs:
                self.structuring_mode = enabled_docs[0].structuring_mode
            elif isinstance(raw_doc_inputs, list):
                self.structuring_mode = "deterministic"

        # Inputs -> Business -> Remote Document Sources
        self.document_sources: list[DocumentSourceConfig] = []
        raw_doc_sources = business_inputs.get("sources") or []
        if isinstance(raw_doc_sources, list):
            for idx, src in enumerate(raw_doc_sources):
                if not isinstance(src, dict):
                    continue
                d_name = str(src.get("name") or f"doc_source_{idx + 1}").strip()
                d_type = str(src.get("type") or "").strip().lower()
                d_enabled = bool(src.get("enabled", True))
                d_options = interpolate_env(
                    dict(src.get("options") or {}),
                    self.env,
                    self.config_warnings,
                )
                d_auth = interpolate_env(
                    dict(src.get("auth") or {}),
                    self.env,
                    self.config_warnings,
                )
                self.document_sources.append(
                    DocumentSourceConfig(
                        name=d_name,
                        type=d_type,
                        enabled=d_enabled,
                        options=d_options,
                        auth=d_auth,
                        project_folder=self.project_folder,
                    )
                )

        default_remote_dir = (
            os.path.join(self.business_docs_dir, "_remote")
            if self.business_docs_dir
            else self._resolve("inputs/business_docs/_remote")
        )
        self.remote_docs_dir = (
            self._resolve(business_inputs.get("remote_cache_dir"))
            if business_inputs.get("remote_cache_dir")
            else default_remote_dir
        )

        # Inputs -> Source Code
        source_code_inputs = inputs.get("source_code", {}) or {}
        self.source_code_repo = source_code_inputs.get("repository_path") # Usually absolute already, but we'll leave it as is if it's absolute
        if self.source_code_repo and not os.path.isabs(self.source_code_repo):
            self.source_code_repo = self._resolve(self.source_code_repo)
        self.file_extensions = source_code_inputs.get("file_extensions", [])
        self.source_code_branches = source_code_inputs.get("branches", [])

        # Cross-domain linking (graph/linker.py)
        linking_cfg = self.data.get("linking") or {}
        self.linking_max_links_per_node: int = int(linking_cfg.get("max_links_per_node", 8))
        self.linking_min_score: float = float(linking_cfg.get("min_score", 0.5))
        self.linking_scan_code_text: bool = bool(linking_cfg.get("scan_code_text", True))
        self.linking_max_commits: int = int(linking_cfg.get("max_commits", 5000))
        self.linking_max_commit_files: int = int(linking_cfg.get("max_commit_files", 50))

        # Inputs -> User Stories (legacy Jira paths)
        user_stories_inputs = inputs.get("user_stories", {}) or {}
        self.jira_tasks_dir = self._resolve(user_stories_inputs.get("tasks_dir"))
        self.jira_components_dir = self._resolve(user_stories_inputs.get("components_dir"))

        # Tickets configuration (new pluggable block + legacy jira synthesis)
        tickets_cfg = self.data.get("tickets") or inputs.get("tickets")
        self.ticket_sources: list[TicketSourceConfig] = []
        self.tickets_scan_git_log: bool = False

        if isinstance(tickets_cfg, dict):
            raw_out_dir = tickets_cfg.get("output_dir", "inputs/tickets")
            self.tickets_dir = self._resolve(raw_out_dir)
            self.tickets_scan_git_log = bool(tickets_cfg.get("scan_git_log", False))
            raw_sources = tickets_cfg.get("sources") or []
            if isinstance(raw_sources, list):
                for idx, src in enumerate(raw_sources):
                    if not isinstance(src, dict):
                        continue
                    s_name = str(src.get("name") or f"source_{idx + 1}").strip()
                    s_type = str(src.get("type") or "").strip().lower()
                    s_enabled = bool(src.get("enabled", True))
                    s_options = interpolate_env(
                        dict(src.get("options") or {}),
                        self.env,
                        self.config_warnings,
                    )
                    s_auth = interpolate_env(
                        dict(src.get("auth") or {}),
                        self.env,
                        self.config_warnings,
                    )
                    s_mapping = dict(src.get("mapping") or {})
                    s_key_pattern = src.get("key_pattern")
                    raw_extra = src.get("extra_tickets") or []
                    s_extra_tickets = (
                        [str(k).strip() for k in raw_extra if str(k).strip()]
                        if isinstance(raw_extra, list)
                        else []
                    )
                    s_follow_links = bool(src.get("follow_links", False))
                    s_follow_depth = max(1, int(src.get("follow_links_depth", 1) or 1))
                    raw_allowed = src.get("allowed_external_projects") or []
                    s_allowed_ext = (
                        [str(p).strip() for p in raw_allowed if str(p).strip()]
                        if isinstance(raw_allowed, list)
                        else []
                    )
                    self.ticket_sources.append(
                        TicketSourceConfig(
                            name=s_name,
                            type=s_type,
                            enabled=s_enabled,
                            options=s_options,
                            auth=s_auth,
                            mapping=s_mapping,
                            key_pattern=str(s_key_pattern) if s_key_pattern else None,
                            project_folder=self.project_folder,
                            extra_tickets=s_extra_tickets,
                            follow_links=s_follow_links,
                            follow_links_depth=s_follow_depth,
                            allowed_external_projects=s_allowed_ext,
                        )
                    )
        else:
            self.tickets_dir = self._resolve("inputs/tickets")
            if self.jira_url and self.jira_project_key:
                s_options = interpolate_env(
                    {
                        "url": self.jira_url,
                        "project_key": self.jira_project_key,
                    },
                    self.env,
                    self.config_warnings,
                )
                s_auth = interpolate_env(
                    {
                        "email": "${JIRA_EMAIL}",
                        "token": "${JIRA_API_TOKEN}",
                    },
                    self.env,
                    self.config_warnings,
                )
                self.ticket_sources.append(
                    TicketSourceConfig(
                        name="main",
                        type="jira",
                        enabled=True,
                        options=s_options,
                        auth=s_auth,
                        mapping={},
                        key_pattern=None,
                        project_folder=self.project_folder,
                    )
                )

        # Resolve canonical ticket/project base_url from configuration
        raw_base_url = self.data.get("base_url")
        if not raw_base_url:
            for src in self.ticket_sources:
                if src.enabled and src.options.get("url"):
                    raw_base_url = src.options.get("url")
                    break
        if not raw_base_url:
            raw_base_url = self.jira_url or "https://example.atlassian.net"
        self.base_url = str(raw_base_url).rstrip("/")

        # Documentation
        self.documentation_list = []
        self.concept_priorities = {"critical": [], "high": [], "medium": [], "low": []}
        self.concept_to_relevance = {} # concept_id -> relevance tier
        self.doc_wiki_settings = {}
        self.sidepanel_groups = []  # list of group dicts sorted by priority
        self.topic_to_group = {}    # topic_name (lower) -> group dict

        # Can be defined at root 'documentation:' or under 'inputs.documentation:'
        doc_cfg = self.data.get("documentation") or inputs.get("documentation", [])

        # Documentation folder
        doc_folder = None
        if isinstance(doc_cfg, dict):
            doc_folder = doc_cfg.get("folder") or doc_cfg.get("docs_dir")

        if isinstance(doc_cfg, dict):
            # Sources / paths
            sources = doc_cfg.get("sources") or doc_cfg.get("paths") or doc_cfg.get("files") or []
            if isinstance(sources, str):
                sources = [sources]
            for doc_path in sources:
                resolved = self._resolve(doc_path)
                if resolved:
                    self.documentation_list.append(resolved)

            # Wiki settings
            self.doc_wiki_settings = doc_cfg.get("wiki", {})

            # ── Sidepanel groups (new structure) ──────────────────────────
            sidepanel_dict = doc_cfg.get("sidepanel", {})
            if isinstance(sidepanel_dict, dict):
                for group_key, group_cfg in sidepanel_dict.items():
                    if not isinstance(group_cfg, dict):
                        continue
                    sanitized_key = re.sub(r'[^a-zA-Z0-9_]', '_', group_key.strip().replace(" ", "_")).lower()
                    topics_raw = group_cfg.get("topics") or []
                    if not isinstance(topics_raw, list):
                        topics_raw = []
                    topics = [str(t).strip() for t in topics_raw if t and str(t).strip()]

                    group = {
                        "key": sanitized_key,
                        "title": group_cfg.get("title") or group_key.strip(),
                        "priority": int(group_cfg.get("priority", 99)),
                        "description": group_cfg.get("description") or "",
                        "topics": topics,
                    }
                    self.sidepanel_groups.append(group)

                    # Build reverse lookup: topic -> group
                    for topic_name in topics:
                        norm_topic = topic_name.lower().strip()
                        self.topic_to_group[norm_topic] = group
                        # Also index the sanitized version
                        sanitized_topic = re.sub(r'[^a-zA-Z0-9_]', '_', norm_topic)
                        self.topic_to_group[sanitized_topic] = group

                self.sidepanel_groups.sort(key=lambda g: g["priority"])

            # ── Legacy concepts grouped by relevance (backward compat) ───
            concepts_dict = doc_cfg.get("concepts", {})
            if isinstance(concepts_dict, dict):
                for tier, items in concepts_dict.items():
                    norm_tier = str(tier).lower().strip()
                    if norm_tier not in self.concept_priorities:
                        self.concept_priorities[norm_tier] = []
                    if isinstance(items, list):
                        for item in items:
                            if isinstance(item, str):
                                c_id = item.strip()
                                self.concept_priorities[norm_tier].append(c_id)
                                self.concept_to_relevance[c_id] = norm_tier
                                self.concept_to_relevance[c_id.lower().replace(" ", "_")] = norm_tier
                            elif isinstance(item, dict) and "id" in item:
                                c_id = str(item["id"]).strip()
                                self.concept_priorities[norm_tier].append(c_id)
                                self.concept_to_relevance[c_id] = norm_tier
                                self.concept_to_relevance[c_id.lower().replace(" ", "_")] = norm_tier

        elif isinstance(doc_cfg, (list, str)):
            doc_input = [doc_cfg] if isinstance(doc_cfg, str) else doc_cfg
            for doc_path in doc_input:
                resolved = self._resolve(doc_path)
                if resolved:
                    self.documentation_list.append(resolved)

        # Backward compatibility for business_docs_dir + remote document cache
        if self.business_docs_dir and self.business_docs_dir not in self.documentation_list:
            self.documentation_list.append(self.business_docs_dir)
        if (
            self.document_sources
            and self.remote_docs_dir
            and self.remote_docs_dir not in self.documentation_list
            and (not self.business_docs_dir or not os.path.abspath(self.remote_docs_dir).startswith(os.path.abspath(self.business_docs_dir)))
        ):
            self.documentation_list.append(self.remote_docs_dir)

        # Auto-discover README in source code repo
        if self.source_code_repo and os.path.isdir(self.source_code_repo):
            try:
                for filename in os.listdir(self.source_code_repo):
                    if filename.lower().startswith("readme") and filename.lower().endswith((".md", ".txt")):
                        readme_path = os.path.join(self.source_code_repo, filename)
                        if readme_path not in self.documentation_list:
                            self.documentation_list.append(readme_path)
            except OSError:
                pass

        # Artifacts & Documentation folder
        artifacts = self.data.get("artifacts", {}) or {}
        if not doc_folder:
            doc_folder = artifacts.get("markdown_docs_dir", "artifacts/markdown_docs")
        self.documentation_folder = self._resolve(doc_folder)
        self.extracted_text_dir = self._resolve(artifacts.get("extracted_text_dir", "artifacts/extracted_text"))
        self.extracted_code_dir = self._resolve(artifacts.get("extracted_code_dir", "artifacts/extracted_code"))
        self.graphify_output_dir = self._resolve(artifacts.get("graphify_output_dir", "artifacts/graphify-out"))
        self.structured_json_dir = self._resolve(artifacts.get("structured_json_dir", "artifacts/structured_json"))
        self.markdown_docs_dir = self.documentation_folder
        self.markdown_features_dir = self._resolve(artifacts.get("markdown_features_dir", "artifacts/markdown_features"))
        self.markdown_concepts_dir = self._resolve(artifacts.get("markdown_concepts_dir", "artifacts/markdown_concepts"))
        self.knowledge_base_json = self._resolve(artifacts.get("knowledge_base_json", "artifacts/knowledge_base.json"))
        self.knowledge_graph_json = self._resolve(artifacts.get("knowledge_graph_json", "artifacts/knowledge_graph.json"))
        self.html_site_dir = self._resolve(artifacts.get("html_site_dir", "artifacts/html_site"))

        # Export configuration
        export_cfg = self.data.get("export", {}) or {}
        self.export_version = export_cfg.get("version", "1.0.0")
        self.exported_html_dir = self._resolve(export_cfg.get("html_dir", "artifacts/exported_html"))
        self.exported_docx_dir = self._resolve(export_cfg.get("docx_dir", "artifacts/exported_docx"))
        self.docx_master_title = export_cfg.get("docx_master_title", f"{self.project_name} Documentation")
        self.export_theme = export_cfg.get("theme", "modern-dark")
        self.export_include_search = export_cfg.get("include_search", True)

    @property
    def has_tickets(self) -> bool:
        """True if at least one ticket source is configured and enabled."""
        return any(s.enabled for s in self.ticket_sources)

    def _resolve(self, path):
        if not path:
            return None
        if os.path.isabs(path):
            return path
        return os.path.abspath(os.path.join(self.project_folder, path))

    def _load_env(self):
        env_vars = {}
        # 1. Search candidate locations for global/root .env
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        for c in [os.getcwd(), repo_root]:
            global_env = os.path.join(c, ".env")
            if os.path.exists(global_env):
                with open(global_env, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            env_vars[k.strip()] = v.strip()
                break

        # 2. Load project .env (supercedes global)
        project_env = os.path.join(self.project_dir, ".env")
        if os.path.exists(project_env):
            with open(project_env, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        env_vars[k.strip()] = v.strip()

        return env_vars


def load_config(yaml_path):
    if not os.path.exists(yaml_path):
        print(f"[!] Error: Project configuration file not found: {yaml_path}")
        sys.exit(1)
    return ProjectConfig(yaml_path)
