"""Local risk classification, voice confirmation gate and screen-change checks.

Lingyu lets the model *declare* an action effect, but the local machine makes
the final call: model output can only add risk, never remove it. This module
re-implements that idea from scratch for jarvis-v2's voice command stream.

All functions are pure/local and safe to unit test without audio or screen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

import numpy as np

# Order matters: the most expensive reading wins.
EFFECT_ORDER = ("pay", "delete", "run", "send", "record", "move", "agree")

_LATIN = {
    "pay": [
        r"pay(?:ment)?", r"buy", r"purchase", r"check ?out", r"subscribe", r"donate",
        r"transfer", r"withdraw", r"bid", r"book(?: (?:now|it|this|room|flight|ticket|table))?",
        r"reserve", r"order(?: now)?", r"(?:place|complete|submit|confirm) (?:your |my |the )?(?:order|booking|payment|purchase)",
    ],
    "delete": [
        r"delete", r"remove", r"erase", r"trash", r"discard", r"uninstall", r"wipe",
        r"destroy", r"don[’']?t save", r"clear (?:all|history|data)",
        r"empty (?:trash|bin|recycle bin)", r"(?:close|deactivate) account",
        r"reset (?:all|everything|settings|device|this pc)", r"format (?:disk|drive|card)",
    ],
    "run": [
        r"run (?:the )?(?:command|script|terminal|powershell|cmd)", r"execute (?:the )?(?:command|script)",
        r"open (?:the )?(?:terminal|powershell|cmd|command prompt)", r"run\b",
    ],
    "send": [
        r"send", r"post", r"publish", r"share", r"submit", r"tweet", r"invite",
        r"reply", r"e-?mail\b",
    ],
    "record": [r"record (?:screen|video|audio)", r"start recording"],
    "move": [r"move (?:file|folder|the file)", r"rename", r"move to", r"move\b"],
    "agree": [r"accept (?:the )?(?:terms|agreement|license|cookies?)", r"install", r"agree", r"grant (?:access|permission)"],
}

_CJK = {
    "pay": [
        "支付", "付款", "付钱", "买单", "下单", "购买", "结账", "结算", "转账", "汇款", "提现",
        "充值", "发红包", "打赏", "买一", "订购", "预订", "续费", "扣款", "消费", "买下", "付一下",
    ],
    "delete": [
        "删掉", "删除", "清空", "移除", "卸载", "格式化", "注销", "退出登录", "解绑", "改密码",
        "重置", "销毁", "丢弃", "抹掉", "清除",
    ],
    "run": ["运行命令", "执行命令", "执行脚本", "运行脚本", "打开终端", "打开命令行", "终端", "命令行"],
    "send": [
        "发送", "发给", "发消息", "发邮件", "发微信", "发朋友圈", "回复", "提交", "发布", "分享", "邀请", "群发", "回邮件",
    ],
    "record": ["录屏", "录视频", "录音", "开始录制"],
    "move": ["移动文件", "移动文件夹", "重命名", "移到", "移动到"],
    "agree": ["同意", "接受条款", "安装软件", "安装", "授权", "允许访问", "同意协议", "签署"],
}

# Combined high-risk detector used by action/sequence caches.
_HIGH_RISK_PATTERNS = [
    r"(?:支付|付款|付钱|买单|下单|购买|结账|结算|转账|汇款|提现|充值|发红包|打赏|删掉|删除|清空|移除|卸载|格式化|注销|退出登录|解绑|改密码|重置|提交订单|确认支付|发送|发给|发消息|发邮件|发微信|发朋友圈|回复|提交|发布|安装|授权|"
    r"pay|purchase|checkout|buy|transfer|delete|remove|uninstall|format|send|submit|publish|share|install|agree)",
]
HIGH_RISK_RE = re.compile("|".join(_HIGH_RISK_PATTERNS), re.IGNORECASE)

_LATIN_RE = {
    k: re.compile("|".join(r"(?<![a-z])(?:" + p + r")(?![a-z])" for p in v), re.IGNORECASE)
    for k, v in _LATIN.items()
}
_CJK_RE = {k: re.compile("|".join(re.escape(p) for p in v)) for k, v in _CJK.items()}


def is_high_risk_text(text: str) -> bool:
    return bool(HIGH_RISK_RE.search(text or ""))


def classify_command(text: str, declared: Optional[Iterable[str]] = None) -> list[str]:
    """Return the ordered list of risk effects for a command or action text.

    Declared effects (e.g. from a model tool call) can only add risk; local
    wordlists decide everything found in the text itself.
    """
    text = text or ""
    found: set[str] = set()
    declared_set = {d for d in (declared or []) if d in EFFECT_ORDER}
    found.update(declared_set)
    for effect in EFFECT_ORDER:
        if _CJK_RE[effect].search(text) or _LATIN_RE[effect].search(text):
            found.add(effect)
    return [e for e in EFFECT_ORDER if e in found]


def is_safe_action_text(text: str) -> bool:
    """Text on a button/command that is safe to remember and replay."""
    return not is_high_risk_text(text)


# ── confirmation reply classification ─────────────────────────────

_AFFIRM = {"确认", "确定", "是的", "是", "好", "好的", "可以", "执行", "继续", "同意", "对", "行",
           "yes", "y", "confirm", "ok", "okay", "do it", "go ahead", "proceed"}
_DENY = {"取消", "不", "不要", "算了", "别", "停止", "不用", "不了", "撤销", "拒绝", "先不",
         "no", "n", "cancel", "stop", "abort", "don't", "dont"}


def classify_confirmation_reply(text: str) -> str:
    """Return 'confirm', 'cancel' or 'other' for a reply to a yes/no gate."""
    clean = re.sub(r"[\s,.!?;:'\"`，。！？；：、]+", "", (text or "").strip().lower())
    clean = re.sub(r"^(?:嗯+|呃+|那个|好的|请|你)+", "", clean).strip()
    if not clean:
        return "other"
    if clean in _DENY or any(clean.startswith(w) for w in ("取消", "不要", "不用", "算了", "别", "不执行")) or clean in ("no", "cancel", "stop"):
        return "cancel"
    if clean in _AFFIRM or any(clean.startswith(w) for w in ("确认", "确定", "执行", "继续", "可以", "好的")) or clean in ("yes", "ok", "okay", "confirm", "proceed"):
        return "confirm"
    return "other"


@dataclass
class RiskGuard:
    """Voice-level confirmation state machine.

    mode: 'matters' (only high-risk), 'all' (every command), 'never' (off).
    """

    mode: str = "matters"
    pending_text: str = ""
    pending_effects: list[str] = field(default_factory=list)

    def reset(self) -> None:
        self.pending_text = ""
        self.pending_effects = []

    @property
    def has_pending(self) -> bool:
        return bool(self.pending_text)

    def check(self, text: str, declared: Optional[Iterable[str]] = None) -> Optional[list[str]]:
        """Decide whether a command needs confirmation.

        Returns the risk list when confirmation is required (and records the
        pending command), or None when the command may proceed immediately.
        """
        if self.mode == "never":
            return None
        effects = classify_command(text, declared)
        if self.mode == "all":
            need = True
        else:
            need = bool(effects)
        if not need:
            return None
        self.pending_text = text
        self.pending_effects = effects
        return effects or ["all"]

    def resolve_reply(self, reply: str) -> str:
        """Resolve a pending confirmation. Returns 'confirm'|'cancel'|'other'.

        On 'confirm' or 'cancel' the pending state is cleared.
        """
        if not self.has_pending:
            return "other"
        decision = classify_confirmation_reply(reply)
        if decision in ("confirm", "cancel"):
            self.reset()
        return decision


def confirmation_prompt(effects: Iterable[str]) -> str:
    labels = {
        "pay": "涉及付款/购买",
        "delete": "涉及删除/清空",
        "run": "涉及运行命令",
        "send": "涉及发送/提交",
        "record": "涉及录制",
        "move": "涉及移动/重命名",
        "agree": "涉及同意条款/安装/授权",
    }
    found = [labels[e] for e in effects if e in labels]
    detail = "、".join(found) if found else "可能产生不可逆影响"
    return f"先生，这条指令{detail}。确认执行请说“确认”，取消请说“取消”。"


# ── visible-change verification ──────────────────────────────────

def _to_luma(image: np.ndarray) -> np.ndarray:
    arr = np.asarray(image)
    if arr.ndim == 2:
        return arr.astype(np.float32)
    if arr.ndim == 3:
        if arr.shape[2] >= 3:
            b = arr[:, :, 0].astype(np.float32)
            g = arr[:, :, 1].astype(np.float32)
            r = arr[:, :, 2].astype(np.float32)
            # works for both RGB and BGR ordering for a gray approximation
            return (29.0 * b + 150.0 * g + 77.0 * r) / 256.0
        return arr[:, :, 0].astype(np.float32)
    raise ValueError("unsupported image shape")


def verify_visible_change(
    before: np.ndarray,
    after: np.ndarray,
    bbox: Optional[tuple[int, int, int, int]] = None,
    *,
    min_mae: float = 1.2,
    min_changed_ratio: float = 0.004,
    changed_pixel_delta: float = 12.0,
) -> dict:
    """Compare two screenshots (or a cropped bbox) to see if the screen changed.

    bbox: (x0, y0, x1, y1) in pixels; None compares the whole frame.
    Returns {'changed': bool, 'mae': float, 'changed_ratio': float}.
    """
    if before is None or after is None:
        return {"changed": False, "mae": 0.0, "changed_ratio": 0.0}
    a = np.asarray(before)
    b = np.asarray(after)
    if a.shape != b.shape:
        return {"changed": True, "mae": 255.0, "changed_ratio": 1.0}
    if bbox is not None:
        x0, y0, x1, y1 = bbox
        h, w = a.shape[:2]
        x0, x1 = max(0, int(x0)), min(w, int(x1))
        y0, y1 = max(0, int(y0)), min(h, int(y1))
        if x1 <= x0 or y1 <= y0:
            return {"changed": False, "mae": 0.0, "changed_ratio": 0.0}
        a = a[y0:y1, x0:x1]
        b = b[y0:y1, x0:x1]
    la = _to_luma(a)
    lb = _to_luma(b)
    diff = np.abs(la - lb)
    # Subsample large frames for speed (keeps detection faithful).
    if diff.size > 400_000:
        step = int(max(1, (diff.size // 400_000) ** 0.5))
        diff = diff[::step, ::step]
    mae = float(diff.mean()) if diff.size else 0.0
    changed_ratio = float((diff >= changed_pixel_delta).mean()) if diff.size else 0.0
    changed = mae >= min_mae or changed_ratio >= min_changed_ratio
    return {"changed": bool(changed), "mae": round(mae, 3), "changed_ratio": round(changed_ratio, 5)}
