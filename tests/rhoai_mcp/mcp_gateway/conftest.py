# Fixtures for the MCP Gateway test suite: rhoai-mcp behind the Kuadrant MCP Gateway.
#
# The suite deploys the full gateway configuration (Gateway, routes, broker
# wiring, AuthPolicy, virtual servers) against a cluster where the operator
# layer is pre-installed — see mcp_gateway_operators below for the required
# preflight state and README.md for the setup scripts.

import base64
from collections.abc import Generator
from contextlib import ExitStack
from typing import Any

import pytest
import structlog
from kubernetes.dynamic import DynamicClient
from kubernetes.dynamic.exceptions import ResourceNotFoundError
from ocp_resources.cluster_role import ClusterRole
from ocp_resources.cluster_role_binding import ClusterRoleBinding
from ocp_resources.config_map import ConfigMap
from ocp_resources.custom_resource_definition import CustomResourceDefinition
from ocp_resources.deployment import Deployment
from ocp_resources.dns_config_openshift_io import DNS
from ocp_resources.gateway_gateway_networking_k8s_io import Gateway
from ocp_resources.namespace import Namespace
from ocp_resources.resource import NamespacedResource
from ocp_resources.role import Role
from ocp_resources.role_binding import RoleBinding
from ocp_resources.secret import Secret
from ocp_resources.service_account import ServiceAccount
from timeout_sampler import TimeoutSampler

from tests.rhoai_mcp.mcp_gateway import constants as mcp_gateway_constants
from tests.rhoai_mcp.mcp_gateway.utils import (
    get_istio_lb_hostname,
    get_oidc_issuer_from_token,
    mcp_initialize,
)
from utilities.infra import create_inference_token, create_ns
from utilities.resources.auth_policy import AuthPolicy
from utilities.resources.http_route import HTTPRoute
from utilities.resources.mcp_server import MCPServer
from utilities.resources.reference_grant import ReferenceGrant

_logger = structlog.get_logger(name=__name__)


class MCPServerV1Beta1(MCPServer):
    """MCPServer pinned to mcp.x-k8s.io/v1beta1.

    The odh-stable MCPLO applies MCPServer status as v1beta1 server-side
    apply, which fails against a v1alpha1-created CR (rhoai-mcp #244).
    Pinning prevents the wrapper from resolving the group's preferred
    version (v1 — not spoken by the odh-stable operator image).

    api_version must be the full group/version: it is written verbatim into
    the request body's apiVersion field, where the API server requires the
    group-qualified form.
    """

    api_version: str = "mcp.x-k8s.io/v1beta1"


class MCPGatewayExtension(NamespacedResource):
    """MCPGatewayExtension links the MCP broker to a Gateway API listener."""

    api_group: str = "mcp.kuadrant.io"
    api_version: str = "mcp.kuadrant.io/v1"


class MCPVirtualServer(NamespacedResource):
    """MCPVirtualServer exposes a filtered subset of the aggregated tools."""

    api_group: str = "mcp.kuadrant.io"
    api_version: str = "mcp.kuadrant.io/v1"


class MCPServerRegistration(NamespacedResource):
    """MCPServerRegistration registers an HTTPRoute backend as a broker server."""

    api_group: str = "mcp.kuadrant.io"
    api_version: str = "mcp.kuadrant.io/v1"


def get_cluster_base_domain(admin_client: DynamicClient) -> str:
    """Return the cluster base domain (e.g. <cluster>.<hash>.p3.openshiftapps.com)."""
    return DNS(client=admin_client, name="cluster").instance.spec.baseDomain


def get_mcp_host(admin_client: DynamicClient) -> str:
    """Return the external MCP hostname (mcp.apps.<base domain>)."""
    return f"{mcp_gateway_constants.MCP_HOST_PREFIX}.{get_cluster_base_domain(admin_client=admin_client)}"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("mcp-gateway", "MCP Gateway test options")
    group.addoption(
        "--mcp-gateway-rhoai-mcp-image",
        default=None,
        help="Override the rhoai-mcp container image deployed via the MCPServer CR.",
    )


@pytest.fixture(scope="session")
def mcp_gateway_operators(admin_client: DynamicClient) -> None:
    """Verify the operator preflight state; skip with guidance when missing.

    Required pre-installed components (see README.md for setup scripts):
      - MCP Lifecycle Operator (ODH fork) in mcp-lifecycle-operator-system
      - OSSM: istiod and the istio GatewayClass, from the Sail operator
      - RHCL: kuadrant-operator-controller-manager in kuadrant-system
      - Kuadrant MCP Gateway controller (v1.0.1) in mcp-system, with the
        mcp.kuadrant.io CRDs established

    The broker deployment (mcp-gateway) is intentionally NOT checked: the
    controller deploys and owns it per MCPGatewayExtension — it exists only
    while an extension does, so on the bare-operators cluster this suite
    targets it is created by the suite's own extension fixture.
    """
    missing: list[str] = []

    def _deployment_available(name: str, namespace: str) -> bool:
        deployment = Deployment(client=admin_client, name=name, namespace=namespace)
        return bool(
            deployment.exists
            and deployment.instance.status.get("conditions")
            and any(
                cond.get("type") == "Available" and cond.get("status") == "True"
                for cond in deployment.instance.status.conditions
            )
        )

    checks = (
        (
            "MCP Lifecycle Operator",
            _deployment_available(
                "mcp-lifecycle-operator-controller-manager", mcp_gateway_constants.MCPLO_SYSTEM_NAMESPACE
            ),
        ),
        ("Istio (istiod)", _deployment_available("istiod", mcp_gateway_constants.ISTIO_SYSTEM_NAMESPACE)),
        (
            "RHCL kuadrant-operator",
            _deployment_available(
                "kuadrant-operator-controller-manager", mcp_gateway_constants.KUADRANT_SYSTEM_NAMESPACE
            ),
        ),
        (
            "MCP Gateway controller",
            _deployment_available(
                mcp_gateway_constants.MCP_GATEWAY_CONTROLLER_DEPLOYMENT_NAME,
                mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
            ),
        ),
    )
    missing.extend(label for label, passed in checks if not passed)

    for crd_name in ("mcpgatewayextensions.mcp.kuadrant.io", "mcpvirtualservers.mcp.kuadrant.io"):
        try:
            CustomResourceDefinition(client=admin_client, name=crd_name, ensure_exists=True)
        except ResourceNotFoundError:
            missing.append(f"CRD {crd_name}")

    if missing:
        pytest.skip(
            f"MCP Gateway preflight components missing: {', '.join(missing)}. "
            "See tests/rhoai_mcp/mcp_gateway/README.md (Cluster prerequisites)."
        )


@pytest.fixture(scope="class")
def mcp_gateway_backend_namespace(
    admin_client: DynamicClient,
    teardown_resources: bool,
) -> Generator[Namespace, Any, Any]:
    """Namespace for the rhoai-mcp deployment."""
    with create_ns(
        admin_client=admin_client,
        name=mcp_gateway_constants.RHOAI_MCP_NAMESPACE,
        teardown=teardown_resources,
    ) as ns:
        yield ns


@pytest.fixture(scope="class")
def mcp_gateway_backend_service_account(
    admin_client: DynamicClient,
    mcp_gateway_backend_namespace: Namespace,
) -> Generator[ServiceAccount, Any, Any]:
    """ServiceAccount the rhoai-mcp pod runs as (user-token strategy)."""
    with ServiceAccount(
        client=admin_client,
        name=mcp_gateway_constants.RHOAI_MCP_APP_NAME,
        namespace=mcp_gateway_backend_namespace.name,
        label={
            "app.kubernetes.io/component": "serviceaccount",
            "app.kubernetes.io/name": mcp_gateway_constants.RHOAI_MCP_APP_NAME,
        },
    ) as sa:
        yield sa


@pytest.fixture(scope="class")
def mcp_gateway_backend_cluster_role(
    admin_client: DynamicClient,
    teardown_resources: bool,
) -> Generator[ClusterRole, Any, Any]:
    """ClusterRole needed for the user-token strategy (openshift-oidc overlay).

    Replaces the base SA-as-actor rules: rhoai-mcp validates opaque bearer
    tokens via TokenReview and filters tools per user via SubjectAccessReview.
    """
    with ClusterRole(
        client=admin_client,
        name=mcp_gateway_constants.RHOAI_MCP_CLUSTERROLE_NAME,
        teardown=teardown_resources,
        rules=[
            {
                "apiGroups": ["authentication.k8s.io"],
                "resources": ["tokenreviews"],
                "verbs": ["create"],
            },
            {
                "apiGroups": ["authorization.k8s.io"],
                "resources": ["subjectaccessreviews"],
                "verbs": ["create"],
            },
            {
                "apiGroups": ["user.openshift.io"],
                "resources": ["users"],
                "verbs": ["get"],
            },
        ],
    ) as cr:
        yield cr


@pytest.fixture(scope="class")
def mcp_gateway_backend_cluster_role_binding(
    admin_client: DynamicClient,
    mcp_gateway_backend_namespace: Namespace,
    mcp_gateway_backend_service_account: ServiceAccount,
    mcp_gateway_backend_cluster_role: ClusterRole,
    teardown_resources: bool,
) -> Generator[ClusterRoleBinding, Any, Any]:
    """Bind the rhoai-mcp SA to its ClusterRole."""
    with ClusterRoleBinding(
        client=admin_client,
        name=mcp_gateway_constants.RHOAI_MCP_CLUSTERROLE_NAME,
        teardown=teardown_resources,
        cluster_role=mcp_gateway_backend_cluster_role.name,
        subjects=[
            {
                "kind": "ServiceAccount",
                "name": mcp_gateway_backend_service_account.name,
                "namespace": mcp_gateway_backend_namespace.name,
            }
        ],
    ) as crb:
        yield crb


@pytest.fixture(scope="class")
def mcp_gateway_backend_config(
    admin_client: DynamicClient,
    mcp_gateway_backend_namespace: Namespace,
) -> Generator[ConfigMap, Any, Any]:
    """rhoai-mcp server configuration (streamable-http, user-token strategy).

    Mirrors the base configmap patched by the openshift-oidc kustomize overlay.
    """
    with ConfigMap(
        client=admin_client,
        name=f"{mcp_gateway_constants.RHOAI_MCP_APP_NAME}-config",
        namespace=mcp_gateway_backend_namespace.name,
        label={
            "app.kubernetes.io/component": "config",
            "app.kubernetes.io/name": mcp_gateway_constants.RHOAI_MCP_APP_NAME,
        },
        data={
            "RHOAI_MCP_TRANSPORT": "streamable-http",
            "RHOAI_MCP_HOST": "0.0.0.0",
            "RHOAI_MCP_PORT": str(mcp_gateway_constants.RHOAI_MCP_PORT),
            "RHOAI_MCP_AUTH_MODE": "auto",
            "RHOAI_MCP_LOG_LEVEL": "INFO",
            "RHOAI_MCP_READ_ONLY_MODE": "false",
            "RHOAI_MCP_ENABLE_DANGEROUS_OPERATIONS": "false",
            "RHOAI_MCP_OIDC_ENABLED": "true",
            "RHOAI_MCP_OIDC_TOKEN_MODE": "token-review",
            "RHOAI_MCP_OIDC_KUBE_AUTH_STRATEGY": "user-token",
            "RHOAI_MCP_PLANNER_MODEL_CATALOG_URL": "https://model-catalog.rhoai-model-registries.svc:8443",
        },
    ) as cm:
        yield cm


@pytest.fixture(scope="class")
def rhoai_mcp_service_ca(
    admin_client: DynamicClient,
    mcp_gateway_backend_namespace: Namespace,
) -> Generator[ConfigMap, Any, Any]:
    """OpenShift service-serving CA bundle (Model Catalog TLS verification).

    Separate from the API-server CA — see the openshift-oidc overlay's
    service-ca-configmap.yaml for why pods need it.
    """
    with ConfigMap(
        client=admin_client,
        name=f"{mcp_gateway_constants.RHOAI_MCP_APP_NAME}-service-ca",
        namespace=mcp_gateway_backend_namespace.name,
        label={
            "app.kubernetes.io/component": "config",
            "app.kubernetes.io/name": mcp_gateway_constants.RHOAI_MCP_APP_NAME,
        },
        annotations={"service.beta.openshift.io/inject-cabundle": "true"},
        data={},
    ) as cm:
        yield cm


@pytest.fixture(scope="class")
def rhoai_mcp_server(
    admin_client: DynamicClient,
    request: pytest.FixtureRequest,
    mcp_gateway_backend_namespace: Namespace,
    mcp_gateway_backend_service_account: ServiceAccount,
    mcp_gateway_backend_cluster_role_binding: ClusterRoleBinding,
    mcp_gateway_backend_config: ConfigMap,
    rhoai_mcp_service_ca: ConfigMap,
    mcp_gateway_operators: None,
    teardown_resources: bool,
) -> Generator[MCPServer, Any, Any]:
    """rhoai-mcp deployed via the MCPServer CR (managed by the MCP Lifecycle Operator).

    Mirrors the openshift-oidc-mcpserver kustomize overlay: the operator owns
    the Deployment/Service/NetworkPolicy lifecycle. The overlay's Route is not
    needed — traffic reaches rhoai-mcp through the Istio gateway.
    """
    image = request.config.getoption("--mcp-gateway-rhoai-mcp-image") or mcp_gateway_constants.RHOAI_MCP_ODH_STABLE
    app_name = mcp_gateway_constants.RHOAI_MCP_APP_NAME
    app_labels = {
        "app.kubernetes.io/name": app_name,
        "app.kubernetes.io/component": "server",
    }
    probe = {
        "httpGet": {
            "path": mcp_gateway_constants.RHOAI_MCP_HEALTH_PATH,
            "port": mcp_gateway_constants.RHOAI_MCP_PORT,
        },
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    }
    with MCPServerV1Beta1(
        client=admin_client,
        teardown=teardown_resources,
        name=app_name,
        namespace=mcp_gateway_backend_namespace.name,
        annotations=mcp_gateway_constants.RHOAI_MCP_CATALOG_ANNOTATION,
        label=app_labels,
        extra_labels=app_labels,
        source={
            "type": "ContainerImage",
            "containerImage": {"ref": image, "pullPolicy": "Always"},
        },
        config={
            "port": mcp_gateway_constants.RHOAI_MCP_PORT,
            "path": mcp_gateway_constants.RHOAI_MCP_ENDPOINT_PATH,
            "arguments": ["--transport", "$(RHOAI_MCP_TRANSPORT)"],
            "envFrom": [{"configMapRef": {"name": mcp_gateway_backend_config.name}}],
            "env": [
                {
                    "name": "MODEL_CATALOG_CA_BUNDLE",
                    "value": f"{mcp_gateway_constants.RHOAI_MCP_SERVICE_CA_MOUNT_PATH}/service-ca.crt",
                },
                # F2 (RHAI-14636, verified 2026-12-07): the gateway broker
                # imports backend catalogs with session-less requests, which
                # stateful backends reject — stateless mode is REQUIRED for
                # the server's tools to be visible through the gateway.
                {"name": "RHOAI_MCP_STATELESS_HTTP", "value": "true"},
                # Shared across replicas so workflow tokens verify cross-pod
                {"name": "RHOAI_MCP_WORKFLOW_HMAC_SECRET", "value": "mcp-gateway-e2e-shared-secret"},
            ],
            "storage": [
                {
                    "path": "/tmp",
                    "permissions": "ReadWrite",
                    "source": {"type": "EmptyDir", "emptyDir": {}},
                },
                {
                    "path": mcp_gateway_constants.RHOAI_MCP_SERVICE_CA_MOUNT_PATH,
                    "permissions": "ReadOnly",
                    "source": {
                        "type": "ConfigMap",
                        "configMap": {"name": rhoai_mcp_service_ca.name},
                    },
                },
            ],
        },
        runtime={
            "replicas": 1,
            "resources": {
                "requests": {"cpu": "100m", "memory": "256Mi"},
                "limits": {"cpu": "500m", "memory": "1Gi"},
            },
            "security": {
                "serviceAccountName": mcp_gateway_backend_service_account.name,
                "podSecurityContext": {
                    "runAsNonRoot": True,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "securityContext": {
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
            },
            "health": {
                "livenessProbe": {**probe, "initialDelaySeconds": 10, "periodSeconds": 30},
                "readinessProbe": {**probe, "initialDelaySeconds": 5, "periodSeconds": 10},
            },
        },
    ) as mcp_server:
        mcp_server.wait_for_condition(
            condition="Available",
            status="True",
            timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT,
        )
        yield mcp_server


@pytest.fixture(scope="class")
def mcp_broker_service_account(
    admin_client: DynamicClient,
    mcp_gateway_backend_namespace: Namespace,
) -> Generator[ServiceAccount, Any, Any]:
    """ServiceAccount the broker uses to connect to rhoai-mcp (user-token strategy)."""
    with ServiceAccount(
        client=admin_client,
        name=mcp_gateway_constants.MCP_BROKER_SA_NAME,
        namespace=mcp_gateway_backend_namespace.name,
    ) as sa:
        yield sa


@pytest.fixture(scope="class")
def mcp_broker_token_secret(
    admin_client: DynamicClient,
    mcp_broker_service_account: ServiceAccount,
    teardown_resources: bool,
) -> Generator[Secret, Any, Any]:
    """Long-lived token secret for the broker ServiceAccount (upstream credential)."""
    with Secret(
        client=admin_client,
        name=mcp_gateway_constants.MCP_BROKER_TOKEN_SECRET_NAME,
        namespace=mcp_broker_service_account.namespace,
        teardown=teardown_resources,
        annotations={
            "kubernetes.io/service-account.name": mcp_broker_service_account.name,
        },
        type="kubernetes.io/service-account-token",
    ) as secret:
        for token in TimeoutSampler(
            wait_timeout=60,
            sleep=5,
            func=lambda: secret.instance.data.get("token", ""),
        ):
            if token:
                break
        yield secret


@pytest.fixture(scope="class")
def mcp_broker_catalog_binding(
    admin_client: DynamicClient,
    mcp_broker_service_account: ServiceAccount,
    teardown_resources: bool,
) -> Generator[ClusterRoleBinding, Any, Any]:
    """Grant the broker SA the scoped tool-catalog ClusterRole.

    rhoai-mcp filters its catalog per caller RBAC: with the built-in ``view``
    role the broker sees only ~22 tools (2026-10-14 run), which starves both
    the aggregation assertion (>= 50 tools) and the virtual-server
    set-equality checks. The full catalog requires the runbook's generated
    ``rhoai-mcp-tool-catalog`` ClusterRole (near cluster-admin — test
    clusters only); the suite binds to it but does not generate it.
    """
    with ClusterRoleBinding(
        client=admin_client,
        name=f"{mcp_gateway_constants.MCP_BROKER_SA_NAME}-catalog",
        teardown=teardown_resources,
        cluster_role=mcp_gateway_constants.MCP_BROKER_CATALOG_CLUSTERROLE_NAME,
        subjects=[
            {
                "kind": "ServiceAccount",
                "name": mcp_broker_service_account.name,
                "namespace": mcp_broker_service_account.namespace,
            }
        ],
    ) as crb:
        yield crb


@pytest.fixture(scope="class")
def mcp_gateway(
    admin_client: DynamicClient,
    rhoai_mcp_server: MCPServer,
    teardown_resources: bool,
) -> Generator[Gateway, Any, Any]:
    """Istio-class Gateway with the two-listener pattern.

    The ``backend`` listener (no hostname restriction) is required for
    tools/call routing: the ext_proc router dispatches tool calls by setting
    :authority to the backend service FQDN, which must bypass the broker's
    /mcp path match (runbook Session 4).
    """
    with Gateway(
        client=admin_client,
        name=mcp_gateway_constants.MCP_GATEWAY_NAME,
        namespace=mcp_gateway_constants.GATEWAY_SYSTEM_NAMESPACE,
        gateway_class_name="istio",
        listeners=[
            {
                "name": "mcp",
                "port": 80,
                "protocol": "HTTP",
                "hostname": get_mcp_host(admin_client=admin_client),
                "allowedRoutes": {"namespaces": {"from": "All"}},
            },
            {
                "name": "backend",
                "port": 80,
                "protocol": "HTTP",
                "allowedRoutes": {"namespaces": {"from": "All"}},
            },
        ],
        teardown=teardown_resources,
    ) as gateway:
        gateway.wait_for_condition(
            condition="Programmed",
            status="True",
            timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT,
        )
        yield gateway


@pytest.fixture(scope="class")
def mcp_gateway_extension(
    admin_client: DynamicClient,
    mcp_gateway: Gateway,
    teardown_resources: bool,
) -> Generator[MCPGatewayExtension, Any, Any]:
    """Link the broker to the Gateway's mcp listener."""
    extension = MCPGatewayExtension(
        client=admin_client,
        name=mcp_gateway_constants.MCP_GATEWAY_EXTENSION_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        kind_dict={
            "apiVersion": "mcp.kuadrant.io/v1",
            "kind": "MCPGatewayExtension",
            "metadata": {
                "name": mcp_gateway_constants.MCP_GATEWAY_EXTENSION_NAME,
                "namespace": mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
            },
            "spec": {
                "targetRef": {
                    "group": "gateway.networking.k8s.io",
                    "kind": "Gateway",
                    "name": mcp_gateway.name,
                    "namespace": mcp_gateway.namespace,
                    "sectionName": "mcp",
                }
            },
        },
    )
    with extension:
        yield extension


@pytest.fixture(scope="class")
def rhoai_mcp_backend_route(
    admin_client: DynamicClient,
    mcp_gateway: Gateway,
    rhoai_mcp_server: MCPServer,
    mcp_gateway_backend_namespace: Namespace,
    teardown_resources: bool,
) -> Generator[HTTPRoute, Any, Any]:
    """Route backend hostnames straight to the rhoai-mcp service (Session 4 fix)."""
    service_fqdn = f"{mcp_gateway_constants.RHOAI_MCP_APP_NAME}.{mcp_gateway_backend_namespace.name}.svc.cluster.local"
    with HTTPRoute(
        client=admin_client,
        name=mcp_gateway_constants.RHOAI_MCP_BACKEND_ROUTE_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        hostnames=[service_fqdn],
        parent_refs=[
            {
                "group": "gateway.networking.k8s.io",
                "kind": "Gateway",
                "name": mcp_gateway.name,
                "namespace": mcp_gateway.namespace,
                "sectionName": "backend",
            }
        ],
        rules=[
            {
                "backendRefs": [
                    {
                        "name": mcp_gateway_constants.RHOAI_MCP_APP_NAME,
                        "namespace": mcp_gateway_backend_namespace.name,
                        "port": mcp_gateway_constants.RHOAI_MCP_PORT,
                        "group": "",
                        "kind": "Service",
                    }
                ],
                "matches": [{"path": {"type": "PathPrefix", "value": "/"}}],
            }
        ],
    ) as route:
        yield route


@pytest.fixture(scope="class")
def mcp_gateway_extension_reference_grant(
    admin_client: DynamicClient,
    mcp_gateway_extension: MCPGatewayExtension,
    teardown_resources: bool,
) -> Generator[ReferenceGrant, Any, Any]:
    """Allow the mcp-system MCPGatewayExtension to reference the gateway-system Gateway."""
    with ReferenceGrant(
        client=admin_client,
        name=mcp_gateway_constants.MCP_EXTENSION_REFERENCE_GRANT_NAME,
        namespace=mcp_gateway_constants.GATEWAY_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        from_=[
            {
                "group": "mcp.kuadrant.io",
                "kind": "MCPGatewayExtension",
                "namespace": mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
            }
        ],
        to=[{"group": "gateway.networking.k8s.io", "kind": "Gateway"}],
    ) as grant:
        yield grant


@pytest.fixture(scope="class")
def rhoai_mcp_backend_reference_grant(
    admin_client: DynamicClient,
    rhoai_mcp_backend_route: HTTPRoute,
    mcp_gateway_backend_namespace: Namespace,
    teardown_resources: bool,
) -> Generator[ReferenceGrant, Any, Any]:
    """Allow the mcp-system backend HTTPRoute to reference the test namespace Service.

    Without it the route reports ResolvedRefs=False (RefNotPermitted) and
    traffic cannot reach the server.
    """
    with ReferenceGrant(
        client=admin_client,
        name=mcp_gateway_constants.MCP_BACKEND_REFERENCE_GRANT_NAME,
        namespace=mcp_gateway_backend_namespace.name,
        teardown=teardown_resources,
        from_=[
            {
                "group": "gateway.networking.k8s.io",
                "kind": "HTTPRoute",
                "namespace": mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
            }
        ],
        to=[{"group": "", "kind": "Service"}],
    ) as grant:
        yield grant


@pytest.fixture(scope="class")
def mcp_broker_credential_secret(
    admin_client: DynamicClient,
    mcp_broker_token_secret: Secret,
    teardown_resources: bool,
) -> Generator[Secret, Any, Any]:
    """Bearer credential for the broker SA, consumed via the registration's credentialRef.

    The mcp.kuadrant.io/secret=true label is required by registration
    validation; the token value includes the "Bearer " prefix.
    """
    broker_token = base64.b64decode(mcp_broker_token_secret.instance.data["token"]).decode()
    with Secret(
        client=admin_client,
        name=mcp_gateway_constants.MCP_BROKER_CREDENTIAL_SECRET_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        label={"mcp.kuadrant.io/secret": "true"},  # pragma: allowlist secret
        string_data={"token": f"Bearer {broker_token}"},
    ) as secret:
        yield secret


@pytest.fixture(scope="class")
def mcp_server_registration(
    admin_client: DynamicClient,
    mcp_gateway_extension_reference_grant: ReferenceGrant,
    rhoai_mcp_backend_route: HTTPRoute,
    rhoai_mcp_backend_reference_grant: ReferenceGrant,
    mcp_broker_credential_secret: Secret,
    teardown_resources: bool,
) -> Generator[MCPServerRegistration, Any, Any]:
    """Register the rhoai-mcp backend route as a broker server (prefix rhoai_)."""
    registration = MCPServerRegistration(
        client=admin_client,
        name=mcp_gateway_constants.MCP_SERVER_REGISTRATION_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        kind_dict={
            "apiVersion": "mcp.kuadrant.io/v1",
            "kind": "MCPServerRegistration",
            "metadata": {
                "name": mcp_gateway_constants.MCP_SERVER_REGISTRATION_NAME,
                "namespace": mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
            },
            "spec": {
                "prefix": "rhoai_",
                "credentialRef": {
                    "name": mcp_gateway_constants.MCP_BROKER_CREDENTIAL_SECRET_NAME,
                    "key": "token",
                },
                "targetRef": {
                    "group": "gateway.networking.k8s.io",
                    "kind": "HTTPRoute",
                    "name": mcp_gateway_constants.RHOAI_MCP_BACKEND_ROUTE_NAME,
                    "namespace": mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
                },
            },
        },
    )
    with registration:
        registration.wait_for_condition(
            condition="Ready",
            status="True",
            timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT,
        )
        yield registration


@pytest.fixture(scope="class")
def mcp_broker_config(
    admin_client: DynamicClient,
    mcp_server_registration: MCPServerRegistration,
    mcp_broker_catalog_binding: ClusterRoleBinding,
    mcp_gateway_backend_namespace: Namespace,
) -> Generator[None, Any, Any]:
    """Wire the broker to rhoai-mcp via the registration and wait for reconcile.

    The v1.0.1 controller builds mcp-gateway-config ONLY from
    MCPServerRegistrations (2026-10-12 runbook validation): the targetRef
    route supplies the server hostname, the credentialRef secret supplies the
    Bearer credential. The broker watches the config secret and reloads on
    change — no restart needed.
    """
    service_fqdn = f"{mcp_gateway_constants.RHOAI_MCP_APP_NAME}.{mcp_gateway_backend_namespace.name}.svc.cluster.local"

    # The controller creates its canonical mcp-gateway-route on reconcile.
    gateway_route = HTTPRoute(
        client=admin_client,
        name=mcp_gateway_constants.MCP_GATEWAY_ROUTE_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
    )
    for exists in TimeoutSampler(
        wait_timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT,
        sleep=10,
        func=lambda: gateway_route.exists,
    ):
        if exists:
            break

    config_secret = Secret(
        client=admin_client,
        name=mcp_gateway_constants.MCP_GATEWAY_CONFIG_SECRET_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
    )

    def _config_yaml() -> str:
        return base64.b64decode(config_secret.instance.data.get("config.yaml", "")).decode()

    for config_ready in TimeoutSampler(
        wait_timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT,
        sleep=10,
        func=lambda: f"hostname: {service_fqdn}" in _config_yaml() and "credential: Bearer" in _config_yaml(),
    ):
        if config_ready:
            break

    yield


@pytest.fixture(scope="class")
def mcp_auth_policy(
    admin_client: DynamicClient,
    mcp_broker_config: None,
    mcp_test_token: str,
    teardown_resources: bool,
) -> Generator[AuthPolicy, Any, Any]:
    """JWT authentication on the gateway route, validated against the cluster OIDC issuer.

    kubernetesTokenReview is deliberately NOT used: the bundled Authorino
    returns authenticated=false for valid tokens (documented upstream bug).
    The issuer is read from the test JWT's ``iss`` claim — whatever signed the
    token is what the policy should validate against.
    """
    with AuthPolicy(
        client=admin_client,
        name="mcp-auth",
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        target_ref={
            "group": "gateway.networking.k8s.io",
            "kind": "HTTPRoute",
            "name": mcp_gateway_constants.MCP_GATEWAY_ROUTE_NAME,
        },
        rules={
            "authentication": {
                "openshift-token": {
                    "credentials": {"authorizationHeader": {"prefix": "Bearer"}},
                    "jwt": {"issuerUrl": get_oidc_issuer_from_token(token=mcp_test_token)},
                }
            }
        },
    ) as policy:
        policy.wait_for_condition(
            condition="Accepted", status="True", timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT
        )
        policy.wait_for_condition(
            condition="Enforced", status="True", timeout=mcp_gateway_constants.RESOURCE_WAIT_TIMEOUT
        )
        yield policy


@pytest.fixture(scope="class")
def mcp_virtual_servers(
    admin_client: DynamicClient,
    mcp_broker_config: None,
    teardown_resources: bool,
) -> Generator[list[MCPVirtualServer], Any, Any]:
    """Two MCPVirtualServer CRs plus the broker RBAC to read them (Session 6).

    Without the Role/RoleBinding the broker's live K8s lookup fails silently
    and virtual server headers return the FULL tool list.
    """
    definitions = (
        (
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_PROJECT_OPS,
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_PROJECT_OPS_TOOLS,
        ),
        (
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_MODEL_DISCOVERY,
            mcp_gateway_constants.MCP_VIRTUAL_SERVER_MODEL_DISCOVERY_TOOLS,
        ),
    )
    role = Role(
        client=admin_client,
        name="mcp-broker-virtualservers",
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        rules=[
            {
                "apiGroups": ["mcp.kuadrant.io"],
                "resources": ["mcpvirtualservers"],
                "verbs": ["get", "list"],
            }
        ],
    )
    role_binding = RoleBinding(
        client=admin_client,
        name="mcp-broker-virtualservers",
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
        teardown=teardown_resources,
        role_ref_kind="Role",
        role_ref_name=role.name,
        subjects_kind="ServiceAccount",
        subjects_name=mcp_gateway_constants.MCP_BROKER_DEPLOYMENT_NAME,
        subjects_namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
    )
    servers = [
        MCPVirtualServer(
            client=admin_client,
            name=name,
            namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
            teardown=teardown_resources,
            kind_dict={
                "apiVersion": "mcp.kuadrant.io/v1",
                "kind": "MCPVirtualServer",
                "metadata": {
                    "name": name,
                    "namespace": mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
                },
                "spec": {"tools": list(tools)},
            },
        )
        for name, tools in definitions
    ]
    with ExitStack() as stack:
        stack.enter_context(cm=role)
        stack.enter_context(cm=role_binding)
        for server in servers:
            stack.enter_context(cm=server)
        yield servers


@pytest.fixture(scope="class")
def mcp_test_service_account(
    admin_client: DynamicClient,
    mcp_gateway_operators: None,
) -> Generator[ServiceAccount, Any, Any]:
    """ServiceAccount used to mint test JWTs (valid against the AuthPolicy)."""
    with ServiceAccount(
        client=admin_client,
        name=mcp_gateway_constants.MCP_TEST_SA_NAME,
        namespace=mcp_gateway_constants.MCP_SYSTEM_NAMESPACE,
    ) as sa:
        yield sa


@pytest.fixture(scope="class")
def mcp_test_token(mcp_test_service_account: ServiceAccount) -> str:
    """Bound SA JWT signed by the cluster OIDC issuer."""
    return create_inference_token(model_service_account=mcp_test_service_account)


@pytest.fixture(scope="class")
def mcp_gateway_endpoint(
    admin_client: DynamicClient,
    mcp_auth_policy: AuthPolicy,
    mcp_virtual_servers: list[MCPVirtualServer],
) -> tuple[str, str]:
    """(url, host-header) for the gateway endpoint.

    Portability: requests go to the Istio LoadBalancer directly with a Host
    header override, so the suite does not depend on cluster DNS (runbook
    Phase 4, DNS portability — option B).
    """
    lb_hostname = get_istio_lb_hostname(admin_client=admin_client)
    return (
        f"http://{lb_hostname}{mcp_gateway_constants.RHOAI_MCP_ENDPOINT_PATH}",
        get_mcp_host(admin_client=admin_client),
    )


@pytest.fixture()
def mcp_session(
    mcp_gateway_endpoint: tuple[str, str],
    mcp_test_token: str,
) -> str:
    """A fresh authenticated MCP session (initialize handshake)."""
    url, host = mcp_gateway_endpoint
    return mcp_initialize(url=url, token=mcp_test_token, host=host)
