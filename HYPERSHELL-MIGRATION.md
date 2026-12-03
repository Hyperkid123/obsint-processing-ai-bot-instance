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
2. **Separate proxy and sandbox policy (hard gate).** The existing obs-int
   proxy is reused; no second gateway Deployment is introduced. PR #112 and
   app-interface !221016 are merged. All three profiles select the team
   services gateway through secret-rendered `sandbox.env` `PROXY_URL` (Rehor
   #700). Verify the dispatcher feature flag, gateway readiness, and
   authorization before enablement. The configured Route hostname failed
   server-side validation because its first DNS label exceeds 63 characters;
   the pinned dispatcher also rejects such a `PROXY_URL` before launch.
   Correct the Route hostname separately and ensure the existing
   `obsint-rehor-proxy-url` Secret's `proxy-url` value matches the corrected
   origin; this PR does not set either value.

   This selection is not an all-traffic proxy: at pin `6ad582c` it changes
   the origin for the Jira, executor, screenshot, and Git service-gateway
   rules, while memory and model use separate origins and enabled public
   egress is separately allowed. The intended per-profile control of all
   sandbox traffic through the selected proxy is not established by #700;
   verify OpenShell policy and routing support before cutover. The pinned
   policy also lacks GlitchTip and registry gateway paths; validate the
   required runtime and end-to-end behavior rather than assuming URL
   selection grants access. Existing GlitchTip and registry credentials
   remain proxy-side. Legacy bot deployments and KEDA scalers stay untouched
   until cutover.
3. **Secret wiring (hard gate; refs in this PR, Secrets in app-interface).**
   App-interface (!221012) materializes exactly two tier-2 Kubernetes
   Secrets via External Secrets Operator `dataFrom.extract`:
   `obsint-rehor-proxy-url` (from the vault `proxy-url` object) and
   `obsint-rehor-slack-webhooks` (from the vault `slack-webhooks`
   object). `dataFrom.extract` preserves the vault objects' property
   names, so the active secret references in the three instance
   `instance.yaml` files use the confirmed keys: `proxy-url`,
   `ccx-dev-notifications`, and `ccx-processing-team`. The vault path itself stays
   out of this repository. App-interface !221012 is merged; verify that
   both ExternalSecrets are synced before enabling the profiles. Missing
   references fail closed when rendered at dispatch time. The
   existing gateway-side credentials — GlitchTip
   (`obsint-processing-glitchtip`) and registry.redhat.io
   (`obsint-processing-registry-redhat`) — stay gateway-side and are NOT
   copied to tier 2 (gate 2). GlitchTip and registry sandbox access still
   requires compatible gateway policy and end-to-end verification. Agent-side
   Slack follows the established Tier 2 pattern
   (`sandbox.env` `SLACK_WEBHOOK_URL` plus the weekly-status override),
   and the watchduty preflights' Slack with-params
   (`obsint-jenkins-status` `webhook`, `obsint-weekly-status-update`
   `webhook`/`weeklyStatusWebhook`, #701) are declared as secret
   references into `obsint-rehor-slack-webhooks`. No secret values or paths
   belong in this repository.
4. Dispatcher runtime wiring: a writable persistent preflight state directory
   (self-throttle and weekly-marker bookkeeping), and network egress from the
   dispatcher to the Jenkins hosts and the Slack webhook endpoint. At pin
   `6ad582c`, `obsint-jenkins-status` accepts only the `webhook` parameter;
   it requires Jenkins instances in the dispatcher-wide
   `AGENT_DISPATCHER_JENKINS_INSTANCES` JSON setting, not profile `with:`
   parameters. The legacy endpoints and prefixes are in
   `instance/watchduty/agent/.opencode/skills/triage-jenkins/triage_jenkins.py`.
   Configure the dispatcher separately or adopt a verified per-profile
   endpoint implementation before enablement. Also verify Jenkins access
   from the watchduty sandbox for agent-run triage.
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
   and introduces no new vault object for it.
8. **obsint-cve-scan #107 parity (hard gate).** The Rehor TS port of the
   groomer's `obsint-cve-scan` preflight predates upstream #107: the legacy
   Python preflight in this repository now also surfaces `Security`/
   `SecurityTracking`-labeled CVE candidates. The Rehor-side port
   (OpenShift-Fleet/rehor#698) is merged, and this pin (`6ad582c`) carries
   it — the dispatcher-side schema now defaults `security_labels` to
   `Security`/`SecurityTracking`, matching the legacy Python. What remains
   is verifying the deployed dispatcher contains this change; enabling an
   older image would still silently drop security-label grooming.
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
