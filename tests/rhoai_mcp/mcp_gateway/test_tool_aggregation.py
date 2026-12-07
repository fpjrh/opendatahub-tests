"""Tool aggregation tests for the MCP Gateway.

Verifies that the broker imports the rhoai-mcp tool catalog through the
configured upstream and serves it with the ``rhoai_`` prefix. The 2026
protocol route is used: an mcp 2.x backend advertises only 2026-era
versions, and the broker's protocol partition serves such tools exclusively
to 2026-era clients (RHAI-14636, verified 2026-12-07). On that route the
broker's own meta-tools are not present (they live on the 2025 route only).
"""

import pytest

from tests.rhoai_mcp.mcp_gateway import constants as mcp_gateway_constants
from tests.rhoai_mcp.mcp_gateway.utils import PROTOCOL_2026, tools_list


@pytest.mark.smoke
class TestToolAggregation:
    """Verify the broker aggregates rhoai-mcp tools."""

    def test_tools_list_aggregates_rhoai_mcp_catalog(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
    ) -> None:
        """Given rhoai-mcp is wired into the broker with the rhoai_ prefix
        When tools/list is called on the 2026 (stateless) protocol route
        Then the rhoai-mcp catalog is returned with the rhoai_ prefix
        """
        url, host = mcp_gateway_endpoint
        tools = tools_list(
            url=url, token=mcp_test_token, host=host, protocol=PROTOCOL_2026
        )
        tool_names = {tool["name"] for tool in tools}
        prefixed = {name for name in tool_names if name.startswith("rhoai_")}
        assert len(prefixed) >= mcp_gateway_constants.MCP_MIN_AGGREGATED_TOOLS, (
            f"Expected at least {mcp_gateway_constants.MCP_MIN_AGGREGATED_TOOLS} rhoai_ tools, "
            f"got {len(prefixed)}: {sorted(tool_names)}"
        )
