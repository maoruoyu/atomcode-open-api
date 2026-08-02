# AtomCode Open API

> 将 [AtomCode](https://atomgit.com/atomgit_atomcode/atomcode) CodingPlan 的免费模型额度，转为标准 OpenAI API。

[English](./README_EN.md) | 中文

---

## 这是什么？

AtomCode 提供免费的 CodingPlan，包含 DeepSeek、GLM、Qwen 等多个大模型的调用额度。本项目将这些额度包装成标准的 OpenAI 兼容 API，让任何支持 OpenAI API / Responses API 的工具（Codex CLI、Cline、Roo、OpenCode、Cursor 等）都能直接使用。

支持三种网关模式：

| 模式 | 网关 | 说明 |
|------|------|------|
| 官方网关 (默认) | `https://api-ai.gitcode.com` | 走官方 atomcode 客户端通道，26+ 模型，Pro 配额 |
| CodingPlan 直连 | `-g https://llm-api.atomgit.com` | 免客户端直连 llm-api，静态模型列表，Lite 配额 |
| 透传 (任意上游) | `-g <任意 OpenAI 兼容地址>` | 接入本地网关 / 网页版逆向 / 第三方 API，模型名原样透传 |

## 支持的模型

**官方网关模式**（调用 `/v1/models` 查看完整列表）：

| 模型 | 说明 | 上下文 |
|------|------|--------|
| `deepseek-ai/DeepSeek-V4-Flash` | 快速推理 | 1M |
| `deepseek-ai/DeepSeek-R1` | 深度推理 | 128K |
| `deepseek-ai/DeepSeek-V3` / `V3.2` / `V4-Pro` | 通用对话 | 128K |
| `zai-org/GLM-5` / `GLM-5.1` | 智谱清言 | 64K |
| `Qwen/Qwen3-235B-A22B` | 通义千问大 MoE | 128K |
| `MoonshotAI/Kimi-K2.6` / `K2.7-Code` | 月之暗面 | 128K |

**CodingPlan 直连模式**（`-g https://llm-api.atomgit.com`，模型名直通，勿用全名）：

| 模型 | 说明 | 上下文 |
|------|------|--------|
| `deepseek-v4-flash` | 快速推理（含 reasoning） | 1M |
| `Qwen/Qwen3-VL-8B-Instruct` | 多模态 | 8K |

> ⚠️ 直连模式下使用全名（如 `deepseek-ai/DeepSeek-V4-Flash`）会返回 403。

**透传模式**（`-g <任意 OpenAI 兼容地址>`）：模型以网关返回为准，原样透传。
常见接入源见下方 [透传模式接入指南](#透传模式接入指南)。

## 快速开始

### 1. 前置条件

- Python 3.9+
- 已安装并登录 AtomCode（需要 `~/.atomcode/auth.toml`）

### 2. 安装

```bash
git clone https://github.com/maoruoyu/atomcode-open-api.git
cd atomcode-open-api
pip install -e .
```

### 3. 启动

官方网关（默认，26+ 模型）：

```bash
atomcode-open-api
```

CodingPlan 直连（免官方客户端，Lite 配额）：

```bash
atomcode-open-api -g https://llm-api.atomgit.com
```

透传任意 OpenAI 兼容上游（本地网关 / 网页版逆向 / 第三方 API，无需 AtomCode 登录）：

```bash
atomcode-open-api -g http://127.0.0.1:8000
```

输出：

```
============================================================
  AtomCode Open API v1.0.0
============================================================
  Local:   http://127.0.0.1:8899
  Gateway: https://llm-api.atomgit.com
  Models:  2 available
  Token:   expires in 1d 21h
============================================================

  Use with any OpenAI-compatible client:
    base_url = http://127.0.0.1:8899/v1
    api_key  = any-string
```

### 4. 使用

#### Python (openai SDK)

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8899/v1",
    api_key="anything",  # 随便填
)

response = client.chat.completions.create(
    model="deepseek-v4-flash",  # 直连模式；官方网关用 deepseek-ai/DeepSeek-V4-Flash
    messages=[{"role": "user", "content": "用一句话介绍你自己"}],
)
print(response.choices[0].message.content)
```

#### curl

```bash
curl http://127.0.0.1:8899/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-v4-flash",
    "messages": [{"role": "user", "content": "hello"}]
  }'
```

#### 流式输出

```python
stream = client.chat.completions.create(
    model="deepseek-v4-flash",
    messages=[{"role": "user", "content": "写一首诗"}],
    stream=True,
)
for chunk in stream:
    if chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="")
```

## 命令行参数

```
atomcode-open-api [-p PORT] [-H HOST] [-g GATEWAY] [-k API_KEY] [-v]

参数:
  -p, --port PORT      监听端口 (default: 8899)
  -H, --host HOST      监听地址 (default: 127.0.0.1)
  -g, --gateway URL    网关地址 (default: https://api-ai.gitcode.com)
  -k, --api-key KEY    透传模式的上游 API Key (Authorization: Bearer <key>)
  -v, --verbose        输出详细日志
  --version            显示版本
```

## API 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/v1/models` | 列出可用模型 |
| `POST` | `/v1/chat/completions` | 聊天补全（支持流式 + function calling） |
| `POST` | `/v1/responses` | Codex CLI 兼容的 responses 端点（支持流式 reasoning） |
| `GET` | `/health` | 健康检查和统计 |
| `GET` | `/stats?hours=N` | 审计聚合统计（总请求、成功率、p95 延迟、Top 模型、错误分布） |
| `GET` | `/` | Web 状态页 |

## 工作原理

```
┌─────────────────┐     OpenAI API      ┌──────────────────┐    带签名请求    ┌──────────────────┐
│  你的应用/工具    │ ─────────────────→  │  atomcode-open-   │ ──────────────→ │ api-ai.gitcode.com│
│  (Codex CLI,    │  POST /v1/chat/...  │  api (本项目)      │  X-AtomCode-*   │ (官方网关, 26模型)│
│   Cline, etc.)  │ ←─────────────────  │  port 8899        │ ←────────────── │                  │
└─────────────────┘     标准响应          └──────────────────┘   网关响应        └──────────────────┘
                                                │
                                                │  -g https://llm-api.atomgit.com (直连模式)
                                                ▼
                                        ┌──────────────────┐
                                        │ llm-api.atomgit  │  免官方客户端, 2 个模型
                                        │ (CodingPlan 直连) │  Lite 配额
                                        └──────────────────┘
```

处理流程：

1. **认证**: 从 `~/.atomcode/auth.toml` 读取 OAuth token
2. **签名**: 官方 v1 签名算法（master key XOR + HKDF 动态 salt + 规范化消息），生成 `X-AtomCode-*` 签名头
3. **模型映射**: 官方网关模式将短名映射为全名；直连模式模型名直通
4. **代理转发**: 转发到所选网关，返回标准 OpenAI 格式响应
5. **审计**: 每次请求异步落库 SQLite，可通过 `/stats` 聚合查询

## 审计功能

- 所有请求（chat / responses / 错误 / 限流 429）写入 SQLite：`~/.atomcode_open_api/request_logs.db`
- 字段：`endpoint, status_code, model_requested, model_mapped, is_stream, latency_ms, error_message, gateway_used, token 统计`
- 聚合查询：`GET /stats?hours=24` 返回成功率、p95 延迟、Top 模型、错误分布
- 异步批量写入，不影响请求延迟；进程退出时自动 drain

## Codex CLI 兼容

Codex CLI 使用 `/v1/responses` 端点，本代理自动处理格式转换：

| 特性 | Chat Completions | Responses (Codex) |
|------|------------------|-------------------|
| 端点 | `/v1/chat/completions` | `/v1/responses` |
| 消息格式 | `messages` 数组 | `input` 数组 |
| 工具格式 | `tools` (嵌套) | `tools` (扁平) |
| 流式事件 | `choices[].delta` | `response.output_text.delta` |

自动处理：

1. **请求格式**: `input` → `messages`，`developer` → `system`，`function_call_output` → `tool`
2. **工具格式**: 扁平 `{name, ...}` → 嵌套 `{function: {name, ...}}`
3. **响应格式**: chat/completions delta → responses delta 事件
4. **推理分离**: 上游 `reasoning_content` 转为独立的 `reasoning` item（`response.reasoning_summary_text.delta`），不会混入正文——Codex 中显示为灰色思考区
5. **Tool calls**: 正确处理流式 tool_calls 的 `index` 追踪

### Codex CLI 配置

```bash
# 启动代理（直连模式）
atomcode-open-api -g https://llm-api.atomgit.com

# ~/.codex/config.toml
model = "deepseek-v4-flash"
model_provider = "atomcode"

[model_providers.atomcode]
name = "atomcode"
base_url = "http://127.0.0.1:8899/v1"
wire_api = "responses"
env_key = "ATOMCODE_API_KEY"
```

```bash
# 环境变量（值随意，代理不校验）
set ATOMCODE_API_KEY=any-string

# 验证
codex exec "Reply with exactly: PONG"
```

## 透传模式接入指南

透传模式 = 本代理把请求原样转发给任意 OpenAI 兼容上游。接入新源只需一行 `-g`，无需改代码。

### 1. 接入 DeepSeek 网页版（免费，逆向通道）

使用开源项目 [deepseek-free-api](https://github.com/Fly143/deepseek-free-api)（纯 HTTP 逆向 chat.deepseek.com，支持 Responses API / 工具调用 / PoW 自动求解 / Token 自动刷新）。

```bash
git clone https://github.com/Fly143/deepseek-free-api.git
cd deepseek-free-api
pip install -r requirements.txt
python proxy.py          # 服务启动于 http://127.0.0.1:8000
```

配置账号（二选一）：

**方式 A：账号密码登录（推荐，支持 Token 自动刷新）**
打开 `http://127.0.0.1:8000/admin`（默认 admin/admin），用 DeepSeek 网页版手机号/邮箱登录。

**方式 B：cURL 导入（不保存密码，Token 过期需手动更新）**
1. 打开 chat.deepseek.com 并登录
2. 按 F12 → Network 面板
3. 发送任意消息，找到 completion 请求
4. 右键 → Copy as cURL，粘贴到 admin 面板的 API 配置

启动本代理：

```bash
atomcode-open-api -g http://127.0.0.1:8000
```

可用模型（以 /v1/models 为准）：`deepseek-default`、`deepseek-reasoner`（深度思考）、`deepseek-search`（联网）、`deepseek-expert`、`deepseek-vision`（图像）等。

> ⚠️ DeepSeek 官方检测严格：单账号并发不要超过 2，否则账号封禁 1 天；建议配置 2-3 个账号轮询。不要在客户端里点"测试连接"。

### 2. 接入本地网关（如 9router）

```bash
atomcode-open-api -g http://127.0.0.1:20128
```

### 3. 接入第三方 OpenAI 兼容 API（需 key）

```bash
atomcode-open-api -g https://api.example.com -k sk-xxx
```

> 透传模式下无需 AtomCode 登录（`~/.atomcode/auth.toml` 缺失也能启动）。

## 配额说明

| 档位 | 配额 | 窗口 |
|------|------|------|
| CodingPlan Lite (直连) | 800 tokens | 5 小时滚动 |
| CodingPlan Pro (官方网关) | 1000 次调用 | 5 小时滚动 |

- 配额查询: 官方 `status-v2` 接口（`codingplan_free.current_usage`）
- Token 有效期约 2 天（过期后需在 AtomCode 中重新登录，代理重启加载新 token）

## 常见问题

### Token 过期了怎么办？

在 AtomCode 中重新登录，代理重启后自动读取新 token。

### 模型返回 403？

- 直连模式必须用短名（`deepseek-v4-flash`），不要用全名
- 官方网关模式必须用 `/v1/models` 返回的完整模型名

### 限流 429 / 配额耗尽？

- Lite 档 800 tokens / 5h，用尽后等待窗口重置（`status-v2` 的 `reset_at`）
- 可用 `-g` 切换网关，多网关 failover 仅限 serverless 模式

### 能从局域网其他机器访问吗？

```bash
atomcode-open-api -H 0.0.0.0
```

### 支持 function calling 吗？

支持。透传代理，function calling、vision、streaming 由上游模型决定。

## 已知限制

- 限流队列实现未接线，耗尽直接 429
- SSL 校验默认禁用（`CERT_NONE`）
- 日志暂无检索/过滤/导出接口
- token 过期无自动刷新

## 开发

```bash
git clone https://github.com/maoruoyu/atomcode-open-api.git
cd atomcode-open-api
pip install -e ".[dev]"
python -m pytest          # 82 tests, 全部通过
```

测试覆盖：签名向量（官方 v1 算法）、CodingPlan 网关头构造、审计 E2E、限流、健康检查、responses 流式转换（含 reasoning 分离回归）。

## 项目结构

```
atomcode-open-api/
├── atomcode_open_api/
│   ├── __init__.py      # 版本信息
│   ├── auth.py          # OAuth 认证读取
│   ├── signing.py       # 官方 v1 请求签名 (HKDF 动态 salt)
│   ├── gateway.py       # 网关通信 (Gateway + CodingPlanGateway)
│   ├── models.py        # 模型名称映射
│   ├── server.py        # HTTP 代理服务器 (chat/responses/审计)
│   ├── logger_db.py     # 审计日志 SQLite 异步写入
│   ├── rate_limiter.py  # 令牌桶限流
│   ├── health_checker.py# 健康检查 / 配额监控
│   └── cli.py           # 命令行入口
├── tests/               # 82 个单元测试
├── pyproject.toml       # 项目配置
├── README.md            # 中文文档
├── README_EN.md         # English docs
└── LICENSE              # MIT License
```

## 致谢

- [AtomCode](https://atomgit.com/atomgit_atomcode/atomcode) — 100% AI 生成的开源编码代理
- [DeepSeek](https://deepseek.com) — 强大的推理模型
- [Zhipu AI](https://zhipuai.cn) — GLM 系列模型

## 免责声明

本项目仅供学习交流使用。请遵守 AtomCode 的使用条款和 CodingPlan 的服务协议。本项目与 AtomCode 官方无关。

## License

[MIT](./LICENSE)
