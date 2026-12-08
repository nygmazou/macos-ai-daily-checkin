"""三个客户端适配器。统一接口：prepare() 保证可连，run() 执行签到并给出证据。

设计约定（和方案文档一致）：
- 只用"接管已登录客户端"这一条路，不碰密码、不存 cookie；
- 点击完必须拿独立证据，拿不到就判 uncertain，绝不假装成功；
- 任何一步失败都只影响自己这个客户端。
"""
import json
import os
import re
import subprocess
import time

import cdp


# ---------------------------------------------------------------- 工具函数

def sh(cmd, timeout=15):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


def quit_app(name):
    sh(f'osascript -e \'tell application "{name}" to quit\'', timeout=10)
    time.sleep(2)


def pkill(pattern):
    sh(f'pkill -f "{pattern}"', timeout=8)
    time.sleep(2)


def running(pattern):
    r = sh(f'pgrep -f "{pattern}" | head -1')
    return bool(r and r.stdout.strip())


def launch(app, binary, mode, port, extra=None):
    args = [f"--remote-debugging-port={port}"] + (extra or [])
    if mode == "binary":
        subprocess.Popen([binary] + args, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        subprocess.Popen(["open", "-na", app, "--args"] + args,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def js_str(s):
    return json.dumps(s, ensure_ascii=False)


def wait_for(sess, expr, timeout=20, interval=0.8):
    """轮询直到表达式为真。重启客户端后界面是异步加载的，一次性查询必然扑空。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if sess.eval(expr):
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


class Result(dict):
    def __init__(self, client, status, channel=None, evidence=None,
                 before=None, after=None, shot=None, error=None, ms=0):
        super().__init__(client=client, status=status, channel=channel,
                         evidence=evidence, before=before, after=after,
                         shot=shot, error=error, ms=ms)


# ---------------------------------------------------------------- 基类

class Adapter:
    name = ""
    process_pattern = ""

    def __init__(self, cfg, root, log):
        self.cfg = cfg
        self.root = root
        self.log = log
        self.port = cfg["port"]

    # --- 连接准备 -------------------------------------------------
    def _alive(self):
        return cdp.port_open(self.port)

    def _restart(self, allow_restart):
        if not allow_restart:
            return False
        quit_app(os.path.basename(self.cfg["app"]).replace(".app", ""))
        if self.process_pattern:
            pkill(self.process_pattern)
        launch(self.cfg["app"], self.cfg.get("binary"), self.cfg.get("launch", "open"), self.port)
        return cdp.wait_port(self.port, self.cfg.get("_wait", 25))

    def prepare(self, allow_restart=None):
        if allow_restart is None:
            allow_restart = self.cfg.get("_allow_restart", True)
        # 客户端级开关优先：某些客户端不允许被工具重启
        if not self.cfg.get("allow_restart", True):
            allow_restart = False
        if self._alive():
            self.log(f"[{self.name}] 端口 {self.port} 已在，直接接管")
            return True, None
        self.log(f"[{self.name}] 端口未开，重启客户端并带调试参数")
        if self._restart(allow_restart):
            self.log(f"[{self.name}] 端口就绪")
            return True, None
        return False, f"无法打开调试端口 {self.port}（客户端可能禁用了调试，或重启被拒）"

    def shot(self, sess, tag):
        d = os.path.join(self.root, "shots", time.strftime("%Y-%m-%d"))
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"{self.name}-{tag}-{int(time.time())}.png")
        try:
            sess.screenshot(p)
            return p
        except Exception as e:
            self.log(f"[{self.name}] 截图失败: {e}")
            return None


# ---------------------------------------------------------------- Trae

class Trae(Adapter):
    name = "trae"
    process_pattern = "Trae CN.app/Contents/MacOS/Electron"

    def _open_workbench(self, tries=3, gap=6):
        """主窗口被关掉时，Trae 只剩两个悬浮按钮页面，没有 vscode-file 工作台页面。
        这种情况下把主窗口叫出来再连一次。"""
        last = None
        for i in range(tries):
            try:
                return cdp.open_page(self.port, self.cfg["page_match"])
            except Exception as e:
                last = e
                self.log(f"[trae] 没有工作台页面（{i + 1}/{tries}），把主窗口叫出来再试")
                subprocess.run(["open", "-a", self.cfg["app"]], capture_output=True)
                time.sleep(gap)
        self.log(f"[trae] 仍然连不上：{last}")
        return None, None

    def run(self, dry=False):
        t0 = time.time()
        c = self.cfg
        ok, err = self.prepare()
        if not ok:
            return Result(self.name, "unsupported", error=err, ms=int((time.time() - t0) * 1000))

        sess, page = self._open_workbench()
        if sess is None:
            return Result(self.name, "failed", channel="cdp",
                          error="Trae 没有工作台页面（主窗口被关掉了，或页面没起来）",
                          ms=int((time.time() - t0) * 1000))
        try:
            before = sess.eval(
                f"(document.querySelector({js_str(c['credits_selector'])})||{{}}).getAttribute"
                f"({js_str(c['credits_attr'])}) || ''"
            )
            self.log(f"[trae] 当前积分标识: {before!r}")

            if not wait_for(sess, f"!!document.querySelector({js_str(c['account_button'])})", 25):
                return Result(self.name, "no_entry", channel="cdp",
                              error="账户按钮 25 秒内未出现（界面改版或未登录）",
                              ms=int((time.time() - t0) * 1000))

            popover_visible = ("(() => { const p = document.querySelector(" + js_str(c["popover"]) + ");"
                               " return !!(p && p.getBoundingClientRect().width > 0); })()")

            # 浮层可能是开着的（上次没关），这时再点一次反而会关掉它
            if not sess.eval(popover_visible):
                sess.eval(f"document.querySelector({js_str(c['account_button'])}).click()")

            opened = False
            for _ in range(24):
                time.sleep(0.25)
                if sess.eval(popover_visible):
                    opened = True
                    break
            if not opened:
                return Result(self.name, "failed", channel="cdp",
                              error="账户浮层未出现", ms=int((time.time() - t0) * 1000))

            btn_js = json.dumps(c["checkin_button"], ensure_ascii=False)
            state = sess.eval(
                "(() => { const b = document.querySelector(" + btn_js + ");"
                " return b ? (b.textContent||'').trim() : null; })()"
            )
            self.log(f"[trae] 签到按钮文案: {state!r}")

            if state is None:
                return Result(self.name, "failed", channel="cdp",
                              error="浮层里找不到签到按钮", ms=int((time.time() - t0) * 1000))

            if any(k in state for k in c["already_text"]):
                return Result(self.name, "skipped", channel="cdp", evidence=state,
                              before=before, ms=int((time.time() - t0) * 1000))

            shot = self.shot(sess, "before")
            if dry:
                return Result(self.name, "dry_run", channel="cdp", evidence=state,
                              before=before, shot=shot, ms=int((time.time() - t0) * 1000))

            sess.eval(f"document.querySelector({btn_js}).click()")
            time.sleep(self.cfg.get("_settle", 3))

            after = sess.eval(
                f"(document.querySelector({js_str(c['credits_selector'])})||{{}}).getAttribute"
                f"({js_str(c['credits_attr'])}) || ''"
            )
            new_state = sess.eval(
                "(() => { const b = document.querySelector(" + btn_js + ");"
                " return b ? (b.textContent||'').trim() : null; })()"
            )
            shot = self.shot(sess, "after")
            self.log(f"[trae] 点击后: 积分 {after!r} 按钮 {new_state!r}")

            def num(s):
                m = re.findall(r"[\d,]+", s or "")
                return int(m[-1].replace(",", "")) if m else None

            b, a = num(before), num(after)
            if b is not None and a is not None and a > b:
                return Result(self.name, "success", channel="cdp",
                              evidence=f"积分 {before} → {after}", before=before, after=after,
                              shot=shot, ms=int((time.time() - t0) * 1000))
            if new_state and any(k in new_state for k in c["already_text"]):
                return Result(self.name, "success", channel="cdp", evidence=new_state,
                              before=before, after=after, shot=shot, ms=int((time.time() - t0) * 1000))
            if new_state is None:
                return Result(self.name, "success", channel="cdp",
                              evidence="按钮点击后消失", before=before, after=after,
                              shot=shot, ms=int((time.time() - t0) * 1000))
            return Result(self.name, "uncertain", channel="cdp",
                          evidence=f"点击已发出，但没拿到证据（按钮仍为 {new_state}，积分 {after}）",
                          before=before, after=after, shot=shot, ms=int((time.time() - t0) * 1000))
        except Exception as e:
            return Result(self.name, "failed", channel="cdp", error=str(e)[:300],
                          ms=int((time.time() - t0) * 1000))
        finally:
            sess.close()


# ---------------------------------------------------------------- WorkBuddy

class WorkBuddy(Adapter):
    name = "workbuddy"
    process_pattern = "WorkBuddy.app/Contents/MacOS/Electron"

    def _slot_text(self, sess):
        return sess.eval(
            "(() => { const h = document.querySelector(" + js_str(self.cfg["slot"]) + ");"
            " if (!h || !h.shadowRoot) return null;"
            " return (h.shadowRoot.textContent || '').replace(/\\s+/g, ' ').trim(); })()"
        )

    def _balance(self, sess, tries=3):
        """点开头像菜单读"积分余额"。这是唯一不会骗人的证据：
        卡片上的"立即领取/领取成功"文案会来回变，余额不会。"""
        for _ in range(tries):
            try:
                sess.eval("document.querySelector('.user-menu-trigger').click()")
                time.sleep(1.6)
                txt = sess.eval("document.body.innerText.replace(/\\s+/g,' ')") or ""
                sess.eval("document.body.click()")
                time.sleep(0.6)
                m = re.search(r"积分余额\s*([\d,]+)", txt)
                if m:
                    return int(m.group(1).replace(",", ""))
            except Exception:
                pass
            time.sleep(1)
        return None

    def run(self, dry=False):
        t0 = time.time()
        c = self.cfg
        ok, err = self.prepare()
        if not ok:
            return Result(self.name, "unsupported", error=err, ms=int((time.time() - t0) * 1000))

        sess, page = cdp.open_page(self.port, c["page_match"])
        try:
            slot_ready = ("(() => { const h = document.querySelector(" + js_str(c["slot"]) + ");"
                          " return !!(h && h.shadowRoot && (h.shadowRoot.textContent || '').trim().length > 5); })()")
            if not wait_for(sess, slot_ready, 25):
                shot = self.shot(sess, "noc")
                return Result(self.name, "no_entry", channel="cdp",
                              evidence="侧栏加油卡为空（活动未投放或组件没加载出来）",
                              shot=shot, ms=int((time.time() - t0) * 1000))
            text = self._slot_text(sess) or ""

            # 卡片是 4 页轮播，签到页默认不渲染，必须先切过去
            if c["credits_text"] not in text:
                clicked = sess.eval(
                    "(() => { const h = document.querySelector(" + js_str(c["slot"]) + ");"
                    " const d = [...h.shadowRoot.querySelectorAll('button.dot')]"
                    f".find(b => b.getAttribute('aria-label') === {js_str(c['dot_label'])});"
                    " if (!d) return 'NO_DOT'; d.click(); return 'OK'; })()"
                )
                if clicked != "OK":
                    # 页签消失本身就是"今日已领"的信号：
                    # 领取成功后该页签会从轮播里移除，而"领取成功"只是一闪而过的 toast，
                    # 隔几分钟就从 DOM 消失了，不能再拿文案当必要条件（否则天天误报失败）。
                    time.sleep(1.0)
                    text2 = self._slot_text(sess) or ""
                    hit = [k for k in c["already_text"] if k in text2]
                    return Result(self.name, "skipped", channel="cdp",
                                  evidence=("轮播里没有加油站页签 → 今日已领取"
                                            + (f"（命中文案 {hit[0]}）" if hit else "（toast 已消失，按页签缺失判定）")),
                                  ms=int((time.time() - t0) * 1000))
                time.sleep(1.5)
                text = self._slot_text(sess) or ""

            self.log(f"[workbuddy] 卡片文案: {text[-60:]!r}")

            btn = sess.eval(
                "(() => { const h = document.querySelector(" + js_str(c["slot"]) + ");"
                " const b = h.shadowRoot.querySelector(" + js_str(c["checkin_button"]) + ");"
                " return b ? (b.textContent||'').trim() : null; })()"
            )
            self.log(f"[workbuddy] 按钮文案: {btn!r}")

            if btn is None:
                return Result(self.name, "failed", channel="cdp",
                              error="加油站页里找不到领取按钮", ms=int((time.time() - t0) * 1000))

            if any(k in (btn or "") + text for k in c["already_text"]):
                return Result(self.name, "skipped", channel="cdp", evidence=btn,
                              ms=int((time.time() - t0) * 1000))

            before_bal = self._balance(sess)
            self.log(f"[workbuddy] 点击前积分余额: {before_bal}")
            shot = self.shot(sess, "before")
            if dry:
                return Result(self.name, "dry_run", channel="cdp", evidence=btn,
                              before=before_bal, shot=shot, ms=int((time.time() - t0) * 1000))

            sess.eval(
                "(() => { const h = document.querySelector(" + js_str(c["slot"]) + ");"
                " h.shadowRoot.querySelector(" + js_str(c["checkin_button"]) + ").click(); })()"
            )
            time.sleep(self.cfg.get("_settle", 3))
            after_text = self._slot_text(sess) or ""
            after_btn = sess.eval(
                "(() => { const h = document.querySelector(" + js_str(c["slot"]) + ");"
                " const b = h.shadowRoot.querySelector(" + js_str(c["checkin_button"]) + ");"
                " return b ? (b.textContent||'').trim() : null; })()"
            )
            shot = self.shot(sess, "after")
            self.log(f"[workbuddy] 点击后: 按钮 {after_btn!r} 文案 {after_text[-60:]!r}")

            # 硬证据优先：积分余额真的涨了才算成功
            after_bal = self._balance(sess)
            self.log(f"[workbuddy] 点击后积分余额: {after_bal}")
            if before_bal is not None and after_bal is not None and after_bal > before_bal:
                return Result(self.name, "success", channel="cdp",
                              evidence=f"积分 {before_bal} → {after_bal}",
                              before=str(before_bal), after=str(after_bal), shot=shot,
                              ms=int((time.time() - t0) * 1000))

            # 余额没变（或读不到）：卡片上的"领取成功/邀好友"文案不具备一次性，
            # 今天实测点三次都弹"领取成功"但余额纹丝不动，所以只能降级为存疑/已领
            marks = list(c["already_text"]) + list(c.get("claimed_text") or [])
            if any(k in (after_btn or "") + after_text for k in marks):
                if before_bal is not None and after_bal is not None:
                    return Result(self.name, "skipped", channel="cdp",
                                  evidence=f"余额未变（{before_bal}），入口已变「{after_btn}」→ 今日已领过",
                                  before=str(before_bal), after=str(after_bal), shot=shot,
                                  ms=int((time.time() - t0) * 1000))
                return Result(self.name, "uncertain", channel="cdp",
                              evidence=f"卡片变了但读不到余额，无法确认：{after_btn}",
                              before=btn, after=after_btn, shot=shot,
                              ms=int((time.time() - t0) * 1000))
            dot_left = sess.eval(
                "(() => { const h = document.querySelector(" + js_str(c["slot"]) + ");"
                " return !![...h.shadowRoot.querySelectorAll('button.dot')]"
                f".find(b => b.getAttribute('aria-label') === {js_str(c['dot_label'])}); }})()"
            )
            if after_btn is None or not dot_left:
                return Result(self.name, "success", channel="cdp",
                              evidence="领取成功后签到页签从轮播中移除", before=btn,
                              shot=shot, ms=int((time.time() - t0) * 1000))
            return Result(self.name, "uncertain", channel="cdp",
                          evidence=f"点击已发出但没证据，按钮仍为 {after_btn}",
                          before=btn, after=after_btn, shot=shot,
                          ms=int((time.time() - t0) * 1000))
        except Exception as e:
            return Result(self.name, "failed", channel="cdp", error=str(e)[:300],
                          ms=int((time.time() - t0) * 1000))
        finally:
            sess.close()


# ---------------------------------------------------------------- 豆包工作

DOUBAO_FIND_JS = """
(() => {
  const el = [...document.querySelectorAll("span,button,div,a")]
    .find(e => e.children.length === 0 && /^(立即签到|签到领)/.test((e.textContent || "").trim()));
  if (!el) return "NO_CARD";
  const r = el.getBoundingClientRect();
  return JSON.stringify({text: (el.textContent || "").trim().slice(0, 12),
                         rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]});
})()
"""

DOUBAO_DONE_JS = """
(() => {
  const kw = /签到成功|已签到|明日再来|明天再来|已领取/;
  return [...document.querySelectorAll("*")]
    .filter(e => e.children.length === 0 && (e.textContent || "").trim().length < 20
                 && kw.test((e.textContent || "").trim())).length;
})()
"""


class Doubao(Adapter):
    name = "doubao"
    process_pattern = "DoubaoWork.app/Contents/MacOS/DoubaoWork"

    def prepare(self, allow_restart=None):
        """豆包：调试参数只在启动时生效，且是单实例应用。

        实测（2026-12-04）：外壳会把 --remote-debugging-port 透传给内置浏览器，
        但必须"外壳完全退出（含残留浏览器子进程）→ 再启动"。
        """
        if self._alive():
            return True, None

        if not self.cfg.get("allow_restart", False):
            return False, ("豆包正在运行但没开调试端口。为避免打断当前会话，工具不会重启它；"
                           "把 config.json 里 doubao.allow_restart 改成 true，或先退出豆包再跑")

        self.log("[doubao] 重启豆包（外壳 + 残留浏览器子进程）以带出调试端口")
        quit_app("DoubaoWork")
        pkill(self.process_pattern)
        pkill("DoubaoWork Browser.app/Contents/MacOS/DoubaoWork Browser")
        time.sleep(1)
        launch(self.cfg["app"], self.cfg.get("binary"), self.cfg.get("launch", "open"), self.port)
        if cdp.wait_port(self.port, self.cfg.get("_wait", 25)):
            return True, None
        return False, "重启后仍无调试端口"

    def _page(self, timeout=25):
        """挑主聊天页（不是 launcher、不是 background）。重启后页面是后来才出现的，要等。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            page = self._pick_page()
            if page is not None:
                return page
            time.sleep(1)
        return None

    def _pick_page(self):
        for t in cdp.list_targets(self.port):
            url = t.get("url") or ""
            if "chat" in url and "launcher" not in url and "background" not in url:
                try:
                    s = cdp.Session(t["webSocketDebuggerUrl"])
                    s.eval("1")
                    return s
                except Exception:
                    continue
        return None

    def run(self, dry=False):
        t0 = time.time()
        ok, err = self.prepare()
        if not ok:
            return Result(self.name, "unsupported", channel="cdp", error=err,
                          ms=int((time.time() - t0) * 1000))

        sess = self._page()
        if sess is None:
            return Result(self.name, "failed", channel="cdp", error="找不到主界面页面",
                          ms=int((time.time() - t0) * 1000))
        try:
            # 界面是异步加载的，卡片可能晚几秒才渲染，必须轮询
            found = "NO_CARD"
            deadline = time.time() + 25
            while time.time() < deadline:
                found = sess.eval(DOUBAO_FIND_JS)
                if found != "NO_CARD":
                    break
                time.sleep(1)
            self.log(f"[doubao] 签到卡片: {found}")

            if found == "NO_CARD":
                # 客户端常驻几天后，侧栏不会自动刷新，今天的卡片可能还没下发；
                # 刷新一次页面通常会带出来。签过的日子刷新也没用，所以不会误签。
                self.log("[doubao] 卡片没出现，刷新页面再找一次")
                try:
                    sess.eval("location.reload()")
                except Exception:
                    pass
                time.sleep(4)
                sess = self._page() or sess
                deadline = time.time() + 25
                while time.time() < deadline:
                    try:
                        found = sess.eval(DOUBAO_FIND_JS)
                    except Exception:
                        found = "NO_CARD"
                    if found != "NO_CARD":
                        break
                    time.sleep(1)
                self.log(f"[doubao] 刷新后卡片: {found}")

            if found == "NO_CARD":
                # 注意：签过之后卡片会消失，但"刚重启还没加载完"也会是空。
                # 两者在界面上分不出来，所以这里只报 no_entry，由上层结合今天是否已成功来定性。
                shot = self.shot(sess, "noc")
                return Result(self.name, "no_entry", channel="cdp",
                              evidence="侧栏未找到签到卡片（可能已签、也可能没加载出来）",
                              shot=shot, ms=int((time.time() - t0) * 1000))

            import json as _json
            info = _json.loads(found)
            x, y, w, h = info["rect"]
            if w == 0 or h == 0:
                return Result(self.name, "failed", channel="cdp", error="签到按钮不可见",
                              ms=int((time.time() - t0) * 1000))

            shot = self.shot(sess, "before")
            if dry:
                return Result(self.name, "dry_run", channel="cdp",
                              evidence=info["text"], shot=shot,
                              ms=int((time.time() - t0) * 1000))

            # 关键：豆包对 element.click() 无反应，必须投递真实鼠标事件
            cx, cy = x + w // 2, y + h // 2
            for et, btn in (("mousePressed", 1), ("mouseReleased", 0)):
                sess.call("Input.dispatchMouseEvent",
                          {"type": et, "x": cx, "y": cy, "button": "left",
                           "clickCount": 1, "buttons": btn})
            time.sleep(self.cfg.get("_settle", 3))

            done = sess.eval(DOUBAO_DONE_JS)
            after = sess.eval(DOUBAO_FIND_JS)
            shot2 = self.shot(sess, "after")
            self.log(f"[doubao] 点击后 完成态节点={done} 卡片={after}")

            if done:
                return Result(self.name, "success", channel="cdp",
                              evidence="出现「签到成功」提示", before=info["text"],
                              shot=shot2, ms=int((time.time() - t0) * 1000))
            if after == "NO_CARD":
                return Result(self.name, "success", channel="cdp",
                              evidence="签到卡片已消失（已领取）", before=info["text"],
                              shot=shot2, ms=int((time.time() - t0) * 1000))
            return Result(self.name, "uncertain", channel="cdp",
                          evidence="点击已发出，但卡片仍在、也没有成功提示",
                          before=info["text"], shot=shot2,
                          ms=int((time.time() - t0) * 1000))
        except Exception as e:
            return Result(self.name, "failed", channel="cdp", error=str(e)[:300],
                          ms=int((time.time() - t0) * 1000))
        finally:
            sess.close()
