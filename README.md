# 每日自动签到工具

给「Trae CN / WorkBuddy / 豆包工作」每日自动领取签到积分与额度。

**设计前提**：不存密码、不存 cookie、不新建浏览器。全部靠"接管已经登录好的客户端"——把调试端口打开，进去点它自己的按钮，从服务端看就是你本人在点。

---

**装到你自己电脑上**：把仓库放到 `~/Tools/daily-checkin`，然后编辑 `com.example.dailycheckin.plist`，把里面的 `YOUR_NAME` 换成你的 macOS 用户名（一共 4 处），再拷到 `~/Library/LaunchAgents/` 并 `launchctl load`。代码本身不含任何绝对路径，改配置就能复用。

**仓库结构**：`run.sh` / `run.py`（调度、去重、落库、通知）、`adapters.py`（三个客户端的选择器与点击逻辑）、`cdp.py`（零依赖的 CDP 客户端）、`config.json`（所有选择器都在这，改版先改它）、`docs/`（技术方案与探针报告）。运行时产生的 `logs/`、`shots/`、`state.sqlite` 已加入 `.gitignore`，不会上传。

## 一、快速使用

```bash
cd ~/Tools/daily-checkin

./run.sh --dry-run            # 先干跑：只定位不点击，验证界面没改版
./run.sh                      # 真正签到
./run.sh --only trae          # 只跑一个
./run.sh --force              # 今天已经成功过也强制再跑
./run.sh --no-restart         # 不许重启客户端（客户端没开端口就直接报失败）
```

零依赖：只用 macOS 自带 `/usr/bin/python3`（3.9），不需要 pip 装任何东西。

输出示例：

```
🔍 trae       dry_run    签到
🔍 workbuddy  dry_run    立即领取
⛔ doubao     unsupported  豆包正在运行但没开调试端口……
```

`--dry-run` 只定位、不点击，是改版后最快的自检方式。

状态含义：`success` 本次签到成功 / `skipped` 今日已完成，无需再签（不是失败）/ `no_entry` 界面上没找到签到入口（可能活动下线、卡片被关，也可能没加载出来，会单发一条提醒）/ `uncertain` 点了但没拿到证据，需人工确认 / `failed` 出错 / `unsupported` 该客户端通道不可用。只有 `uncertain` / `failed` / `unsupported` 会让退出码变成 1。

---

## 二、当前实测状态（2026-12-04）

| 客户端 | 通道 | 状态 | 入口 | 成功证据 |
|---|---|---|---|---|
| Trae CN 3.4.25 | CDP 9333 | ✅ 已跑通 | 账户按钮 → 浮层 → "签到" | 积分 1,400 → 1,500 |
| WorkBuddy 5.11.3 | CDP 9444 | ✅ 已跑通 | 侧栏 Shadow DOM 轮播"Buddy加油站"页 → `#go` | "领取成功" + 该页签从轮播中移除 |
| 豆包工作 2.39.13 | CDP 9455 | ✅ 已跑通 | 侧栏底部"今日签到领 200 额度 [立即签到]" | "签到成功" toast + 卡片消失 |

2026-12-04 14:19 首次全量实跑：**三家全部到账**（Trae +100 积分、WorkBuddy +100 积分、豆包 +200 额度）。

---

## 三、目录与文件

> 工具装在 `~/Tools/daily-checkin`，项目目录里留了一个同名软链，点进去就是同一份。
> **为什么不在桌面**：macOS 对桌面/文稿/下载有 TCC 保护，后台 launchd 任务读不到，会报 `Operation not permitted`（踩过）。

```
daily-checkin/
├── run.sh          入口（用系统 python3 跑）
├── run.py          调度：去重、串行执行、落库、通知
├── adapters.py     三个客户端的具体操作
├── cdp.py          极简 CDP 客户端（纯标准库，自带 WebSocket 实现）
├── config.json     所有定位规则（改版只改这里）
├── state.sqlite    每日结果
├── logs/           运行日志
└── shots/<日期>/   每个客户端点击前/后的截图
```

---

## 四、改版了怎么修（最重要的一节）

原则：**能改配置就不改代码。** 客户端改版后，按这个顺序处理：

1. `./run.sh --dry-run --only <客户端>` 看它停在哪一步。
2. 看 `shots/<日期>/` 里点击前的截图，肉眼确认界面变成什么样。
3. 改 `config.json` 对应字段：
   - 按钮文案变了 → 改 `checkin_text` / `already_text`
   - 类名或结构变了 → 改选择器（`account_button`、`checkin_button`、`slot`、`dot_label`）
   - 端口冲突 → 改 `port`
4. 再 `--dry-run`，通了再真跑。

只有当"入口整个换了位置/换了页面"时，才需要改 `adapters.py` 里那一段步骤。

---

## 五、已知坑（都是用血换的，别重复踩）

1. **Trae 用 `open -na --args` 传不进参数**，会丢掉。必须直接执行二进制：
   `/Applications/Trae CN.app/Contents/MacOS/Electron --remote-debugging-port=9333`
2. **WorkBuddy 的签到卡片在 Shadow DOM 的 4 页轮播里**，默认停在第 2 页（活动通知）。直接搜"立即领取"是搜不到的，必须先点 `button.dot[aria-label="Buddy加油站"]` 让那一页渲染出来。
3. **卡片被 ✕ 关掉后就没了**，`--dry-run` 会报"找不到侧栏卡片容器"，需要在 App 里把它重新打开。
4. **Trae 的账户浮层是开关式的**：它开着的时候再点一次会关掉。代码里已做"先看是否已开"。
5. **豆包是单实例应用**，调试端口只能在它完全退出后重新启动时传入；而且**残留的浏览器子进程会占住数据目录**，只杀外壳不杀子进程，重启后端口照样不开（这条踩过一次，浪费了一轮测试）。
6. **豆包对 `element.click()` 完全没反应**，必须用 CDP 的 `Input.dispatchMouseEvent` 在按钮中心投递真实鼠标事件，才会触发签到。这是豆包和另外两家的最大差别。
7. **WorkBuddy 领取成功后，"Buddy加油站"页签会从轮播里消失**（4 页变 3 页）；而"领取成功"只是一闪而过的 toast，几分钟后就从 DOM 里没了。所以**判断依据必须是"页签缺失"，不能是"找到成功文案"**——否则每天晚些时候复跑都会误报失败（这条踩过一次）。
8. **豆包签到成功后整张卡片消失**，没有"已签到"的常驻文案。所以"没有卡片"= 今日已签，不是失败。

---

9. **重启客户端后不能马上查 DOM。** 重启只是让进程起来，渲染层是之后几秒才把界面画出来的。在实际只有 1 秒就查询的那次运行里，WorkBuddy 判了 failed（卡片容器还没挂上）、豆包判了 skipped（卡片还没出现）——看起来像"改版"，其实是太早。现在每个适配器都先用 `wait_for()` 等自己的锚点出现，最多等 25 秒；卡片本身也改成轮询而不是一次性查询。
10. **`skipped` 绝不能当"今天已完成"来去重。** 早期把 skipped 也写进 `already_done`，结果豆包误报一次 skipped 之后，当天后面所有重跑都被挡住，卡片明明还在也点不了。现在只认 `success` 去重。
11. **整个进程要有超时。** 2026-12-07 早上 9:07 那次跑到 Trae 就没了下文（没有失败、没有继续跑），日志停在"端口就绪"。现在每个客户端外面套了 `signal.alarm`（默认 180 秒），超时就记 failed 并继续跑下一个，不会整轮静默中断。

## 六、判定成功的标准（不是"点到了"就叫成功）

- Trae：积分数字从 1,400 变成 1,500，或按钮文案进入"已签到"。
- WorkBuddy：出现"领取成功"，或"Buddy加油站"页签从轮播消失。
- 任何客户端拿不到证据 → 记为 `uncertain`（存疑），**不会报成功**。

这是刻意的：宁可告诉你"我不确定"，也不要让你以为签到了其实没签。

**判定的通用原则：只认"结构性变化"，不认"临时提示"。**
按钮置灰、页签消失、卡片消失、积分数字变化 —— 这些是稳定的；toast、弹窗、动画提示都是临时的，拿它当必要条件必然误报。

---

## 七、定时

已安装 `~/Library/LaunchAgents/com.example.dailycheckin.plist`：

- 每天 **09:07**（开机/唤醒后若已错过会补跑）
- 每天 **12:30**（午休补一次的兜底）

改时间就编辑那个 plist，然后：

```bash
launchctl unload ~/Library/LaunchAgents/com.example.dailycheckin.plist
launchctl load   ~/Library/LaunchAgents/com.example.dailycheckin.plist
```

卸载（不再自动跑）：`launchctl unload ~/Library/LaunchAgents/com.example.dailycheckin.plist`

---

## 八、安全说明

- 调试端口只监听 `127.0.0.1`，不对外网开放；但它在客户端运行期间一直在，属于本机攻击面，介意的话用完重启一次客户端即可关闭。
- 工具不读取、不存储任何账号密码或 cookie；`state.sqlite` 只记结果和截图路径。
- 频率固定一天一次，没有重试轰炸——重复请求是风控最敏感的指纹。
