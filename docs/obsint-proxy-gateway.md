# Obsint proxy — sandbox services gateway

`deploy/proxy-template.yaml` exposes the **existing**
`devbot-obsint-processing-proxy` Deployment as an authenticated services
gateway for cross-cluster sandboxed agents. The change is additive: no second
Deployment, no new proxy image, and no changes to the legacy bot Service,
bot/monitoring NetworkPolicy rules, listeners, KEDA schedules, params, or
secret references. `deploy/template.yaml` (bot deployment) is untouched.

## Objects added to the existing proxy

| Object | Purpose |
| --- | --- |
| `ServiceAccount ${PROXY_NAME}` | OAuth client identity for the gateway sidecar (bearer-only, no redirect URI) |
| `ClusterRoleBinding ${PROXY_NAME}-auth-delegator` | Lets the sidecar post TokenReview / SubjectAccessReview |
| `oauth-services` sidecar (`:8453`) | oauth-proxy in front of the loopback mux `127.0.0.1:8454` |
| `Service ${PROXY_NAME}-gateways` | ClusterIP exposing only `:8453` |
| `Route ${PROXY_NAME}-services` | Edge TLS (Redirect), host `${SERVICE_GATEWAY_URL}` |
| NetworkPolicy rule | Router ingress (`network.openshift.io/policy-group: ingress`) on `:8453` only |

The cookie-signing secret is projected from the existing `${PROXY_SECRET_NAME}`
(`devbot-secrets`) key `session_secret`; no Secret objects are created or
duplicated.

## Pod service-account identity (important)

The Deployment pod spec sets `serviceAccountName: ${PROXY_NAME}` (as the
shared proxy template does for `devbot-proxy`). This is required, not
cosmetic: the projected token mounted in the sidecar is minted for the
**pod's** service account, and only `${PROXY_NAME}` is bound to
`system:auth-delegator` via the `${PROXY_NAME}-auth-delegator`
ClusterRoleBinding. Without it the pod runs as namespace `default`, whose
token cannot post TokenReview or SubjectAccessReview — every request would
fail authentication at the API server. The SA holds no other permissions.

This changes the identity of the proxy container too, but it is harmless:
`automountServiceAccountToken` stays `false`, the proxy container has zero
`volumeMounts`, so it never sees any API token — it only loses its nominal
(unused) membership in `default`.

## Authentication contract

Mirrors the reviewed shared-proxy template in `OpenShift-Fleet/rehor`
(`deploy/template.yaml`):

- Clients present a dispatcher-minted service-account bearer token.
- The sidecar validates it via TokenReview and authorizes via
  `--openshift-delegate-urls` requiring `create` on
  `serviceaccounts/token` for `${MODEL_PROXY_TOKEN_SERVICE_ACCOUNT}`
  (default `devbot-memory-server`) — exactly the credential the dispatcher
  delivers to sandboxed agents.
- The mux itself never validates bearers; the sidecar is the authentication
  boundary.

## Projected API token (important)

The pod keeps `automountServiceAccountToken: false` so the secrets-holding
proxy container never receives an API token. The sidecar instead mounts a
projected volume (`token` with `expirationSeconds: 3600`, `kube-root-ca.crt`
as `ca.crt`, downward-API `namespace`; `defaultMode: 0644`) at the standard
path `/var/run/secrets/kubernetes.io/serviceaccount` — the pinned
`ose-oauth-proxy-rhel9` image uses client-go `rest.InClusterConfig()`, which
hardcodes that path. Do not use a custom mount path.

## Parameters

| Parameter | Default | Meaning |
| --- | --- | --- |
| `AGENT_HTTP_GATEWAY_ENABLED` | `false` | Gates the loopback mux `:8454`; sidecar returns 502 while off |
| `SERVICE_GATEWAY_URL` | `""` | Route host; empty = router-assigned. Pin a stable host when enabling |
| `MODEL_PROXY_TOKEN_SERVICE_ACCOUNT` | `devbot-memory-server` | SA identity the dispatcher mints tokens for |

## Status and rollout

This template alone does **not** activate the endpoint. It renders with the
gateway disabled (`AGENT_HTTP_GATEWAY_ENABLED=false`,
`SERVICE_GATEWAY_URL` empty) — the mux stays off and the sidecar returns 502.
The `session_secret` key in `devbot-secrets` is a mandatory volume for the
oauth sidecar, even while the gateway is disabled, so it must exist before
the template is first deployed.

To enable (separate app-interface change, not in this repo):

1. Set `AGENT_HTTP_GATEWAY_ENABLED=true` and pin `SERVICE_GATEWAY_URL` on the
   proxy template parameters in the app-interface SaaS file.
2. Grant the token-identity SA (`MODEL_PROXY_TOKEN_SERVICE_ACCOUNT`)
   `create` on `serviceaccounts/token` for itself (Role/RoleBinding), mirroring
   the dispatcher's token-request role.

Sandbox traffic additionally requires the Rehor dispatcher/proxy image to
include per-profile `PROXY_URL` support and the new mux policy paths —
`/glitchtip/**` and the registry paths: an exact unauthenticated `GET /v2/`
returning only the Bearer challenge, plus authenticated
`/v2/registry.redhat.io/**` (a Skopeo mirror `location` of
`<gateway-host>/registry.redhat.io` emits `/v2/registry.redhat.io/<repo>/...`).
Signature verification additionally needs one narrow sigstore route,
`/registry.redhat.io/containers/sigstore/registry.redhat.io/**` rewritten to
upstream `https://registry.redhat.io/containers/sigstore/**`; see the
[registry access reference](instance/developer-bot/agent/.opencode/skills/resolve-cve/reference/redhat-registry-proxy.md)
for the client side and the exact lookaside path shape. Do not assume the
current proxy image serves those routes yet.
