"""Tests for interactive and non-interactive `okfgraph init` schema-v2 wizard."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from okfgraph.cli import cmd_init
from okfgraph.core.config import load_config


def test_init_non_interactive_generates_valid_v2_schema_and_mcp_default(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")

    target = tmp_path / "project.yaml"
    args = Namespace(name="Alpha Engine", path=str(target), force=True, yes=True, interactive=False)
    rc = cmd_init(args)
    assert rc == 0
    assert target.is_file()

    cfg = load_config(str(target))
    assert cfg.schema_version == 2
    assert cfg.project_name == "Alpha Engine"
    assert len(cfg.document_inputs) == 2
    assert {d.name for d in cfg.document_inputs} == {"overview", "docs"}
    assert all(d.structuring_mode == "deterministic" for d in cfg.document_inputs)

    llm_cfg = json.loads((tmp_path / "llm_config.json").read_text(encoding="utf-8"))
    assert llm_cfg["active_provider"] == "mcp"
    assert llm_cfg["enforce_mcp_only"] is True


def test_init_interactive_wizard_builds_multi_input_and_github_tickets(tmp_path: Path):
    target = tmp_path / "project.yaml"
    answers = iter([
        "Nova Platform",            # 1. Project name
        "y",                        # 2. Index source code?
        "./backend",                #    Source code path
        ".py, .go",                 #    Extensions
        "develop",                  #    Branch
        "y",                        # 3. Add a document input?
        "rfcs",                     #    Input #1 name
        "docs/rfcs",                #    Input #1 path
        "Architecture RFCs",        #    Input #1 description
        "deterministic",            #    Input #1 mode
        "y",                        #    Add another document input?
        "runbooks",                 #    Input #2 name
        "docs/runbooks",            #    Input #2 path
        "SRE playbooks",            #    Input #2 description
        "none",                     #    Input #2 mode
        "n",                        #    Add another document input?
        "github",                   # 4. Ticket connector
        "acme",                     #    GitHub owner
        "nova",                     #    GitHub repo
        "ollama",                   # 5. Active LLM provider
    ])

    args = Namespace(name=None, path=str(target), force=True, yes=False, interactive=True)
    rc = cmd_init(args, input_fn=lambda _p: next(answers))
    assert rc == 0

    cfg = load_config(str(target))
    assert cfg.schema_version == 2
    assert cfg.project_name == "Nova Platform"
    assert cfg.file_extensions == [".py", ".go"]
    assert len(cfg.document_inputs) == 2
    assert cfg.document_inputs[0].name == "rfcs"
    assert cfg.document_inputs[0].structuring_mode == "deterministic"
    assert cfg.document_inputs[1].name == "runbooks"
    assert cfg.document_inputs[1].structuring_mode == "none"

    assert len(cfg.ticket_sources) == 1
    assert cfg.ticket_sources[0].type == "github"
    assert cfg.ticket_sources[0].options["owner"] == "acme"
    assert cfg.ticket_sources[0].options["repo"] == "nova"

    llm_cfg = json.loads((tmp_path / "llm_config.json").read_text(encoding="utf-8"))
    assert llm_cfg["active_provider"] == "ollama"
    assert llm_cfg["enforce_mcp_only"] is False
