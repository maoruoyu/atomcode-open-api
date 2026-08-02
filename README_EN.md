# AtomCode Open API

> Convert [AtomCode](https://atomgit.com/atomgit_atomcode/atomcode) CodingPlan free model credits into a standard OpenAI API.

English | [中文](./README.md)

---

## What is this?

AtomCode provides a free CodingPlan with access to multiple LLMs (DeepSeek, GLM, Qwen, etc.). This project wraps those credits into a standard OpenAI-compatible API, so any tool that supports the OpenAI API / Responses API (Codex CLI, Cline, Roo, OpenCode, Cursor, ...) can use them directly.

Two gateway modes are supported:

| Mode | Gateway | Notes |
|------|---------|-------|
| Official gateway (default) | `https://api-ai.gitcode.com` | Official atomcode client channel, 26+ models, Pro quota |
| CodingPlan direct | `-g https://llm-api.atomgit.com` | Direct llm-api access, no official client needed, static model list, Lite quota |
| Passthrough (any upstream) | `-g <any OpenAI-compatible URL>` | Local gateways / web-scrape reverse proxies / third-party APIs; model names pass through |

## Supported Models

**Official gateway mode** (call `/v1/models` for the full list):

| Model | Description | Context |
|-------|-------------|---------|
| `deepseek-ai/DeepSeek-V4-Flash` | Fast inference | 1M |
| `deepseek-ai/DeepSeek-R1` | Deep reasoning | 128K |
| `deepseek-ai/DeepSeek-V3` / `V3.2` / `V4-Pro` | General | 128K |
| `zai-org/GLM-5` / `GLM-5.1` | Zhipu AI | 64K |
| `Qwen/Qwen3-235B-A22B` | Qwen large MoE | 128K |
| `MoonshotAI/Kimi-K2.6` / `K2.7-Code` | Moonshot | 128K |

**CodingPlan direct mode** (`-g https://llm-api.atomgit.com`, model names pass through — do NOT use full names):

| Model | Description | Context |
|-------|-------------|---------|
| `deepseek-v4-flash` | Fast inference (with reasoning) | 1M |
| `Qwen/Qwen3-VL-8B-Instruct` | Multimodal | 8K |

> ⚠️ In direct mode, using full names (e.g. `deepseek-ai/DeepSeek-V4-Flash`) returns 403.

## Quick Start

### Prerequisites

- Python 3.9+
- AtomCode installed and logged in (`~/.atomcode/auth.toml` must exist)

### Install

```bash
git clone https://github.com/maoruoyu/atomcode-open-api.git
cd atomcode-open-api
pip install -e .
```

### Run

Official gateway (default, 26+ models):

```bash
atomcode-open-api
```

CodingPlan direct (no official client needed, Lite quota):

```bash
atomcode-open-api -g https://llm-api.atomgit.com
```

Passthrough to any OpenAI-compatible upstream (local gateway / web reverse proxy / third-party API, no AtomCode login required):

```bash
atomcode-open-api -g http://127.0.0.1:8000
```

Output:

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

### Usage

#### Python (openai SDK)

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8899/v1",
    api_key="anything",  # any value works
)

response = client.chat.completions.create(
    model="deepseek-v4-flash",  # direct mode; official mode uses deepseek-ai/DeepSeek-V4-Flash
    messages=[{"role": "user", "content": "Introduce yourself in one sentence"}],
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

#### Streaming

```python
stream = client.chat.completions.create(
    model="deepseek-v4-flash",
    messages=[{"role": "user", "content": "Write a poem"}],
    stream=True,
)
for chunk in stream:
    if chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="")
```

## CLI Options

```
atomcode-open-api [-p PORT] [-H HOST] [-g GATEWAY] [-v]

Options:
  -p, --port PORT      Listening port (default: 8899)
  -H, --host HOST      Bind address (default: 127.0.0.1)
  -g, --gateway URL    Gateway URL (default: https://api-ai.gitcode.com)
  -v, --verbose        Verbose logging
  --version            Show version
```

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/v1/models` | List available models |
| `POST` | `/v1/chat/completions` | Chat completions (streaming + function calling) |
| `POST` | `/v1/responses` | Codex CLI compatible responses endpoint (streaming reasoning) |
| `GET` | `/health` | Health check and stats |
| `GET` | `/stats?hours=N` | Audit aggregates (total, success rate, p95 latency, top models, error breakdown) |
| `GET` | `/` | Web status page |

## How It Works

```
┌─────────────────┐     OpenAI API      ┌──────────────────┐    signed request  ┌──────────────────┐
│  Your tools     │ ─────────────────→  │  atomcode-open-   │ ────────────────→ │ api-ai.gitcode.com│
│  (Codex CLI,    │  POST /v1/chat/...  │  api (this repo)  │  X-AtomCode-*     │ (official, 26 models)│
│   Cline, etc.)  │ ←─────────────────  │  port 8899        │ ←──────────────── │                  │
└─────────────────┘    standard reply   └──────────────────┘   gateway reply    └──────────────────┘
                                                │
                                                │  -g https://llm-api.atomgit.com (direct mode)
                                                ▼
                                        ┌──────────────────┐
                                        │ llm-api.atomgit  │  no official client, 2 models
                                        │ (CodingPlan direct)│ Lite quota
                                        └──────────────────┘
```

Pipeline:

1. **Auth**: read OAuth token from `~/.atomcode/auth.toml`
2. **Signing**: official v1 algorithm (master key XOR + HKDF dynamic salt + canonical message) → `X-AtomCode-*` headers
3. **Model mapping**: official mode maps short names to full names; direct mode passes through
4. **Forwarding**: proxy to the selected gateway, return standard OpenAI format
5. **Audit**: every request is asynchronously persisted to SQLite; aggregate via `/stats`

## Audit Logging

- All requests (chat / responses / errors / 429 rate-limited) are written to SQLite: `~/.atomcode_open_api/request_logs.db`
- Fields: `endpoint, status_code, model_requested, model_mapped, is_stream, latency_ms, error_message, gateway_used, token stats`
- Aggregates: `GET /stats?hours=24` → success rate, p95 latency, top models, error breakdown
- Async batched writes; auto-drain on shutdown

## Codex CLI Compatibility

Codex CLI uses the `/v1/responses` endpoint; this proxy handles the format conversion automatically:

| Feature | Chat Completions | Responses (Codex) |
|---------|------------------|-------------------|
| Endpoint | `/v1/chat/completions` | `/v1/responses` |
| Message format | `messages` array | `input` array |
| Tool format | `tools` (nested) | `tools` (flat) |
| Streaming events | `choices[].delta` | `response.output_text.delta` |

Automatic handling:

1. **Request**: `input` → `messages`, `developer` → `system`, `function_call_output` → `tool`
2. **Tools**: flat `{name, ...}` → nested `{function: {name, ...}}`
3. **Response**: chat/completions delta → responses delta events
4. **Reasoning separation**: upstream `reasoning_content` becomes a dedicated `reasoning` item (`response.reasoning_summary_text.delta`) — never merged into the visible text (shown as the grey thinking block in Codex)
5. **Tool calls**: correct `index` tracking for streaming tool_calls

### Codex CLI setup

```bash
# start the proxy (direct mode)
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
# env var (any value, proxy does not validate)
set ATOMCODE_API_KEY=***
codex exec "Reply with exactly: PONG"
```

## Passthrough Mode Guide

Passthrough mode forwards requests verbatim to any OpenAI-compatible upstream. Adding a new source is just one `-g` flag — no code changes.

### 1. DeepSeek Web (free, reverse-engineered channel)

Use the open-source project [deepseek-free-api](https://github.com/Fly143/deepseek-free-api) (pure-HTTP reverse proxy for chat.deepseek.com; supports Responses API / tool calling / PoW auto-solving / token auto-refresh).

```bash
git clone https://github.com/Fly143/deepseek-free-api.git
cd deepseek-free-api
pip install -r requirements.txt
python proxy.py          # service on http://127.0.0.1:8000
```

Configure an account (either way):

**Option A: account/password login (recommended, auto token refresh)**
Open `http://127.0.0.1:8000/admin` (default admin/admin), log in with your DeepSeek web phone/email.

**Option B: cURL import (password not saved; manual token refresh on expiry)**
1. Open chat.deepseek.com and log in
2. Press F12 → Network tab
3. Send any message, find the completion request
4. Right-click → Copy as cURL, paste into the admin panel API config

Start this proxy:

```bash
atomcode-open-api -g http://127.0.0.1:8000
```

Available models (see /v1/models): `deepseek-default`, `deepseek-reasoner` (deep thinking), `deepseek-search` (web search), `deepseek-expert`, `deepseek-vision` (image), etc.

> ⚠️ DeepSeek monitors strictly: keep concurrency ≤ 2 per account or the account gets banned for 1 day; use 2-3 accounts with rotation. Do NOT click "test connection" in clients.

### 2. Local gateway (e.g. 9router)

```bash
atomcode-open-api -g http://127.0.0.1:20128
```

### 3. Third-party OpenAI-compatible API (with key)

```bash
atomcode-open-api -g https://api.example.com -k sk-xxx
```

> Passthrough mode does not require AtomCode login (starts fine without `~/.atomcode/auth.toml`).

## Quotas

| Tier | Quota | Window |
|------|-------|--------|
| CodingPlan Lite (direct) | 800 tokens | rolling 5h |
| CodingPlan Pro (official) | 1000 calls | rolling 5h |

- Quota check: official `status-v2` API (`codingplan_free.current_usage`)
- Token lifetime ~2 days (re-login in AtomCode and restart the proxy when expired)

## FAQ

### Token expired?

Re-login in AtomCode and restart the proxy — the new token is picked up automatically.

### 403 errors?

- Direct mode: must use short names (`deepseek-v4-flash`), never full names
- Official mode: must use full model names from `/v1/models`

### Rate limited / quota exhausted?

- Lite: 800 tokens per 5h; wait for the window reset (see `reset_at` in `status-v2`)
- Switch gateway with `-g`; multi-gateway failover is serverless-only

### Access from LAN?

```bash
atomcode-open-api -H 0.0.0.0
```

### Function calling?

Yes — transparent proxy; support depends on the upstream model.

## Known Limitations

- Rate limiter queue is not wired up; exhaustion returns 429 directly
- SSL verification disabled (`CERT_NONE`)
- No log search/filter/export endpoints yet
- No automatic token refresh on expiry

## Development

```bash
git clone https://github.com/maoruoyu/atomcode-open-api.git
cd atomcode-open-api
pip install -e ".[dev]"
python -m pytest          # 82 tests, all passing
```

Test coverage: signing vectors (official v1 algorithm), CodingPlan gateway header construction, audit E2E, rate limiting, health checks, responses streaming conversion (incl. reasoning separation regression).

## Project Structure

```
atomcode-open-api/
├── atomcode_open_api/
│   ├── __init__.py      # version
│   ├── auth.py          # OAuth credential loading
│   ├── signing.py       # official v1 request signing (HKDF dynamic salt)
│   ├── gateway.py       # gateways (Gateway + CodingPlanGateway)
│   ├── models.py        # model name mapping
│   ├── server.py        # HTTP proxy (chat / responses / audit)
│   ├── logger_db.py     # audit SQLite async writer
│   ├── rate_limiter.py  # token bucket rate limiting
│   ├── health_checker.py# health / quota monitoring
│   └── cli.py           # CLI entry point
├── tests/               # 82 unit tests
├── pyproject.toml
├── README.md            # 中文文档
├── README_EN.md         # English docs
└── LICENSE              # MIT License
```

## Credits

- [AtomCode](https://atomgit.com/atomgit_atomcode/atomcode) — 100% AI-generated open-source coding agent
- [DeepSeek](https://deepseek.com) — powerful reasoning models
- [Zhipu AI](https://zhipuai.cn) — GLM models

## Disclaimer

For learning purposes only. Please comply with AtomCode's terms of service and the CodingPlan service agreement. This project is not affiliated with AtomCode.

## License

[MIT](./LICENSE)
