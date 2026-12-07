#!/bin/bash
# 豆包工作签到通道测试 v3
#
# 版本教训：
#  v1 —— osascript 退出被 TCC 拦了、报错被吞、pkill 没验证，进程根本没重启，结论无效。
#  v2 —— 补了进程验证，但没处理"浏览器子进程残留"：子进程不死会占住数据目录锁，
#        新实例起来也开不了端口，又是一次假失败。
#  v3 —— 动手前先列清单，杀完外壳再清残留子进程，清零了才继续。
#
# 注意：执行期间"豆包工作"会关闭（本对话窗口一起消失），十几秒后自动重启。
#       同机的"豆包"消费版不会被动到。
set -u
cd "$(dirname "$0")"

PORT=9455
APP="/Applications/DoubaoWork.app"
SHELL_PROC="DoubaoWork.app/Contents/MacOS/DoubaoWork"
BROWSER_PROC="DoubaoWork Browser.app/Contents/MacOS/DoubaoWork Browser"
CONSUMER_PROC="Doubao.app/Contents/MacOS/Doubao"
LOG="logs/doubao-probe.log"
mkdir -p logs shots/probe

exec > >(tee -a "$LOG") 2>&1
echo "=============================================="
echo "$(date '+%Y-%m-%d %H:%M:%S') 豆包签到通道测试 v3"
echo "=============================================="

pids_of() { pgrep -f "$1" 2>/dev/null | tr '\n' ' ' | sed 's/ *$//'; }

echo "[1/7] 动手前的清单（请确认没有误伤）"
echo "  将要结束 - 豆包工作主进程:"
for p in $(pids_of "$SHELL_PROC"); do
    echo "    PID $p  $(ps -p "$p" -o lstart= | sed 's/^ *//')  $(ps -p "$p" -o args= | cut -c1-100)"
done
echo "  将要结束 - 豆包工作浏览器子进程:"
for p in $(pids_of "$BROWSER_PROC"); do
    echo "    PID $p  $(ps -p "$p" -o lstart= | sed 's/^ *//')"
done
echo "  不会处理 - 豆包消费版:"
for p in $(pids_of "$CONSUMER_PROC"); do
    echo "    PID $p  $(ps -p "$p" -o args= | cut -c1-100)"
done
echo

if curl -s --max-time 1 "http://127.0.0.1:$PORT/json/version" >/dev/null 2>&1; then
    echo "[2/7] 端口已开，跳过重启"
else
    echo "[2/7] 退出豆包工作（优雅 → TERM → KILL，每步验证）"
    osascript -e 'tell application "DoubaoWork" to quit' 2>&1 | sed 's/^/      osascript: /'
    for _ in $(seq 1 12); do [ -z "$(pids_of "$SHELL_PROC")" ] && break; sleep 0.5; done
    if [ -n "$(pids_of "$SHELL_PROC")" ]; then
        echo "      优雅退出无效 → SIGTERM"
        pkill -f "$SHELL_PROC"
        for _ in $(seq 1 10); do [ -z "$(pids_of "$SHELL_PROC")" ] && break; sleep 0.5; done
    fi
    if [ -n "$(pids_of "$SHELL_PROC")" ]; then
        echo "      SIGTERM 无效 → SIGKILL"
        pkill -9 -f "$SHELL_PROC"
        for _ in $(seq 1 10); do [ -z "$(pids_of "$SHELL_PROC")" ] && break; sleep 0.5; done
    fi
    if [ -n "$(pids_of "$SHELL_PROC")" ]; then
        echo "      ❌ 主进程杀不掉（PID $(pids_of "$SHELL_PROC")），中止"
        exit 3
    fi
    echo "      ✅ 主进程已退出"

    echo "[3/7] 清理残留浏览器子进程（不清会占住数据目录，导致假失败）"
    LEFTOVER=$(pids_of "$BROWSER_PROC")
    if [ -n "$LEFTOVER" ]; then
        echo "      残留: $LEFTOVER → 结束"
        pkill -f "$BROWSER_PROC"; sleep 2
        LEFTOVER=$(pids_of "$BROWSER_PROC")
        if [ -n "$LEFTOVER" ]; then
            echo "      仍未退: $LEFTOVER → SIGKILL"
            pkill -9 -f "$BROWSER_PROC"; sleep 1
            LEFTOVER=$(pids_of "$BROWSER_PROC")
        fi
    fi
    if [ -z "$LEFTOVER" ]; then
        echo "      ✅ 子进程已清零"
    else
        echo "      ⚠️ 仍有残留: $LEFTOVER（继续，但可能影响结果）"
    fi

    echo "[4/7] 带参数重新启动"
    open -a "$APP" --args --remote-debugging-port=$PORT
    sleep 4
    NEW_PID=$(pids_of "$SHELL_PROC" | awk '{print $1}')
    echo "      新主进程 PID: ${NEW_PID:-启动失败}"
    if [ -n "$NEW_PID" ]; then
        echo "      参数: $(ps -p "$NEW_PID" -o args= | cut -c1-160)"
        case "$(ps -p "$NEW_PID" -o args=)" in
            *remote-debugging-port*) echo "      ✅ 外壳收到了调试参数";;
            *) echo "      ⚠️ 外壳没收到调试参数";;
        esac
    fi
    BPID=$(pids_of "$BROWSER_PROC" | awk '{print $1}')
    if [ -n "$BPID" ]; then
        echo "      浏览器子进程参数:$(ps -p "$BPID" -o args= | sed 's#.*MacOS/DoubaoWork Browser##' | cut -c1-140)"
        case "$(ps -p "$BPID" -o args=)" in
            *remote-debugging-port*) echo "      ✅ 参数已透传给浏览器内核";;
            *) echo "      ⚠️ 浏览器子进程没有调试参数 → 外壳不透传";;
        esac
    else
        echo "      浏览器子进程: 未启动"
    fi
fi

echo
echo "[5/7] 等待调试端口（30 秒）"
OK=0
for i in $(seq 1 30); do
    if curl -s --max-time 1 "http://127.0.0.1:$PORT/json/version" >/dev/null 2>&1; then
        echo "      第 ${i} 秒端口就绪"; OK=1; break
    fi
    sleep 1
done
[ $OK -eq 0 ] && echo "      30 秒内端口未开"

echo
echo "[6/7] 探测界面"
/usr/bin/python3 doubao_probe.py $PORT
RC=$?

echo
echo "[7/7] 结果"
case $RC in
    0) echo "      ✅ 可自动化（端口通 + 找到签到入口）";;
    1) echo "      ⚠️ 端口通但没定位到入口，看 shots/probe/ 截图";;
    2) echo "      ❌ 端口不通，CDP 对豆包不成立";;
    *) echo "      ❓ 未知（退出码 $RC）";;
esac
echo "      日志：$LOG"
exit $RC
