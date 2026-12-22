#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""运行日志落盘：把 stdout/stderr 与 logging 一起写进 <项目根>/logs/。

项目主体用 print 输出、部分模块用 logging。这里用 Tee 接管 stdout/stderr，
并让 root logger 也走（已被 Tee 的）stdout，从而把两类输出汇入同一份运行日志，
顺序与控制台一致。每行行首统一盖 [年-月-日 时:分:秒] 时间戳。

运行日志是**有上限**的（WS-260）：
  - logs/jarvis_run.log：全量时间线（print + logging），10MB 轮转、保留 5 份；
  - logs/jarvis_diag.log：仅 ERROR 级诊断（get_diag_logger），2MB 轮转、保留 3 份。
不再按 PID 每次新建一个只写 ERROR 的空文件——旧实现会让 logs/ 里全是 0 字节文件，
排查时反而拿不到证据。
"""

import atexit
import logging
import logging.handlers
import os
import sys
import threading
from datetime import datetime

# 文件级诊断/错误日志的 logger 名。用 get_diag_logger() 取用。
# 该 logger propagate=False、只挂 diag 文件句柄，写进 logs/ 但**不进控制中心**
# （控制中心读的是进程 stdout，而此 logger 不经过 stdout）。
DIAG_LOGGER_NAME = "jarvis.diag"

RUN_LOG_NAME = "jarvis_run.log"
DIAG_LOG_NAME = "jarvis_diag.log"
RUN_LOG_MAX_BYTES = 10 * 1024 * 1024
RUN_LOG_BACKUPS = 5
DIAG_LOG_MAX_BYTES = 2 * 1024 * 1024
DIAG_LOG_BACKUPS = 3


def get_diag_logger() -> logging.Logger:
    """取文件级诊断/错误 logger（只落盘、不进控制中心）。

    用于排查类、错误类日志：希望留底但不想刷控制中心的内容都走这里。
    setup_logging() 未调用前也可安全取用（无 handler 时按 root 处理，不报错）。
    """
    return logging.getLogger(DIAG_LOGGER_NAME)


class _RotatingLogFile:
    """按大小轮转的纯文本日志文件（Tee 的落盘端）。

    只由本进程写，故无需跨进程锁；内部加锁防止多线程写入交错。
    """

    def __init__(self, path, max_bytes, backups):
        self.path = path
        self.max_bytes = max_bytes
        self.backups = backups
        self._lock = threading.Lock()
        self._fh = None
        self._size = 0
        self._open()

    def _open(self):
        self._fh = open(self.path, "a", encoding="utf-8", errors="replace", buffering=1)
        try:
            self._size = os.path.getsize(self.path)
        except OSError:
            self._size = 0

    def _rotate(self):
        try:
            self._fh.close()
        except Exception:
            pass
        try:
            for i in range(self.backups - 1, 0, -1):
                src = f"{self.path}.{i}"
                dst = f"{self.path}.{i + 1}"
                if os.path.exists(src):
                    os.replace(src, dst)
            os.replace(self.path, f"{self.path}.1")
        except OSError:
            pass
        self._open()

    def write(self, data):
        if not data:
            return
        with self._lock:
            if self._fh is None:
                return
            try:
                self._fh.write(data)
                self._size += len(data.encode("utf-8", "replace"))
            except Exception:
                return
            if self._size >= self.max_bytes:
                self._rotate()

    def flush(self):
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.flush()
                except Exception:
                    pass

    def close(self):
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None


class _Tee:
    """同时写入原始流和运行日志文件，并在每行行首盖上 [年-月-日 时:分:秒] 时间戳。

    所有 print / logging 都经此流，故每行输出统一带时间戳（控制中心与日志文件
    一致）。空行不盖戳。多个 _Tee（stdout/stderr）共享行首状态与写锁，避免
    交错时重复盖戳或串行写坏一行。
    """

    def __init__(self, stream, log_file, state):
        self._stream = stream
        self._log = log_file
        self._state = state  # {"line_start": bool, "lock": threading.Lock}

    def _stamp(self, data):
        if not data:
            return data
        ts = datetime.now().strftime("[%Y-%m-%d %H:%M:%S] ")
        out = []
        for ch in data:
            if self._state["line_start"] and ch not in ("\n", "\r"):
                out.append(ts)
                self._state["line_start"] = False
            out.append(ch)
            if ch == "\n":
                self._state["line_start"] = True
        return "".join(out)

    def write(self, data):
        if not data:
            return 0
        with self._state["lock"]:
            stamped = self._stamp(data)
            try:
                self._stream.write(stamped)
            except Exception:
                pass
            if self._log is not None:
                self._log.write(stamped)
        return len(data)

    def flush(self):
        try:
            self._stream.flush()
        except Exception:
            pass
        if self._log is not None:
            self._log.flush()

    def __getattr__(self, name):
        # 透传 isatty/encoding/fileno 等属性，保持终端行为
        return getattr(self._stream, name)


def _cleanup_legacy_logs(logs_dir, keep=5):
    """清理旧版按 PID 生成的 jarvis_<ts>_<pid>.log（新版改用固定名轮转）。"""
    try:
        names = [
            f for f in os.listdir(logs_dir)
            if f.startswith("jarvis_") and f.endswith(".log")
            and f not in (RUN_LOG_NAME, DIAG_LOG_NAME)
            and not f.startswith("jarvis_run.log.")
            and not f.startswith("jarvis_diag.log.")
        ]
        paths = [os.path.join(logs_dir, n) for n in names]
        paths.sort(key=os.path.getmtime, reverse=True)
        for old in paths[keep:]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def setup_logging(project_dir, keep=15):
    """接管 stdout/stderr 与 logging，把完整时间线写进项目 logs/ 下的轮转日志。

    Args:
        project_dir: 项目根目录
        keep: 兼容旧签名，保留最近 keep 个旧版按 PID 命名的日志（默认 15）

    Returns:
        本次运行的运行日志路径
    """
    logs_dir = os.path.join(project_dir, "logs")
    os.makedirs(logs_dir, exist_ok=True)

    run_log_path = os.path.join(logs_dir, RUN_LOG_NAME)
    diag_log_path = os.path.join(logs_dir, DIAG_LOG_NAME)

    run_log = _RotatingLogFile(run_log_path, RUN_LOG_MAX_BYTES, RUN_LOG_BACKUPS)
    atexit.register(run_log.close)

    _tee_state = {"line_start": True, "lock": threading.Lock()}
    sys.stdout = _Tee(sys.stdout, run_log, _tee_state)
    sys.stderr = _Tee(sys.stderr, run_log, _tee_state)

    # 控制台 logging（INFO+）：经 stdout -> Tee -> 运行日志，一份输出两处可见，
    # 不再额外挂第二个文件 handler（否则每条 logging 记录会在文件里出现两次）。
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    console = logging.StreamHandler(sys.stdout)
    # 时间戳由 _Tee 统一在行首添加，这里不再带 asctime，避免双重时间戳
    console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(console)

    # 诊断/错误日志：独立轮转文件，只落 ERROR，不进控制中心
    diag_handler = logging.handlers.RotatingFileHandler(
        diag_log_path,
        maxBytes=DIAG_LOG_MAX_BYTES,
        backupCount=DIAG_LOG_BACKUPS,
        encoding="utf-8",
    )
    diag_handler.setLevel(logging.ERROR)
    diag_handler.setFormatter(
        logging.Formatter(
            "[%(asctime)s] [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    diag = logging.getLogger(DIAG_LOGGER_NAME)
    diag.setLevel(logging.ERROR)
    diag.handlers.clear()
    diag.addHandler(diag_handler)
    diag.propagate = False
    atexit.register(diag_handler.close)

    # 未捕获异常除了照常打印，也写进 diag 日志，保证崩溃有据可查
    def _log_uncaught(exc_type, exc, tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            logging.getLogger("jarvis.uncaught").error(
                "未捕获异常", exc_info=(exc_type, exc, tb)
            )
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _log_uncaught

    _cleanup_legacy_logs(logs_dir, keep)
    print(f"[日志] 运行日志(10MB x {RUN_LOG_BACKUPS} 轮转): {run_log_path}")
    print(f"[日志] 诊断日志(仅 error): {diag_log_path}")
    return run_log_path
