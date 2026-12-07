# Constants for the MCP Gateway (rhoai-mcp behind Kuadrant MCP Gateway) test suite.

# Namespaces
RHOAI_MCP_NAMESPACE: str = "test-rhoai-mcp-gateway"
MCP_SYSTEM_NAMESPACE: str = "mcp-system"
GATEWAY_SYSTEM_NAMESPACE: str = "gateway-system"
KUADRANT_SYSTEM_NAMESPACE: str = "kuadrant-system"
ISTIO_SYSTEM_NAMESPACE: str = "istio-system"
MCPLO_SYSTEM_NAMESPACE: str = "mcp-lifecycle-operator-system"

# rhoai-mcp deployment (managed by MCP Lifecycle Operator via MCPServer CR)
RHOAI_MCP_APP_NAME: str = "rhoai-mcp"
RHOAI_MCP_PORT: int = 8000
RHOAI_MCP_ENDPOINT_PATH: str = "/mcp"
RHOAI_MCP_HEALTH_PATH: str = "/health"
RHOAI_MCP_CLUSTERROLE_NAME: str = "test-rhoai-mcp-gateway"
RHOAI_MCP_CATALOG_ANNOTATION: dict[str, str] = {"mcp.opendatahub.io/catalog-server": "com.redhat/rhoai-mcp-server"}
RHOAI_MCP_SERVICE_CA_MOUNT_PATH: str = "/etc/pki/service-ca"
RHOAI_MCP_ODH_STABLE: str = "quay.io/opendatahub/odh-rhoai-mcp:odh-stable"  # noqa: IMG001

# MCP Gateway components
MCP_GATEWAY_NAME: str = "mcp-gateway"
MCP_GATEWAY_EXTENSION_NAME: str = "mcp-gateway-extension"
# The v1.0.1 MCP Gateway controller deploys its own broker: deployment and
# service account are both named "mcp-gateway" in mcp-system.
MCP_BROKER_DEPLOYMENT_NAME: str = "mcp-gateway"
MCP_GATEWAY_CONTROLLER_DEPLOYMENT_NAME: str = "mcp-gateway-controller"
MCP_GATEWAY_CONFIG_SECRET_NAME: str = "mcp-gateway-config"
MCP_GATEWAY_ROUTE_NAME: str = "mcp-gateway-route"  # controller-managed canonical name
RHOAI_MCP_BACKEND_ROUTE_NAME: str = "rhoai-mcp-backend"
MCP_HOST_PREFIX: str = "mcp.apps"

# Broker wiring (2026-10-12 runbook validation): the v1.0.1 controller builds
# mcp-gateway-config ONLY from MCPServerRegistration resources — the backend
# HTTPRoute alone leaves "servers: []". The registration's targetRef supplies
# the server hostname; its credentialRef secret supplies the Bearer credential.
MCP_SERVER_REGISTRATION_NAME: str = "rhoai-mcp"
# Required label: registration validation fails without mcp.kuadrant.io/secret=true.
MCP_BROKER_CREDENTIAL_SECRET_NAME: str = "rhoai-mcp-broker-credential"
MCP_EXTENSION_REFERENCE_GRANT_NAME: str = "allow-mcp-gateway-extension"
MCP_BACKEND_REFERENCE_GRANT_NAME: str = "allow-mcp-backend-route"

# Broker SA (connects to rhoai-mcp to import the tool catalog)
MCP_BROKER_SA_NAME: str = "mcp-gateway-broker"
MCP_BROKER_TOKEN_SECRET_NAME: str = "mcp-gateway-broker-token"
# rhoai-mcp filters its catalog per caller RBAC; the built-in "view" role
# yields only ~22 tools. The full catalog needs the runbook's generated
# scoped ClusterRole (near cluster-admin — test clusters only); the suite
# binds to it but does not generate it (runbook lib/rhoai-mcp-catalog-role.py).
MCP_BROKER_CATALOG_CLUSTERROLE_NAME: str = "rhoai-mcp-tool-catalog"

# Test SA (minted JWTs authenticate through the AuthPolicy)
MCP_TEST_SA_NAME: str = "mcp-test-user"

# Virtual servers (X-Mcp-Virtualserver: <namespace>/<name>)
MCP_VIRTUAL_SERVER_PROJECT_OPS: str = "rhoai-project-ops"
MCP_VIRTUAL_SERVER_MODEL_DISCOVERY: str = "rhoai-model-discovery"
MCP_VIRTUAL_SERVER_PROJECT_OPS_TOOLS: tuple[str, ...] = (
    "rhoai_list_data_science_projects",
    "rhoai_create_data_science_project",
    "rhoai_get_project_details",
    "rhoai_project_summary",
    "rhoai_list_data_connections",
    "rhoai_get_data_connection",
    "rhoai_create_s3_data_connection",
    "rhoai_suggest_tools",
)
MCP_VIRTUAL_SERVER_MODEL_DISCOVERY_TOOLS: tuple[str, ...] = (
    "rhoai_list_registered_models",
    "rhoai_get_registered_model",
    "rhoai_list_model_versions",
    "rhoai_get_model_version",
    "rhoai_list_catalog_sources",
    "rhoai_get_catalog_model_artifacts",
    "rhoai_recommend_model",
    "rhoai_suggest_tools",
)

# Broker meta-tools (always present, not prefixed)
DISCOVER_TOOLS_NAME: str = "discover_tools"
SELECT_TOOLS_NAME: str = "select_tools"

# Tool aggregation on the 2026 (stateless) protocol route: the visible set is
# the virtual-server-scoped view — the union of the MCPVirtualServer-declared
# tools plus the ungoverned planner tools the broker SA sees (~20 for this
# suite's two-VS config). The v1-era 50 (the full catalog) no longer applies:
# the broker's protocol partition serves an mcp 2.x backend's tools only on
# the 2026 route, where VS scoping applies (RHAI-14636, verified 2026-12-07).
MCP_MIN_AGGREGATED_TOOLS: int = 16

# Session tool selection (select_tools is session-scoped)
SESSION_SELECTED_TOOLS: tuple[str, ...] = (
    "rhoai_list_data_science_projects",
    "rhoai_suggest_tools",
)
TOOLS_AFTER_SELECT: int = len(SESSION_SELECTED_TOOLS) + 2  # selected + both meta-tools

# Tool-call test cases: (tool name, arguments)
# Tools depending on RHOAI components absent from the gateway test cluster
# return graceful "not permitted" errors — assert the error is graceful, not a crash.
HEALTHY_TOOL_CALLS: tuple[tuple[str, dict], ...] = (
    ("rhoai_list_data_science_projects", {}),
    ("rhoai_suggest_tools", {"intent": "list data science projects"}),
    ("rhoai_list_tool_categories", {}),
)
UNHEALTHY_PLUGIN_TOOL_CALLS: tuple[str, ...] = (
    "rhoai_list_serving_runtimes",
    "rhoai_list_inference_services",
    "rhoai_list_workbenches",
)

# Timeouts (seconds)
MCP_REQUEST_TIMEOUT: int = 30
DEPLOYMENT_TIMEOUT: int = 600
CRD_TIMEOUT: int = 180
RESOURCE_WAIT_TIMEOUT: int = 300

# MCP protocol
MCP_PROTOCOL_VERSION: str = "2025-11-25"
PROTOCOL_2026: str = "2026-07-28"
MCP_ACCEPT_HEADER: str = "application/json, text/event-stream"
