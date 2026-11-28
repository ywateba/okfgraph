"""
Tests for project.yaml schema versioning and migration.
"""

from pathlib import Path
import pytest
import yaml

from okfgraph.cli import main
from okfgraph.core.config import (
    CURRENT_SCHEMA_VERSION,
    ProjectConfig,
    UnsupportedSchemaVersionError,
    load_config,
    migrate_project_config_dict,
    migrate_project_config_file,
)


def test_legacy_v1_config_in_memory_migration(tmp_path: Path):
    """Verify legacy v1 project.yaml is migrated in-memory to schema v2 with warnings."""
    legacy_yaml = tmp_path / "project.yaml"
    legacy_yaml.write_text(
        """
project_name: "Legacy Project"
jira:
  url: "https://legacy.atlassian.net"
  project_key: "LEG"
inputs:
  user_stories:
    tasks_dir: "inputs/jira_tasks"
  source_code:
    repository: "src/repo"
""",
        encoding="utf-8",
    )

    cfg = load_config(str(legacy_yaml))
    assert cfg.raw_schema_version == 1
    assert cfg.is_legacy_schema is True
    assert cfg.schema_version == CURRENT_SCHEMA_VERSION
    assert any("schema_version 1 (legacy)" in w for w in cfg.config_warnings)

    # Jira source was synthesized into ticket_sources
    assert len(cfg.ticket_sources) == 1
    src = cfg.ticket_sources[0]
    assert src.name == "main"
    assert src.type == "jira"
    assert src.options["url"] == "https://legacy.atlassian.net"
    assert src.options["project_key"] == "LEG"

    # Source code repository was consolidated
    assert cfg.source_code_repo is not None
    assert cfg.source_code_repo.endswith("src/repo") or cfg.source_code_repo.endswith("src\\repo")


def test_schema_v2_config_loads_directly(tmp_path: Path):
    """Verify schema v2 project.yaml loads directly without legacy migration warnings."""
    v2_yaml = tmp_path / "project.yaml"
    v2_yaml.write_text(
        """
schema_version: 2
project_name: "V2 Project"
tickets:
  sources:
    - name: gh
      type: github
      options:
        owner: "org"
        repo: "repo"
""",
        encoding="utf-8",
    )

    cfg = load_config(str(v2_yaml))
    assert cfg.raw_schema_version == 2
    assert cfg.is_legacy_schema is False
    assert cfg.schema_version == 2
    assert not any("schema_version 1" in w for w in cfg.config_warnings)
    assert len(cfg.ticket_sources) == 1
    assert cfg.ticket_sources[0].type == "github"


def test_future_schema_version_raises_error(tmp_path: Path):
    """Verify future schema versions raise UnsupportedSchemaVersionError."""
    future_yaml = tmp_path / "project.yaml"
    future_yaml.write_text(
        """
schema_version: 99
project_name: "Future Project"
""",
        encoding="utf-8",
    )

    with pytest.raises(UnsupportedSchemaVersionError) as exc_info:
        load_config(str(future_yaml))
    assert "schema_version 99" in str(exc_info.value)


def test_migrate_project_config_file(tmp_path: Path):
    """Verify migrate_project_config_file writes upgraded file and creates backup."""
    legacy_file = tmp_path / "project.yaml"
    legacy_file.write_text(
        """
project_name: "Test Migration"
jira:
  url: "https://test.atlassian.net"
  project_key: "TEST"
inputs:
  user_stories:
    tasks_dir: "inputs/jira_tasks"
  source_code:
    repository: "code"
""",
        encoding="utf-8",
    )

    changes, backup = migrate_project_config_file(str(legacy_file), backup=True)
    assert len(changes) >= 3
    assert backup is not None
    assert Path(backup).exists()

    with open(legacy_file, "r", encoding="utf-8") as f:
        migrated = yaml.safe_load(f)

    assert migrated["schema_version"] == 2
    assert "jira" not in migrated
    assert "tickets" in migrated
    assert migrated["tickets"]["sources"][0]["type"] == "jira"
    assert "user_stories" not in migrated.get("inputs", {})
    assert migrated["inputs"]["source_code"]["repository_path"] == "code"


def test_cli_migrate_config_command(tmp_path: Path, capsys):
    """Verify 'okfgraph migrate-config' CLI command runs cleanly."""
    cfg_file = tmp_path / "project.yaml"
    cfg_file.write_text(
        """
project_name: "CLI Test"
jira:
  url: "https://cli.atlassian.net"
  project_key: "CLI"
""",
        encoding="utf-8",
    )

    # 1. Dry run
    res = main(["migrate-config", str(cfg_file), "--dry-run"])
    assert res == 0
    out = capsys.readouterr().out
    assert "[Dry Run]" in out
    assert "schema_version: 2" in out

    # File still at v1
    assert "schema_version" not in cfg_file.read_text(encoding="utf-8")

    # 2. Actual migration
    res = main(["migrate-config", str(cfg_file)])
    assert res == 0
    out = capsys.readouterr().out
    assert "Successfully migrated configuration" in out
    assert (tmp_path / "project.yaml.bak").exists()

    # 3. Running again reports already up-to-date
    res = main(["migrate-config", str(cfg_file)])
    assert res == 0
    out = capsys.readouterr().out
    assert "already up-to-date" in out

