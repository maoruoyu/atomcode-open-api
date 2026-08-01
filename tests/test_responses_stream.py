"""
test_responses_stream - /v1/responses 流式转换的单元测试

重点回归: 2026-08-01 修复的 reasoning 泄漏 bug —
上游 reasoning_content 必须走 OpenAI Responses API 标准的 reasoning 事件,
绝不能拼进 output_text 正文 (Codex 会把推理当正文显示并执行)。
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from atomcode_open_api.logger_db import AsyncLogWriter  # noqa: E402
from atomcode_open_api.server import ProxyHandler, RequestStats  # noqa: E402


def _sse_chunk(delta: dict) -> bytes:
    """构造一条 chat/completions 流式行"""
    payload = {"choices": [{"index": 0, "delta": delta}]}
    return f"data: {json.dumps(payload)}\n\n".encode()


class _StreamingGateway:
    """可编程上游: 返回预置的 SSE 行"""

    def __init__(self, lines: list):
        self.lines = lines
        self.gateway_url = "https://fake.example.com"

    def chat_completions_stream(self, body):
        for line in self.lines:
            yield line
        yield b"data: [DONE]"


class _FakeMapper:
    def resolve(self, model_name: str) -> str:
        return model_name


class ResponsesStreamTestBase(unittest.TestCase):
    def _start_server(self, gateway):
        class _H(ProxyHandler):
            pass

        _H.gateway = gateway
        _H.model_mapper = _FakeMapper()
        _H.stats = RequestStats()
        _H.auth = None
        _H.log_writer = None
        _H.log_db_path = None
        _H.rate_limiter = None
        _H.gateway_pool = None
        _H.verbose = False
        _H.log_message = lambda *a, **kw: None

        server = HTTPServer(("127.0.0.1", 0), _H)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, port, thread

    def _post_responses(self, port: int) -> list:
        """POST /v1/responses, 返回解析后的 SSE 事件列表"""
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        body = json.dumps({"model": "m", "input": "hi"}).encode()
        conn.request("POST", "/v1/responses", body=body,
                     headers={"Content-Type": "application/json",
                              "Connection": "close"})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        conn.close()
        events = []
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("data: ") and line[6:] != "[DONE]":
                events.append(json.loads(line[6:]))
        return events

    def _run(self, gateway):
        server, port, thread = self._start_server(gateway)
        try:
            return self._post_responses(port)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


class TestReasoningSeparation(ResponsesStreamTestBase):
    def test_reasoning_not_merged_into_output_text(self):
        """核心回归: reasoning 不能出现在 output_text 事件里"""
        gateway = _StreamingGateway([
            _sse_chunk({"role": "assistant", "reasoning_content": ""}),
            _sse_chunk({"reasoning_content": "I need to"}),
            _sse_chunk({"reasoning_content": " think first"}),
            _sse_chunk({"content": "Hello"}),
            _sse_chunk({"content": " world"}),
        ])
        events = self._run(gateway)

        types = [e["type"] for e in events]

        # reasoning item 创建 + delta + done
        self.assertIn("response.output_item.added", types)
        reasoning_added = [e for e in events
                           if e["type"] == "response.output_item.added"
                           and e["item"]["type"] == "reasoning"]
        self.assertEqual(len(reasoning_added), 1)
        self.assertIn("response.reasoning_summary_text.delta", types)
        self.assertIn("response.reasoning_summary_text.done", types)

        # 关键断言: 推理文本只出现在 reasoning 事件
        output_text_deltas = "".join(
            e.get("delta", "") for e in events
            if e["type"] == "response.output_text.delta"
        )
        self.assertEqual(output_text_deltas, "Hello world")
        self.assertNotIn("think", output_text_deltas)

        # reasoning delta 汇总
        reasoning_text = "".join(
            e.get("delta", "") for e in events
            if e["type"] == "response.reasoning_summary_text.delta"
        )
        self.assertEqual(reasoning_text, "I need to think first")

        # output_text.done 只含正文
        done = [e for e in events if e["type"] == "response.output_text.done"]
        self.assertEqual(done[0]["text"], "Hello world")

        # response.completed 的 output 含 reasoning + message 两个 item
        completed = [e for e in events if e["type"] == "response.completed"]
        outputs = completed[0]["response"]["output"]
        self.assertEqual([o["type"] for o in outputs],
                         ["reasoning", "message"])
        self.assertEqual(outputs[0]["summary"][0]["text"], "I need to think first")

    def test_reasoning_only_no_content(self):
        """只有推理没有正文: 不创建 message item"""
        gateway = _StreamingGateway([
            _sse_chunk({"reasoning_content": "thinking..."}),
        ])
        events = self._run(gateway)
        types = [e["type"] for e in events]
        self.assertIn("response.reasoning_summary_text.delta", types)
        self.assertNotIn("response.output_text.delta", types)
        # 没有 message 类型的 output_item.done（reasoning 自己的 done 正常）
        msg_done = [e for e in events
                    if e["type"] == "response.output_item.done"
                    and e["item"]["type"] == "message"]
        self.assertEqual(msg_done, [])
        completed = [e for e in events if e["type"] == "response.completed"]
        outputs = completed[0]["response"]["output"]
        # 只有 reasoning item，没有 message
        self.assertEqual([o["type"] for o in outputs], ["reasoning"])

    def test_no_reasoning_backward_compatible(self):
        """无 reasoning 的普通响应: 行为不变"""
        gateway = _StreamingGateway([
            _sse_chunk({"role": "assistant"}),
            _sse_chunk({"content": "PONG"}),
        ])
        events = self._run(gateway)
        types = [e["type"] for e in events]
        self.assertNotIn("response.reasoning_summary_text.delta", types)
        output_text = "".join(
            e.get("delta", "") for e in events
            if e["type"] == "response.output_text.delta"
        )
        self.assertEqual(output_text, "PONG")
        completed = [e for e in events if e["type"] == "response.completed"]
        outputs = completed[0]["response"]["output"]
        self.assertEqual([o["type"] for o in outputs], ["message"])

    def test_output_indices_monotonic(self):
        """reasoning/message 的 output_index 必须递增且不冲突"""
        gateway = _StreamingGateway([
            _sse_chunk({"reasoning_content": "r1"}),
            _sse_chunk({"content": "c1"}),
        ])
        events = self._run(gateway)
        # item_id -> output_index（从 output_item.added 建立）
        idx_by_item_id = {}
        for e in events:
            if e["type"] == "response.output_item.added":
                idx_by_item_id[e["item"]["id"]] = e["output_index"]
        # 所有 delta 事件的 output_index 必须与所属 item 一致
        for e in events:
            if e["type"] in ("response.output_text.delta",
                             "response.reasoning_summary_text.delta"):
                self.assertEqual(e["output_index"],
                                 idx_by_item_id[e["item_id"]],
                                 f"event {e['type']} index mismatch")
        added = [e for e in events if e["type"] == "response.output_item.added"]
        self.assertEqual(added[0]["item"]["type"], "reasoning")
        self.assertEqual(added[1]["item"]["type"], "message")
        self.assertEqual([e["output_index"] for e in added], [0, 1])

    def test_tool_call_with_reasoning(self):
        """reasoning + content + tool_calls 混合: 索引连续递增"""
        gateway = _StreamingGateway([
            _sse_chunk({"reasoning_content": "plan"}),
            _sse_chunk({"content": "calling"}),
            _sse_chunk({"tool_calls": [{"index": 0, "id": "call_1",
                                        "function": {"name": "shell", "arguments": ""}}]}),
            _sse_chunk({"tool_calls": [{"index": 0,
                                        "function": {"arguments": "{\"cmd\":\"ls\"}"}}]}),
        ])
        events = self._run(gateway)
        added = [e for e in events if e["type"] == "response.output_item.added"]
        item_types = [e["item"]["type"] for e in added]
        self.assertEqual(item_types, ["reasoning", "message", "function_call"])
        indices = [e["output_index"] for e in added]
        self.assertEqual(indices, [0, 1, 2])
        # function_call 参数完整
        done = [e for e in events
                if e["type"] == "response.output_item.done"
                and e["item"]["type"] == "function_call"]
        self.assertEqual(done[0]["item"]["arguments"], '{"cmd":"ls"}')


if __name__ == "__main__":
    unittest.main()
