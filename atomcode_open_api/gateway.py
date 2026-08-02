"""
gateway - AtomCode API 网关通信

处理与 AtomCode API 网关 (api-ai.gitcode.com) 的所有通信，
包括模型列表获取、请求转发和流式响应处理。
"""

import hashlib
import json
import os
import ssl
import time
import urllib.request
import urllib.error
from typing import Dict, Generator, Optional, Tuple

from .signing import fake_sign_headers, sign_request_v1

# 默认网关地址
DEFAULT_GATEWAY = "https://api-ai.gitcode.com"

# CodingPlan 网关（llm-api，官方推理通道）
CODINGPLAN_GATEWAY = "https://llm-api.atomgit.com"
# CodingPlan REST API（模型列表/状态查询）
CODINGPLAN_API_BASE = "https://api.gitcode.com/api/v5"
# 官方客户端版本（签名盐派生参数）
CODINGPLAN_CLIENT_VERSION = "5.0.3"

# Lite 档官方可用模型（models-v2 实测名单，动态拉取失败时的后备）
CODINGPLAN_MODELS_LITE = [
    {
        "id": "deepseek-v4-flash",
        "object": "model",
        "owned_by": "atomgit",
        "context_window": 1000000,
    },
    {
        "id": "Qwen/Qwen3-VL-8B-Instruct",
        "object": "model",
        "owned_by": "atomgit",
    },
]

# SSL 上下文（跳过证书验证，与 AtomCode 行为一致）
_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE


class GatewayError(Exception):
    """网关错误"""
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(f"HTTP {status}: {code} - {message}")


def is_codingplan_gateway(url: str) -> bool:
    """判断是否为 CodingPlan 网关 (llm-api.atomgit.com)"""
    return "llm-api.atomgit.com" in (url or "").lower()


def is_passthrough_gateway(url: str) -> bool:
    """判断是否应使用透传网关（非 AtomCode 官方网关即透传）

    AtomCode 官方网关: api-ai.gitcode.com (serverless) / llm-api.atomgit.com (CodingPlan)
    其他任何 URL（localhost、内网、第三方 OpenAI 兼容服务）→ 透传。
    """
    u = (url or "").rstrip("/").lower()
    if "api-ai.gitcode.com" in u or "llm-api.atomgit.com" in u:
        return False
    return True


class Gateway:
    """AtomCode API 网关客户端"""

    def __init__(self, access_token: str, gateway_url: str = DEFAULT_GATEWAY,
                 user_id: str = ""):
        self.access_token = access_token
        self.gateway_url = gateway_url.rstrip("/")
        self.user_id = user_id
        self._model_cache: Optional[Dict] = None
        self._model_cache_time: float = 0
        self._model_cache_ttl: float = 300  # 5 分钟缓存
        # 最近一次请求的耗时（毫秒）；-1 表示请求异常
        self.latency_ms: int = 0

    def _build_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """构建请求头"""
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }
        headers.update(fake_sign_headers())
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method: str, path: str, body: Optional[bytes] = None,
                 extra_headers: Optional[Dict[str, str]] = None) -> Tuple[int, bytes]:
        """
        发送 HTTP 请求

        Returns:
            (status_code, response_body)
        """
        url = f"{self.gateway_url}{path}"
        headers = self._build_headers(extra_headers)

        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=120) as resp:
                status, data = resp.status, resp.read()
                self.latency_ms = int((time.monotonic() - start) * 1000)
                return status, data
        except urllib.error.HTTPError as e:
            self.latency_ms = int((time.monotonic() - start) * 1000)
            return e.code, e.read()
        except Exception as e:
            self.latency_ms = -1
            raise GatewayError(0, "NETWORK_ERROR", str(e))

    def fetch_models(self) -> Dict:
        """
        获取可用模型列表

        Returns:
            OpenAI 格式的模型列表 JSON
        """
        now = time.time()
        if self._model_cache and (now - self._model_cache_time) < self._model_cache_ttl:
            return self._model_cache

        status, body = self._request("GET", "/v1/models")
        if status != 200:
            raise GatewayError(status, "MODELS_ERROR", body.decode("utf-8", errors="replace")[:200])

        data = json.loads(body)
        self._model_cache = data
        self._model_cache_time = now
        return data

    def chat_completions(self, body: bytes, stream: bool = False) -> Tuple[int, bytes]:
        """
        发送聊天补全请求

        Args:
            body: JSON 请求体
            stream: 是否流式

        Returns:
            (status_code, response_body)
        """
        try:
            return self._request("POST", "/v1/chat/completions", body)
        except GatewayError:
            self.latency_ms = -1
            raise

    def chat_completions_stream(self, body: bytes) -> Generator[bytes, None, None]:
        """
        发送流式聊天补全请求

        Yields:
            SSE data 行的原始字节
        """
        url = f"{self.gateway_url}/v1/chat/completions"
        headers = self._build_headers()

        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=300) as resp:
                buffer = b""
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        line = line.strip()
                        if line:
                            yield line
                if buffer.strip():
                    yield buffer.strip()
            self.latency_ms = int((time.monotonic() - start) * 1000)
        except urllib.error.HTTPError as e:
            self.latency_ms = -1
            error_body = e.read()
            yield f'data: {json.dumps({"error": {"message": error_body.decode("utf-8", errors="replace"), "code": e.code}})}'.encode()
            yield b"data: [DONE]"
        except Exception as e:
            self.latency_ms = -1
            yield f'data: {json.dumps({"error": {"message": str(e)}})}'.encode()
            yield b"data: [DONE]"


class PassthroughGateway(Gateway):
    """
    OpenAI 兼容上游透传网关（无 AtomCode 签名）

    用于接入任意 OpenAI 兼容服务:
      - 本地网关 (9router 等)
      - 网页版逆向项目 (qwen-free-api / deepseek-free-api 等)
    仅透传 Authorization（可选），不加任何 AtomCode 签名头，
    /v1/chat/completions 与 /v1/models 均由上游原生提供。
    """

    def _build_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        if extra:
            headers.update(extra)
        return headers


class CodingPlanGateway:
    """
    CodingPlan 网关客户端（llm-api.atomgit.com，官方免费推理通道）

    与 Gateway（serverless 通道）的差异：
      - 认证: Bearer OAuth token + 官方 atomcode-signing-v1 签名头
        （仅 POST /v1/chat/completions 需要签名，与官方客户端一致）
      - 模型名: 使用官方模型 ID（deepseek-v4-flash 等），不做别名改写
      - /v1/models: llm-api 不提供该端点（403），模型列表从
        api.gitcode.com CodingPlan REST 动态拉取，失败时用静态名单
      - 额度: CodingPlan 免费额度（每 5 小时窗口），由 llm-api 侧记账
    """

    def __init__(self, access_token: str, user_id: str,
                 gateway_url: str = CODINGPLAN_GATEWAY,
                 client_version: str = CODINGPLAN_CLIENT_VERSION):
        self.access_token = access_token
        self.user_id = user_id
        self.gateway_url = gateway_url.rstrip("/")
        self.client_version = client_version
        self._model_cache: Optional[Dict] = None
        self._model_cache_time: float = 0
        self._model_cache_ttl: float = 300  # 5 分钟缓存
        # 最近一次请求的耗时（毫秒）；-1 表示请求异常
        self.latency_ms: int = 0

    def _build_headers(self, body: Optional[bytes] = None,
                       extra: Optional[Dict[str, str]] = None,
                       method: str = "POST",
                       path: str = "/v1/chat/completions") -> Dict[str, str]:
        """
        构建请求头

        仅 POST /v1/chat/completions 附加官方签名头（与官方客户端一致，
        签名绑定实际请求体；llm-api 对 GET /v1/models 等端点不做签名校验）。
        """
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "User-Agent": f"atomcode/{self.client_version}",
            "Accept": "*/*",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        if method == "POST" and path == "/v1/chat/completions":
            headers.update(sign_request_v1(
                "POST", path, body or b"",
                self.access_token, self.user_id, self.client_version,
            ))
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method: str, path: str, body: Optional[bytes] = None,
                 extra_headers: Optional[Dict[str, str]] = None,
                 timeout: float = 120.0) -> Tuple[int, bytes]:
        """发送 HTTP 请求（同步）"""
        url = f"{self.gateway_url}{path}"
        headers = self._build_headers(body, extra_headers)
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=timeout) as resp:
                status, data = resp.status, resp.read()
                self.latency_ms = int((time.monotonic() - start) * 1000)
                return status, data
        except urllib.error.HTTPError as e:
            self.latency_ms = int((time.monotonic() - start) * 1000)
            return e.code, e.read()
        except Exception as e:
            self.latency_ms = -1
            raise GatewayError(0, "NETWORK_ERROR", str(e))

    def fetch_models(self) -> Dict:
        """
        获取可用模型列表（OpenAI 格式）

        优先从 CodingPlan REST (models-v2) 动态拉取当前档位可用模型，
        失败时回退到静态名单（Lite 档）。
        """
        now = time.time()
        if self._model_cache and (now - self._model_cache_time) < self._model_cache_ttl:
            return self._model_cache

        models = self._fetch_models_remote()
        if models is None:
            models = list(CODINGPLAN_MODELS_LITE)

        data = {"object": "list", "data": models}
        self._model_cache = data
        self._model_cache_time = now
        return data

    def _fetch_models_remote(self) -> Optional[list]:
        """从 models-v2 动态拉取（需先查 plan_type）"""
        try:
            # 1. 查询当前档位
            req = urllib.request.Request(
                f"{CODINGPLAN_API_BASE}/coding-plan/status-v2",
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "X-Atom-User-Id": self.user_id,
                    "User-Agent": f"atomcode/{self.client_version}",
                },
            )
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=15) as resp:
                status = json.loads(resp.read())
            plan_type = (status.get("codingplan_free") or {}).get("plan_type") or "Lite"

            # 2. 拉取该档位模型
            req = urllib.request.Request(
                f"{CODINGPLAN_API_BASE}/coding-plan/models-v2?plan_type={plan_type}",
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "X-Atom-User-Id": self.user_id,
                    "User-Agent": f"atomcode/{self.client_version}",
                },
            )
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=15) as resp:
                entries = json.loads(resp.read())

            models = []
            for e in entries:
                if not e.get("display_model_name") or not e.get("plan_available"):
                    continue
                models.append({
                    "id": e["display_model_name"],
                    "object": "model",
                    "owned_by": "atomgit",
                    "context_window": e.get("context_window") or 64000,
                })
            return models or None
        except Exception:
            return None

    def chat_completions(self, body: bytes, stream: bool = False) -> Tuple[int, bytes]:
        """发送聊天补全请求（非流式）"""
        try:
            return self._request("POST", "/v1/chat/completions", body)
        except GatewayError:
            self.latency_ms = -1
            raise

    def chat_completions_stream(self, body: bytes) -> Generator[bytes, None, None]:
        """发送流式聊天补全请求（SSE）"""
        url = f"{self.gateway_url}/v1/chat/completions"
        headers = self._build_headers(body)
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=300) as resp:
                buffer = b""
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        line = line.strip()
                        if line:
                            yield line
                if buffer.strip():
                    yield buffer.strip()
            self.latency_ms = int((time.monotonic() - start) * 1000)
        except urllib.error.HTTPError as e:
            self.latency_ms = -1
            error_body = e.read()
            yield f'data: {json.dumps({"error": {"message": error_body.decode("utf-8", errors="replace"), "code": e.code}})}'.encode()
            yield b"data: [DONE]"
        except Exception as e:
            self.latency_ms = -1
            yield f'data: {json.dumps({"error": {"message": str(e)}})}'.encode()
            yield b"data: [DONE]"
