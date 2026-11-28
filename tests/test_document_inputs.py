"""Tests for flexible multi-input `inputs.documents` configuration, extraction, and per-input structuring."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from okfgraph.core.config import load_config
from okfgraph.ingestion.business import extractor, structurer


def test_config_parses_multiple_document_inputs_and_code_only_empty_list(tmp_path: Path):
    proj_multi = tmp_path / "project_multi.yaml"
    proj_multi.write_text(
        """
schema_version: 2
project_name: "Multi Input Demo"
project_folder: "."
inputs:
  source_code:
    repository_path: "./src"
    file_extensions: [".py"]
  documents:
    - name: "architecture"
      path: "docs/arch"
      description: "Architecture RFCs and ADRs"
      structuring_mode: "deterministic"
    - name: "notes"
      path: "docs/notes.md"
      description: "Raw scratch notes"
      structuring_mode: "none"
    - name: "disabled_one"
      path: "docs/old"
      enabled: false
""",
        encoding="utf-8",
    )
    cfg = load_config(str(proj_multi))
    assert cfg.structuring_mode == "deterministic"
    assert len(cfg.document_inputs) == 3
    assert cfg.document_inputs[0].name == "architecture"
    assert cfg.document_inputs[0].structuring_mode == "deterministic"
    assert cfg.document_inputs[0].description == "Architecture RFCs and ADRs"
    assert cfg.document_inputs[1].structuring_mode == "none"
    assert cfg.document_inputs[2].enabled is False

    # Code-only project with zero document inputs
    proj_code_only = tmp_path / "project_code_only.yaml"
    proj_code_only.write_text(
        """
schema_version: 2
project_name: "Code Only"
project_folder: "."
inputs:
  source_code:
    repository_path: "./src"
    file_extensions: [".py"]
  documents: []
""",
        encoding="utf-8",
    )
    cfg_code = load_config(str(proj_code_only))
    assert cfg_code.document_inputs == []


def test_config_legacy_inputs_business_synthesizes_document_input(tmp_path: Path):
    proj = tmp_path / "legacy.yaml"
    proj.write_text(
        """
schema_version: 2
project_name: "Legacy Business"
project_folder: "."
inputs:
  business:
    business_docs_dir: "docs/biz"
    business_context: "Legacy context"
    structuring_mode: "deterministic"
""",
        encoding="utf-8",
    )
    cfg = load_config(str(proj))
    assert len(cfg.document_inputs) == 1
    assert cfg.document_inputs[0].name == "business"
    assert cfg.document_inputs[0].description == "Legacy context"
    assert cfg.document_inputs[0].structuring_mode == "deterministic"


def test_extractor_and_structurer_respect_per_input_structuring_mode(tmp_path: Path, monkeypatch):
    arch_dir = tmp_path / "docs" / "arch"
    arch_dir.mkdir(parents=True)
    (arch_dir / "design.md").write_text(
        "# Order Allocation Policy\n\nOrders must never exceed warehouse capacity limit.\n",
        encoding="utf-8",
    )
    raw_file = tmp_path / "README.md"
    raw_file.write_text("# Raw Readme\n\nJust an intro file.\n", encoding="utf-8")

    proj = tmp_path / "project.yaml"
    proj.write_text(
        f"""
schema_version: 2
project_name: "Per-Input Mode Test"
project_folder: "{tmp_path.as_posix()}"
inputs:
  business:
    use_embeddings_for_structuring: false
  documents:
    - name: "architecture"
      path: "docs/arch"
      description: "Core architecture rules"
      structuring_mode: "deterministic"
    - name: "readme_raw"
      path: "README.md"
      description: "Do not structure"
      structuring_mode: "none"
artifacts:
  extracted_text_dir: "artifacts/extracted_text"
  structured_json_dir: "artifacts/structured_json"
  knowledge_graph_json: "artifacts/kg.json"
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "argv", ["extractor", "--project", str(proj)])
    extractor.main()

    design_meta = json.loads((tmp_path / "artifacts" / "extracted_text" / "design.meta.json").read_text(encoding="utf-8"))
    readme_meta = json.loads((tmp_path / "artifacts" / "extracted_text" / "README.meta.json").read_text(encoding="utf-8"))
    assert design_meta["input_name"] == "architecture"
    assert design_meta["structuring_mode"] == "deterministic"
    assert readme_meta["input_name"] == "readme_raw"
    assert readme_meta["structuring_mode"] == "none"

    monkeypatch.setattr(sys, "argv", ["structurer", "--project", str(proj)])
    structurer.main()

    design_json = tmp_path / "artifacts" / "structured_json" / "design.json"
    readme_json = tmp_path / "artifacts" / "structured_json" / "README.json"
    assert design_json.is_file()
    assert not readme_json.exists()  # skipped because structuring_mode == "none"

    parsed = json.loads(design_json.read_text(encoding="utf-8"))
    assert parsed["input_source"] == "architecture"
