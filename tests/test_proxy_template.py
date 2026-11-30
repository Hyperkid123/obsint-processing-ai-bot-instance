"""Pin the sandbox services-gateway additions to deploy/proxy-template.yaml.

The gateway must stay additive on the EXISTING proxy Deployment: legacy bot
Service, bot/monitoring NetworkPolicy rules, listeners, and secret refs stay
unchanged; only the oauth-services sidecar, its projected API token, the
-gateways Service, the -services Route, and router ingress on :8453 are new.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = REPOSITORY_ROOT / "deploy" / "proxy-template.yaml"

DUMMY_PARAMS = {
    "NAMESPACE": "test-ns",
    "PROXY_IMAGE_TAG": "test-tag",
    "GCP_PROJECT_ID": "test-project",
    "GCP_REGION": "us-east1",
    "VERTEX_ALLOWED_MODELS": "test-model",
}

GATEWAY_DEFAULTS = {
    "AGENT_HTTP_GATEWAY_ENABLED": "false",
    "SERVICE_GATEWAY_URL": "",
    "MODEL_PROXY_TOKEN_SERVICE_ACCOUNT": "devbot-memory-server",
}


def _template() -> dict:
    return yaml.safe_load(TEMPLATE_PATH.read_text())


def _render(overrides: dict[str, str] | None = None) -> list[dict]:
    template = _template()
    params = {
        p["name"]: p.get("value", "")
        for p in template["parameters"]
        if not p.get("required")
    }
    params.update(DUMMY_PARAMS)
    params.update(GATEWAY_DEFAULTS)
    params.update(overrides or {})
    text = TEMPLATE_PATH.read_text()
    text = re.sub(r"\$\{([A-Z][A-Z0-9_]*)\}", lambda m: params[m.group(1)], text)
    return list(yaml.safe_load_all(text))[0]["objects"]


def _deployment(objects: list[dict]) -> dict:
    return next(o for o in objects if o["kind"] == "Deployment")


def test_gateway_parameters_default_to_disabled() -> None:
    params = {p["name"]: p for p in _template()["parameters"]}
    assert params["AGENT_HTTP_GATEWAY_ENABLED"]["value"] == "false"
    assert params["SERVICE_GATEWAY_URL"]["value"] == ""
    assert params["MODEL_PROXY_TOKEN_SERVICE_ACCOUNT"]["value"] == "devbot-memory-server"


def test_gateway_objects_are_additive_on_existing_deployment() -> None:
    objects = _render()
    kinds = [(o["kind"], o["metadata"]["name"]) for o in objects]

    # Exactly one Deployment: the existing proxy, no second one.
    deployments = [o for o in objects if o["kind"] == "Deployment"]
    assert len(deployments) == 1
    assert deployments[0]["metadata"]["name"] == "devbot-obsint-processing-proxy"

    assert ("ServiceAccount", "devbot-obsint-processing-proxy") in kinds
    binding = next(o for o in objects if o["kind"] == "ClusterRoleBinding")
    assert binding["metadata"]["name"] == "devbot-obsint-processing-proxy-auth-delegator"
    assert binding["roleRef"]["name"] == "system:auth-delegator"
    assert binding["subjects"] == [{
        "kind": "ServiceAccount",
        "name": "devbot-obsint-processing-proxy",
        "namespace": "test-ns",
    }]

    gateway_service = next(
        o for o in objects
        if o["kind"] == "Service" and o["metadata"]["name"].endswith("-gateways")
    )
    assert gateway_service["spec"]["ports"] == [{
        "port": 8453,
        "targetPort": "gateway-auth",
        "protocol": "TCP",
        "name": "gateway-auth",
    }]


def test_projected_token_mounted_only_in_oauth_sidecar() -> None:
    objects = _render()
    pod = _deployment(objects)["spec"]["template"]["spec"]

    # Pod-level automount stays false: the secrets-holding proxy container
    # must never receive an API token.
    assert pod["automountServiceAccountToken"] is False
    # The pod runs as the dedicated proxy SA: the projected token is
    # minted for the pod's SA, and only that SA has the auth-delegator
    # binding needed for TokenReview/SubjectAccessReview.
    assert pod["serviceAccountName"] == "devbot-obsint-processing-proxy"
    binding = next(o for o in objects if o["kind"] == "ClusterRoleBinding")
    subject = binding["subjects"][0]
    assert subject["kind"] == "ServiceAccount"
    assert subject["name"] == pod["serviceAccountName"]
    assert subject["namespace"] == "test-ns"

    volumes = {v["name"]: v for v in pod["volumes"]}
    projected = volumes["oauth-services-api-token"]["projected"]
    assert projected["defaultMode"] == 0o644
    sources = projected["sources"]
    assert sources[0]["serviceAccountToken"] == {
        "path": "token",
        "expirationSeconds": 3600,
    }
    assert sources[1]["configMap"]["name"] == "kube-root-ca.crt"
    assert sources[1]["configMap"]["items"] == [{"key": "ca.crt", "path": "ca.crt"}]
    assert sources[2]["downwardAPI"]["items"] == [{
        "path": "namespace",
        "fieldRef": {"fieldPath": "metadata.namespace"},
    }]

    cookie = volumes["oauth-proxy-cookie-secret"]["secret"]
    assert cookie["secretName"] == "devbot-secrets"
    assert cookie["items"] == [{"key": "session_secret", "path": "session_secret"}]

    containers = {c["name"]: c for c in pod["containers"]}
    # The pinned oauth-proxy image hardcodes the standard serviceaccount
    # path via rest.InClusterConfig(); custom mount paths break it.
    assert containers["oauth-services"]["volumeMounts"] == [
        {"name": "oauth-proxy-cookie-secret", "mountPath": "/etc/secrets", "readOnly": True},
        {
            "name": "oauth-services-api-token",
            "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount",
            "readOnly": True,
        },
    ]
    # Legacy proxy container keeps no mounts and no API token.
    assert "volumeMounts" not in containers["proxy"]


def test_oauth_services_sidecar_auth_contract() -> None:
    objects = _render()
    sidecar = next(
        c for c in _deployment(objects)["spec"]["template"]["spec"]["containers"]
        if c["name"] == "oauth-services"
    )
    args = sidecar["args"]
    assert "-http-address=:8453" in args
    assert "-upstream=http://127.0.0.1:8454" in args
    assert "-openshift-ca=/var/run/secrets/kubernetes.io/serviceaccount/ca.crt" in args
    assert "--cookie-secret-file=/etc/secrets/session_secret" in args
    assert "--client-id=system:serviceaccount:test-ns:devbot-obsint-processing-proxy" in args
    assert "--client-secret-file=/var/run/secrets/kubernetes.io/serviceaccount/token" in args

    sar = next(a for a in args if a.startswith("--openshift-sar="))
    delegate = next(a for a in args if a.startswith("--openshift-delegate-urls="))
    assert '"resourceName": "devbot-memory-server"' in sar
    assert '"name": "devbot-memory-server"' in delegate
    assert '"namespace": "test-ns"' in sar
    assert '"namespace": "test-ns"' in delegate

    ports = sidecar["ports"]
    assert ports == [{
        "containerPort": 8453,
        "name": "gateway-auth",
        "protocol": "TCP",
    }]


def test_oauth_services_skip_auth_regex_ping_and_sigstore_only() -> None:
    objects = _render()
    sidecar = next(
        c for c in _deployment(objects)["spec"]["template"]["spec"]["containers"]
        if c["name"] == "oauth-services"
    )
    args = sidecar["args"]

    # Exactly one skip-auth exception combining both public paths in a
    # single anchored alternation (avoids oauth-proxy flag-parser
    # ambiguity when --skip-auth-regex is repeated):
    # 1. Exact Docker API version ping: Skopeo 1.24 needs the mux's
    #    challenge-only 401 before it sends its bearer.
    # 2. The exact Sigstore object grammar under the registry mux prefix:
    #    public signature metadata, mirroring the legacy anonymous fetch.
    #    Keep oauth-proxy's bypass as narrow as the mux handler's validation.
    skip_args = [a for a in args if a.startswith("--skip-auth-regex=")]
    assert skip_args == [
        "--skip-auth-regex=^(/v2/$|/registry\\.redhat\\.io/containers/"
        "sigstore/registry\\.redhat\\.io/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
        "(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*@sha256=[0-9a-f]{64}/"
        "signature-[0-9]+$)",
    ]

    # No broader bypass, no unanchored/unescaped variants, and no split
    # into multiple flags: image pulls (/v2/registry.redhat.io/**) and
    # all other paths keep requiring the dispatcher bearer at the sidecar.
    for forbidden in (
        "--skip-auth-regex=/v2/.*",
        "--skip-auth-regex=/v2/",
        "--skip-auth-regex=/v2",
        "--skip-auth-regex=^/v2",
        "--skip-auth-regex=/v2/registry",
        "--skip-auth-regex=/registry.redhat.io/.*",
        "--skip-auth-regex=/registry.redhat.io/",
        "--skip-auth-regex=/registry.redhat.io/containers/sigstore/"
        "registry.redhat.io/",
        "--skip-auth-regex=^/registry.redhat.io/containers/sigstore/"
        "registry.redhat.io/",
        "--skip-auth-regex=^/registry\\.redhat\\.io/containers/sigstore/"
        "registry\\.redhat\\.io$",
        "--skip-auth-regex=^/registry\\.redhat\\.io/containers/sigstore/"
        "registry\\.redhat\\.io/[a-z0-9]+.*/signature-[0-9]+$",
        "--skip-auth-regex=^/v2/$",
        "--skip-auth-regex=^/registry\\.redhat\\.io/containers/sigstore/"
        "registry\\.redhat\\.io/",
    ):
        assert forbidden not in skip_args


def test_proxy_env_gains_gateway_flag_and_api_urls() -> None:
    objects = _render({"AGENT_HTTP_GATEWAY_ENABLED": "true"})
    proxy = next(
        c for c in _deployment(objects)["spec"]["template"]["spec"]["containers"]
        if c["name"] == "proxy"
    )
    env = {e["name"]: e.get("value") for e in proxy["env"]}
    assert env["GITHUB_API_URL"] == "https://api.github.com"
    assert env["GITLAB_API_URL"] == "https://gitlab.cee.redhat.com"
    # Naive substitution leaves a bare true; oc process would quote it.
    assert str(env["AGENT_HTTP_GATEWAY_ENABLED"]).lower() == "true"


def test_route_and_networkpolicy_preserve_legacy_rules() -> None:
    objects = _render({"SERVICE_GATEWAY_URL": "gw.example.com"})
    route = next(o for o in objects if o["kind"] == "Route")
    assert route["metadata"]["name"] == "devbot-obsint-processing-proxy-services"
    assert route["spec"]["host"] == "gw.example.com"
    assert route["spec"]["to"]["name"] == "devbot-obsint-processing-proxy-gateways"
    assert route["spec"]["port"]["targetPort"] == "gateway-auth"
    assert route["spec"]["tls"] == {
        "termination": "edge",
        "insecureEdgeTerminationPolicy": "Redirect",
    }

    policy = next(o for o in objects if o["kind"] == "NetworkPolicy")
    bot_rule, router_rule, monitoring_rule = policy["spec"]["ingress"]
    assert bot_rule["from"][0]["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/component": "bot",
        "devbot-proxy-client": "devbot-obsint-processing-proxy",
    }
    assert [p["port"] for p in bot_rule["ports"]] == [
        3128, 9090, 8443, 8444, 8446, 8447, 8448, 8450, 8451,
    ]
    assert router_rule["from"][0]["namespaceSelector"]["matchLabels"] == {
        "network.openshift.io/policy-group": "ingress",
    }
    assert [p["port"] for p in router_rule["ports"]] == [8453]
    assert [p["port"] for p in monitoring_rule["ports"]] == [9091]

    # Legacy bot-facing Service is untouched: no gateway port added.
    main_service = next(
        o for o in objects
        if o["kind"] == "Service" and o["metadata"]["name"] == "devbot-obsint-processing-proxy"
    )
    assert [p["port"] for p in main_service["spec"]["ports"]] == [
        3128, 9090, 8443, 8444, 8446, 8447, 8448, 8450, 8451, 9091,
    ]
