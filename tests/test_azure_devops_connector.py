from unittest.mock import MagicMock
from okfgraph.tickets.connectors.azure_devops import AzureDevOpsConnector
from tests.connector_contract import assert_connector_contract


def test_azure_devops_connector_contract_and_features():
    org = "acme-org"
    base_api_url = f"https://dev.azure.com/{org}/_apis/wit/workItems"

    def make_conn():
        conn = AzureDevOpsConnector(
            source_name="ado",
            options={"organization": org, "project": "FreshPlanner"},
            auth={"token": "ado_pat_secret"},
        )

        wiql_resp = MagicMock(
            status_code=200,
            json=lambda: {"workItems": [{"id": 1001}, {"id": 1002}]},
        )
        batch_resp = MagicMock(
            status_code=200,
            json=lambda: {
                "value": [
                    {
                        "id": 1001,
                        "fields": {
                            "System.Title": "Safety stock target calculation",
                            "System.Description": "<p>Compute <strong>safety stock</strong> per hub.</p>",
                            "System.WorkItemType": "User Story",
                            "System.State": "Resolved",
                            "Microsoft.VSTS.Common.Priority": 1,
                            "System.AssignedTo": {"displayName": "Marco Bianchi"},
                            "System.CreatedBy": {"displayName": "Elena Rossi"},
                            "System.Tags": "fair-share; inventory",
                            "System.AreaPath": "FreshPlanner\\Fair Share",
                            "System.IterationPath": "FreshPlanner\\Release 1.0",
                            "System.CommentCount": 1,
                            "System.CreatedDate": "2025-03-01T08:00:00Z",
                            "System.ChangedDate": "2025-03-02T12:00:00Z",
                        },
                        "relations": [
                            {
                                "rel": "System.LinkTypes.Hierarchy-Reverse",
                                "url": f"{base_api_url}/1000",
                            },
                            {
                                "rel": "System.LinkTypes.Dependency-Forward",
                                "url": f"{base_api_url}/1002",
                            },
                        ],
                    },
                    {
                        "id": 1002,
                        "fields": {
                            "System.Title": "Fix negative stock alert",
                            "System.Description": "Alert triggered erroneously.",
                            "System.WorkItemType": "Bug",
                            "System.State": "Active",
                            "System.CommentCount": 0,
                            "System.CreatedDate": "2025-03-03T08:00:00Z",
                            "System.ChangedDate": "2025-03-04T15:00:00Z",
                        },
                    },
                ]
            },
        )
        comments_resp = MagicMock(
            status_code=200,
            json=lambda: {
                "comments": [
                    {
                        "createdBy": {"displayName": "Luca"},
                        "createdDate": "2025-03-02T10:00:00Z",
                        "text": "<p>Tested on staging.</p>",
                    }
                ]
            },
        )

        def fake_request(method, url, **kwargs):
            if "wiql" in url:
                return wiql_resp
            if "workitemsbatch" in url:
                return batch_resp
            if "comments" in url:
                return comments_resp
            return MagicMock(status_code=200, json=lambda: {})

        conn.session.request = MagicMock(side_effect=fake_request)
        return conn

    tickets = assert_connector_contract(make_conn, expected_min_count=2)
    t1 = tickets[0]
    assert t1.key == "AB#1001"
    assert t1.type == "story"
    assert t1.status == "done"
    assert "**safety stock**" in t1.description
    assert t1.parent_key == "AB#1000"
    assert t1.components == ["Fair Share"]
    assert t1.labels == ["fair-share", "inventory"]
    assert len(t1.links) == 1
    assert t1.links[0].type == "blocks"
    assert t1.links[0].target_key == "AB#1002"
    assert len(t1.comments) == 1
    assert t1.comments[0].body == "Tested on staging."
