"""
web_manager - LLM 服务统一管理页 (9router 风格)

一个页面管理所有模型服务: DeepSeek 网页版 / Qwen Gate / 统一代理
支持: 状态总览 / 一键启停 / 单服务切换 / 日志查看 / 打开各管理页

启动: python web_manager.py   (默认端口 8890)
页面: http://localhost:8890
"""

import json
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import service_tray as st  # noqa: E402

PORT = 8890

PAGE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>LLM 服务管理器</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; }
  body { font-family:'Segoe UI',system-ui,sans-serif; background:#14161c; color:#e8eaf0;
         padding:20px 24px; }
  h1 { font-size:20px; margin-bottom:4px; }
  .sub { color:#8a90a0; font-size:13px; margin-bottom:16px; }
  .tabs { display:flex; gap:6px; margin-bottom:14px; border-bottom:1px solid #2a2e3a; }
  .tab { padding:8px 16px; font-size:14px; cursor:pointer; color:#8a90a0;
         border:1px solid transparent; border-bottom:none; border-radius:8px 8px 0 0; }
  .tab:hover { color:#e8eaf0; }
  .tab.active { color:#e8eaf0; background:#1d2028; border-color:#2a2e3a; }
  .panel { display:none; }
  .panel.active { display:block; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:14px; }
  .card { background:#1d2028; border:1px solid #2a2e3a; border-radius:10px; padding:16px; }
  .card .head { display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; }
  .card .name { font-size:15px; font-weight:600; }
  .card .port { font-size:12px; color:#8a90a0; margin-top:2px; }
  .dot { width:10px; height:10px; border-radius:50%; display:inline-block; }
  .dot.on { background:#35d07f; box-shadow:0 0 6px #35d07f88; }
  .dot.off { background:#5a5f6e; }
  .status { font-size:13px; margin-bottom:12px; }
  .status.on { color:#35d07f; } .status.off { color:#8a90a0; }
  .btns { display:flex; gap:8px; flex-wrap:wrap; }
  button { background:#262b36; color:#e8eaf0; border:1px solid #3a4050; border-radius:6px;
           padding:6px 12px; font-size:13px; cursor:pointer; }
  button:hover { background:#323948; }
  button.green { background:#1f5c3d; border-color:#2a7a52; }
  button.green:hover { background:#277a52; }
  button.red { background:#5c2424; border-color:#7a3232; }
  button.red:hover { background:#7a3232; }
  button.blue { background:#1e3a5c; border-color:#2a527a; }
  button.blue:hover { background:#2a527a; }
  .log { background:#101218; border:1px solid #2a2e3a; border-radius:8px; padding:10px;
         font-family:Consolas,monospace; font-size:12px; color:#9aa0b0; height:180px;
         overflow-y:auto; white-space:pre-wrap; margin-top:10px; }
  .actions { margin:0 0 14px; display:flex; gap:10px; }
  .hint { color:#6a7080; font-size:12px; margin-top:16px; line-height:1.8; }
  a { color:#6fa8dc; text-decoration:none; } a:hover { text-decoration:underline; }
  code { background:#262b36; padding:1px 6px; border-radius:4px; font-size:12px; }
  iframe { width:100%; height:calc(100vh - 130px); border:1px solid #2a2e3a; border-radius:10px;
           background:#1d2028; }
  .guide { background:#1d2028; border:1px solid #2a2e3a; border-radius:10px; padding:14px 18px;
           margin-bottom:14px; font-size:13px; line-height:1.9; }
  .guide b { color:#e8eaf0; }
</style>
</head>
<body>
<h1>⚡ LLM 服务管理器</h1>
<div class="sub">DeepSeek 网页版 · Qwen Gate · 统一代理 — 一个页面管理全部模型源</div>

<div class="tabs">
  <div class="tab active" onclick="showTab('overview', this)">总览</div>
  <div class="tab" onclick="showTab('deepseek', this)">DeepSeek 配置</div>
  <div class="tab" onclick="showTab('qwen', this)">Qwen 配置</div>
  <div class="tab" onclick="showTab('proxy', this)">代理与模型</div>
</div>

<div class="panel active" id="tab-overview">
  <div class="actions">
    <button class="green" onclick="act('start','all')">▶ 全部启动</button>
    <button class="red" onclick="act('stop','all')">■ 全部停止</button>
    <button class="blue" onclick="refresh()">↻ 刷新状态</button>
  </div>
  <div class="grid" id="grid"></div>
  <div class="hint">
    💡 客户端只需一个入口: base_url = <code>http://127.0.0.1:8899/v1</code><br>
    📦 模型自动路由: <code>deepseek-*</code> → DeepSeek 网页版 · <code>qwen*</code> → Qwen Gate · 其他 → 默认网关<br>
    🆕 将来接入新 provider: 在 <code>services/service_tray.py</code> 的 SERVICES 加一项, 页面自动出现新卡片
  </div>
</div>

<div class="panel" id="tab-deepseek">
  <div class="guide">
    <b>DeepSeek 网页版配置</b> — 两种方式:<br>
    ① 账号密码登录(推荐, token 自动刷新): 在下方面板用手机号/邮箱 + 密码登录<br>
    ② cURL 导入(不保存密码): 浏览器登录 chat.deepseek.com → F12 → Network → 发送消息找到 completion 请求 → Copy as cURL → 粘贴到下方面板<br>
    ⚠️ 单账号并发 ≤2, 建议 2-3 个账号轮询, 否则封禁 1 天
  </div>
  <iframe id="f-deepseek" src="http://localhost:8000/admin"></iframe>
</div>

<div class="panel" id="tab-qwen">
  <div class="guide">
    <b>Qwen 配置</b> — 添加账号:<br>
    ① 邮箱/手机号 + 密码 → 自动登录<br>
    ② <b>密码留空</b> → 自动弹出浏览器窗口, 用千问 APP 扫码 或 手机验证码登录(推荐)<br>
    ⚠️ 建议 3+ 账号轮询绕过冷却限制
  </div>
  <iframe id="f-qwen" src="http://localhost:26405/dashboard/accounts"></iframe>
</div>

<div class="panel" id="tab-proxy">
  <div class="guide">
    <b>统一代理 (8899)</b><br>
    客户端配置: base_url = <code>http://127.0.0.1:8899/v1</code>, api_key 任意<br>
    Codex: <code>~/.codex/config.toml</code> 的 base_url 指向 <code>http://127.0.0.1:8899/v1</code><br>
    模型路由: deepseek-* → DeepSeek 网页版(8000) · qwen* → Qwen Gate(26405) · 其他 → 默认网关<br>
    审计: <code>GET /stats?hours=24</code> 查看请求统计
  </div>
  <div class="grid" id="proxy-grid"></div>
</div>

<script>
const NAMES = { deepseek:'DeepSeek 网页版', qwen:'Qwen Gate', proxy:'统一代理 (8899)' };
function showTab(name, el) {
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  el.classList.add('active');
  document.getElementById('tab-' + name).classList.add('active');
}
async function api(path, opts) {
  const r = await fetch(path, opts);
  return r.json();
}
function cardHtml(svc) {
  const on = svc.running;
  return `
    <div class="card">
      <div class="head">
        <div><div class="name">${svc.name}</div><div class="port">端口 :${svc.port} · <a href="${svc.url}" target="_blank">独立页 ↗</a></div></div>
        <span class="dot ${on?'on':'off'}"></span>
      </div>
      <div class="status ${on?'on':'off'}">${on ? '● 运行中' : '○ 已停止'}</div>
      <div class="btns">
        <button class="green" onclick="act('start','${svc.short}')">启动</button>
        <button class="red" onclick="act('stop','${svc.short}')">停止</button>
        <button onclick="loadLog('${svc.short}')">日志</button>
      </div>
      <div class="log" id="log-${svc.short}" style="display:none"></div>
    </div>`;
}
async function refresh() {
  const s = await api('/api/status');
  const grid = document.getElementById('grid');
  grid.innerHTML = s.services.map(cardHtml).join('');
  const pg = document.getElementById('proxy-grid');
  pg.innerHTML = s.services.map(cardHtml).join('');
  // 状态变化时自动重载对应 iframe (deepseek/qwen 配置面板)
  s.services.forEach(svc => {
    const prev = (window.__prevState || {})[svc.short];
    if (prev === false && svc.running) {
      if (svc.short === 'deepseek' && document.getElementById('f-deepseek')) {
        document.getElementById('f-deepseek').src = 'http://localhost:8000/admin';
      }
      if (svc.short === 'qwen' && document.getElementById('f-qwen')) {
        document.getElementById('f-qwen').src = 'http://localhost:26405/dashboard/accounts';
      }
    }
    (window.__prevState = window.__prevState || {})[svc.short] = svc.running;
  });
}
async function act(a, which) {
  // 防抖: 操作期间禁用全部按钮
  document.querySelectorAll('button').forEach(b => b.disabled = true);
  try {
    await api('/api/action', { method:'POST', headers:{'Content-Type':'application/json'},
                               body: JSON.stringify({action:a, service:which}) });
  } finally {
    setTimeout(() => document.querySelectorAll('button').forEach(b => b.disabled = false), 2500);
  }
  setTimeout(refresh, 1500);
}
async function loadLog(short) {
  const el = document.getElementById('log-' + short);
  if (el.style.display === 'none') {
    const d = await api('/api/log/' + short);
    el.textContent = d.log || '(无日志)';
    el.style.display = 'block';
  } else { el.style.display = 'none'; }
}
refresh();
setInterval(refresh, 8000);
</script>
</body>
</html>"""


def _check(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            continue
    return False


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/" or path == "/index.html":
            self._html(PAGE)
        elif path == "/api/status":
            self._json({"services": [
                {"short": s["short"], "name": s["name"], "port": s["port"],
                 "running": _check(s["port"]), "url": s["url"]}
                for s in st.SERVICES
            ]})
        elif path.startswith("/api/log/"):
            short = path.rsplit("/", 1)[-1]
            svc = next((s for s in st.SERVICES if s["short"] == short), None)
            if not svc:
                return self._json({"error": "unknown service"}, 404)
            try:
                with open(os.path.join(st.LOG_DIR, f"{short}.log"),
                          encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()[-60:]
                self._json({"log": "".join(lines)})
            except OSError:
                self._json({"log": "(无日志文件)"})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if urlparse(self.path).path != "/api/action":
            return self._json({"error": "not found"}, 404)
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        except Exception:
            return self._json({"error": "bad request"}, 400)
        action = req.get("action")
        which = req.get("service", "all")

        def work():
            targets = st.SERVICES if which == "all" else \
                [s for s in st.SERVICES if s["short"] == which]
            if action == "start":
                for s in targets:
                    st.start_service(s)
            elif action == "stop":
                for s in reversed(targets):
                    st.stop_service(s)

        threading.Thread(target=work, daemon=True).start()
        self._json({"ok": True, "action": action, "service": which})


def main():
    # 调试日志文件 (pythonw 无控制台, 异常写文件)
    logf = os.path.join(st.LOG_DIR, "web_manager.log")
    try:
        sys.stderr = open(logf, "a", encoding="utf-8")
    except Exception:
        pass
    # 单实例互斥锁 (重复启动自动退出)
    try:
        import ctypes
        _m = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\LLMServiceManagerWeb")
        if ctypes.windll.kernel32.GetLastError() == 183:
            print("管理页已在运行", file=sys.stderr)
            sys.exit(0)
    except Exception:
        pass
    threading.Thread(target=st._refresh_state_cache, daemon=True).start()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        print(f"端口 {PORT} 被占用, 已有实例在运行? {e}", file=sys.stderr)
        sys.exit(1)
    print(f"LLM 服务管理页: http://localhost:{PORT}", file=sys.stderr)
    server.serve_forever()


if __name__ == "__main__":
    main()
