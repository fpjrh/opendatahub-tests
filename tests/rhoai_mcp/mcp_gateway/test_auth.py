"""AuthPolicy enforcement tests for the MCP Gateway.

Verifies that requests reaching the gateway through the Istio LoadBalancer
are rejected without a valid token and that a cluster-minted SA JWT
authenticates the MCP handshake.
"""

import pytest

from tests.rhoai_mcp.mcp_gateway.utils import mcp_request


@pytest.mark.smoke
class TestGatewayAuthentication:
    """Verify JWT authentication on the MCP Gateway route."""

    @pytest.mark.parametrize(
        "token",
        [
            pytest.param(None, id="test_missing_token"),
            pytest.param("invalid-token", id="test_invalid_token"),
        ],
    )
    def test_unauthenticated_request_rejected(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        token: str | None,
    ) -> None:
        """Given the AuthPolicy enforces JWT authentication on the gateway route
        When an MCP request is sent without a valid Bearer token
        Then the gateway responds 401 Unauthorized
        """
        url, host = mcp_gateway_endpoint
        response = mcp_request(url=url, method="initialize", token=token, host=host)
        assert response.status_code == 401, (
            f"Expected 401 for unauthenticated request, got {response.status_code}: {response.text[:200]}"
        )

    def test_authenticated_initialize_creates_session(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
    ) -> None:
        """Given a valid SA JWT minted by the cluster OIDC issuer
        When the MCP initialize handshake is sent through the gateway
        Then the broker responds 200 and issues a session id
        """
        url, host = mcp_gateway_endpoint
        response = mcp_request(url=url, method="initialize", token=mcp_test_token, host=host)
        assert response.status_code == 200, (
            f"Expected 200 for authenticated initialize, got {response.status_code}: {response.text[:200]}"
        )
        session_id = response.headers.get("Mcp-Session-Id")
        assert session_id, f"No Mcp-Session-Id in initialize response headers: {response.headers}"
