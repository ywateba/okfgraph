import os
import shutil
import tempfile
import pytest
import yaml

from okfgraph.core.config import ProjectConfig
from okfgraph.docs.export.html import DocManifest, export_html_portal


@pytest.fixture
def temp_project(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    artifacts_dir = project_dir / "artifacts"
    artifacts_dir.mkdir()
    docs_dir = artifacts_dir / "markdown_docs"
    docs_dir.mkdir()
    features_dir = artifacts_dir / "markdown_features"
    features_dir.mkdir()
    concepts_dir = artifacts_dir / "markdown_concepts"
    concepts_dir.mkdir()

    # Create dummy feature and concept files (should NOT be exported)
    (features_dir / "feat_ignored.md").write_text("# Feature Doc\nThis should be ignored.", encoding="utf-8")
    (concepts_dir / "concept_ignored.md").write_text("# Concept Doc\nThis should be ignored.", encoding="utf-8")

    # Create documentation files in docs_dir
    # 1. Tagged document matching sidepanel group
    (docs_dir / "kpi_doc.md").write_text(
        "---\ntag: KPIs\n---\n# KPI Overview\nDetails on KPIs.\n",
        encoding="utf-8"
    )

    # 2. Untagged document -> should default to General
    (docs_dir / "general_doc.md").write_text(
        "# General Architecture\nArchitecture notes without tag.\n",
        encoding="utf-8"
    )

    # 3. Document with custom tag not in sidepanel -> should create custom group
    (docs_dir / "custom_doc.md").write_text(
        "---\ncategory: Security\n---\n# Security Guide\nSecurity principles.\n",
        encoding="utf-8"
    )

    # project.yaml without topics
    config_dict = {
        "project_name": "Test Project",
        "schema_version": 2,
        "inputs": {
            "source_code": {
                "repository_path": str(project_dir),
            },
            "documentation": {
                "folder": str(docs_dir),
                "sidepanel": {
                    "General": {
                        "title": "General Architecture",
                        "priority": 0,
                        "description": "General domain architecture",
                    },
                    "KPIs": {
                        "title": "KPIs",
                        "priority": 1,
                        "description": "Key performance indicators",
                    },
                },
            },
        },
        "artifacts": {
            "markdown_docs_dir": str(docs_dir),
            "markdown_features_dir": str(features_dir),
            "markdown_concepts_dir": str(concepts_dir),
            "html_site_dir": str(artifacts_dir / "html_site"),
        },
        "export": {
            "version": "2.0.0",
            "html_dir": str(artifacts_dir / "exported_html"),
            "theme": "modern-dark",
            "include_search": True,
        },
    }

    yaml_path = project_dir / "project.yaml"
    with open(yaml_path, "w", encoding="utf-8") as f:
        yaml.dump(config_dict, f)

    return ProjectConfig(str(yaml_path))


def test_sidepanel_groups_without_topics_parsed(temp_project):
    groups = temp_project.sidepanel_groups
    assert len(groups) == 2
    titles = [g["title"] for g in groups]
    assert "General Architecture" in titles
    assert "KPIs" in titles


def test_collect_docs_scopes_to_docs_dir_and_categorizes(temp_project):
    manifest = DocManifest(temp_project)
    docs = manifest.collect_docs()

    # Features and concepts must NOT be present
    filenames = [d["filename"] for d in docs]
    assert "feat_ignored.md" not in filenames
    assert "concept_ignored.md" not in filenames

    # Only documents in markdown_docs_dir should be collected
    assert "kpi_doc.md" in filenames
    assert "general_doc.md" in filenames
    assert "custom_doc.md" in filenames
    assert len(docs) == 3

    # Check categorization
    doc_map = {d["filename"]: d for d in docs}
    
    # Tagged with KPIs -> matches KPIs sidepanel group
    assert doc_map["kpi_doc.md"]["category"] == "KPIs"
    assert doc_map["kpi_doc.md"]["group_key"] == "kpis"

    # Untagged -> defaults to General
    assert doc_map["general_doc.md"]["category"] == "General Architecture" or doc_map["general_doc.md"]["category"] == "General"
    assert doc_map["general_doc.md"]["group_key"] == "general"

    # Custom category "Security" -> dynamically registered
    assert doc_map["custom_doc.md"]["category"] == "Security"
    assert doc_map["custom_doc.md"]["group_key"] == "security"


def test_export_html_portal_runs_successfully(temp_project):
    out_dir = export_html_portal(temp_project)
    assert os.path.exists(out_dir)
    assert os.path.exists(os.path.join(out_dir, "index.html"))
    assert os.path.exists(os.path.join(out_dir, "assets", "search_index.js"))

    # Feature and concept files should not exist in output
    assert not os.path.exists(os.path.join(out_dir, "features"))
    assert not os.path.exists(os.path.join(out_dir, "other_concepts"))

