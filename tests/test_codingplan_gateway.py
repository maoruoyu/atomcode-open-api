"""
test_codingplan_gateway - CodingPlanGateway（llm-api 官方推理通道）单元测试

覆盖: 签名头构造、模型列表动态拉取/静态回退、请求转发。
"""

import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from atomcode_open_api.gateway import (  # noqa: E402
    CODINGPLAN_MODELS_LITE,
    CodingPlanGateway,
    GatewayError,
    is_codingplan_gateway,
)

TOKEN = "test_access_token_123"
USER_ID = "67235d6026af5708e80ad188"
BODY = b'{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"hi"}],"stream":false}'


def _make_gateway(**kwargs):
    defaults = dict(access_token=TOKEN, user_id=USER_ID)
    defaults.update(kwargs)
    return CodingPlanGateway(**defaults)


class TestIsCodingPlanGateway(unittest.TestCase):
    def test_detects_llm_api(self):
        self.assertTrue(is_codingplan_gateway("https://llm-api.atomgit.com"))
        self.assertTrue(is_codingplan_gateway("https://llm-api.atomgit.com/v1"))

    def test_rejects_others(self):
        self.assertFalse(is_codingplan_gateway("https://api-ai.gitcode.com"))
        self.assertFalse(is_codingplan_gateway(""))
        self.assertFalse(is_codingplan_gateway(None))


class TestBuildHeaders(unittest.TestCase):
    def test_chat_post_includes_all_headers(self):
        g = _make_gateway()
        headers = g._build_headers(BODY)
        self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(headers["User-Agent"], "atomcode/5.0.3")
        self.assertEqual(headers["Content-Type"], "application/json")
        for k in ("X-AtomCode-Sig", "X-AtomCode-Ts", "X-AtomCode-Nonce",
                  "X-AtomCode-Alg", "X-AtomCode-Ver"):
            self.assertIn(k, headers)
        self.assertEqual(headers["X-AtomCode-Alg"], "1")
        self.assertTrue(headers["X-AtomCode-Sig"].startswith("v1:"))

    def test_signature_bound_to_body(self):
        g = _make_gateway()
        h1 = g._build_headers(BODY)
        h2 = g._build_headers(BODY + b" ")
        self.assertNotEqual(h1["X-AtomCode-Sig"], h2["X-AtomCode-Sig"])

    def test_non_chat_path_no_signature(self):
        """非 chat/completions 请求（如 GET）不加签名头"""
        g = _make_gateway()
        headers = g._build_headers(None, method="GET", path="/v1/models")
        self.assertNotIn("X-AtomCode-Sig", headers)

    def test_client_version_override(self):
        g = _make_gateway(client_version="4.25.0")
        headers = g._build_headers(BODY)
        self.assertEqual(headers["User-Agent"], "atomcode/4.25.0")
        self.assertEqual(headers["X-AtomCode-Ver"], "4.25.0")


class TestFetchModels(unittest.TestCase):
    def test_remote_failure_falls_back_to_static(self):
        """动态拉取失败时回退到 Lite 静态名单"""
        g = _make_gateway()
        with mock.patch("urllib.request.urlopen", side_effect=OSError("no net")):
            data = g.fetch_models()
        ids = [m["id"] for m in data["data"]]
        self.assertEqual(ids, [m["id"] for m in CODINGPLAN_MODELS_LITE])

    def test_remote_success_filters_available(self):
        """models-v2 返回按 plan_available 过滤"""
        g = _make_gateway()

        def fake_open(req, context=None, timeout=None):
            url = req.full_url
            if "status-v2" in url:
                body = json.dumps({
                    "codingplan_free": {"plan_type": "Lite"},
                }).encode()
            elif "models-v2" in url:
                body = json.dumps([
                    {"display_model_name": "deepseek-v4-flash", "plan_available": True,
                     "context_window": 1000000},
                    {"display_model_name": "GLM-5.2", "plan_available": False},
                ]).encode()
            else:
                body = b"{}"
            return mock.MagicMock(
                status=200,
                read=lambda: body,
                __enter__=lambda s: s,
                __exit__=lambda *a: False,
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_open):
            data = g.fetch_models()
        ids = [m["id"] for m in data["data"]]
        self.assertEqual(ids, ["deepseek-v4-flash"])

    def test_models_cached(self):
        g = _make_gateway()
        with mock.patch("urllib.request.urlopen", side_effect=OSError("no net")) as m:
            g.fetch_models()
            g.fetch_models()
        # 第二次命中缓存，不应再发网络请求
        self.assertEqual(m.call_count, 1)


class TestChatCompletions(unittest.TestCase):
    def _assert_sig_headers_present(self, headers):
        """urllib 会把 header 名规范化为 Title-Case，需大小写不敏感检查"""
        lowered = {k.lower(): v for k, v in headers.items()}
        for name in ("x-atomcode-sig", "x-atomcode-ts", "x-atomcode-nonce",
                     "x-atomcode-alg", "x-atomcode-ver"):
            self.assertIn(name, lowered)

    def test_success(self):
        g = _make_gateway()
        resp_body = json.dumps({"id": "x", "choices": [{"message": {"content": "PONG"}}]}).encode()

        def fake_open(req, context=None, timeout=None):
            self.assertEqual(req.get_method(), "POST")
            self._assert_sig_headers_present(req.headers)
            self.assertIn("Authorization", req.headers)
            return mock.MagicMock(
                status=200,
                read=lambda: resp_body,
                __enter__=lambda s: s,
                __exit__=lambda *a: False,
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_open):
            status, body = g.chat_completions(BODY)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["choices"][0]["message"]["content"], "PONG")
        self.assertGreater(g.latency_ms, -1)

    def test_http_error_returns_status(self):
        g = _make_gateway()
        err = urllib.error.HTTPError(
            "https://llm-api.atomgit.com/v1/chat/completions",
            403, "Forbidden", {}, io.BytesIO(b'{"error": {"message": "forbidden"}}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err):
            status, body = g.chat_completions(BODY)
        self.assertEqual(status, 403)
        self.assertIn(b"forbidden", body)

    def test_network_error_raises_gateway_error(self):
        g = _make_gateway()
        with mock.patch("urllib.request.urlopen", side_effect=OSError("dns fail")):
            with self.assertRaises(GatewayError):
                g.chat_completions(BODY)
        self.assertEqual(g.latency_ms, -1)


class TestStream(unittest.TestCase):
    def test_stream_yields_lines(self):
        g = _make_gateway()
        chunks = [b'data: {"id":"1"}\n\n', b"data: [DONE]\n\n"]

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return chunks.pop(0) if chunks else b""

        with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
            lines = list(g.chat_completions_stream(BODY))
        self.assertEqual(lines, [b'data: {"id":"1"}', b"data: [DONE]"])
        self.assertGreaterEqual(g.latency_ms, 0)


if __name__ == "__main__":
    unittest.main()
