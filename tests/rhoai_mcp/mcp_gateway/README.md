# MCP Gateway Tests

End-to-end tests for [rhoai-mcp](https://github.com/opendatahub-io/rhoai-mcp)
served behind the [Kuadrant MCP Gateway](https://github.com/kuadrant/mcp-gateway):
the broker aggregates the rhoai-mcp tool catalog behind a single MCP endpoint,
with JWT authentication (AuthPolicy) and virtual server scoping.

The suite deploys rhoai-mcp (via the MCP Lifecycle Operator's `MCPServer` CR),
the full gateway configuration (Gateway, routes, broker wiring), the
AuthPolicy, and the virtual servers — everything below the operator layer.

## Cluster prerequisites

The operator layer must be pre-installed and healthy; the suite skips with
guidance when it is not (see `mcp_gateway_operators` in `conftest.py`):

| Component | Namespace | Install |
| --- | --- | --- |
| MCP Lifecycle Operator (ODH fork) | `mcp-lifecycle-operator-system` | OLM + fork quirks (v1beta1 CRDs, webhook TLS secret, RBAC patches) |
| OSSM (Sail) — istiod + `istio` GatewayClass | `istio-system` | Kuadrant service-mesh kustomize |
| RHCL kuadrant-operator | `kuadrant-system` | OLM kustomize + `Kuadrant` CR |
| MCP Gateway broker `mcp-broker-router` (v1.0.1) + controller | `mcp-system` | gateway config/install kustomizes |

Reference setup scripts (fresh ROSA cluster → fully configured gateway, the
validated path from the
[testing runbook](https://github.com/fpjrh/fpj-dev-notes/blob/main/navigator/testing/rhoai-mcp-gateway-testing-runbook.md)):
`00-create-cluster.sh` … `10-smoke-tests.sh`. The scripts are idempotent and
derive all cluster-specific values (base domain, OIDC issuer, Istio
LoadBalancer, hosted zone) dynamically.

## Running

```bash
uv run pytest tests/rhoai_mcp/mcp_gateway/                # all
uv run pytest tests/rhoai_mcp/mcp_gateway/ -m smoke       # T01–T03 only
uv run pytest tests/rhoai_mcp/mcp_gateway/ -m tier1
```

Override the rhoai-mcp image (defaults to `odh-stable`):

```bash
uv run pytest tests/rhoai_mcp/mcp_gateway/ --mcp-gateway-rhoai-mcp-image=quay.io/opendatahub/odh-rhoai-mcp:latest
```

## Test matrix

| File | Covers | Marker |
| --- | --- | --- |
| `test_auth.py` | 401 unauthenticated/invalid token; initialize + session id | smoke |
| `test_tool_aggregation.py` | tools/list aggregates the rhoai-mcp catalog (`rhoai_` prefix + meta-tools) | smoke |
| `test_tool_execution.py` | tools/call routing (healthy tools); graceful failure for tools whose plugin dependencies are absent | tier1 |
| `test_broker_meta_tools.py` | discover_tools, select_tools, session-scoped selection | tier1 |
| `test_virtual_servers.py` | X-Mcp-Virtualserver header scopes tools/list | tier1 |
| `test_resources.py` | resources/list federation; resources/read (xfail, upstream limitation) | tier1 |

## Design notes

- **Raw JSON-RPC client** (`utils.py`) instead of FastMCP: the suite asserts
  gateway behavior — status codes, SSE bodies, `Mcp-Session-Id` headers, the
  `X-Mcp-Virtualserver` header — that a full MCP client would hide.
- **No cluster DNS dependency** (runbook Phase 4, DNS portability — option B):
  requests go to the Istio LoadBalancer address with a `Host` header override,
  so the suite runs on any cluster without creating DNSRecords.
- **JWT authentication against the cluster OIDC issuer**: the AuthPolicy
  validates SA JWTs minted via TokenRequest (`create_inference_token`).
  `kubernetesTokenReview` is deliberately avoided — the Authorino build in
  RHCL 1.4.3 returns `authenticated=false` for valid tokens.
- **Two-listener Gateway** (`mcp` + `backend`): tools/call is dispatched by
  the ext_proc router with `:authority` set to the rhoai-mcp service FQDN,
  which must bypass the broker's `/mcp` path match.
- **Broker credential**: the gateway controller does not create the upstream
  credential; `mcp_broker_config` patches it into the controller-managed
  `mcp-gateway-config` secret (restored on teardown via `ResourceEditor`) and
  restarts the broker.

## Known limitations

- `resources/read` for `rhoai://` URIs is not routed by gateway v1.0.1 (only
  `ui://` resources are rewritten) — covered by an `xfail` test.
- Virtual server scoping is catalog reduction, not a security boundary; it
  requires broker RBAC to read `MCPVirtualServer` CRs (granted by the suite).
- Tool counts are asserted as a lower bound (`> 50`) — the exact catalog
  varies by rhoai-mcp release.
