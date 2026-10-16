"""Virtual server scoping tests for the MCP Gateway.

Verifies that the X-Mcp-Virtualserver header narrows tools/list to the
tools listed in the referenced MCPVirtualServer CR.

Scoping is a catalog-reduction feature, NOT a security boundary: the broker
performs a live K8s lookup of the CR, which is why the broker SA needs
mcpvirtualservers read RBAC (runbook Session 6).
"""

import pytest

from tests.rhoai_mcp.mcp_gateway import constants as mcp_gateway_constants
from tests.rhoai_mcp.mcp_gateway.utils import tools_list


@pytest.mark.tier1
@pytest.mark.parametrize(
    ("virtual_server_name", "expected_tools"),
    [
        pytest.param(
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_PROJECT_OPS,
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_PROJECT_OPS_TOOLS,
            id="test_project_ops_virtual_server",
        ),
        pytest.param(
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_MODEL_DISCOVERY,
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_MODEL_DISCOVERY_TOOLS,
            id="test_model_discovery_virtual_server",
        ),
    ],
)
class TestVirtualServerScoping:
    """Verify MCPVirtualServer header scoping."""

    def test_virtual_server_header_scopes_tools_list(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
        virtual_server_name: str,
        expected_tools: tuple[str, ...],
    ) -> None:
        """Given MCPVirtualServer CRs listing subsets of the rhoai-mcp tools
        When tools/list is sent with the matching X-Mcp-Virtualserver header
        Then exactly the tools listed in the virtual server are returned
        """
        url, host = mcp_gateway_endpoint
        virtual_server = f"{mcp_gateway_constants.MCP_SYSTEM_NAMESPACE}/{virtual_server_name}"
        tools = tools_list(
            url=url,
            token=mcp_test_token,
            session_id=mcp_session,
            virtual_server=virtual_server,
            host=host,
        )
        tool_names = {tool["name"] for tool in tools}
        assert tool_names == set(expected_tools), (
            f"Virtual server {virtual_server} returned {sorted(tool_names)}, expected {sorted(expected_tools)}"
        )
