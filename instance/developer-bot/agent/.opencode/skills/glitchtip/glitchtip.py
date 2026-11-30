#!/usr/bin/env python3
"""GlitchTip API client via the authenticated gateway or in-cluster proxy.

Dispatcher sandbox runs (REHOR_INPUT_SOURCE=sandbox) with PROXY_URL set use
the selected public services gateway: the base URL is <PROXY_URL>/glitchtip
and every request carries the dispatcher-issued opaque BOT_MEMORY_TOKEN
placeholder as `Authorization: Bearer <placeholder>` for the gateway's oauth
sidecar. This is caller-to-route auth only — the supervisor substitutes the
real short-lived bearer on the authorized outbound request and the gateway
holds the upstream GlitchTip token. PROXY_URL takes priority over
GLITCHTIP_API_URL in sandbox mode.

Otherwise the legacy behavior is unchanged: GLITCHTIP_API_URL can override
the endpoint locally; else the selected EXECUTOR_ADDR host provides the
proxy on port 8448. The legacy proxy injects the Bearer token — this script
sends no Authorization header and never handles real credentials.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ORG = os.environ.get("GLITCHTIP_ORG", "ccx")
TIMEOUT = 30
# OpenShell static-provider placeholder (same contract as the sandbox proxy
# routes): the supervisor substitutes the real short-lived credential only on
# the authorized outbound request. A real token must never reach this script.
PLACEHOLDER = re.compile(r"openshell:resolve:env:[A-Za-z0-9_]+")

USAGE = """Usage: glitchtip.py <command> [args]

Commands:
  list [--project ID] [--query Q] [--limit N]
        List issues for the organization (default query: is:unresolved).
  issue <issue-id>
        Get a single issue by numeric ID.
  latest <issue-id>
        Get the latest event for an issue (full stacktrace).
  events <issue-id> [--limit N]
        List recent events for an issue.
  resolve <issue-id>
        Mark an issue as resolved.

All output is pretty-printed JSON on stdout. Errors go to stderr with a
non-zero exit code. Auth is handled by the gateway or proxy — never pass or
log a token.
"""


def _sandbox_target():
    """Gateway target for sandbox runs: (base_url, authorization).

    Reuses the established sandbox proxy request contract: the dispatcher
    renders the selected gateway origin as PROXY_URL and issues the opaque
    OpenShell placeholder in BOT_MEMORY_TOKEN. The exact origin is preserved
    and the placeholder — never a real token — is the only credential sent.
    """
    proxy = os.environ.get("PROXY_URL", "")
    try:
        parsed = urllib.parse.urlsplit(proxy)
        if (
            any(ord(c) <= 32 or ord(c) == 127 for c in proxy)
            or "\\" in proxy
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.port == 0
        ):
            raise ValueError()
    except ValueError:
        raise ValueError("PROXY_URL must be a bare HTTPS gateway origin") from None
    token = os.environ.get("BOT_MEMORY_TOKEN", "")
    if not PLACEHOLDER.fullmatch(token):
        raise ValueError(
            "BOT_MEMORY_TOKEN must be the dispatcher-issued credential "
            "placeholder; real tokens are not accepted"
        )
    return proxy.rstrip("/") + "/glitchtip", f"Bearer {token}"


def _legacy_target():
    """Legacy in-cluster target: (base_url, None) — the proxy adds auth."""
    explicit = os.environ.get("GLITCHTIP_API_URL")
    if explicit is not None:
        if not explicit.strip():
            raise ValueError("GLITCHTIP_API_URL must not be empty")
        return explicit.rstrip("/"), None

    executor = os.environ.get("EXECUTOR_ADDR")
    if executor is None:
        return "http://devbot-proxy:8448", None
    try:
        address = urllib.parse.urlsplit("//" + executor)
        host = address.hostname
        if (not host or address.netloc != executor
                or address.username is not None or address.password is not None
                or address.port is None or not 0 < address.port <= 65535):
            raise ValueError()
        if ":" not in host and (executor.startswith("[") or not all(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in host.removesuffix(".").split("."))):
            raise ValueError()
    except ValueError:
        raise ValueError(
            "EXECUTOR_ADDR must be a TCP host:port; set GLITCHTIP_API_URL "
            "for other proxy configurations"
        ) from None
    authority = f"[{host}]" if ":" in host else host
    return f"http://{authority}:8448", None


def _target():
    """Resolve (base_url, authorization) for the current execution mode.

    In sandbox mode the dispatcher-selected PROXY_URL route takes priority
    over the legacy GLITCHTIP_API_URL override. Without PROXY_URL the legacy
    resolution (GLITCHTIP_API_URL, then EXECUTOR_ADDR:8448) applies unchanged,
    and no Authorization header is sent.
    """
    if (os.environ.get("REHOR_INPUT_SOURCE") == "sandbox"
            and os.environ.get("PROXY_URL")):
        return _sandbox_target()
    return _legacy_target()


def _request(path, method="GET", body=None):
    try:
        base_url, authorization = _target()
    except ValueError as error:
        print(f"ERR: {error}", file=sys.stderr)
        sys.exit(2)
    url = base_url + path
    data = None
    headers = {"Accept": "application/json"}
    if authorization is not None:
        headers["Authorization"] = authorization
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode()
            if not raw:
                return {"status": resp.status}
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        detail = e.read().decode() if e.fp else ""
        print(f"ERR: HTTP {e.code} {e.reason} for {method} {path}\n{detail[:500]}",
              file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        if authorization is None:
            print(f"ERR: cannot reach GlitchTip proxy at {base_url}: {e.reason}",
                  file=sys.stderr)
        else:
            # Do not echo the gateway origin or any credential material.
            print(f"ERR: cannot reach GlitchTip gateway: {e.reason}",
                  file=sys.stderr)
        sys.exit(1)


def _opt(args, name, default=None):
    """Pull '--name value' out of a positional arg list."""
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            val = args[i + 1]
            del args[i:i + 2]
            return val
        del args[i]
    return default


def _emit(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_list(args):
    project = _opt(args, "--project")
    query = _opt(args, "--query", "is:unresolved")
    limit = _opt(args, "--limit", "25")
    params = {"query": query, "limit": limit}
    if project:
        params["project"] = project
    qs = urllib.parse.urlencode(params)
    _emit(_request(f"/api/0/organizations/{ORG}/issues/?{qs}"))


def cmd_issue(args):
    if not args:
        print("issue: missing <issue-id>", file=sys.stderr)
        sys.exit(2)
    _emit(_request(f"/api/0/issues/{args[0]}/"))


def cmd_latest(args):
    if not args:
        print("latest: missing <issue-id>", file=sys.stderr)
        sys.exit(2)
    _emit(_request(f"/api/0/issues/{args[0]}/events/latest/"))


def cmd_events(args):
    limit = _opt(args, "--limit", "10")
    if not args:
        print("events: missing <issue-id>", file=sys.stderr)
        sys.exit(2)
    _emit(_request(f"/api/0/issues/{args[0]}/events/?limit={limit}"))


def cmd_resolve(args):
    if not args:
        print("resolve: missing <issue-id>", file=sys.stderr)
        sys.exit(2)
    _emit(_request(f"/api/0/issues/{args[0]}/", method="PUT",
                   body={"status": "resolved"}))


COMMANDS = {
    "list": cmd_list,
    "issue": cmd_issue,
    "latest": cmd_latest,
    "events": cmd_events,
    "resolve": cmd_resolve,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(USAGE)
        sys.exit(0 if len(sys.argv) >= 2 else 1)
    command = sys.argv[1]
    handler = COMMANDS.get(command)
    if not handler:
        print(f"Unknown command: {command}\n\n{USAGE}", file=sys.stderr)
        sys.exit(2)
    handler(list(sys.argv[2:]))


if __name__ == "__main__":
    main()
