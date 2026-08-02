"""
test_passthrough_gateway - PassthroughGateway 单元测试

验证: 透传网关不加 AtomCode 签名头、可选 Bearer、
网关判定逻辑 (is_passthrough_gateway / is_codingplan_gateway)。
"""

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from atomcode_open_api.gateway import (  # noqa: E402
    PassthroughGateway,
    is_codingplan_gateway,
    is_passthrough_gateway,
)


class TestGatewayDetection(unittest.TestCase):
    def test_codingplan_url(self):
        self.assertTrue(is_codingplan_gateway("https://llm-api.atomgit.com"))
        self.assertFalse(is_codingplan_gateway("http://127.0.0.1:20128"))

    def test_passthrough_urls(self):
        # 官方网关 → 不透传
        self.assertFalse(is_passthrough_gateway("https://api-ai.gitcode.com"))
        self.assertFalse(is_passthrough_gateway("https://llm-api.atomgit.com"))
        # 本地/第三方 → 透传
        self.assertTrue(is_passthrough_gateway("http://127.0.0.1:20128"))
        self.assertTrue(is_passthrough_gateway("http://localhost:3000"))
        self.assertTrue(is_passthrough_gateway("http://192.168.1.5:8080"))
        self.assertTrue(is_passthrough_gateway("https://qwen-free-api.example.com"))


class TestPassthroughGateway(unittest.TestCase):
    def _make(self, token=""):
        return PassthroughGateway(
            access_token=token,
            gateway_url="http://127.0.0.1:20128",
        )

    def test_headers_no_atomcode_signature(self):
        """透传请求头不得包含 X-AtomCode-* 签名头"""
        gw = self._make()
        headers = gw._build_headers()
        self.assertNotIn("X-AtomCode-Client", headers)
        self.assertNotIn("X-AtomCode-Timestamp", headers)
        self.assertNotIn("X-AtomCode-Signature", headers)
        self.assertNotIn("X-Atom-User-Id", headers)
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_headers_optional_bearer(self):
        """有 token 时带 Authorization, 无 token 时不带"""
        gw = self._make(token="sk-test-123")
        headers = gw._build_headers()
        self.assertEqual(headers["Authorization"], "Bearer sk-test-123")

        gw2 = self._make(token="")
        headers2 = gw2._build_headers()
        self.assertNotIn("Authorization", headers2)

    def test_chat_completions_uses_passthrough_headers(self):
        """chat_completions 请求头必须是透传头(无签名)"""
        gw = self._make(token="sk-test")
        body = json.dumps({"model": "m", "messages": []}).encode()

        class FakeResp:
            status = 200

            def read(self):
                return b'{"choices": []}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, context=None, timeout=None):
            # 捕获请求头并返回假响应
            captured_headers["req"] = req
            return FakeResp()

        captured_headers = {}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            status, resp = gw.chat_completions(body)

        self.assertEqual(status, 200)
        req = captured_headers["req"]
        self.assertEqual(req.full_url, "http://127.0.0.1:20128/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-test")
        self.assertIsNone(req.get_header("X-AtomCode-Signature"))
        self.assertIsNone(req.get_header("X-AtomCode-Timestamp"))

    def test_fetch_models_uses_v1_models(self):
        """模型列表走上游 /v1/models"""
        gw = self._make()

        class FakeResp:
            status = 200

            def read(self):
                return json.dumps({"object": "list", "data": [
                    {"id": "openCombo", "object": "model"}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, context=None, timeout=None):
            captured_headers["url"] = req.full_url
            return FakeResp()

        captured_headers = {}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            data = gw.fetch_models()

        self.assertEqual(captured_headers["url"],
                         "http://127.0.0.1:20128/v1/models")
        self.assertEqual(data["data"][0]["id"], "openCombo")


if __name__ == "__main__":
    unittest.main()
