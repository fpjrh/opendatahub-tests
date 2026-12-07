"""Tool execution tests for the MCP Gateway.

Verifies end-to-end tools/call routing through the gateway's ext_proc
architecture: the broker dispatches tool calls to the rhoai-mcp service by
:authority, bypassing the broker's /mcp path (runbook Session 4). The 2026
(stateless) protocol route is used — an mcp 2.x backend's tools are served
only there (RHAI-14636).
"""

import pytest

from tests.rhoai_mcp.mcp_gateway import constants as mcp_gateway_constants
from tests.rhoai_mcp.mcp_gateway.utils import PROTOCOL_2026, MCPGatewayError, tools_call


@pytest.mark.tier1
class TestToolExecution:
    """Verify tools/call routing through the gateway."""

    @pytest.mark.parametrize(
        ("tool_name", "arguments"),
        [
            pytest.param(name, arguments, id=f"test_{name}")
            for name, arguments in mcp_gateway_constants.HEALTHY_TOOL_CALLS
        ],
    )
    def test_healthy_tool_call_succeeds(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        tool_name: str,
        arguments: dict,
    ) -> None:
        """Given a tool backed by a healthy plugin (permissions available to the broker SA)
        When the tool is called through the gateway
        Then the call is routed to rhoai-mcp and returns a successful result
        """
        url, host = mcp_gateway_endpoint
        payload = tools_call(
            url=url,
            token=mcp_test_token,
            name=tool_name,
            arguments=arguments,
            host=host,
            protocol=PROTOCOL_2026,
        )
        assert "error" not in payload, f"Tool {tool_name} returned JSON-RPC error: {payload['error']}"
        result = payload["result"]
        assert not result.get("isError"), f"Tool {tool_name} failed: {result}"
        assert result.get("content"), f"Tool {tool_name} returned no content: {result}"

    @pytest.mark.parametrize(
        "tool_name",
        [pytest.param(name, id=f"test_{name}") for name in mcp_gateway_constants.UNHEALTHY_PLUGIN_TOOL_CALLS],
    )
    def test_unhealthy_plugin_tool_fails_gracefully(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        tool_name: str,
    ) -> None:
        """Given a tool whose plugin dependencies are absent from the gateway cluster
        When the tool is called through the gateway
        Then rhoai-mcp returns a well-formed tool-level error, not a transport failure
        """
        url, host = mcp_gateway_endpoint
        # A graceful failure is a JSON-RPC error, in either transport shape:
        # the 2025 route wraps it in HTTP 200; the 2026 (stateless) route
        # returns HTTP 400 with the JSON-RPC error in the body. Both are
        # well-formed tool-level errors — what must NOT happen is a
        # transport failure (connection reset, malformed payload).
        try:
            payload = tools_call(
                url=url,
                token=mcp_test_token,
                name=tool_name,
                host=host,
                protocol=PROTOCOL_2026,
            )
        except MCPGatewayError as gateway_error:
            assert "jsonrpc" in str(gateway_error), (
                f"Tool {tool_name}: non-JSON-RPC transport failure: {gateway_error}"
            )
            return
        if "error" in payload:
            assert payload["error"], f"Tool {tool_name} returned an empty error object: {payload}"
        else:
            result = payload["result"]
            assert result.get("isError"), (
                f"Tool {tool_name} unexpectedly succeeded on a cluster without its plugin dependencies: {result}"
            )
            assert result.get("content"), f"Tool {tool_name} error result has no content: {result}"
