"""Pin the sandbox Skopeo gateway configuration in the resolve-cve reference.

Docs-only contract: the rendered shell snippets must stay syntactically valid,
and the two access modes must remain distinguishable — the legacy in-cluster
flow (``EXECUTOR_ADDR`` → internal ``:8451``, ``insecure = true``, no
dispatcher token) and the dispatcher-sandbox mirror flow (bare HTTPS gateway
origin, scheme-less ``location`` with the ``/registry.redhat.io`` prefix, the
``BOT_MEMORY_TOKEN`` placeholder bearer, and preserved signature
verification). No network, credentials, or containers are needed.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = (
    REPOSITORY_ROOT
    / "instance"
    / "developer-bot"
    / "agent"
    / ".opencode"
    / "skills"
    / "resolve-cve"
    / "reference"
    / "redhat-registry-proxy.md"
)
PLACEHOLDER = "openshell:resolve:env:BOT_MEMORY_TOKEN"


def _doc() -> str:
    return DOC_PATH.read_text()


def _section(text: str, start: str, end: str) -> str:
    after = text.split(start, 1)[1]
    return after.split(end, 1)[0]


def _parseable(block: str) -> str:
    """Replace ``<...>`` fill-in placeholders so bash -n can parse the snippet.

    The document's placeholder convention (e.g. ``<task scratch directory>``,
    ``<namespace>/<repo>:<tag>``) is not valid shell. Comment and heredoc
    marker lines are left untouched.
    """
    lines = []
    for line in block.splitlines():
        if line.lstrip().startswith("#") or "<<" in line:
            lines.append(line)
        else:
            lines.append(re.sub(r"<[^<>\s][^<>]*>", "PLACEHOLDER", line))
    return "\n".join(lines) + "\n"


def test_bash_snippets_are_valid_shell() -> None:
    blocks = re.findall(r"```bash\n(.*?)```", _doc(), re.DOTALL)
    assert len(blocks) >= 5
    for index, block in enumerate(blocks):
        result = subprocess.run(
            ["bash", "-n"],
            input=_parseable(block),
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, f"snippet {index} failed bash -n: {result.stderr}"


def test_sandbox_mirror_location_and_placeholder_bearer() -> None:
    text = _doc()
    sandbox = _section(text, "### Dispatcher sandbox", "## Inspect and scan")
    assert 'location = "${gateway_host}/registry.redhat.io"' in sandbox
    assert "https://" not in re.search(
        r"location = \"([^\"]+)\"", sandbox
    ).group(1), "mirror location must stay scheme-less"
    assert '--src-registry-token "$BOT_MEMORY_TOKEN"' in sandbox
    assert '--registry-token "$BOT_MEMORY_TOKEN"' in sandbox
    assert PLACEHOLDER in sandbox


def test_sandbox_gateway_origin_derivation() -> None:
    sandbox = _section(_doc(), "### Dispatcher sandbox", "## Inspect and scan")
    assert 'if [ -n "${PROXY_URL:-}" ]; then' in sandbox
    assert "executor_url=${EXECUTOR_HTTP_URL:?PROXY_URL or EXECUTOR_HTTP_URL is required}" in sandbox
    assert "/executor/execute" in sandbox


def test_sandbox_section_preserves_signature_verification() -> None:
    text = _doc()
    sandbox = _section(text, "### Dispatcher sandbox", "## Inspect and scan")
    conf = re.search(
        r'90-rehor-redhat\.conf" <<EOF\n(.*?)EOF', sandbox, re.DOTALL
    ).group(1)
    assert "insecure" not in conf, "sandbox mirror must use verified HTTPS"
    sigstore = re.search(r"sigstore: (\S+)", sandbox).group(1)
    assert sigstore == "https://${gateway_host}/registry.redhat.io/containers/sigstore"
    # The gateway sigstore route requirement stays documented, not bypassed.
    assert "/registry.redhat.io/containers/sigstore/registry.redhat.io/**" in sandbox
    assert "A signature was required, but no signature exists" in sandbox


def test_legacy_flow_remains_unchanged() -> None:
    text = _doc()
    legacy = _section(text, "### Legacy in-cluster bot", "### Dispatcher sandbox")
    assert "proxy_host=${EXECUTOR_ADDR:?Executor Service address is required}" in legacy
    assert 'location = "${proxy_host}:8451"' in legacy
    assert "insecure = true" in legacy
    assert "sigstore: https://registry.redhat.io/containers/sigstore" in legacy
    assert "BOT_MEMORY_TOKEN" not in legacy
    # Every insecure flag in the document belongs to the legacy Service hop.
    assert text.count("insecure = true") == legacy.count("insecure = true")
