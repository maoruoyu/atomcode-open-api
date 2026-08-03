"""
service_tray - LLM 服务托盘管理器 (9router 风格)

管理三个服务:
  1. deepseek-free-api   (DeepSeek 网页版, 端口 8000)
  2. qwengate            (Qwen 网页版,   端口 26405)
  3. atomcode-open-api   (统一代理+路由, 端口 8899)

用法:
  pythonw service_tray.py    # 托盘启动(无窗口)
  托盘菜单: 全部启动 / 全部停止 / 单服务开关 / 退出(停止全部)
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser

import pystray
from PIL import Image, ImageDraw

BASE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

# 固定使用系统 Python 3.12 (PATH 里的 pythonw 可能是其他 venv, 缺依赖)
PYEXE = r"C:\Users\28169\AppData\Local\Programs\Python\Python312\python.exe"
if not os.path.exists(PYEXE):
    PYEXE = sys.executable

SERVICES = [
    {
        "name": "DeepSeek 网页版",
        "short": "deepseek",
        "port": 8000,
        "workdir": r"D:\workspace\atom++\deepseek-free-api",
        "cmd": [PYEXE, "proxy.py"],
        "url": "http://localhost:8000/admin",
    },
    {
        "name": "Qwen Gate",
        "short": "qwen",
        "port": 26405,
        "workdir": r"D:\workspace\atom++\qwengate",
        "cmd": [r"D:\AgentStart\npm-global\node_modules\bun\bin\bun.exe", "start"],
        "url": "http://localhost:26405/dashboard",
    },
    {
        "name": "统一代理 (8899)",
        "short": "proxy",
        "port": 8899,
        "workdir": r"D:\workspace\atom++\atomcode-open-api",
        "cmd": [sys.executable, "-m", "atomcode_open_api",
                "-g", "http://127.0.0.1:8000", "-p", "8899",
                "--route", "qwen=http://localhost:26405",
                "--rate-limit", "2", "--queue-size", "10"],
        "url": "http://localhost:8899/v1/models",
    },
]

# 子进程句柄: short -> Popen
_procs: dict = {}
_lock = threading.Lock()

# 端口状态缓存: 后台线程每 5 秒刷新, 菜单构建/刷新零阻塞
_state_cache: dict = {}
_state_lock = threading.Lock()


def _refresh_state_cache():
    while True:
        try:
            snap = {svc["port"]: _port_open(svc["port"]) for svc in SERVICES}
            with _state_lock:
                _state_cache.clear()
                _state_cache.update(snap)
        except Exception:
            pass
        time.sleep(5)


def _cached_open(port: int) -> bool:
    with _state_lock:
        return _state_cache.get(port, False)


def _port_open(port: int) -> bool:
    """端口探测: 同时尝试 IPv4 与 IPv6 (qwengate 只监听 ::1)"""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.8):
                return True
        except OSError:
            continue
    return False


def _is_running(svc) -> bool:
    """端口监听即视为运行中 (用缓存, 实时性 5 秒)"""
    return _cached_open(svc["port"])


def start_service(svc) -> bool:
    with _lock:
        if _is_running(svc):
            return True
        # 端口被残留进程占用(非本托盘启动): 先按端口清理再启动
        try:
            out = _run_hidden(["netstat", "-ano"]).stdout or ""
            for line in out.splitlines():
                if f":{svc['port']}" in line and "LISTENING" in line:
                    pid = line.split()[-1]
                    _run_hidden(["taskkill", "/F", "/PID", pid])
        except Exception:
            pass
        time.sleep(0.5)
        try:
            logf = open(os.path.join(LOG_DIR, f"{svc['short']}.log"), "a", encoding="utf-8")
            p = subprocess.Popen(
                svc["cmd"], cwd=svc["workdir"],
                stdout=logf, stderr=logf,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            _procs[svc["short"]] = p
            return True
        except Exception:
            return False


def _run_hidden(args) -> subprocess.CompletedProcess:
    """执行命令并容忍 Windows GBK 输出; CREATE_NO_WINDOW 防止弹黑窗"""
    return subprocess.run(args, capture_output=True,
                          encoding="gbk", errors="ignore",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def stop_service(svc) -> bool:
    """停止: 优先 kill 记录的进程树; 兜底按端口找 PID"""
    with _lock:
        p = _procs.pop(svc["short"], None)
        if p is not None and p.poll() is None:
            _run_hidden(["taskkill", "/F", "/T", "/PID", str(p.pid)])
        # 兜底: 端口仍占用时按端口杀
        for _ in range(5):
            if not _is_running(svc):
                return True
            try:
                out = _run_hidden(["netstat", "-ano"]).stdout or ""
                for line in out.splitlines():
                    if f":{svc['port']}" in line and "LISTENING" in line:
                        pid = line.split()[-1]
                        _run_hidden(["taskkill", "/F", "/PID", pid])
            except Exception:
                pass
            time.sleep(0.5)
        return not _is_running(svc)


def status_text() -> str:
    parts = []
    for svc in SERVICES:
        mark = "●" if _is_running(svc) else "○"
        parts.append(f"{mark} {svc['name']} :{svc['port']}")
    return "\n".join(parts)


def _make_icon() -> Image.Image:
    """绘制图标: 深蓝渐变圆角底 + 白色闪电"""
    S = 64
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 渐变背景(竖条)
    top, bottom = (30, 60, 140), (10, 20, 60)
    for y in range(S):
        t = y / S
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        d.line([(0, y), (S, y)], fill=c + (255,))
    # 圆角遮罩
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([2, 2, S - 3, S - 3], radius=14, fill=255)
    img.putalpha(mask)
    # 白色闪电
    bolt = [(34, 8), (20, 36), (29, 36), (24, 56), (44, 28), (34, 28), (44, 8)]
    d2 = ImageDraw.Draw(img)
    d2.polygon(bolt, fill=(255, 255, 255, 255))
    return img


class TrayApp:
    def __init__(self):
        self.icon = None

    def build_menu(self):
        items = []
        items.append(pystray.MenuItem("全部启动", self._start_all))
        items.append(pystray.MenuItem("全部停止", self._stop_all))
        items.append(pystray.Menu.SEPARATOR)
        # 状态文字用 callable: 每次打开菜单实时读取缓存, 不更新菜单结构
        # (pystray 在 Windows 上动态 update_menu 会导致托盘卡死/无响应)
        for svc in SERVICES:
            items.append(pystray.MenuItem(
                lambda item, s=svc: f"{'●' if _cached_open(s['port']) else '○'} {s['name']}  :{s['port']}",
                self._toggle(svc),
            ))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("打开管理页面", pystray.Menu(
            *[pystray.MenuItem(svc["name"], self._open_page(svc))
              for svc in SERVICES],
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("全部管理页面", self._open_all_pages),
        )))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("退出 (停止全部)", self._quit))
        return pystray.Menu(*items)

    def _open_page(self, svc):
        def handler(icon, item):
            webbrowser.open(svc["url"])
        return handler

    def _open_all_pages(self, icon, item):
        for svc in SERVICES:
            webbrowser.open(svc["url"])

    def _toggle(self, svc):
        def handler(icon, item):
            threading.Thread(target=self._toggle_worker, args=(svc,), daemon=True).start()
        return handler

    def _toggle_worker(self, svc):
        if _cached_open(svc["port"]):
            stop_service(svc)
        else:
            start_service(svc)

    def _start_all(self, icon, item):
        threading.Thread(target=self._start_all_worker, daemon=True).start()

    def _start_all_worker(self):
        for svc in SERVICES:
            start_service(svc)
        time.sleep(3.0)
        # 自动打开管理页面(登录/配置入口)
        try:
            webbrowser.open(SERVICES[1]["url"])  # Qwen dashboard
            webbrowser.open(SERVICES[0]["url"])  # DeepSeek admin
        except Exception:
            pass

    def _stop_all(self, icon, item):
        threading.Thread(target=self._stop_all_worker, daemon=True).start()

    def _stop_all_worker(self):
        for svc in reversed(SERVICES):
            stop_service(svc)

    def _quit(self, icon, item):
        # 退出: 后台停止服务, 立即关闭托盘图标(不卡 UI)
        threading.Thread(target=self._quit_worker, daemon=True).start()
        try:
            icon.stop()
        except Exception:
            pass

    def _quit_worker(self):
        for svc in reversed(SERVICES):
            stop_service(svc)

    def run(self):
        self.icon = pystray.Icon(
            "llm-services", _make_icon(), "LLM 服务管理器", self.build_menu())
        self.icon.run()


def main():
    # 单实例互斥锁 (仅主程序执行; import 时不检查, 否则会误杀 import 方)
    try:
        import ctypes
        h = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\LLMServiceManagerTray")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            print("托盘已在运行", file=sys.stderr)
            sys.exit(0)
    except Exception:
        pass
    # 状态缓存后台线程(每 5 秒刷新端口状态, 保证托盘 UI 零阻塞)
    threading.Thread(target=_refresh_state_cache, daemon=True).start()
    # 自启动辅助: 若带 --autostart 参数, 由托盘重启自身管理的服务
    if "--autostart" in sys.argv:
        for svc in SERVICES:
            start_service(svc)
    TrayApp().run()


if __name__ == "__main__":
    main()
