"""Text normalization helpers shared by action memory and intent routing.

Purely local, no external deps. Normalizes colloquial Chinese/English voice
commands into a compact cache key, while rejecting ambiguous or dynamic
phrases whose target changes from turn to turn.
"""

from __future__ import annotations

import re

_PUNCT = r"[\s,.!?;:'\"`，。！？；：、‘’“”（）()【】\[\]《》<>~～\-_/\\|]+"
_PREFIX_RE = re.compile(
    r"^(?:好的|好滴|嗯+|呃+|那个|帮我|帮忙|请你?|给我|麻烦你?|把|去|再去|点击|点一下|按一下|点|按|open|please|can you|could you)+",
    re.IGNORECASE,
)
_SUFFIX_RE = re.compile(
    r"(?:按钮|图标|一下|吧|呀|啊|呢|好吗|可以吗|行吗|谢谢|please)+$",
    re.IGNORECASE,
)

# Only unambiguous phrase-level synonyms. Keys/values are already normalized.
FIXED_SYNONYMS = {
    "点一下": "点击",
    "点下": "点击",
    "点": "点击",
    "按一下": "点击",
    "戳一下": "点击",
    "确认": "确定",
    "是的": "确定",
    "好": "确定",
    "ok": "确定",
    "okay": "确定",
    "返回上一页": "返回",
    "后退": "返回",
    "回到上一页": "返回",
    "刷新一下": "刷新",
    "重新加载": "刷新",
    "关掉": "关闭",
    "退出": "关闭",
    "search": "搜索",
}

# Ambiguous / context-dependent words must never be cached.
AMBIGUOUS_RE = re.compile(
    r"^(?:这|那|这里|那里|这个|那个|它|上面|下面|左边|右边|中间|继续|好|好的|可以|行|确定吧|"
    r"再点一次|重试|再来一次|here|there|this|that|it|yes|ok|again|retry)$",
    re.IGNORECASE,
)

# Dynamic content (card ranks, pure numbers, ordinals, selection indices).
_DYNAMIC_RE = re.compile(
    r"^(?:[2-9ajqk]|10|一|二|两|三|四|五|六|七|八|九|十|钩|圈|尖|对子?|三带|四带|顺子|连对|飞机|"
    r"炸弹|王炸|双王|大王|小王|单张?|散牌|第[一二三四五六七八九十\d]+(?:个|张|项|条|行)?|"
    r"\d+(?:号|个|张|项|条|行)?)$",
    re.IGNORECASE,
)

_DOTTED_NUMBER = re.compile(r"^\d+(?:\.\d+)+$")


def strip_punctuation(text: str) -> str:
    return re.sub(_PUNCT, "", text or "")


def normalize_command(text: str, *, max_len: int = 16, min_len: int = 2) -> str:
    """Return a cache key for a spoken command, or '' if it must not be cached."""
    if not isinstance(text, str):
        return ""
    clean = strip_punctuation(text.strip().lower())
    if not clean:
        return ""
    # Peel common politeness prefixes/suffixes (bounded loop for stacked fillers).
    for _ in range(2):
        new = _PREFIX_RE.sub("", clean)
        new = _SUFFIX_RE.sub("", new)
        if new == clean:
            break
        clean = new
    if not clean:
        return ""
    if clean in FIXED_SYNONYMS:
        return FIXED_SYNONYMS[clean]
    if len(clean) < min_len or len(clean) > max_len:
        return ""
    if AMBIGUOUS_RE.match(clean):
        return ""
    if _DYNAMIC_RE.match(clean) or _DOTTED_NUMBER.match(clean):
        return ""
    # "打开/启动 xx" are application launches, handled by a different path.
    if re.match(r"^(?:打开|开启|启动|运行|open|launch|start)", clean, re.IGNORECASE):
        return ""
    return clean


def canonical_command(text: str) -> str:
    """Lighter normalization for routing/comparison (keeps 'open ...' commands)."""
    clean = strip_punctuation((text or "").strip().lower())
    for _ in range(2):
        new = re.sub(r"^(?:好的|嗯+|帮我|请你?|给我|麻烦你?)+", "", clean)
        new = re.sub(r"(?:一下|吧|呀|啊|呢|好吗|可以吗)+$", "", new)
        if new == clean:
            break
        clean = new
    return FIXED_SYNONYMS.get(clean, clean)
