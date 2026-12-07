#!/usr/bin/env python3
"""豆包工作探针：在已开调试端口的豆包里，找签到入口并截图。

只定位、不点击。用来判断"参数透传成功之后，界面能不能被接管"。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cdp  # noqa: E402

SCAN = r"""
(() => {
  const kw = /立即签到|签到领|今日签到|免费领额度/;
  const hits = [];
  const visit = (root) => {
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) visit(el.shadowRoot);
      let own = "";
      for (const n of el.childNodes) if (n.nodeType === 3) own += n.textContent;
      own = own.trim();
      if (own && own.length < 40 && kw.test(own)) {
        const r = el.getBoundingClientRect();
        hits.push({tag: el.tagName, cls: String(el.className || "").slice(0, 40),
                   text: own.slice(0, 30),
                   rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]});
      }
    }
  };
  visit(document);
  return JSON.stringify({url: location.href.slice(0, 90),
                         title: document.title.slice(0, 40),
                         bodyLen: document.body ? document.body.innerText.length : 0,
                         hits: hits.slice(0, 10)});
})()
"""


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9455
    print(f"[probe] 调试端口 {port} 探活: {cdp.port_open(port)}")
    if not cdp.port_open(port):
        print("[probe] FAIL 端口没开，参数没有透传到浏览器子进程")
        return 2

    v = cdp._http_get(port, "/json/version")
    print(f"[probe] PASS 端口开了：{v.get('Browser')} / {v.get('User-Agent', '')[:60]}")

    targets = cdp.list_targets(port)
    print(f"[probe] 可接管页面 {len(targets)} 个")
    found = False
    for t in targets:
        try:
            s = cdp.Session(t["webSocketDebuggerUrl"])
        except Exception as e:
            print(f"  - 连不上: {(t.get('url') or '')[:60]} ({e})")
            continue
        try:
            raw = s.eval(SCAN)
            data = json.loads(raw)
            print(f"  - {data['title'] or '(无标题)'} | {data['url']}")
            print(f"    正文 {data['bodyLen']} 字")
            if data["hits"]:
                found = True
                for h in data["hits"]:
                    print(f"    ★ {h['tag']}.{h['cls']} '{h['text']}' rect={h['rect']}")
            sd = os.path.join(HERE, "shots", "probe")
            os.makedirs(sd, exist_ok=True)
            p = os.path.join(sd, f"doubao-{abs(hash(t['id'])) % 10000}.png")
            s.screenshot(p)
            print(f"    截图: {p}")
        except Exception as e:
            print(f"    执行失败: {e}")
        finally:
            s.close()

    if found:
        print("[probe] 结论：界面可接管，签到入口已定位 → 可以把 config.json 的 "
              "doubao.allow_restart 改成 true 交给工具自动跑")
        return 0
    print("[probe] 结论：端口通了但没找到签到入口（可能是登录态/首页未加载），"
          "看截图确认")
    return 1


if __name__ == "__main__":
    sys.exit(main())
