"""
server - OpenAI 兼容的 HTTP 代理服务器

提供标准的 OpenAI API 端点（/v1/chat/completions, /v1/models），
将请求转发到 AtomCode API 网关，自动处理签名和模型名称映射。
"""

import http.server
import json
import socketserver
import sys
import threading
import time
from typing import Optional, Tuple

from . import __version__
from .auth import AuthInfo
from .gateway import Gateway, GatewayError
from .health_checker import GatewayPool
from .logger_db import AsyncLogWriter, LogEntry, default_db_path, query_stats
from .models import ModelMapper
from .rate_limiter import RateLimiter


class RequestStats:
    """请求统计"""

    def __init__(self):
        self.total_requests = 0
        self.total_tokens = 0
        self.errors = 0
        self.start_time = time.time()
        self._lock = threading.Lock()

    def record(self, tokens: int = 0, error: bool = False):
        with self._lock:
            self.total_requests += 1
            self.total_tokens += tokens
            if error:
                self.errors += 1

    @property
    def uptime_display(self) -> str:
        secs = int(time.time() - self.start_time)
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m {secs % 60}s"
        hours = secs // 3600
        return f"{hours}h {secs % 3600 // 60}m"


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    """OpenAI 兼容的代理请求处理器"""

    # 这些属性在 create_handler_class 中注入
    gateway: Gateway = None  # type: ignore
    model_mapper: ModelMapper = None  # type: ignore
    stats: RequestStats = None  # type: ignore
    auth: AuthInfo = None  # type: ignore
    log_writer: Optional[AsyncLogWriter] = None
    log_db_path: str = ""
    rate_limiter: Optional[RateLimiter] = None
    gateway_pool: Optional[GatewayPool] = None
    verbose: bool = False

    def do_GET(self):
        if self.path == "/v1/models":
            self._handle_models()
        elif self.path == "/health":
            self._handle_health()
        elif self.path == "/":
            self._handle_index()
        elif self.path == "/stats" or self.path.startswith("/stats?"):
            self._handle_stats()
        else:
            self._respond_json(404, {"error": {"message": "Not found", "type": "invalid_request_error"}})

    # 最大请求体大小（10MB）
    MAX_BODY_SIZE = 10 * 1024 * 1024

    def do_POST(self):
        content_len = int(self.headers.get("Content-Length", 0))

        # 请求体大小限制（在读取之前检查）
        if content_len > self.MAX_BODY_SIZE:
            self._respond_json(413, {"error": {"message": "Request body too large", "type": "invalid_request_error"}})
            return

        body = b""
        if content_len > 0:
            remaining = content_len
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                body += chunk
                remaining -= len(chunk)

        if self.path == "/v1/chat/completions":
            self._handle_chat_completions(body)
        elif self.path == "/v1/responses":
            self._handle_responses(body)
        else:
            self._respond_json(404, {"error": {"message": "Not found", "type": "invalid_request_error"}})

    def do_OPTIONS(self):
        """CORS preflight"""
        self.send_response(200)
        self._send_cors_headers()
        self.end_headers()

    # ── Handlers ──────────────────────────────────────────────────────

    def _handle_chat_completions(self, body: bytes):
        """处理 /v1/chat/completions 请求"""
        start_ts = time.time()

        # 速率限制（可选）
        if self.rate_limiter is not None:
            decision = self.rate_limiter.try_acquire()
            if not decision["allowed"]:
                # 直接拒绝（429），不使用队列（队列未实现处理逻辑）
                self._respond_json(429, {
                    "error": {
                        "message": decision["message"],
                        "type": "rate_limit_error",
                    }
                })
                self._log_request(
                    start_ts=start_ts,
                    status_code=429,
                    model_requested="",
                    model_mapped="",
                    is_stream=False,
                    error_message=decision["message"],
                )
                return

        try:
            req = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._respond_json(400, {"error": {"message": "Invalid JSON body", "type": "invalid_request_error"}})
            self._log_request(
                start_ts=start_ts,
                status_code=400,
                model_requested="",
                model_mapped="",
                is_stream=False,
                error_message="Invalid JSON body",
            )
            return

        # 映射模型名称
        original_model = req.get("model", "")
        mapped_model = self.model_mapper.resolve(original_model)
        if mapped_model != original_model:
            req["model"] = mapped_model
            if self.verbose:
                self._log(f"Model: {original_model} -> {mapped_model}")

        is_stream = req.get("stream", False)
        body = json.dumps(req).encode()

        if is_stream:
            self._handle_stream(body, start_ts, original_model, mapped_model)
        else:
            self._handle_non_stream(body, start_ts, original_model, mapped_model)

    def _handle_responses(self, body: bytes):
        """处理 /v1/responses 请求（Codex 使用），转换为 chat/completions 格式"""
        start_ts = time.time()
        try:
            req = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._respond_json(400, {"error": {"message": "Invalid JSON body", "type": "invalid_request_error"}})
            self._log_request(
                start_ts=start_ts,
                status_code=400,
                model_requested="",
                model_mapped="",
                is_stream=False,
                error_message="Invalid JSON body",
            )
            return

        # 映射模型
        original_model = req.get("model", "")
        mapped_model = self.model_mapper.resolve(original_model)

        # 转换 input → messages
        messages = []
        instructions = req.get("instructions", "")
        if instructions:
            messages.append({"role": "system", "content": instructions})

        input_data = req.get("input", "")
        if isinstance(input_data, str):
            if input_data:
                messages.append({"role": "user", "content": input_data})
        elif isinstance(input_data, list):
            for item in input_data:
                if isinstance(item, dict):
                    # 处理 tool results (function_call_output)
                    if item.get("type") == "function_call_output":
                        output = item.get("output", "")
                        if output:
                            messages.append({"role": "tool", "content": output, "tool_call_id": item.get("call_id", "")})
                        continue
                    
                    role = item.get("role", "user")
                    content = item.get("content", "")
                    # 处理不同类型的内容格式
                    if isinstance(content, list):
                        texts = []
                        for part in content:
                            if isinstance(part, dict):
                                # 尝试多种可能的字段名
                                text = part.get("text", "") or part.get("output", "") or part.get("content", "")
                                if text:
                                    texts.append(text)
                            elif isinstance(part, str):
                                texts.append(part)
                        content = "\n".join(texts)
                    if role == "developer":
                        role = "system"
                    if role in ("user", "assistant", "system", "tool"):
                        # 过滤掉包含乱码或错误信息的 assistant 消息
                        if role == "assistant" and isinstance(content, str):
                            # 更宽泛的过滤条件
                            if ("litellm.BadRequestError" in content or 
                                "completion_id" in content or 
                                "completion ID" in content or
                                "乱码" in content or
                                "异常的 API 响应" in content or
                                "上游 API" in content or
                                "无法正常调用工具" in content or
                                len(content) > 5000):
                                continue  # 跳过被污染的消息
                        messages.append({"role": role, "content": content})
                elif isinstance(item, str):
                    messages.append({"role": "user", "content": item})

        if not messages:
            messages.append({"role": "user", "content": "Hello"})

        # 后处理：确保 tool 消息前面有 assistant 的 tool_calls
        # 如果没有，把 tool 消息转为 user 消息（防止 400 错误）
        fixed_messages = []
        for i, msg in enumerate(messages):
            if msg.get("role") == "tool":
                # 检查前面是否有 assistant 消息带 tool_calls
                has_tool_call = False
                for j in range(i - 1, -1, -1):
                    prev = messages[j]
                    if prev.get("role") == "assistant":
                        if prev.get("tool_calls"):
                            has_tool_call = True
                        break
                    elif prev.get("role") in ("user", "system"):
                        break
                if has_tool_call:
                    fixed_messages.append(msg)
                else:
                    # 转为 user 消息
                    fixed_messages.append({"role": "user", "content": msg.get("content", "")})
            else:
                fixed_messages.append(msg)
        messages = fixed_messages

        # 白名单字段过滤
        chat_req = {"model": mapped_model, "messages": messages, "stream": True}
        for k in ("temperature", "top_p", "max_tokens", "stop", "frequency_penalty", "presence_penalty"):
            if k in req:
                chat_req[k] = req[k]

        # 转发 tools 和 tool_choice（Codex 必需）
        # 转换 tools 格式：Codex 发送 {type: "function", name: "...", ...}，后端需要 {type: "function", function: {name: "...", ...}}
        if req.get("tools"):
            converted_tools = []
            for tool in req["tools"]:
                if tool.get("type") == "function":
                    # 转换为后端格式
                    converted_tools.append({
                        "type": "function",
                        "function": {
                            "name": tool.get("name", ""),
                            "description": tool.get("description", ""),
                            "parameters": tool.get("parameters", {})
                        }
                    })
                # 非 function 类型（如 web_search）直接忽略，后端不支持
            if converted_tools:
                chat_req["tools"] = converted_tools
        if req.get("tool_choice"):
            chat_req["tool_choice"] = req["tool_choice"]

        # tool_choice 无 tools 时移除
        if not chat_req.get("tools") and "tool_choice" in chat_req:
            del chat_req["tool_choice"]

        # 默认 max_tokens
        if chat_req.get("max_tokens", 0) <= 0:
            chat_req["max_tokens"] = 8192

        chat_body = json.dumps(chat_req).encode()
        if self.verbose:
            tools_count = len(chat_req.get("tools", []))
            self._log(f"Responses→Chat: model={mapped_model}, msgs={len(messages)}, tools={tools_count}, max_tokens={chat_req.get('max_tokens')}")
            if tools_count > 0:
                self._log(f"Tools[0]: {json.dumps(chat_req['tools'][0])[:200]}")
            for i, m in enumerate(messages):
                c = m.get("content", "")
                if isinstance(c, str):
                    c = c[:100]
                else:
                    c = str(c)[:100]
                self._log(f"  msg[{i}] role={m.get('role')} content={c}")

        # 强制流式，转换格式
        self._handle_responses_stream(chat_body, start_ts, original_model, mapped_model)

    def _handle_responses_stream(self, body: bytes, start_ts: float,
                                  original_model: str, mapped_model: str):
        """流式处理 responses 请求：chat/completions delta → responses delta"""
        status = 200
        error_message: Optional[str] = None
        gateway, gw_url = self._select_gateway(original_model)
        response_id = f"resp_{int(time.time() * 1000)}"
        msg_id = f"msg_{int(time.time() * 1000)}"
        seq = 0
        full_content = ""
        reasoning_full = ""
        has_sent_msg_header = False
        has_sent_reasoning_header = False
        reason_id = None
        reasoning_idx = 0
        msg_idx = 0
        has_sent_fc_headers = {}  # tc_key -> (fc_id, fc_idx)
        output_index = 0
        tool_calls_map = {}  # tc_id -> {name, arguments}

        def _send(data: dict):
            nonlocal seq
            seq += 1
            data["sequence_number"] = seq
            try:
                self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                raise

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self._send_cors_headers()
            self.end_headers()

            _send({"type": "response.created", "response": {
                "id": response_id, "object": "response",
                "created_at": int(time.time()), "status": "in_progress",
                "model": original_model, "output": []
            }})

            for line in gateway.chat_completions_stream(body):
                try:
                    if line.startswith(b"data: "):
                        data_str = line[6:].decode('utf-8').strip()
                        if data_str == "[DONE]":
                            break
                        data = json.loads(data_str)
                        choices = data.get("choices", [])
                        if choices:
                            delta = choices[0].get("delta", {})
                            # 拆分 reasoning 与正文（不能拼接：Codex 会把推理当正文显示并执行）
                            reasoning = delta.get("reasoning_content") or ""
                            content = delta.get("content") or ""
                            # reasoning → 独立 reasoning item（OpenAI Responses API 标准事件）
                            if reasoning:
                                if not has_sent_reasoning_header:
                                    has_sent_reasoning_header = True
                                    reason_id = f"rs_{int(time.time() * 1000)}"
                                    reasoning_idx = output_index
                                    output_index += 1
                                    _send({"type": "response.output_item.added", "output_index": reasoning_idx,
                                           "item": {"type": "reasoning", "id": reason_id,
                                                    "summary": [], "content": []}})
                                reasoning_full += reasoning
                                _send({"type": "response.reasoning_summary_text.delta",
                                       "item_id": reason_id, "output_index": reasoning_idx,
                                       "content_index": 0, "delta": reasoning})
                            # content → message item
                            if content:
                                if not has_sent_msg_header:
                                    has_sent_msg_header = True
                                    msg_idx = output_index
                                    output_index += 1
                                    _send({"type": "response.output_item.added", "output_index": msg_idx,
                                           "item": {"type": "message", "id": msg_id, "role": "assistant", "content": []}})
                                    _send({"type": "response.content_part.added", "item_id": msg_id,
                                           "output_index": msg_idx, "content_index": 0,
                                           "part": {"type": "output_text", "text": ""}})
                                if self.verbose and len(full_content) < 200:
                                    self._log(f"TEXT chunk: {content[:100]}")
                                full_content += content
                                _send({"type": "response.output_text.delta", "item_id": msg_id,
                                       "output_index": msg_idx, "content_index": 0, "delta": content})
                            # tool_calls
                            for tc in delta.get("tool_calls", []):
                                tc_id = tc.get("id", "")
                                tc_index = tc.get("index", 0)
                                func = tc.get("function", {})
                                args_str = func.get("arguments", "")
                                name = func.get("name", "")
                                # 始终使用 index 作为 key，因为 id 只在第一个 chunk 出现
                                key = f"_idx_{tc_index}"
                                if key not in tool_calls_map:
                                    tool_calls_map[key] = {"name": name, "arguments": "", "real_id": tc_id}
                                    fc_id = f"fc_{tc_index}"
                                    fc_idx = output_index
                                    output_index += 1
                                    has_sent_fc_headers[key] = (fc_id, fc_idx)
                                    _send({"type": "response.output_item.added", "output_index": fc_idx,
                                           "item": {"type": "function_call", "id": fc_id, "call_id": tc_id,
                                                    "name": name, "arguments": ""}})
                                tool_calls_map[key]["arguments"] += args_str
                                if tc_id:
                                    tool_calls_map[key]["real_id"] = tc_id
                                fc_id, fc_idx = has_sent_fc_headers[key]
                                if args_str:
                                    _send({"type": "response.function_call_arguments.delta",
                                           "item_id": fc_id, "output_index": fc_idx,
                                           "content_index": 0, "delta": args_str})
                                if self.verbose:
                                    self._log(f"TC chunk: key={key}, id={tc_id}, name={name}, args_len={len(args_str)}, total_args_len={len(tool_calls_map[key]['arguments'])}")
                except json.JSONDecodeError:
                    if self.verbose:
                        self._log(f"Non-JSON line: {line[:80]}")
                except Exception as e:
                    if self.verbose:
                        self._log(f"Stream parse error: {e}")

            # 完成 reasoning item
            final_items = []
            if has_sent_reasoning_header:
                reasoning_item = {"type": "reasoning", "id": reason_id,
                                  "summary": [{"type": "summary_text", "text": reasoning_full}],
                                  "content": []}
                _send({"type": "response.reasoning_summary_text.done",
                       "item_id": reason_id, "output_index": reasoning_idx,
                       "content_index": 0, "text": reasoning_full})
                _send({"type": "response.output_item.done", "output_index": reasoning_idx,
                       "item": reasoning_item})
                final_items.append(reasoning_item)

            # 完成 text
            if has_sent_msg_header:
                _send({"type": "response.output_text.done", "item_id": msg_id,
                       "output_index": msg_idx, "content_index": 0,
                       "text": full_content, "logprobs": []})
                msg_item = {"type": "message", "id": msg_id, "role": "assistant",
                            "content": [{"type": "output_text", "text": full_content}]}
                _send({"type": "response.output_item.done", "output_index": msg_idx, "item": msg_item})
                final_items.append(msg_item)

            # 完成每个 function_call
            for key, info in tool_calls_map.items():
                fc_id, fc_idx = has_sent_fc_headers[key]
                real_id = info.get("real_id", "")
                if self.verbose:
                    self._log(f"TC final: key={key}, id={real_id}, name={info['name']}, args={info['arguments'][:200]}")
                _send({"type": "response.function_call_arguments.done",
                       "item_id": fc_id, "output_index": fc_idx,
                       "content_index": 0, "arguments": info["arguments"]})
                fc_item = {"type": "function_call", "id": fc_id, "call_id": real_id,
                           "name": info["name"], "arguments": info["arguments"]}
                _send({"type": "response.output_item.done", "output_index": fc_idx, "item": fc_item})
                final_items.append(fc_item)

            _send({"type": "response.completed", "response": {
                "id": response_id, "object": "response",
                "created_at": int(time.time()), "status": "completed",
                "model": original_model, "output": final_items
            }})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.stats.record()
        except (BrokenPipeError, ConnectionResetError, OSError):
            if self.verbose:
                self._log("Client disconnected during responses stream")
        except Exception as e:
            self.stats.record(error=True)
            status = 500
            error_message = str(e)[:500]
            try:
                error_data = json.dumps({"error": {"message": str(e)}})
                self.wfile.write(f"data: {error_data}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except Exception:
                pass
        finally:
            self._log_request(start_ts=start_ts, status_code=status,
                              model_requested=original_model, model_mapped=mapped_model,
                              is_stream=True,
                              token_count_prompt=-1,
                              token_count_completion=-1,
                              error_message=error_message)

    def _select_gateway(self, model: str = "") -> Tuple[Gateway, str]:
        """根据是否启用 gateway_pool / 模型路由，选择本次请求使用的 Gateway 与 URL。

        优先级: 模型前缀路由 (route_gateways) > gateway_pool > 默认网关
        """
        # 按模型路由: 最长前缀匹配
        route_gateways = getattr(self, "route_gateways", {}) or {}
        if route_gateways:
            best_prefix = ""
            best_gw = None
            for prefix, gw in route_gateways.items():
                if model.startswith(prefix) and len(prefix) > len(best_prefix):
                    best_prefix = prefix
                    best_gw = gw
            if best_gw is not None:
                return best_gw, best_gw.gateway_url
        if self.gateway_pool is not None:
            url = self.gateway_pool.select()
            return self.gateway_pool.get_gateway(url), url
        return self.gateway, getattr(self.gateway, "gateway_url", "")

    def _handle_non_stream(self, body: bytes, start_ts: float,
                            original_model: str, mapped_model: str):
        """处理非流式请求"""
        prompt_tokens: Optional[int] = None
        completion_tokens: Optional[int] = None
        error_message: Optional[str] = None
        gateway, gw_url = self._select_gateway(original_model)
        req_start = time.monotonic()
        try:
            status, resp_body = gateway.chat_completions(body)
            if status == 200:
                try:
                    data = json.loads(resp_body)
                    usage = data.get("usage", {}) or {}
                    tokens = usage.get("total_tokens", 0)
                    prompt_tokens = usage.get("prompt_tokens")
                    completion_tokens = usage.get("completion_tokens")
                    self.stats.record(tokens=tokens)
                except Exception:
                    self.stats.record()
            else:
                self.stats.record(error=True)
                try:
                    error_message = resp_body.decode("utf-8", errors="replace")[:500]
                except Exception:
                    error_message = None
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(resp_body)

            self._log_request(
                start_ts=start_ts,
                status_code=status,
                model_requested=original_model,
                model_mapped=mapped_model,
                is_stream=False,
                token_count_prompt=prompt_tokens,
                token_count_completion=completion_tokens,
                error_message=error_message,
            )
            # 上报到 GatewayPool（如启用）
            if self.gateway_pool is not None and gw_url:
                lat = int((time.monotonic() - req_start) * 1000)
                success = 200 <= status < 500
                self.gateway_pool.report_result(gw_url, lat, success)
                if status >= 500:
                    self.gateway_pool.mark_down(gw_url)
        except GatewayError as e:
            self.stats.record(error=True)
            status = e.status or 502
            self._respond_json(status, {"error": {"message": e.message, "type": "server_error"}})
            self._log_request(
                start_ts=start_ts,
                status_code=status,
                model_requested=original_model,
                model_mapped=mapped_model,
                is_stream=False,
                error_message=str(e.message)[:500],
            )
            if self.gateway_pool is not None and gw_url:
                self.gateway_pool.report_result(gw_url, -1, False)
                self.gateway_pool.mark_down(gw_url)

    def _handle_stream(self, body: bytes, start_ts: float,
                       original_model: str, mapped_model: str):
        """处理流式请求"""
        status = 200
        error_message: Optional[str] = None
        gateway, gw_url = self._select_gateway(original_model)
        req_start = time.monotonic()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self._send_cors_headers()
            self.end_headers()

            for line in gateway.chat_completions_stream(body):
                self.wfile.write(line + b"\n")
                self.wfile.flush()

            self.stats.record()
        except Exception as e:
            self.stats.record(error=True)
            status = 500
            error_message = str(e)[:500]
            error_data = json.dumps({"error": {"message": str(e)}})
            try:
                self.wfile.write(f"data: {error_data}\n".encode())
                self.wfile.write(b"data: [DONE]\n")
                self.wfile.flush()
            except Exception:
                pass
        finally:
            if self.gateway_pool is not None and gw_url:
                lat = int((time.monotonic() - req_start) * 1000) if status == 200 else -1
                self.gateway_pool.report_result(gw_url, lat, status == 200)
                if status >= 500:
                    self.gateway_pool.mark_down(gw_url)
            self._log_request(
                start_ts=start_ts,
                status_code=status,
                model_requested=original_model,
                model_mapped=mapped_model,
                is_stream=True,
                # 流式响应无法从 SSE 中可靠汇总 token 用量
                token_count_prompt=-1,
                token_count_completion=-1,
                error_message=error_message,
            )

    def _handle_models(self):
        """处理 /v1/models 请求"""
        try:
            models_data = self.gateway.fetch_models()
            # 路由模式下合并所有上游的模型列表（去重）
            route_gateways = getattr(self, "route_gateways", {}) or {}
            if route_gateways:
                seen = set()
                merged = []
                for m in models_data.get("data", []):
                    mid = m.get("id", "")
                    if mid not in seen:
                        seen.add(mid)
                        merged.append(m)
                for gw in route_gateways.values():
                    try:
                        gw_data = gw.fetch_models()
                        for m in gw_data.get("data", []):
                            mid = m.get("id", "")
                            if mid not in seen:
                                seen.add(mid)
                                merged.append(m)
                    except Exception:
                        continue
                models_data = {"object": "list", "data": merged}
            self.model_mapper.update_from_api(models_data)
            self._respond_json(200, self.model_mapper.get_openai_models_response())
        except GatewayError as e:
            self._respond_json(e.status or 502, {"error": {"message": e.message}})

    def _handle_stats(self):
        """处理 /stats 请求：返回最近 N 小时的统计摘要"""
        from urllib.parse import urlparse, parse_qs

        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query or "")
        try:
            hours = int(qs.get("hours", ["24"])[0])
        except (TypeError, ValueError):
            hours = 24
        if hours <= 0:
            hours = 24

        if not self.log_db_path:
            self._respond_json(503, {"error": {"message": "logging not enabled"}})
            return

        # 在查询前先把 writer 中的 pending 项写入，确保统计反映最新数据
        if self.log_writer is not None:
            try:
                self.log_writer.flush_now()
            except Exception:
                pass

        try:
            data = query_stats(self.log_db_path, hours=hours)
            self._respond_json(200, data)
        except Exception as e:
            self._respond_json(500, {"error": {"message": f"stats query failed: {e}"}})

    def _handle_health(self):
        """处理 /health 健康检查"""
        payload = {
            "status": "ok",
            "version": __version__,
            "gateway": self.gateway.gateway_url,
            "models": len(self.model_mapper.available_models),
            "requests": self.stats.total_requests,
            "tokens": self.stats.total_tokens,
            "errors": self.stats.errors,
            "uptime": self.stats.uptime_display,
            "token_expires_in": self.auth.remaining_display if self.auth is not None else "n/a",
            "rate_limit": (
                self.rate_limiter.stats() if self.rate_limiter is not None
                else {"enabled": False}
            ),
        }
        if self.gateway_pool is not None:
            payload["gateways"] = self.gateway_pool.status()
        self._respond_json(200, payload)

    def _handle_index(self):
        """处理 / 根路径"""
        html = f"""<!DOCTYPE html>
<html>
<head><title>AtomCode Open API</title></head>
<body style="font-family:system-ui;max-width:600px;margin:40px auto;padding:20px">
<h1>AtomCode Open API</h1>
<p>OpenAI-compatible proxy for AtomCode CodingPlan.</p>
<h2>Endpoints</h2>
<ul>
<li><code>GET  /v1/models</code> - List available models</li>
<li><code>POST /v1/chat/completions</code> - Chat completions</li>
<li><code>GET  /health</code> - Health check & stats</li>
<li><code>GET  /stats</code> - Persistent request stats (?hours=N)</li>
</ul>
<h2>Usage</h2>
<pre>
base_url: http://127.0.0.1:8899/v1
api_key:  any-string (ignored)
</pre>
<h2>Stats</h2>
<ul>
<li>Models: {len(self.model_mapper.available_models)}</li>
<li>Requests: {self.stats.total_requests}</li>
<li>Tokens: {self.stats.total_tokens}</li>
<li>Uptime: {self.stats.uptime_display}</li>
<li>Token expires: {self.auth.remaining_display if self.auth is not None else 'n/a'}</li>
</ul>
</body>
</html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(html.encode())

    # ── Helpers ───────────────────────────────────────────────────────

    def _respond_json(self, status: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _log(self, message: str):
        sys.stderr.write(f"  {message}\n")
        sys.stderr.flush()

    def _log_request(self, *, start_ts: float, status_code: int,
                     model_requested: str, model_mapped: str,
                     is_stream: bool,
                     token_count_prompt: Optional[int] = None,
                     token_count_completion: Optional[int] = None,
                     error_message: Optional[str] = None) -> None:
        """把当前请求记录写入异步日志队列（不阻塞）。"""
        if self.log_writer is None:
            return
        try:
            latency_ms = int((time.time() - start_ts) * 1000)
            gateway_used = getattr(self.gateway, "gateway_url", "") if self.gateway else ""
            entry = LogEntry(
                timestamp=int(start_ts),
                method=self.command or "POST",
                path=self.path.split("?", 1)[0],
                model_requested=model_requested or None,
                model_mapped=model_mapped or None,
                status_code=status_code,
                latency_ms=latency_ms,
                is_stream=is_stream,
                token_count_prompt=token_count_prompt,
                token_count_completion=token_count_completion,
                error_message=error_message,
                gateway_used=gateway_used,
            )
            self.log_writer.log(entry)
        except Exception:
            # 日志失败绝不影响业务响应
            pass

    def log_message(self, format, *args):
        # 只记录非健康检查的请求
        msg = format % args
        if "/health" not in msg:
            sys.stderr.write(f"  {msg}\n")
            sys.stderr.flush()


def create_handler_class(gateway: Gateway, model_mapper: ModelMapper,
                         auth=None, verbose: bool = False,
                         log_db_path=None,
                         log_writer: Optional[AsyncLogWriter] = None,
                         rate_limiter: Optional[RateLimiter] = None,
                         gateway_pool: Optional[GatewayPool] = None,
                         route_gateways: Optional[dict] = None):
    """
    创建绑定了依赖的请求处理器类

    Args:
        gateway: API 网关客户端
        model_mapper: 模型名称映射器
        auth: 认证信息
        verbose: 是否输出详细日志
        log_db_path: 日志 SQLite 路径；为 None 时使用默认路径
        log_writer: 可选的预构造 AsyncLogWriter（测试时方便注入）
        rate_limiter: 可选的 RateLimiter；为 None 时不启用限流

    Returns:
        (BoundHandler, stats, log_writer)
    """
    stats = RequestStats()

    if log_writer is None:
        db_path = log_db_path or default_db_path()
        log_writer = AsyncLogWriter(db_path)
    else:
        db_path = log_writer.db_path

    class BoundHandler(ProxyHandler):
        pass

    BoundHandler.gateway = gateway
    BoundHandler.model_mapper = model_mapper
    BoundHandler.stats = stats
    BoundHandler.auth = auth
    BoundHandler.log_writer = log_writer
    BoundHandler.log_db_path = db_path
    BoundHandler.rate_limiter = rate_limiter
    BoundHandler.gateway_pool = gateway_pool
    BoundHandler.route_gateways = route_gateways or {}
    BoundHandler.verbose = verbose

    return BoundHandler, stats, log_writer
