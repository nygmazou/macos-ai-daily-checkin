"""极简 CDP 客户端：仅依赖 Python 标准库，直接连 Chromium 系客户端的调试端口。

为什么不用 Playwright：
1. 少一个依赖，launchd 里跑不用管虚拟环境；
2. 我们只需要三件事——列页面、执行一段 JS、截图，Playwright 太重。
"""
import base64
import json
import os
import socket
import struct
import time
import urllib.request


class CDPError(Exception):
    pass


def _http_get(port, path, timeout=2):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def port_open(port, timeout=0.6):
    try:
        _http_get(port, "/json/version", timeout)
        return True
    except Exception:
        return False


def wait_port(port, timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_open(port):
            return True
        time.sleep(0.5)
    return False


def list_targets(port):
    return [t for t in _http_get(port, "/json/list") if t.get("type") == "page"]


class Session:
    """一条 WebSocket 会话，对应一个页面 target。"""

    def __init__(self, ws_url, timeout=15):
        if not ws_url.startswith("ws://"):
            raise CDPError("只支持 ws:// " + ws_url)
        rest = ws_url[5:]
        host_port, path = rest.split("/", 1)
        host, port = host_port.rsplit(":", 1)
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET /{path} HTTP/1.1\r\nHost: {host_port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("握手失败")
            buf += chunk
        if b" 101 " not in buf.split(b"\r\n")[0]:
            raise CDPError("握手被拒绝: " + buf.split(b"\r\n")[0].decode("latin-1"))
        self._id = 0

    def _send(self, payload):
        data = json.dumps(payload).encode()
        n = len(data)
        header = b"\x81"
        mask = os.urandom(4)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise CDPError("连接已断开")
            buf += chunk
        return buf

    def _recv_text(self):
        payload = b""
        while True:
            b1, b2 = self._recv_exact(2)
            fin, length = b1 & 0x80, b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            if b2 & 0x80:
                mask = self._recv_exact(4)
                payload += bytes(x ^ mask[i % 4] for i, x in enumerate(self._recv_exact(length)))
            else:
                payload += self._recv_exact(length)
            if fin:
                return payload.decode("utf-8", "replace")

    def call(self, method, params=None):
        self._id += 1
        self._send({"id": self._id, "method": method, "params": params or {}})
        while True:
            msg = json.loads(self._recv_text())
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise CDPError(str(msg["error"]))
                return msg.get("result", {})

    def eval(self, expr):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True,
        })
        if "exceptionDetails" in r:
            raise CDPError(json.dumps(r["exceptionDetails"])[:300])
        return r.get("result", {}).get("value")

    def screenshot(self, path):
        r = self.call("Page.captureScreenshot", {"format": "png"})
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))
        return path

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def open_page(port, match=None):
    """挑一个页面 target 建立会话；match 为 URL 子串。"""
    pages = list_targets(port)
    if match:
        pages = [p for p in pages if match in (p.get("url") or "")]
    for p in pages:
        try:
            s = Session(p["webSocketDebuggerUrl"])
            s.eval("1")           # 探活，有些 target 会超时
            return s, p
        except Exception:
            continue
    raise CDPError(f"端口 {port} 上没有可用的页面 target（匹配 {match!r}）")
