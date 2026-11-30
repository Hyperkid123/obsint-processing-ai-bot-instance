"""Offline transport tests for the GlitchTip skill helper.

Covers sandbox PROXY_URL gateway routing (dispatcher-issued opaque
BOT_MEMORY_TOKEN placeholder bearer), fail-closed validation with fixed
value-free error messages, and unchanged legacy in-cluster behavior. All
HTTP access is faked; no real GlitchTip, gateway, or network is contacted.
"""

import contextlib
import importlib.util
import io
import json
import os
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

HELPER = Path(__file__).resolve().parents[1] / "glitchtip.py"
PLACEHOLDER = "openshell:resolve:env:BOT_MEMORY_TOKEN"
GATEWAY = "https://gateway.example"


def load_helper():
    spec = importlib.util.spec_from_file_location("glitchtip_helper_under_test", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def header(request, name):
    for key, value in request.headers.items():
        if key.lower() == name.lower():
            return value
    return None


class FakeOpener:
    """urllib.request.urlopen stand-in capturing requests, never dialing out."""

    def __init__(self, result=None, error=None):
        self.result = {"ok": True} if result is None else result
        self.error = error
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return io.BytesIO(json.dumps(self.result).encode("utf-8"))


class SandboxTargetTests(unittest.TestCase):
    def setUp(self):
        self.module = load_helper()

    def target(self, **env):
        with mock.patch.dict(os.environ, env, clear=True):
            return self.module._target()

    def test_gateway_route_with_placeholder_bearer(self):
        base, auth = self.target(
            REHOR_INPUT_SOURCE="sandbox",
            PROXY_URL=GATEWAY,
            BOT_MEMORY_TOKEN=PLACEHOLDER,
        )
        self.assertEqual(base, GATEWAY + "/glitchtip")
        self.assertEqual(auth, "Bearer " + PLACEHOLDER)

    def test_trailing_slash_origin_keeps_single_glitchtip_path(self):
        base, _ = self.target(
            REHOR_INPUT_SOURCE="sandbox",
            PROXY_URL=GATEWAY + "/",
            BOT_MEMORY_TOKEN=PLACEHOLDER,
        )
        self.assertEqual(base, GATEWAY + "/glitchtip")

    def test_proxy_url_takes_priority_over_glitchtip_api_url(self):
        base, auth = self.target(
            REHOR_INPUT_SOURCE="sandbox",
            PROXY_URL=GATEWAY,
            GLITCHTIP_API_URL="https://legacy.example/api",
            BOT_MEMORY_TOKEN=PLACEHOLDER,
        )
        self.assertEqual(base, GATEWAY + "/glitchtip")
        self.assertEqual(auth, "Bearer " + PLACEHOLDER)

    def test_sandbox_without_proxy_url_keeps_legacy_resolution(self):
        base, auth = self.target(
            REHOR_INPUT_SOURCE="sandbox",
            GLITCHTIP_API_URL="https://legacy.example/api",
        )
        self.assertEqual(base, "https://legacy.example/api")
        self.assertIsNone(auth)

    def test_missing_placeholder_fails_closed(self):
        with self.assertRaises(ValueError) as ctx:
            self.target(REHOR_INPUT_SOURCE="sandbox", PROXY_URL=GATEWAY)
        message = str(ctx.exception)
        self.assertIn("BOT_MEMORY_TOKEN", message)
        self.assertNotIn(PLACEHOLDER, message)

    def test_non_placeholder_token_fails_closed_without_echoing_value(self):
        for token in (
            "gt_real_secret_value",
            "Bearer " + PLACEHOLDER,
            "openshell:resolve:env:",
            "openshell:resolve:env:has-dash",
            "openshell:resolve:env:has space",
        ):
            with self.assertRaises(ValueError) as ctx:
                self.target(
                    REHOR_INPUT_SOURCE="sandbox",
                    PROXY_URL=GATEWAY,
                    BOT_MEMORY_TOKEN=token,
                )
            message = str(ctx.exception)
            self.assertNotIn(token, message)
            self.assertNotIn("real_secret", message)

    def test_invalid_proxy_url_fails_closed_without_echoing_value(self):
        for value in (
            "http://gateway.example",
            "https://gateway.example/path",
            "https://gateway.example?q=1",
            "https://gateway.example#frag",
            "https://user:pw@gateway.example",
            "https://gateway.example:0",
            "not a url",
        ):
            with self.assertRaises(ValueError) as ctx:
                self.target(
                    REHOR_INPUT_SOURCE="sandbox",
                    PROXY_URL=value,
                    BOT_MEMORY_TOKEN=PLACEHOLDER,
                )
            message = str(ctx.exception)
            self.assertIn("PROXY_URL", message)
            self.assertNotIn(value, message)


class LegacyTargetTests(unittest.TestCase):
    def setUp(self):
        self.module = load_helper()

    def target(self, **env):
        with mock.patch.dict(os.environ, env, clear=True):
            return self.module._target()

    def test_default_fallback_and_no_authorization(self):
        base, auth = self.target()
        self.assertEqual(base, "http://devbot-proxy:8448")
        self.assertIsNone(auth)

    def test_executor_addr_host_selects_proxy(self):
        base, auth = self.target(EXECUTOR_ADDR="proxy.example:1234")
        self.assertEqual(base, "http://proxy.example:8448")
        self.assertIsNone(auth)

    def test_glitchtip_api_url_override(self):
        base, auth = self.target(GLITCHTIP_API_URL="https://gt.example/api")
        self.assertEqual(base, "https://gt.example/api")
        self.assertIsNone(auth)

    def test_executor_addr_without_port_is_rejected(self):
        with self.assertRaises(ValueError):
            self.target(EXECUTOR_ADDR="proxy.example")


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.module = load_helper()

    def request(self, opener, **env):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(urllib.request, "urlopen", opener):
            return self.module._request("/api/0/issues/1/")

    def test_sandbox_request_sends_placeholder_bearer_to_gateway(self):
        opener = FakeOpener()
        result = self.request(
            opener,
            REHOR_INPUT_SOURCE="sandbox",
            PROXY_URL=GATEWAY,
            BOT_MEMORY_TOKEN=PLACEHOLDER,
        )
        self.assertEqual(result, {"ok": True})
        (request,) = opener.requests
        self.assertEqual(request.full_url, GATEWAY + "/glitchtip/api/0/issues/1/")
        self.assertEqual(header(request, "Authorization"), "Bearer " + PLACEHOLDER)
        self.assertEqual(header(request, "Accept"), "application/json")

    def test_sandbox_body_request_sets_json_content_type(self):
        opener = FakeOpener()
        with mock.patch.dict(
            os.environ,
            {"REHOR_INPUT_SOURCE": "sandbox", "PROXY_URL": GATEWAY,
             "BOT_MEMORY_TOKEN": PLACEHOLDER},
            clear=True,
        ), mock.patch.object(urllib.request, "urlopen", opener):
            self.module._request(
                "/api/0/issues/1/", method="PUT", body={"status": "resolved"}
            )
        (request,) = opener.requests
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(header(request, "Content-Type"), "application/json")
        self.assertEqual(header(request, "Authorization"), "Bearer " + PLACEHOLDER)

    def test_legacy_request_sends_no_authorization(self):
        opener = FakeOpener()
        self.request(opener)
        (request,) = opener.requests
        self.assertEqual(request.full_url, "http://devbot-proxy:8448/api/0/issues/1/")
        self.assertIsNone(header(request, "Authorization"))

    def test_legacy_executor_addr_request_target_and_no_authorization(self):
        opener = FakeOpener()
        self.request(opener, EXECUTOR_ADDR="proxy.example:1234")
        (request,) = opener.requests
        self.assertEqual(request.full_url, "http://proxy.example:8448/api/0/issues/1/")
        self.assertIsNone(header(request, "Authorization"))

    def test_legacy_api_url_override_request(self):
        opener = FakeOpener()
        self.request(opener, GLITCHTIP_API_URL="https://gt.example/api")
        (request,) = opener.requests
        self.assertEqual(request.full_url, "https://gt.example/api/api/0/issues/1/")
        self.assertIsNone(header(request, "Authorization"))

    def test_sandbox_config_error_exits_without_leaking_values(self):
        stderr = io.StringIO()
        opener = FakeOpener()
        with mock.patch.dict(
            os.environ,
            {"REHOR_INPUT_SOURCE": "sandbox",
             "PROXY_URL": "https://gateway.example/secret-path",
             "BOT_MEMORY_TOKEN": "gt_real_secret_value"},
            clear=True,
        ), mock.patch.object(urllib.request, "urlopen", opener), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as ctx:
                self.module._request("/api/0/issues/1/")
        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(opener.requests, [])
        output = stderr.getvalue()
        self.assertNotIn("secret-path", output)
        self.assertNotIn("gateway.example", output)
        self.assertNotIn("gt_real_secret_value", output)

    def test_sandbox_connection_error_hides_gateway_and_placeholder(self):
        opener = FakeOpener(error=urllib.error.URLError(OSError("connection refused")))
        stderr = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {"REHOR_INPUT_SOURCE": "sandbox", "PROXY_URL": GATEWAY,
             "BOT_MEMORY_TOKEN": PLACEHOLDER},
            clear=True,
        ), mock.patch.object(urllib.request, "urlopen", opener), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as ctx:
                self.module._request("/api/0/issues/1/")
        self.assertEqual(ctx.exception.code, 1)
        output = stderr.getvalue()
        self.assertIn("cannot reach GlitchTip gateway", output)
        self.assertNotIn(GATEWAY, output)
        self.assertNotIn(PLACEHOLDER, output)
        self.assertNotIn("openshell", output)

    def test_legacy_connection_error_still_reports_proxy_base(self):
        opener = FakeOpener(error=urllib.error.URLError(OSError("connection refused")))
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(urllib.request, "urlopen", opener), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit):
                self.module._request("/api/0/issues/1/")
        self.assertIn("http://devbot-proxy:8448", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
