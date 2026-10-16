"""Resource federation tests for the MCP Gateway.

Verifies that resources exposed by rhoai-mcp (rhoai:// URIs) are aggregated
into the gateway's resources/list. Reading them through the gateway is a
known upstream limitation (runbook Open Item 1).
"""

import pytest

from tests.rhoai_mcp.mcp_gateway.utils import resources_list, resources_read


@pytest.mark.tier1
class TestResourceFederation:
    """Verify resource federation through the gateway."""

    def test_resources_list_aggregates_rhoai_resources(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
    ) -> None:
        """Given rhoai-mcp exposes rhoai:// resources
        When resources/list is called through the gateway
        Then the federated resource list includes rhoai:// URIs
        """
        url, host = mcp_gateway_endpoint
        resources = resources_list(url=url, token=mcp_test_token, session_id=mcp_session, host=host)
        assert resources, "resources/list returned no resources"
        rhoai_uris = [res["uri"] for res in resources if res["uri"].startswith("rhoai://")]
        assert rhoai_uris, f"No rhoai:// URIs in resources: {resources}"

    @pytest.mark.xfail(
        reason=(
            "MCP Gateway v1.0.1 only rewrites ui:// scheme resources for resources/read; "
            "rhoai:// URIs are not routed to the upstream (runbook Open Item 1)"
        ),
        strict=True,
    )
    def test_resources_read_rhoai_uri(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
    ) -> None:
        """Given a federated rhoai:// resource
        When resources/read is called for its URI through the gateway
        Then the resource contents are returned

        Currently fails upstream: the gateway does not route rhoai:// reads.
        """
        url, host = mcp_gateway_endpoint
        resources = resources_list(url=url, token=mcp_test_token, session_id=mcp_session, host=host)
        uri = next(res["uri"] for res in resources if res["uri"].startswith("rhoai://"))
        payload = resources_read(url=url, token=mcp_test_token, session_id=mcp_session, uri=uri, host=host)
        assert "error" not in payload, f"resources/read failed: {payload.get('error')}"
        assert payload["result"].get("contents"), f"resources/read returned no contents: {payload}"
