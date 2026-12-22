#!/bin/bash
# 贾维斯 v2 —— 唯一启动入口：单实例监督者（supervisor）
#
# 背景（WS-260）：以前本脚本直接 exec src/main.py，进程死掉后没人记录死因，
# Control Center 的 5s 轮询看门狗又会和手动启动抢实例（两套拉起机制并存）。
# 现在统一为：
#   - 全项目只有一个 supervisor（mkdir 原子锁）。第二个调用者不重复拉起，
#     而是等现有 supervisor 退出后接管——不会出现两个 src/main.py；
#   - 子进程 stdout/stderr 落 logs/console_<ts>.log，不再依赖调用方重定向
#     （这是之前"0 字节日志 + 死因不明"的根源）；
#   - 每次拉起/退出都写 logs/supervisor.log：pid、exit code、信号名、运行时长；
#   - 非正常退出自动重启（2s 起，指数退避到 60s；稳定运行 2 分钟后计数归零）；
#   - Control Center、手动、将来的 launchd 都调本脚本，禁止另起一套启动方式。
#
# 用法：
#   ./scripts/start.sh                # 启动；已在运行则等待并接管
#   ./scripts/start.sh --status       # 查看 supervisor / 子进程状态
#   ./scripts/start.sh --stop         # 停止 supervisor 与子进程
#   ./scripts/start.sh --no-restart   # 调试：子进程退出后不再自动重启
#   其余参数（如 --provider）原样透传给 src/main.py。

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_DIR="$( cd "${SCRIPT_DIR}/.." && pwd )"
VENV_PYTHON="${PROJECT_DIR}/venv/bin/python"

LOG_DIR="${PROJECT_DIR}/logs"
RUN_DIR="${PROJECT_DIR}/run"
SUPERVISOR_LOG="${LOG_DIR}/supervisor.log"
LOCK_DIR="${RUN_DIR}/start.lock"
SUPERVISOR_PID_FILE="${RUN_DIR}/supervisor.pid"
CHILD_PID_FILE="${RUN_DIR}/child.pid"

CONSOLE_LOG_MAX_BYTES=$((20 * 1024 * 1024))   # 单个 console 日志上限 20MB
KEEP_CONSOLE_LOGS=10                          # 保留最近 10 份
SUPERVISOR_LOG_MAX_BYTES=$((2 * 1024 * 1024)) # supervisor.log 上限 2MB
STABLE_UPTIME_SECONDS=120                     # 稳定跑满 2 分钟则重置退避
HARD_MAX_RESTARTS_PER_HOUR=${JARVIS_MAX_RESTARTS_PER_HOUR:-40}

mkdir -p "$LOG_DIR" "$RUN_DIR"

ts() { date "+%Y-%m-%d %H:%M:%S"; }

rotate_supervisor_log() {
    [ -f "$SUPERVISOR_LOG" ] || return 0
    local size
    size=$(stat -f%z "$SUPERVISOR_LOG" 2>/dev/null || echo 0)
    if [ "$size" -gt "$SUPERVISOR_LOG_MAX_BYTES" ]; then
        mv -f "$SUPERVISOR_LOG" "${SUPERVISOR_LOG}.1" 2>/dev/null
    fi
}

log() {
    rotate_supervisor_log
    printf '[%s] [supervisor] %s\n' "$(ts)" "$*" >> "$SUPERVISOR_LOG"
}

prune_console_logs() {
    local old
    ls -1t "$LOG_DIR"/console_*.log 2>/dev/null | tail -n +$((KEEP_CONSOLE_LOGS + 1)) | while read -r old; do
        rm -f "$old"
    done
}

signal_name() {
    case "$1" in
        129) echo "SIGHUP" ;;
        130) echo "SIGINT" ;;
        131) echo "SIGQUIT" ;;
        134) echo "SIGABRT" ;;
        137) echo "SIGKILL(强杀，无死因输出)" ;;
        139) echo "SIGSEGV" ;;
        141) echo "SIGPIPE(写管道已关闭)" ;;
        143) echo "SIGTERM" ;;
        *)   echo "信号 $(( $1 - 128 ))" ;;
    esac
}

# ── 进程识别（只认本项目的 src/main.py）────────────────────────────
_jarvis_pids() {
    local pid cwd
    for pid in $(pgrep -f "src/main.py" 2>/dev/null); do
        [ "$pid" = "$$" ] && continue
        cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1)
        [ "$cwd" = "${PROJECT_DIR}" ] && echo "$pid"
    done
}

_port_pids() {
    local port
    for port in 17888 17889 18790; do
        lsof -ti:$port 2>/dev/null
    done
}

# ── 单实例锁 ────────────────────────────────────────────────────
_lock_owner_pid() {
    cat "${LOCK_DIR}/pid" 2>/dev/null | tr -d '[:space:]'
}

acquire_lock() {
    local other tries=0
    while ! mkdir "$LOCK_DIR" 2>/dev/null; do
        if [ ! -f "${LOCK_DIR}/pid" ]; then
            # 刚拿到锁的进程可能还没来得及写 pid，等它一下再判陈旧
            sleep 0.3
        fi
        other=$(_lock_owner_pid)
        if [ -n "$other" ] && [ "$other" != "$$" ] && kill -0 "$other" 2>/dev/null; then
            LOCK_HOLDER="$other"
            return 1
        fi
        tries=$((tries + 1))
        if [ "$tries" -gt 5 ]; then
            LOCK_HOLDER=""
            return 1
        fi
        log "清理陈旧锁（pid=${other:-unknown} 已不存在）"
        rm -rf "$LOCK_DIR"
    done
    echo "$$" > "${LOCK_DIR}/pid"
    echo "$$" > "$SUPERVISOR_PID_FILE"
    return 0
}

release_lock() {
    rm -rf "$LOCK_DIR"
    [ "$(cat "$SUPERVISOR_PID_FILE" 2>/dev/null)" = "$$" ] && rm -f "$SUPERVISOR_PID_FILE"
}

healthy_child_pid() {
    local child_pid port_pid
    child_pid=$(cat "$CHILD_PID_FILE" 2>/dev/null | tr -d '[:space:]')
    case "$child_pid" in
        ''|*[!0-9]*) return 1 ;;
    esac
    kill -0 "$child_pid" 2>/dev/null || return 1

    local jarvis_pid
    for jarvis_pid in $(_jarvis_pids); do
        [ "$jarvis_pid" = "$child_pid" ] || continue
        for port_pid in $(lsof -ti:18790 2>/dev/null); do
            [ "$port_pid" = "$child_pid" ] && echo "$child_pid" && return 0
        done
    done
    return 1
}

# ── 一次性清理 / 预检 ────────────────────────────────────────────
cleanup_ports_and_processes() {
    local pids healthy_pid
    healthy_pid=$(healthy_child_pid || true)
    if [ -n "$healthy_pid" ]; then
        echo "检测到健康 child (pid=$healthy_pid)，跳过端口/进程清理"
        return 0
    fi
    echo "清理占用端口的进程..."
    for port in 17888 17889 18790; do
        pids=$(lsof -ti:$port 2>/dev/null)
        if [ -n "$pids" ]; then
            echo " 杀掉占用端口 $port 的进程: $pids"
            kill -9 $pids 2>/dev/null
        fi
    done
    sleep 1

    # 主进程 cmdline 是相对路径 `src/main.py`，按 cwd 确认归属，避免误杀别的项目
    pids=$(_jarvis_pids)
    if [ -n "$pids" ]; then
        echo "  停止旧的语音助手进程: $pids"
        kill $pids 2>/dev/null
        local i
        for i in 1 2 3 4 5; do
            pids=$(_jarvis_pids)
            [ -z "$pids" ] && break
            sleep 1
        done
        if [ -n "$pids" ]; then
            echo "  旧进程未及时退出，强制结束: $pids"
            kill -9 $pids 2>/dev/null
        fi
    fi

    # 旧助手被 SIGKILL 时无法执行 AEC.close()，清理可能残留的采集 helper
    local helper_pids
    helper_pids=$(pgrep -f "${PROJECT_DIR}/native/macos_system_audio_capture" 2>/dev/null)
    if [ -n "$helper_pids" ]; then
        echo "  清理遗留的系统音频采集进程: $helper_pids"
        kill $helper_pids 2>/dev/null
        sleep 1
    fi
}

merge_keywords() {
    local keywords_dir="${PROJECT_DIR}/keywords"
    local global_file="${keywords_dir}/global.txt"
    echo "合并唤醒词文件到 global.txt..."
    [ -f "$global_file" ] && rm "$global_file"
    touch "$global_file"
    local txt
    for txt in "${keywords_dir}"/*.txt; do
        [ "$(basename "$txt")" = "global.txt" ] && continue
        if [ -f "$txt" ]; then
            echo "  合并: $(basename "$txt")"
            cat "$txt" >> "$global_file"
            echo "" >> "$global_file"
        fi
    done
    sed -i '' -e :a -e '/^\n*$/{$d;N;ba' -e '}' "$global_file" 2>/dev/null || true
    echo "✓ 已合并所有唤醒词到 global.txt (共 $(wc -l < "$global_file" 2>/dev/null || echo 0) 行)"
}

launch_overlay() {
    local app=""
    local debug_app="${PROJECT_DIR}/assistant_overlay/build/macos/Build/Products/Debug/assistant_overlay.app"
    local release_app="${PROJECT_DIR}/assistant_overlay/build/macos/Build/Products/Release/assistant_overlay.app"
    local system_app="/Applications/assistant_overlay.app"
    if pgrep -f "jarvis_overlay.*Debug" > /dev/null 2>&1; then
        echo "Debug 版 JARVIS Overlay 已在运行，使用已启动的实例"
        return 0
    elif [ -d "$debug_app" ]; then
        app="$debug_app"
        echo "使用 Debug 版 JARVIS Overlay: $app"
    elif [ -d "$release_app" ]; then
        app="$release_app"
        echo "使用 Release 版 JARVIS Overlay: $app"
    elif [ -d "$system_app" ]; then
        app="$system_app"
        echo "使用系统安装版 JARVIS Overlay: $app"
    else
        echo "错误: 找不到 assistant_overlay.app"
        echo "构建命令: cd ${PROJECT_DIR} && flutter build macos [--debug]"
        return 1
    fi
    open "$app"
    sleep 3
}

provision_engine() {
    local assistants_cfg="${PROJECT_DIR}/config/assistants.json"
    local engine
    engine=$("$VENV_PYTHON" -c "import json;print((json.load(open('${assistants_cfg}')).get('engine') or 'claude-code').strip().lower())" 2>/dev/null || echo claude-code)
    HERMES_PIDS_FILE="${PROJECT_DIR}/.hermes_gateways.pids"
    if [ "$engine" = "hermes" ]; then
        echo "[引擎] hermes：校验各角色网关…"
        if "$VENV_PYTHON" "${SCRIPT_DIR}/hermes_provision.py"; then
            echo "[引擎] hermes：角色网关就绪"
        else
            echo "[引擎] hermes：角色网关自愈失败，请检查 hermes 安装与模型凭证"
            return 1
        fi
    else
        echo "[引擎] ${engine}：跳过 Hermes 自愈"
    fi
    return 0
}

cleanup_all() {
    echo "正在关闭..."
    local pids
    for port in 17888 17889 18790; do
        pids=$(lsof -ti:$port 2>/dev/null)
        [ -n "$pids" ] && kill -9 $pids 2>/dev/null
    done
    if [ "${ENGINE:-}" = "hermes" ] && [ -f "${HERMES_PIDS_FILE:-}" ]; then
        while read -r VPID; do
            [ -n "$VPID" ] && kill "$VPID" 2>/dev/null && echo "  已关闭 Hermes 网关 (pid=$VPID)"
        done < "$HERMES_PIDS_FILE"
        rm -f "$HERMES_PIDS_FILE"
    fi
    osascript -e 'quit app "jarvis_overlay"' 2>/dev/null
}

# ── 参数解析（只吃本脚本自己的开关，其余透传给 main.py）─────────
ACTION="start"
NO_RESTART=0
PASSTHRU=()
for arg in "$@"; do
    case "$arg" in
        --status) ACTION="status" ;;
        --stop) ACTION="stop" ;;
        --no-restart) NO_RESTART=1 ;;
        *) PASSTHRU[${#PASSTHRU[@]}]="$arg" ;;
    esac
done

if [ "$ACTION" = "status" ]; then
    spid=$(cat "$SUPERVISOR_PID_FILE" 2>/dev/null)
    cpid=$(cat "$CHILD_PID_FILE" 2>/dev/null)
    echo "supervisor pid: ${spid:-未运行}"
    if [ -n "$spid" ] && kill -0 "$spid" 2>/dev/null; then
        echo "supervisor 存活: 是"
    else
        echo "supervisor 存活: 否"
    fi
    echo "child pid: ${cpid:-无}"
    if [ -n "$cpid" ] && kill -0 "$cpid" 2>/dev/null; then
        echo "child 存活: 是"
    else
        echo "child 存活: 否"
    fi
    echo "18790 监听: $(lsof -nP -iTCP:18790 -sTCP:LISTEN 2>/dev/null | awk 'NR>1{print $2}' | tr '\n' ' ')"
    exit 0
fi

if [ "$ACTION" = "stop" ]; then
    spid=$(cat "$SUPERVISOR_PID_FILE" 2>/dev/null)
    if [ -z "$spid" ] || ! kill -0 "$spid" 2>/dev/null; then
        echo "supervisor 未运行；清理残留实例"
        cleanup_ports_and_processes
        rm -rf "$LOCK_DIR" "$SUPERVISOR_PID_FILE" "$CHILD_PID_FILE"
        exit 0
    fi
    echo "停止 supervisor (pid=$spid)…"
    kill -TERM "$spid" 2>/dev/null
    for i in $(seq 1 40); do
        kill -0 "$spid" 2>/dev/null || break
        sleep 0.5
    done
    if kill -0 "$spid" 2>/dev/null; then
        echo "supervisor 未响应 TERM，强制结束"
        kill -9 "$spid" 2>/dev/null
        cleanup_ports_and_processes
        rm -rf "$LOCK_DIR" "$SUPERVISOR_PID_FILE" "$CHILD_PID_FILE"
    fi
    echo "已停止"
    exit 0
fi

# ── 启动前检查 ──────────────────────────────────────────────────
if [ ! -f "$VENV_PYTHON" ]; then
    echo "错误: 虚拟环境不存在，请先创建: python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt"
    exit 1
fi

if [[ $(uname -m) == "arm64" ]]; then
    PROVIDER="coreml"
else
    # sherpa-onnx 不支持 mps（日志会刷 "Unsupported string: mps. Fallback to cpu"）。
    # Intel Mac 上 CoreML 可用则走 CoreML，不可用由 sherpa-onnx 自行回落 CPU。
    PROVIDER="coreml"
fi
echo "[启动] 检测到芯片架构: $(uname -m)，使用 provider: $PROVIDER"

# 无论谁调用，都先把本脚本自身的输出落到文件：
# 这样 Control Center 退出 / 调用方管道关闭都不会让 supervisor 被 SIGPIPE 带走。
CONSOLE_LOG="${LOG_DIR}/console_$(date +%Y%m%d_%H%M%S).log"
exec >>"$CONSOLE_LOG" 2>&1
ln -sfn "$CONSOLE_LOG" "${LOG_DIR}/console_latest.log" 2>/dev/null
prune_console_logs
log "supervisor 启动 (pid=$$, ppid=$PPID, provider=$PROVIDER, 参数=${PASSTHRU[*]:-无})"
log "console 日志: $CONSOLE_LOG"

# ── 抢锁：已有 supervisor 就等它退出后接管，绝不并存 ────────────
LOCK_HOLDER=""
while ! acquire_lock; do
    if [ -n "$LOCK_HOLDER" ] && kill -0 "$LOCK_HOLDER" 2>/dev/null; then
        echo "已有 supervisor 在运行 (pid=$LOCK_HOLDER)，等待其退出后接管…"
        log "检测到已在运行的 supervisor pid=$LOCK_HOLDER，等待其退出后接管"
        while kill -0 "$LOCK_HOLDER" 2>/dev/null; do
            sleep 5
        done
        log "原 supervisor pid=$LOCK_HOLDER 已退出，接管"
    else
        echo "无法获取启动锁，退出"
        log "无法获取启动锁，退出"
        exit 1
    fi
done

STOP_REQUESTED=0
CHILD_PID=$(healthy_child_pid || true)
if [ -n "$CHILD_PID" ]; then
    log "接管健康子进程 pid=$CHILD_PID，跳过启动前清理"
else
    cleanup_ports_and_processes
fi
on_stop() {
    STOP_REQUESTED=1
    log "收到退出信号，停止 supervisor"
    if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
        kill -TERM "$CHILD_PID" 2>/dev/null
        local i
        for i in $(seq 1 20); do
            kill -0 "$CHILD_PID" 2>/dev/null || break
            sleep 0.5
        done
        if kill -0 "$CHILD_PID" 2>/dev/null; then
            log "子进程 pid=$CHILD_PID 未响应 TERM，强制结束"
            kill -9 "$CHILD_PID" 2>/dev/null
        fi
    fi
    cleanup_all
    rm -f "$CHILD_PID_FILE"
    release_lock
    log "supervisor 已退出 (pid=$$)"
    exit 0
}
trap on_stop TERM INT
# 父进程（Control Center 等）退出时不要连带杀死 supervisor
trap '' HUP

# ── 一次性预检 ──────────────────────────────────────────────────
merge_keywords
echo ""
launch_overlay || { log "找不到 overlay，启动中止"; exit 1; }
if ! provision_engine; then
    log "引擎预检失败，启动中止"
    exit 1
fi
ENGINE=$("$VENV_PYTHON" -c "import json;print((json.load(open('${PROJECT_DIR}/config/assistants.json')).get('engine') or 'claude-code').strip().lower())" 2>/dev/null || echo claude-code)

cd "$PROJECT_DIR" || exit 1

# ── 监督循环 ────────────────────────────────────────────────────
RESTARTS=0
BACKOFF=2
HOUR_START=$(date +%s)
HOUR_RESTARTS=0

while :; do
    prune_console_logs
    if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
        CHILD_START=$(date +%s)
        CHILD_LOG=""
        log "继续监督已接管的子进程 pid=$CHILD_PID"
    else
        # 子进程日志名带 pid，避免和 supervisor 自己的 console 文件同秒重名
        CHILD_LOG="${LOG_DIR}/console_$(date +%Y%m%d_%H%M%S)_$$.log"
        ln -sfn "$CHILD_LOG" "${LOG_DIR}/console_latest.log" 2>/dev/null

        CHILD_START=$(date +%s)
        log "拉起子进程: ${VENV_PYTHON} -u src/main.py --provider ${PROVIDER} ${PASSTHRU[*]:-}"
        # JARVIS_SUPERVISED：告知子进程"有人监督"，其内部重启指令只退出、不再自拉一份
        JARVIS_SUPERVISED=1 "$VENV_PYTHON" -u src/main.py --provider "$PROVIDER" ${PASSTHRU[@]+"${PASSTHRU[@]}"} >>"$CHILD_LOG" 2>&1 &
        CHILD_PID=$!
        echo "$CHILD_PID" > "$CHILD_PID_FILE"
        log "子进程 pid=${CHILD_PID} 已启动，console=${CHILD_LOG}"
    fi

    while kill -0 "$CHILD_PID" 2>/dev/null; do
        sleep 5
        if [ -f "$CHILD_LOG" ]; then
            size=$(stat -f%z "$CHILD_LOG" 2>/dev/null || echo 0)
            if [ "$size" -gt "$CONSOLE_LOG_MAX_BYTES" ]; then
                : > "$CHILD_LOG"
                log "console 日志超过 ${CONSOLE_LOG_MAX_BYTES} 字节，已截断: ${CHILD_LOG}"
            fi
        fi
    done

    wait "$CHILD_PID"
    STATUS=$?
    UPTIME=$(( $(date +%s) - CHILD_START ))
    if [ "$STATUS" -ge 128 ]; then
        REASON="$(signal_name "$STATUS")"
    elif [ "$STATUS" -eq 0 ]; then
        REASON="正常退出(code=0)"
    else
        REASON="异常退出(code=${STATUS})"
    fi
    log "子进程 pid=${CHILD_PID} 退出：${REASON}，运行 ${UPTIME}s"
    [ -f "$CHILD_PID_FILE" ] && rm -f "$CHILD_PID_FILE"

    if [ "$STOP_REQUESTED" -eq 1 ] || [ "$NO_RESTART" -eq 1 ]; then
        break
    fi

    # 限制单位时间内的重启次数，避免"秒退循环"刷满磁盘/CPU
    if [ $(( $(date +%s) - HOUR_START )) -gt 3600 ]; then
        HOUR_START=$(date +%s)
        HOUR_RESTARTS=0
    fi
    HOUR_RESTARTS=$((HOUR_RESTARTS + 1))
    if [ "$HOUR_RESTARTS" -gt "$HARD_MAX_RESTARTS_PER_HOUR" ]; then
        log "一小时内重启超过 ${HARD_MAX_RESTARTS_PER_HOUR} 次，停止自动重启（保留 supervisor，等待人工处理）"
        break
    fi

    if [ "$UPTIME" -ge "$STABLE_UPTIME_SECONDS" ]; then
        RESTARTS=0
        BACKOFF=2
    fi
    RESTARTS=$((RESTARTS + 1))
    log "准备第 ${RESTARTS} 次自动重启，等待 ${BACKOFF}s（上次运行 ${UPTIME}s）"
    sleep "$BACKOFF" &
    wait $!
    [ "$STOP_REQUESTED" -eq 1 ] && break
    BACKOFF=$((BACKOFF * 2))
    [ "$BACKOFF" -gt 60 ] && BACKOFF=60
done

cleanup_all
release_lock
log "supervisor 结束 (pid=$$, 累计重启 ${RESTARTS} 次)"
exit 0
