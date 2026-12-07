# MCP Gateway test utilities: JSON-RPC client helpers and cluster discovery.

import base64
import json
import socket
from typing import Any

import requests
from kubernetes.dynamic import DynamicClient
from ocp_resources.service import Service
from timeout_sampler import TimeoutExpiredError, TimeoutSampler

from tests.rhoai_mcp.mcp_gateway.constants import (
    GATEWAY_SYSTEM_NAMESPACE,
    MCP_ACCEPT_HEADER,
    MCP_PROTOCOL_VERSION,
    MCP_REQUEST_TIMEOUT,
    PROTOCOL_2026,
)

_DATA_LINE_PREFIX = "data:"


class MCPGatewayError(Exception):
    """Raised when the MCP Gateway returns a non-2xx response."""


def parse_mcp_response(response: requests.Response) -> dict[str, Any]:
    """Parse a JSON-RPC response body.

    The broker answers meta-tools with plain JSON and upstream calls with SSE
    (``text/event-stream``); the JSON payload is on the ``data:`` line.
    """
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("text/event-stream"):
        for line in response.text.splitlines():
            if line.startswith(_DATA_LINE_PREFIX):
                return json.loads(line.removeprefix(_DATA_LINE_PREFIX).strip())
        raise MCPGatewayError(f"No data line in SSE response: {response.text[:200]}")
    return response.json()


def mcp_request(
    url: str,
    method: str,
    params: dict[str, Any] | None = None,
    request_id: int = 1,
    token: str | None = None,
    session_id: str | None = None,
    virtual_server: str | None = None,
    host: str | None = None,
    timeout: int = MCP_REQUEST_TIMEOUT,
    protocol: str = MCP_PROTOCOL_VERSION,
) -> requests.Response:
    """Send a JSON-RPC request to the MCP Gateway.

    ``host`` overrides the HTTP Host header — used to reach the Istio
    LoadBalancer directly instead of relying on cluster DNS (portable path;
    see runbook Phase 4, DNS portability).

    ``protocol`` selects the gateway's protocol route: "2025-11-25" (the
    stateful/legacy route — session-based, broker meta-tools) or
    "2026-07-28" (the stateless route — required to see tools from an
    mcp 2.x backend, which advertises only 2026-era versions; the gateway
    partitions tools by the upstream's advertised protocol family). The
    2026 route adds the MCP-Protocol-Version / Mcp-Method / Mcp-Name
    headers and the _meta protocolVersion field the stateless handler
    requires.
    """
    headers = {
        "Content-Type": "application/json",
        "Accept": MCP_ACCEPT_HEADER,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    if virtual_server:
        headers["X-Mcp-Virtualserver"] = virtual_server
    if host:
        headers["Host"] = host
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": request_id}
    if params is not None:
        body["params"] = params
    if protocol == PROTOCOL_2026:
        headers["MCP-Protocol-Version"] = PROTOCOL_2026
        headers["Mcp-Method"] = method
        # tools/call and prompts/get additionally carry the target name
        tool_name = (params or {}).get("name")
        if tool_name:
            headers["Mcp-Name"] = str(tool_name)
        # the stateless handler requires both _meta fields: the protocol
        # version and the client capabilities (the SDK client sets both
        # natively; the raw-requests path must mirror it — the 2026-12-07
        # run failed with -32602 on clientCapabilities when only
        # protocolVersion was set)
        body.setdefault("params", {})
        meta = body["params"].setdefault("_meta", {})
        meta["io.modelcontextprotocol/protocolVersion"] = PROTOCOL_2026
        meta.setdefault("io.modelcontextprotocol/clientCapabilities", {})
    return requests.post(url=url, headers=headers, json=body, timeout=timeout)


def mcp_initialize(
    url: str,
    token: str,
    host: str | None = None,
    client_name: str = "odh-tests",
) -> str:
    """Run the MCP initialize handshake and return the session id."""
    response = mcp_request(
        url=url,
        method="initialize",
        params={
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": client_name, "version": "1.0"},
        },
        token=token,
        host=host,
    )
    _raise_for_status(response=response)
    session_id = response.headers.get("Mcp-Session-Id")
    if not session_id:
        raise MCPGatewayError(f"No Mcp-Session-Id in initialize response: {response.headers}")
    return session_id


def tools_list(
    url: str,
    token: str,
    session_id: str | None = None,
    virtual_server: str | None = None,
    host: str | None = None,
    protocol: str = MCP_PROTOCOL_VERSION,
) -> list[dict[str, Any]]:
    """Return the tool list visible to the session (optionally VS-scoped)."""
    response = mcp_request(
        url=url,
        method="tools/list",
        token=token,
        session_id=session_id,
        virtual_server=virtual_server,
        host=host,
        protocol=protocol,
    )
    _raise_for_status(response=response)
    return parse_mcp_response(response=response)["result"]["tools"]


def tools_call(
    url: str,
    token: str,
    name: str,
    session_id: str | None = None,
    arguments: dict[str, Any] | None = None,
    host: str | None = None,
    protocol: str = MCP_PROTOCOL_VERSION,
) -> dict[str, Any]:
    """Call a tool through the gateway; return the full JSON-RPC payload.

    Both shapes are possible: a successful call has ``result`` (with
    ``isError`` false), while a gracefully-failing tool has ``result`` with
    ``isError`` true or a JSON-RPC ``error`` object. Callers assert on the
    shape they expect.
    """
    response = mcp_request(
        url=url,
        method="tools/call",
        params={"name": name, "arguments": arguments or {}},
        token=token,
        session_id=session_id,
        host=host,
        protocol=protocol,
    )
    _raise_for_status(response=response)
    return parse_mcp_response(response=response)


def resources_list(
    url: str,
    token: str,
    session_id: str | None = None,
    host: str | None = None,
    protocol: str = MCP_PROTOCOL_VERSION,
) -> list[dict[str, Any]]:
    """Return the resources federated from backend MCP servers."""
    response = mcp_request(
        url=url,
        method="resources/list",
        token=token,
        session_id=session_id,
        host=host,
        protocol=protocol,
    )
    _raise_for_status(response=response)
    return parse_mcp_response(response=response)["result"]["resources"]


def resources_read(
    url: str,
    token: str,
    uri: str,
    session_id: str | None = None,
    host: str | None = None,
    protocol: str = MCP_PROTOCOL_VERSION,
) -> dict[str, Any]:
    """Read a federated resource through the gateway; return the full JSON-RPC payload."""
    response = mcp_request(
        url=url,
        method="resources/read",
        params={"uri": uri},
        token=token,
        session_id=session_id,
        host=host,
        protocol=protocol,
    )
    _raise_for_status(response=response)
    return parse_mcp_response(response=response)


def _raise_for_status(response: requests.Response) -> None:
    if response.status_code != 200:
        raise MCPGatewayError(f"HTTP {response.status_code} from gateway: {response.text[:200]}")


def get_oidc_issuer_from_token(token: str) -> str:
    """Extract the OIDC issuer URL from a cluster-minted SA JWT (``iss`` claim).

    The issuer signed the token, so it is by definition the ``issuerUrl`` an
    AuthPolicy on this cluster should validate against — no need to fetch
    ``/.well-known/openid-configuration`` from the API server.
    """
    payload_part = token.split(".")[1]
    padded = payload_part + "=" * (-len(payload_part) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded))
    issuer = payload.get("iss")
    if not issuer:
        raise MCPGatewayError(f"No iss claim in token payload keys: {sorted(payload)}")
    return issuer


def _lb_accepts_connections(hostname: str) -> bool:
    """Return whether the LoadBalancer hostname currently accepts TCP connections.

    DNS resolution alone is not sufficient: a freshly created AWS NLB can
    resolve before its listeners/targets accept connections, and a request
    sent in that window burns its whole connect timeout against a cold
    LoadBalancer (observed as a class-setup ConnectTimeout on 2026-10-16).
    A successful TCP handshake on the port the tests use (80, matching the
    ``http://`` external URL) implies the hostname resolved as well.

    Args:
        hostname: Fully-qualified LoadBalancer hostname.

    Returns:
        True if a TCP connection is established within the probe timeout,
        False on any socket error (NXDOMAIN, connect timeout, refused).
    """
    try:
        with socket.create_connection(address=(hostname, 80), timeout=5):
            return True
    except OSError:
        return False


def get_istio_lb_hostname(admin_client: DynamicClient) -> str:
    """Wait for the Istio gateway LoadBalancer hostname and for it to accept connections.

    AWS populates ``status.loadBalancer.ingress`` as soon as the NLB is
    allocated, but the hostname only becomes usable some time later: DNS
    has to propagate first (61 s measured on this cluster's region on
    2026-10-14), and the NLB's listeners/targets additionally have to start
    accepting TCP connections. Handing it to tests before both hold fails
    requests client-side with NXDOMAIN or a connect timeout.

    The hostname is re-fetched on every iteration instead of latching onto
    the first one seen: between test classes the previous class's service
    can still be deleting (its NLB hostname already removed from DNS), so
    a latched wait would poll a dead hostname until timeout.

    Terminating services (``deletionTimestamp`` set) are excluded from the
    candidate set entirely: the per-class Gateway is always named
    ``mcp-gateway``, so while the previous class's service drains its AWS
    finalizer (NLB teardown, minutes) a dying same-named service can shadow
    the fresh one or hold the name outright. The 600 s budget absorbs that
    deletion tail plus the fresh NLB's DNS and listener warm-up (observed
    as a class-setup timeout on 2026-10-19).
    """
    for sample in TimeoutSampler(
        wait_timeout=600,
        sleep=10,
        func=lambda: next(
            (
                svc.instance.status.loadBalancer.ingress[0].hostname
                for svc in Service.get(
                    client=admin_client,
                    namespace=GATEWAY_SYSTEM_NAMESPACE,
                )
                if svc.instance.spec.type == "LoadBalancer"
                and not svc.instance.metadata.get("deletionTimestamp")
                and svc.instance.status.get("loadBalancer", {}).get("ingress")
            ),
            "",
        ),
    ):
        if sample and _lb_accepts_connections(hostname=sample):
            return sample
    raise TimeoutExpiredError("Istio gateway LoadBalancer hostname not assigned or not accepting connections")
