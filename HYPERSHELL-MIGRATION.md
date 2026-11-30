# Obsint HyperShell migration draft

This prepares dispatcher profiles for the three obsint instances (developer
bot, backlog groomer, watchduty). It does not enable the dispatcher or replace
the existing deployments. Do not enable this repository in the dispatcher until
the gates below are complete — this draft is expected to stay open longer than
the other instance migrations because of the proxy and secret dependencies.

## What changes here

- Each profile gains the dispatcher profile layer: sandbox image (`tag:
  latest`, newest promoted Konflux build of main), top-level non-secret `env`
  (instance identity, label, config path, coordinator engine), and declarative
  TypeScript preflights executed by the dispatcher's engine instead of the
  workflow Python sets. The OpenCode/OpenAI migration itself (runtime,
  provider, models, native AGENTS/subagents/skills) is already on master and
  unchanged here.
- Preflight ports live in Rehor (`@rehor/preflights`):
  `obsint-jenkins-status`, `obsint-mintmaker-prs`,
  `obsint-weekly-status-update` (watchduty), `obsint-backlog-scan`,
  `obsint-cve-scan` (groomer), `obsint-cve-ci-review` (developer bot), plus
  the shared `gh-pr-status` / `gl-mr-status` / `jira-sprint` set. The
  workflow manifests keep their Python preflight lists as the legacy rollback
  path.
- Instance IDs, labels, and board settings are copied from the current stage
  GitOps deployment; changing an instance ID hides its existing tasks.

## Before rollout

1. Rehor PR #667 (preflights package), #668 (top-level
   `env`), and the obsint preflights port (#670) are merged; deploy a dispatcher
   image containing them. Older dispatchers ignore top-level `env` and cannot
   run the declared preflights. The `dev-bot` submodule is pinned to merged Rehor
   master `6ad582c` (#701 tip), which carries the env-unit preflight handling,
   native sandbox environment delivery, Tier 2 `sandbox.env` secret rendering,
   rendering of `${{ secret(...) }}` placeholders in preflight `with:`
   parameters (#694), coordinator forwarding of workflow environment
   variables (#691), constrained per-profile egress requests (#690), durable
   memory-server task documents (#693), and runtime-agnostic GitLab transport
   guidance (#695), plus the Renovate preflights (#689), which this
   repository does not declare, Fabric-only preflight fixes (#692, #697), and
   a deploy-side devbot-proxy memory-limit bump (#696), none of which affect
   these profiles. Added since the previous pin (`b1d4f0e`): the
   `obsint-cve-scan` security-label candidate scan (#698 — the Rehor side of
   gate 8), per-profile services gateway selection through the reserved,
   secret-renderable `sandbox.env` `PROXY_URL` (#700), the literal
   `secret()` grammar with provenance checks and the obsint Slack webhook
   with-params — `obsint-jenkins-status` `webhook` and
   `obsint-weekly-status-update` `webhook`/`weeklyStatusWebhook` (#701) —
   and profile-declared egress granted directly behind
   `AGENT_DISPATCHER_PUBLIC_EGRESS_ENABLED`, removing the approval registry
   (#699).
2. **Separate proxy decision (hard gate).** The existing obs-int team proxy
   is reused as the sandbox services gateway — no second gateway Deployment
   is introduced. Its new authenticated Route lands as PR #112 plus
   app-interface !221016; dispatcher sandboxes select it per profile via
   the reserved, secret-renderable `sandbox.env` `PROXY_URL` (Rehor #700,
   carried by this pin; the dispatcher-side
   `AGENT_DISPATCHER_PROFILE_GATEWAY_ENABLED` flag lands with the dispatcher
   image bump), never a change to a legacy template. The proxy keeps its
   existing credential set — the GlitchTip org token
   (`obsint-processing-glitchtip`) and the registry.redhat.io account
   (`obsint-processing-registry-redhat`) stay mounted proxy-side and are
   never copied to Tier 2; auth is proxy-injected, never a sandbox env
   var. The legacy bot deployments and KEDA scalers stay untouched until
   cutover. The Route PRs must merge before any dispatcher enablement.
3. **Secret wiring (hard gate, not in this PR).** App-interface (!221012)
   materializes exactly two tier-2 Kubernetes Secrets via External Secrets
   Operator `dataFrom.extract`: `obsint-rehor-proxy-url` (from the vault
   `proxy-url` object) and `obsint-rehor-slack-webhooks` (from the vault
   `slack-webhooks` object). `dataFrom.extract` preserves the vault
   objects' property names, so secret references must use the actual
   synced keys, taken from the vault objects — not guessed; the vault path
   itself stays out of this repository. The existing gateway-side
   credentials — GlitchTip (`obsint-processing-glitchtip`) and
   registry.redhat.io (`obsint-processing-registry-redhat`) — stay
   proxy-side and are NOT copied to tier 2 (gate 2); sandbox access to
   those services flows through the selected gateway with proxy-injected
   auth. Agent-side Slack follows the established Tier 2 pattern
   (`sandbox.env` `SLACK_WEBHOOK_URL` and the weekly-status override as
   secret references into `obsint-rehor-slack-webhooks`, sends routed
   through the memory server). The only dispatcher-side Slack consumers
   are the preflights' no-session reports (jenkins-status skip-path
   compact reports, the weekly-status Friday announcement), which need
   `AGENT_DISPATCHER_SLACK_WEBHOOKS` wiring or degrade to the ported
   no-webhook path. Jenkins instance endpoints are non-secret deployment
   parameters (`AGENT_DISPATCHER_JENKINS_INSTANCES`). The
   preflight-parameter secret rendering (#694) also makes secret-backed
   `with:` values a concrete option for the watchduty Slack with-params.
   Placeholder comments in the three instance `instance.yaml` files mark
   exactly where the secret rendering will land — the `sandbox.env`
   PROXY_URL/Slack blocks and the commented with-param forms — targeting
   the two Secret names above; they stay commented until the
   ExternalSecrets sync and the actual key names are confirmed, because
   a live reference fails rendering (fail-closed) at deploy time while
   the Secret or key is missing. No secret values, paths, or live
   references belong in this repository.
4. Dispatcher runtime wiring: a writable persistent preflight state directory
   (self-throttle and weekly-marker bookkeeping) and network egress from the
   dispatcher to the Jenkins hosts and the Slack webhook endpoint.
5. Promote a runner image built from the pinned `dev-bot` submodule
   (`6ad582c`) and verify the configured `latest` tag resolves to it. The
   dispatcher checks out the config repository and its pinned submodule
   separately from the baked runner image; their contents must stay compatible.
6. Schedule parity: each profile's `schedule:` declaration now mirrors its
   legacy KEDA window from app-interface (developer-bot Mon-Fri 08:00-18:00
   Prague; backlog-groomer and watchduty Mon-Fri 08:00-16:00 Prague), so the
   dispatcher starts no sessions outside the windows the legacy deployments
   used. The ported preflights keep self-throttling inside them (mintmaker
   8 h, weekly-status Friday/Monday windows, groomer Wednesday gate);
   in-flight sessions drain past a window's end. Confirm the windows still
   match intent before cutover so legacy runners and the dispatcher never
   process the same instance simultaneously.
7. The `jira-sprint` `email` candidate pass is unconfigured (the bot's Jira
   identity is a deployment secret); validate assigned-ticket behavior before
   cutover. The shared tier-1 `devbot-secrets` `jira-email` remains the
   default identity; this migration declares no per-instance email override
   and introduces no new vault object for it — the vault and Jenkins updates
   are being pushed separately. Until those land, the pass stays
   unconfigured.
8. **obsint-cve-scan #107 parity (hard gate).** The Rehor TS port of the
   groomer's `obsint-cve-scan` preflight predates upstream #107: the legacy
   Python preflight in this repository now also surfaces `Security`/
   `SecurityTracking`-labeled CVE candidates. The Rehor-side port
   (OpenShift-Fleet/rehor#698) is merged, and this pin (`6ad582c`) carries
   it — the dispatcher-side schema now defaults `security_labels` to
   `Security`/`SecurityTracking`, matching the legacy Python. What remains
   is deploying a dispatcher image built from this pin; enabling the
   dispatcher on an older image would still silently drop security-label
   grooming.
9. Validation cycles: no-work cycle; watchduty new-failure and
   recovery/cleanup cycles including the compact Slack report; mintmaker
   triage and merged-PR cleanup; weekly-status Friday announce and Monday
   AI fallback; groomer Wednesday scan plus a security-label cycle —
   `Security`/`SecurityTracking` candidates surfaced, sharing the ten-ticket
   per-cycle budget with the CVE scan, with 1500-character description
   excerpts; CVE fixVersion assignment; developer-bot CVE retry cycles
   covering #106 — assessment comments recognized on retry, a branch
   supplied for no-change tasks, verified image repository paths, and
   verified-unaffected tickets closed; one representative developer-bot
   integration cycle. Verify task identity, memory bookkeeping, and cleanup.

## Rollback

Remove this repository from dispatcher configuration and let in-flight
sessions drain before re-enabling the legacy KEDA deployments. The workflow
manifests, Python preflights, and the legacy deployment templates remain in
this repository unchanged; a config revert restores the pre-migration state
with the currently deployed image.
