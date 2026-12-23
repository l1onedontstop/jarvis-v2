"""Tier 0 local quick actions — zero-model, sub-200 ms spoken commands.

Revives the curated rules in ``config/quick_actions.json`` (version 4):
time/date, greeting, thanks, presence check, self intro, volume up/down/mute,
lock screen, screenshot, open installed app, web search.

Rules:
- Only explicitly matched short commands run locally; everything else (and any
  high-risk utterance) returns None and goes to the main brain.
- Handlers are thin wrappers around a ``SystemActions`` adapter so matching and
  execution are unit-testable without touching the real volume/apps/lock screen.
"""

from __future__ import annotations

import datetime
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CONFIG_PATH = os.path.join(_PROJECT_ROOT, "config", "quick_actions.json")
_LOADED = False
_RULES: list[dict] = []


def _load_rules() -> list[dict]:
    global _LOADED, _RULES
    if _LOADED:
        return _RULES
    rules: list[dict] = []
    try:
        import json
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        for item in data.get("rules") or []:
            try:
                rx = re.compile(str(item.get("pattern") or ""), re.IGNORECASE)
            except re.error:
                continue
            if rx.pattern:
                rules.append({
                    "intent": str(item.get("intent") or item.get("action") or ""),
                    "action": str(item.get("action") or ""),
                    "priority": int(item.get("priority") or 0),
                    "regex": rx,
                })
        rules.sort(key=lambda r: -r["priority"])
    except Exception:
        rules = []
    _RULES = rules
    _LOADED = True
    return _RULES


def reload_rules() -> None:
    global _LOADED
    _LOADED = False


def match_quick_action(text: str) -> Optional[dict]:
    """Return {'intent','action','arg','text'} for an explicit quick command, else None."""
    raw = (text or "").strip()
    if not raw or raw.startswith("voice-assistant-wake-up"):
        return None
    try:
        from safety_guard import is_high_risk_text
        if is_high_risk_text(raw):
            return None
    except Exception:
        pass
    for rule in _load_rules():
        m = rule["regex"].search(raw)
        if not m:
            continue
        arg = ""
        try:
            arg = (m.groupdict().get("arg") or "").strip()
        except Exception:
            arg = ""
        return {"intent": rule["intent"], "action": rule["action"], "arg": arg, "text": raw}
    return None


def _weekday_cn(dt: datetime.datetime) -> str:
    return "星期" + "一二三四五六日"[dt.weekday()]


def reply_time_date(now: datetime.datetime, text: str) -> str:
    low = (text or "").lower()
    date_q = any(k in low for k in ("几号", "几月", "日期", "星期", "周几", "日子", "date"))
    time_q = any(k in low for k in ("几点", "时间", "time"))
    if date_q and not time_q:
        return f"今天是{now.month}月{now.day}日，{_weekday_cn(now)}。"
    if time_q and not date_q:
        return f"现在是{now.hour}点{now.minute:02d}分。"
    return f"现在是{now.month}月{now.day}日{_weekday_cn(now)}，{now.hour}点{now.minute:02d}分。"


def reply_greeting(now: datetime.datetime) -> str:
    h = now.hour
    if h < 5:
        return "夜深了，先生。"
    if h < 11:
        return "早上好，先生。"
    if h < 13:
        return "中午好，先生。"
    if h < 18:
        return "下午好，先生。"
    return "晚上好，先生。"


_SEARCH_REJECT_WORDS = ("然后", "并且", "并", "再", "打开", "第一个", "第1个", "微信", "发送", "文件")
_OPEN_APP_REJECT_WORDS = ("并", "然后", "再", "输入", "写", "点击", "发送", "搜索", "查", "把", "第")


class SystemActions:
    """Real side effects for quick actions (overridable in tests)."""

    def __init__(self):
        self._app_index = None

    def now(self) -> datetime.datetime:
        return datetime.datetime.now()

    @staticmethod
    def _press_media_key(vk: int) -> bool:
        try:
            import ctypes
            user32 = ctypes.windll.user32
            KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
            user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
            time.sleep(0.03)
            user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
            return True
        except Exception:
            return False

    def volume_up(self) -> bool:
        return self._press_media_key(0xAF)  # VK_VOLUME_UP

    def volume_down(self) -> bool:
        return self._press_media_key(0xAE)  # VK_VOLUME_DOWN

    def volume_mute(self) -> bool:
        return self._press_media_key(0xAD)  # VK_VOLUME_MUTE

    def lock_screen(self) -> bool:
        try:
            import ctypes

            def _lock():
                try:
                    ctypes.windll.user32.LockWorkStation()
                except Exception:
                    pass

            # 延迟一点，让语音回复先播出去
            threading.Timer(1.2, _lock).start()
            return True
        except Exception:
            return False

    def screenshot(self) -> Optional[str]:
        try:
            from PIL import ImageGrab
            out_dir = os.path.join(_PROJECT_ROOT, "data", "screenshots")
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, time.strftime("screenshot_%Y%m%d_%H%M%S.png"))
            ImageGrab.grab().save(path)
            return path
        except Exception:
            return None

    def _apps(self) -> list[dict]:
        try:
            if self._app_index is None:
                from app_index import AppIndex
                self._app_index = AppIndex()
            return self._app_index.get(limit=500)
        except Exception:
            return []

    def resolve_app(self, name: str) -> Optional[str]:
        target = (name or "").strip().casefold().replace(" ", "")
        if not target:
            return None
        apps = self._apps()
        exact = [a for a in apps if str(a.get("name", "")).casefold().replace(" ", "") == target]
        if len(exact) == 1:
            return exact[0].get("path")
        if len(exact) > 1:
            return None
        fuzzy = []
        for a in apps:
            n = str(a.get("name", "")).casefold().replace(" ", "")
            if n and target in n:
                fuzzy.append(a)
        if not fuzzy:
            # 反过来包含（如“计算器专业版”里说了全名多了后缀）只在唯一时接受
            for a in apps:
                n = str(a.get("name", "")).casefold().replace(" ", "")
                if n and n in target:
                    fuzzy.append(a)
        if len(fuzzy) == 1:
            return fuzzy[0].get("path")
        # 多个候选（如“计算”）视为有歧义，交回主脑询问
        return None

    def open_app(self, name: str) -> Optional[str]:
        path = self.resolve_app(name)
        if not path:
            return None
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
            return path
        except Exception:
            return None

    def search_web(self, query: str) -> bool:
        try:
            url = "https://www.baidu.com/s?wd=" + urllib.parse.quote(query)
            return bool(webbrowser.open(url))
        except Exception:
            return False


def execute_quick_action(match: dict, actions: Optional[Any] = None) -> Optional[str]:
    """Execute a matched quick action; return the spoken reply or None to fall back."""
    if not isinstance(match, dict):
        return None
    act = str(match.get("action") or "")
    arg = str(match.get("arg") or "").strip()
    text = str(match.get("text") or "")
    actions = actions or SystemActions()
    try:
        if act == "time_date":
            return reply_time_date(actions.now(), text)
        if act == "greeting":
            return reply_greeting(actions.now())
        if act == "thanks":
            return "不客气，先生。"
        # 附和 / 反应类短句：零模型本地处理（返回 "" 表示静默，不再进主脑）
        if act == "ack_receipt":
            return "嗯。"
        if act in ("ack_acceptance", "ack_confirmation", "ack_finalize", "decline_offer", "cancel_current"):
            return "好的。"
        if act == "apology":
            return "没关系，先生。"
        if act == "understanding_reaction":
            return "嗯。"
        if act in ("laughter", "positive_reaction", "surprise_reaction"):
            return ""
        if act == "presence_check":
            return "在的，先生。"
        if act == "self_intro":
            return "我是贾维斯，先生的桌面管家。"
        if act == "volume_up":
            return "已调大音量。" if actions.volume_up() is not False else None
        if act == "volume_down":
            return "已调小音量。" if actions.volume_down() is not False else None
        if act == "volume_mute":
            return "已静音。" if actions.volume_mute() is not False else None
        if act == "lock_screen":
            return "好的，先生。" if actions.lock_screen() is not False else None
        if act == "screenshot":
            path = actions.screenshot()
            return "已截屏。" if path else None
        if act == "open_app":
            name = arg.strip()
            if not name or any(w in name for w in _OPEN_APP_REJECT_WORDS):
                return None
            resolved = actions.open_app(name)
            if not resolved:
                return None
            print(f"[快捷] 打开应用: {name} -> {resolved}")
            return "好的，先生。"
        if act == "search_web":
            q = arg.strip()
            if (
                not q
                or q in ("一下", "吧", "一搜", "点", "一些")
                or len(q) > 24
                or any(w in q for w in _SEARCH_REJECT_WORDS)
            ):
                return None
            return "好的，先生。" if actions.search_web(q) else None
    except Exception:
        return None
    return None
