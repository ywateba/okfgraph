from datetime import datetime, timezone
from okfgraph.core.config import ProjectConfig
from okfgraph.tickets.base import ConnectorError, TicketConnector
from okfgraph.tickets.model import Component, Ticket
from okfgraph.tickets.registry import register_connector, unregister_connector
from okfgraph.tickets.store import TicketStore
from okfgraph.tickets.sync import main as sync_main, sync_project_tickets


def test_sync_end_to_end_and_incremental_cursor(tmp_path):
    received_since = []

    class FakeMemConnector(TicketConnector):
        type_name = "fakemem"

        def iter_tickets(self, since=None):
            received_since.append(since)
            t1 = Ticket(
                source=self.source_name,
                system="fakemem",
                key="FM-1",
                title="First",
                updated="2025-03-01T10:00:00Z",
            )
            t2 = Ticket(
                source=self.source_name,
                system="fakemem",
                key="FM-2",
                title="Second",
                updated="2025-03-05T12:00:00Z",
            )
            for t in (t1, t2):
                if since is None or (t.updated and t.updated >= since):
                    yield t

        def list_components(self):
            return [Component(source=self.source_name, id="c1", name="Engine")]

    register_connector("fakemem", FakeMemConnector)
    try:
        yaml_path = tmp_path / "project.yaml"
        yaml_path.write_text(
            """
project_name: "SyncTest"
tickets:
  output_dir: "inputs/tickets"
  sources:
    - name: mem
      type: fakemem
""",
            encoding="utf-8",
        )

        # First run: full sync (since=None)
        rc = sync_main(["--project", str(yaml_path)])
        assert rc == 0
        assert received_since == [None]

        store = TicketStore(str(tmp_path / "inputs" / "tickets"))
        assert set(store.load_all().keys()) == {"FM-1", "FM-2"}
        assert len(store.load_components("mem")) == 1
        state = store.get_state("mem")
        assert state["last_updated"] == "2025-03-05T12:00:00+00:00"

        # Second run: incremental sync uses cursor
        rc2 = sync_main(["--project", str(yaml_path)])
        assert rc2 == 0
        assert received_since[-1] == datetime(2025, 3, 5, 12, 0, 0, tzinfo=timezone.utc)

        # Third run with --full resets since to None
        rc3 = sync_main(["--project", str(yaml_path), "--full"])
        assert rc3 == 0
        assert received_since[-1] is None
    finally:
        unregister_connector("fakemem")


def test_sync_failing_source_does_not_abort_others(tmp_path):
    class GoodConnector(TicketConnector):
        type_name = "good_conn"

        def iter_tickets(self, since=None):
            yield Ticket(source=self.source_name, system="good", key="G-1", title="Good")

    class BadConnector(TicketConnector):
        type_name = "bad_conn"

        def iter_tickets(self, since=None):
            raise ConnectorError("API down")

    register_connector("good_conn", GoodConnector)
    register_connector("bad_conn", BadConnector)
    try:
        yaml_path = tmp_path / "project.yaml"
        yaml_path.write_text(
            """
project_name: "MultiSync"
tickets:
  output_dir: "inputs/tickets"
  sources:
    - name: failing_one
      type: bad_conn
    - name: healthy_one
      type: good_conn
""",
            encoding="utf-8",
        )
        cfg = ProjectConfig(str(yaml_path))
        rc = sync_project_tickets(cfg)
        assert rc == 1

        store = TicketStore(str(tmp_path / "inputs" / "tickets"))
        loaded = store.load_all()
        assert "G-1" in loaded
    finally:
        unregister_connector("good_conn")
        unregister_connector("bad_conn")
