"""Broker meta-tool tests for the MCP Gateway.

Verifies the broker's own discover_tools/select_tools meta-tools and that
select_tools scoping is confined to the session that issued it.

SKIPPED against an mcp 2.x backend (F1, RHAI-14636, verified 2026-12-07):
the meta-tools live on the 2025 (stateful) route, where the broker's
protocol partition shows only upstreams advertising 2025-era versions — an
mcp 2.x backend advertises only 2026-07-28, so discover_tools returns an
empty catalog and select_tools has nothing to scope. Re-enabling requires
either a 2025-advertising backend fixture or gateway-side changes; the
meta-machinery itself is version-independent and covered by the gateway's
own tests.
"""

import pytest

from tests.rhoai_mcp.mcp_gateway import constants as mcp_gateway_constants
from tests.rhoai_mcp.mcp_gateway.utils import tools_call, tools_list


@pytest.mark.tier1
@pytest.mark.skip(
    reason=(
        "F1 (RHAI-14636): the 2025-route meta-tools see an empty catalog against "
        "an mcp 2.x (2026-only) backend — see the module docstring"
    )
)
class TestBrokerMetaTools:
    """Verify broker meta-tools and session-scoped tool selection."""

    def test_discover_tools_returns_catalog(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
    ) -> None:
        """Given the broker aggregates the rhoai-mcp catalog
        When discover_tools is called with no filter
        Then it returns a non-empty result describing the available tools
        """
        url, host = mcp_gateway_endpoint
        payload = tools_call(
            url=url,
            token=mcp_test_token,
            session_id=mcp_session,
            name=mcp_gateway_constants.DISCOVER_TOOLS_NAME,
            host=host,
        )
        assert "error" not in payload, f"discover_tools returned JSON-RPC error: {payload['error']}"
        result = payload["result"]
        assert not result.get("isError"), f"discover_tools failed: {result}"
        assert result.get("content"), f"discover_tools returned no content: {result}"

    def test_select_tools_scopes_session(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
    ) -> None:
        """Given an initialized session
        When select_tools narrows the session to a subset of tools
        Then the selection is acknowledged in the response
        """
        url, host = mcp_gateway_endpoint
        payload = tools_call(
            url=url,
            token=mcp_test_token,
            session_id=mcp_session,
            name=mcp_gateway_constants.SELECT_TOOLS_NAME,
            arguments={"tools": list(mcp_gateway_constants.SESSION_SELECTED_TOOLS)},
            host=host,
        )
        assert "error" not in payload, f"select_tools returned JSON-RPC error: {payload['error']}"
        assert mcp_gateway_constants.SESSION_SELECTED_TOOLS[0] in str(payload), (
            f"select_tools response does not mention the selected tools: {payload}"
        )

    def test_tools_list_after_select(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
    ) -> None:
        """Given a session that selected a subset of tools
        When tools/list is called on the same session
        Then only the selected tools plus the broker meta-tools are returned
        """
        url, host = mcp_gateway_endpoint
        tools_call(
            url=url,
            token=mcp_test_token,
            session_id=mcp_session,
            name=mcp_gateway_constants.SELECT_TOOLS_NAME,
            arguments={"tools": list(mcp_gateway_constants.SESSION_SELECTED_TOOLS)},
            host=host,
        )
        tools = tools_list(url=url, token=mcp_test_token, session_id=mcp_session, host=host)
        tool_names = {tool["name"] for tool in tools}
        expected = set(mcp_gateway_constants.SESSION_SELECTED_TOOLS) | {
            mcp_gateway_constants.DISCOVER_TOOLS_NAME,
            mcp_gateway_constants.SELECT_TOOLS_NAME,
        }
        assert tool_names == expected, (
            f"Expected exactly {sorted(expected)} after select_tools, got {sorted(tool_names)}"
        )

    def test_select_tools_scoping_is_per_session(
        self,
        mcp_gateway_endpoint: tuple[str, str],
        mcp_test_token: str,
        mcp_session: str,
    ) -> None:
        """Given another session previously narrowed its tool selection
        When this session (fresh mcp_session fixture) calls tools/list without selecting
        Then the full aggregated catalog is still visible
        """
        url, host = mcp_gateway_endpoint
        tools = tools_list(url=url, token=mcp_test_token, session_id=mcp_session, host=host)
        prefixed = sum(tool["name"].startswith("rhoai_") for tool in tools)
        assert prefixed >= mcp_gateway_constants.MCP_MIN_AGGREGATED_TOOLS, (
            f"Fresh session sees only {prefixed} rhoai_ tools; select_tools leaked across sessions"
        )
