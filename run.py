#!/usr/bin/env python3
"""每日自动签到 · 入口

用法：
  ./run.sh                    # 正常跑（会真的点签到）
  ./run.sh --dry-run          # 只定位不点击，用来验证选择器有没有失效
  ./run.sh --only trae        # 只跑一个客户端
  ./run.sh --no-restart       # 不允许重启客户端（客户端没开调试端口就直接判失败）
  ./run.sh --force            # 忽略"今天已成功"的记录，强制再跑

退出码：0 全部成功/已签；1 有失败或存疑。
"""
import argparse
import json
import os
import sqlite3
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import adapters  # noqa: E402

DB = os.path.join(HERE, "state.sqlite")
LOGDIR = os.path.join(HERE, "logs")

ORDER = ["trae", "workbuddy", "doubao"]


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    os.makedirs(LOGDIR, exist_ok=True)
    with open(os.path.join(LOGDIR, time.strftime("%Y-%m-%d") + ".log"), "a") as f:
        f.write(line + "\n")


def init_db():
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY, date TEXT, client TEXT, status TEXT, channel TEXT,
        evidence TEXT, before_val TEXT, after_val TEXT, shot TEXT, error TEXT,
        duration_ms INTEGER, ts TEXT)""")
    con.commit()
    return con


def already_done(con, client):
    cur = con.execute(
        # 只认 success。skipped 可能是"没找到卡片"的误判，不能当作已完成来挡住重跑
        "SELECT id FROM runs WHERE date=? AND client=? AND status='success'",
        (time.strftime("%Y-%m-%d"), client))
    return cur.fetchone() is not None


def record(con, r):
    con.execute(
        "INSERT INTO runs (date,client,status,channel,evidence,before_val,after_val,shot,error,duration_ms,ts)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (time.strftime("%Y-%m-%d"), r["client"], r["status"], r.get("channel"),
         r.get("evidence"), str(r.get("before") or ""), str(r.get("after") or ""),
         r.get("shot"), r.get("error"), r.get("ms", 0),
         time.strftime("%Y-%m-%d %H:%M:%S")))
    con.commit()


def _on_timeout(signum, frame):
    raise TimeoutError("单端执行超过上限，已强制中断")


def notify(title, body):
    script = f'display notification {json.dumps(body, ensure_ascii=False)} with title {json.dumps(title, ensure_ascii=False)}'
    subprocess.run(["osascript", "-e", script], capture_output=True)


def badge(status):
    return {"success": "✅", "skipped": "☑️", "dry_run": "🔍", "no_entry": "⚠️",
            "uncertain": "❓", "failed": "❌", "unsupported": "⛔"}.get(status, "·")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    with open(os.path.join(HERE, "config.json")) as f:
        cfg = json.load(f)
    run_cfg = cfg.get("run", {})

    targets = [x.strip() for x in a.only.split(",") if x.strip()] or run_cfg.get("order", ORDER)
    allow_restart = run_cfg.get("allow_restart", True) and not a.no_restart

    con = init_db()
    results = []
    log(f"==== 开始，模式={'dry-run' if a.dry_run else '实际签到'}，目标={targets}")

    for name in targets:
        if name not in cfg:
            log(f"[{name}] 配置里没有这个客户端，跳过")
            continue
        ccfg = dict(cfg[name])
        ccfg["_settle"] = run_cfg.get("settle_seconds", 3)
        ccfg["_wait"] = run_cfg.get("restart_wait", 25)
        ccfg["_allow_restart"] = allow_restart

        if not a.dry_run and not a.force and already_done(con, name):
            log(f"[{name}] 今天已成功过，跳过（--force 可强制）")
            results.append(adapters.Result(name, "skipped", evidence="今日已完成（历史记录）"))
            continue

        cls = {"trae": adapters.Trae, "workbuddy": adapters.WorkBuddy,
               "doubao": adapters.Doubao}[name]
        ad = cls(ccfg, HERE, log)
        signal.signal(signal.SIGALRM, _on_timeout)
        signal.alarm(int(run_cfg.get("adapter_timeout", 180)))
        try:
            r = ad.run(dry=a.dry_run)
        except Exception as e:
            r = adapters.Result(name, "failed", channel="cdp",
                                error=f"{type(e).__name__}: {e}")
        finally:
            signal.alarm(0)
        # 允许重启的开关透传
        if r["status"] == "no_entry" and already_done(con, name):
            r["status"] = "skipped"
            r["evidence"] = "今日已完成（历史记录）；当前界面无入口"
        record(con, r)
        results.append(r)
        log(f"[{name}] {badge(r['status'])} {r['status']} "
            f"{(r.get('evidence') or r.get('error') or '')[:120]}")

    ok_states = {"success", "skipped", "dry_run", "no_entry"}
    bad = [r for r in results if r["status"] not in ok_states]

    print("\n" + "=" * 52)
    for r in results:
        print(f"{badge(r['status'])} {r['client']:<10} {r['status']:<10} "
              f"{(r.get('evidence') or r.get('error') or '')[:60]}")
    print("=" * 52)

    if run_cfg.get("notify"):
        rest = [r for r in results if r["status"] == "no_entry"]
        if bad:
            notify("签到未全部完成", "；".join(f"{r['client']}:{r['status']}" for r in bad))
        elif rest:
            notify("签到完成，但有客户端没找到入口",
                   "；".join(f"{r['client']} 未出现签到入口" for r in rest))
        else:
            notify("今日签到完成", " ".join(f"{r['client']}+" for r in results))

    con.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
