from unittest.mock import MagicMock, patch
import pytest

from okfgraph.core.config import ProjectConfig
from okfgraph.tickets.base import ConnectorError, TicketConnector
from okfgraph.tickets.model import Ticket
from okfgraph.tickets.registry import (
    get_connector,
    list_connectors,
    register_connector,
    unregister_connector,
)


def test_relative_project_folder_resolves_against_yaml_dir(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "project.yaml").write_text('project_name: "Demo"\nproject_folder: "."\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    cfg = ProjectConfig(str(project / "project.yaml"))
    assert cfg.project_folder == str(project)
    assert cfg.knowledge_graph_json.startswith(str(project))


def test_config_interpolation_and_new_tickets_block(tmp_path):
    (tmp_path / ".env").write_text("MY_TOKEN=secret123\n", encoding="utf-8")
    yaml_content = """
project_name: "Demo"
tickets:
  output_dir: "custom_tickets"
  scan_git_log: true
  sources:
    - name: main
      type: jira
      enabled: true
      options:
        url: "${JIRA_URL:-https://fallback.atlassian.net}"
        project_key: "DEMO"
      auth:
        email: "${MISSING_EMAIL}"
        token: "${MY_TOKEN}"
"""
    yaml_file = tmp_path / "project.yaml"
    yaml_file.write_text(yaml_content, encoding="utf-8")

    cfg = ProjectConfig(str(yaml_file))
    assert cfg.has_tickets is True
    assert cfg.tickets_scan_git_log is True
    assert cfg.tickets_dir.endswith("custom_tickets")
    assert len(cfg.ticket_sources) == 1
    src = cfg.ticket_sources[0]
    assert src.options["url"] == "https://fallback.atlassian.net"
    assert src.auth["token"] == "secret123"
    assert src.auth["email"] == ""
    assert any("MISSING_EMAIL" in w for w in cfg.config_warnings)


def test_legacy_jira_synthesis(tmp_path):
    (tmp_path / ".env").write_text(
        "JIRA_EMAIL=user@example.com\nJIRA_API_TOKEN=tok456\n", encoding="utf-8"
    )
    yaml_content = """
project_name: "Legacy Project"
jira:
  url: "https://legacy.atlassian.net"
  project_key: "LEG"
inputs:
  user_stories:
    tasks_dir: "inputs/jira_tasks"
"""
    yaml_file = tmp_path / "project.yaml"
    yaml_file.write_text(yaml_content, encoding="utf-8")

    cfg = ProjectConfig(str(yaml_file))
    assert cfg.jira_url == "https://legacy.atlassian.net"
    assert cfg.jira_project_key == "LEG"
    assert cfg.has_tickets is True
    assert len(cfg.ticket_sources) == 1
    src = cfg.ticket_sources[0]
    assert src.name == "main"
    assert src.type == "jira"
    assert src.options["url"] == "https://legacy.atlassian.net"
    assert src.options["project_key"] == "LEG"
    assert src.auth["email"] == "user@example.com"
    assert src.auth["token"] == "tok456"


def test_registry_unknown_type_and_runtime_registration():
    with pytest.raises(ConnectorError, match="Unknown ticket connector type 'nonexistent'"):
        get_connector({"name": "bad", "type": "nonexistent"})

    class DummyConnector(TicketConnector):
        type_name = "dummy"

        def iter_tickets(self, since=None):
            yield Ticket(source=self.source_name, system="dummy", key="D-1", title="Hi")

    register_connector("dummy", DummyConnector)
    try:
        assert "dummy" in list_connectors()
        conn = get_connector({"name": "test_src", "type": "dummy"})
        assert isinstance(conn, DummyConnector)
        assert list(conn.iter_tickets())[0].key == "D-1"
    finally:
        unregister_connector("dummy")


def test_registry_entrypoint_discovery():
    class EpConnector(TicketConnector):
        type_name = "redmine_ep"

        def iter_tickets(self, since=None):
            return iter([])

    fake_ep = MagicMock()
    fake_ep.name = "redmine_ep"
    fake_ep.load.return_value = EpConnector

    with patch("importlib.metadata.entry_points", return_value=[fake_ep]):
        connectors = list_connectors()
        assert "redmine_ep" in connectors
        conn = get_connector({"name": "rm", "type": "redmine_ep"})
        assert isinstance(conn, EpConnector)


def test_registry_local_python_class(tmp_path):
    mod_file = tmp_path / "my_custom_tickets.py"
    mod_file.write_text(
        """
from okfgraph.tickets.base import TicketConnector
from okfgraph.tickets.model import Ticket

class CustomTracker(TicketConnector):
    type_name = "custom"
    def iter_tickets(self, since=None):
        yield Ticket(source=self.source_name, system="custom", key="C-99", title="From Local Class")
""",
        encoding="utf-8",
    )

    cfg_dict = {
        "name": "local_src",
        "type": "python",
        "options": {"class": "my_custom_tickets:CustomTracker"},
    }

    # Blocked by default unless explicitly opted in
    with pytest.raises(ConnectorError):
        get_connector(cfg_dict, project_folder=str(tmp_path))

    conn = get_connector(
        cfg_dict,
        project_folder=str(tmp_path),
        allow_python_plugins=True,
    )
    items = list(conn.iter_tickets())
    assert len(items) == 1
    assert items[0].key == "C-99"
