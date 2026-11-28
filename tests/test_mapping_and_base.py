from unittest.mock import MagicMock, patch
import pytest
import requests

from okfgraph.tickets.base import ConnectorError, HttpMixin, TicketConnector
from okfgraph.tickets.mapping import FieldMapping, get_path, normalize_status, normalize_type


def test_normalize_status_and_type_defaults():
    assert normalize_status("Closed") == "done"
    assert normalize_status("Released") == "done"
    assert normalize_status("In Progress") == "in_progress"
    assert normalize_status("Code Review") == "in_progress"
    assert normalize_status("Backlog") == "todo"
    assert normalize_status("Won't Do") == "cancelled"
    assert normalize_status("Mystery State") == "other"
    assert normalize_status(None) == "other"

    assert normalize_type("Epic") == "epic"
    assert normalize_type("User Story") == "story"
    assert normalize_type("Technical Task") == "task"
    assert normalize_type("Defect") == "bug"
    assert normalize_type("Sub-task") == "subtask"
    assert normalize_type("CustomType") == "other"


def test_field_mapping_overrides_and_get_path():
    mapping = FieldMapping.from_dict(
        {
            "status": {
                "done": ["Shipped to Plant"],
                "in_progress": ["Awaiting Planner Signoff"],
            },
            "type": {
                "epic": ["Macro Stream"],
            },
            "fields": {
                "parent_key": "fields.customfield_10014",
                "title": "nested.items.0.headline",
            },
            "extra": {
                "points": "fields.customfield_10020",
            },
        }
    )

    assert mapping.normalize_status("shipped to plant") == "done"
    assert mapping.normalize_status("Awaiting Planner Signoff") == "in_progress"
    assert mapping.normalize_type("Macro Stream") == "epic"

    payload = {
        "fields": {
            "customfield_10014": "FP-999",
            "customfield_10020": 8,
        },
        "nested": {
            "items": [{"headline": "First item title"}],
        },
    }
    assert get_path(payload, "nested.items.0.headline") == "First item title"
    assert get_path(payload, "nested.items.5.headline", "fallback") == "fallback"
    assert mapping.extract_field(payload, "parent_key") == "FP-999"
    assert mapping.extract_field(payload, "title") == "First item title"
    assert mapping.extract_extra(payload) == {"points": 8}


def test_http_mixin_retry_on_429_and_500():
    class DummyClient(HttpMixin):
        pass

    client = DummyClient()
    client._init_http({"max_retries": 3, "backoff_base": 0.01})

    resp_429 = MagicMock(status_code=429, headers={"Retry-After": "0.01"})
    resp_502 = MagicMock(status_code=502, headers={})
    resp_200 = MagicMock(status_code=200, headers={})

    client.session.request = MagicMock(side_effect=[resp_429, resp_502, resp_200])

    with patch("time.sleep") as mock_sleep:
        r = client.get_with_retry("https://example.test/api")
        assert r.status_code == 200
        assert client.session.request.call_count == 3
        assert mock_sleep.call_count == 2


def test_http_mixin_raises_connector_error_on_network_failure():
    class DummyClient(HttpMixin):
        pass

    client = DummyClient()
    client._init_http({"max_retries": 2, "backoff_base": 0.01})
    client.session.request = MagicMock(side_effect=requests.exceptions.ConnectionError("boom"))

    with patch("time.sleep"):
        with pytest.raises(ConnectorError, match="failed after 2 attempts"):
            client.get_with_retry("https://example.test/api")
