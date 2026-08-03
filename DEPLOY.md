# 部署与使用文档 (DEPLOY)

本仓库是 LLM 免费通道整套方案的存档与使用文档。共 4 个组件:

```
┌────────────────────────────────────────────────────────────┐
│  统一管理页 http://localhost:8890  (services/web_manager.py) │
│  总览 | DeepSeek配置 | Qwen配置 | 代理模型                    │
└──────────┬─────────────────────────────┬───────────────────┘
           │                             │
   ┌───────▼────────┐           ┌────────▼─────────┐
   │ DeepSeek 网页版 │           │  Qwen Gate        │
   │ :8000          │           │  :26405           │
   │ (deepseek-     │           │  (qwen* 模型)      │
   │  free-api)     │           │  (qwengate)       │
   └───────┬────────┘           └────────┬─────────┘
           │                             │
           └──────────┬──────────────────┘
                      ▼
     统一代理 http://127.0.0.1:8899/v1  (本项目 atomcode_open_api)
     模型自动路由: deepseek-* → :8000,  qwen* → :26405
     客户端(Codex/Cline/任意 OpenAI 兼容工具)只连这一个地址
```

## 组件清单

| 组件 | 仓库 | 端口 | 作用 |
|------|------|------|------|
| atomcode-open-api | 本仓库 | 8899 | 统一代理: OpenAI 兼容入口 + 模型路由 + 审计 + 限流 |
| deepseek-free-api | maoruoyu/deepseek-free-api | 8000 | DeepSeek 网页版逆向(chat.deepseek.com → OpenAI API) |
| qwengate | maoruoyu/qwengate | 26405 | Qwen 网页版逆向(chat.qwen.ai → OpenAI API) |
| services | 本仓库 services/ | 8890 | 托盘管理器 + 统一管理页(启停/配置/日志) |

## 快速开始

1. 安装依赖:
   ```bash
   # 本项目
   cd atomcode-open-api && pip install -e ".[dev]"
   # deepseek-free-api
   cd deepseek-free-api && pip install -r requirements.txt
   # qwengate (需要 Bun: npm install -g bun)
   cd qwengate && bun install && bun add playwright@1.61.0
   PLAYWRIGHT_BROWSERS_PATH=D:\workspace\pw-browsers node node_modules/playwright/cli.js install chromium
   ```
2. 启动: 双击 `services/start_tray.vbs`(零窗口),自动拉起全部并打开管理页
3. 打开 http://localhost:8890 配置账号(见下)
4. 客户端: base_url = `http://127.0.0.1:8899/v1`, api_key 任意

## 账号配置

### DeepSeek 网页版 (http://localhost:8000/admin, 默认 admin/admin)
- 方式 A: 手机号/邮箱 + 密码登录(推荐, token 自动刷新)
- 方式 B: cURL 导入(chat.deepseek.com 登录 → F12 → Network → completion 请求 → Copy as cURL)
- 建议 2-3 个账号轮询(自动)

### Qwen (http://localhost:26405/dashboard/accounts)
- 方式 A: 手机号/邮箱 + 密码 → 自动登录
- 方式 B: 密码留空 → 自动弹出浏览器窗口, 千问 APP 扫码或手机验证码登录
  (Playwright 浏览器安装在 D:\workspace\pw-browsers, 不占 C 盘)
- 建议 3+ 账号轮询(自动)

## 防封禁规范 (重要)

DeepSeek 官方对网页版逆向检测严格, 单账号封禁 1 天。规范:
1. 多账号轮询(核心): 每个源 ≥2-3 个账号
2. 限流已内置: 代理 --rate-limit 2 (每秒 2 请求), 超限排队/拒绝
3. 绝不点客户端"测试连接"(高频请求触发风控)
4. 同一账号并发 ≤2, 一次只开一个客户端
5. 行为像真人: 单会话 20-30 请求后休息, 避免深夜高频
6. 封禁信号: 请求 0.5 秒返回空 content → 立即停手, 换账号, 歇 30 分钟

## 模型路由

代理(8899)按模型名前缀路由(最长前缀优先):
- `deepseek-*` → deepseek-free-api (:8000) — deepseek-default/reasoner/search/expert/vision
- `qwen*` → qwengate (:26405) — qwen3.7-plus/qwen3.8-max 等
- 其他 → 默认网关(第一个 -g 参数)

新增模型源: services/service_tray.py 的 SERVICES 加一项 + 代理加一条 --route。

## 本仓库的本地修改 (相对上游)

### atomcode-open-api (maoruoyu fork 相对 baimocn 上游)
- /v1/responses 端点(Codex 兼容) + reasoning 流式分离(推理不混入正文)
- CodingPlan 直连通道(llm-api.atomgit.com, 官方 v1 签名)
- PassthroughGateway(任意 OpenAI 兼容上游透传) + --route 模型前缀路由
- 审计(SQLite + /stats)、banner 修正、非 UTF-8 请求 400

### qwengate (maoruoyu/qwengate 相对上游的修改)
- 人工辅助登录模式: 密码留空 → 打开可见浏览器, 扫码/手机验证码登录(轮询 10 分钟)
- 账号输入支持手机号(type=text, 不再强制邮箱格式)
- Playwright 浏览器路径指向 D:\workspace\pw-browsers(不占 C 盘)
- playwright 版本对齐 1.61.0(上游依赖错位修复)

### deepseek-free-api
- 无修改(原样存档)

## 已知限制

- 代理限流队列未接线, 超限直接 429(不排队)
- SSL 校验禁用(CERT_NONE)
- qwengate 的 usage 页面无数据时显示为空(正常, 有请求后有数据)
