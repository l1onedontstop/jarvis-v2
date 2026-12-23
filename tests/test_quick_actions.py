"""Tier 0 quick actions: curated matching, false-positive guards, fake execution."""
import datetime

import quick_actions as qa


class FakeActions:
    def __init__(self, now=None):
        self.calls = []
        self._now = now or datetime.datetime(2026, 12, 23, 14, 5)
        self.apps = {"计算器": r"C:\Windows\System32\calc.exe"}

    def now(self):
        return self._now

    def volume_up(self):
        self.calls.append("volume_up")
        return True

    def volume_down(self):
        self.calls.append("volume_down")
        return True

    def volume_mute(self):
        self.calls.append("volume_mute")
        return True

    def lock_screen(self):
        self.calls.append("lock_screen")
        return True

    def screenshot(self):
        self.calls.append("screenshot")
        return r"C:\tmp\shot.png"

    def open_app(self, name):
        self.calls.append(("open", name))
        return self.apps.get(name)

    def search_web(self, query):
        self.calls.append(("search", query))
        return True


def _run(text, actions=None):
    actions = actions or FakeActions()
    m = qa.match_quick_action(text)
    reply = qa.execute_quick_action(m, actions=actions) if m else None
    return m, reply, actions


def test_rules_load_from_config():
    assert len(qa._load_rules()) >= 10


def test_time_date_replies():
    _, reply, _ = _run("现在几点")
    assert reply == "现在是14点05分。"
    _, reply, _ = _run("今天几号")
    now = datetime.datetime(2026, 12, 23, 14, 5)
    assert "12月23日" in reply and qa._weekday_cn(now) in reply
    _, reply, _ = _run("what time is it")
    assert reply == "现在是14点05分。"
    # Anchored: a longer sentence asking about time is left to the brain.
    assert qa.match_quick_action("现在几点开会") is None


def test_social_and_presence_replies():
    assert _run("你好")[1] == "下午好，先生。"
    assert _run("谢谢")[1] == "不客气，先生。"
    assert _run("在吗？")[1] == "在的，先生。"
    assert "贾维斯" in _run("你是谁")[1]
    assert qa.match_quick_action("你是谁啊帮我写个代码") is None


def test_volume_lock_screenshot_actions():
    m, reply, a = _run("音量调大")
    assert m["intent"] == "volume_up" and reply == "已调大音量。" and a.calls == ["volume_up"]
    m, reply, a = _run("把音量调小一点")
    assert m["intent"] == "volume_down" and a.calls == ["volume_down"]
    m, reply, a = _run("静音")
    assert m["intent"] == "volume_mute" and a.calls == ["volume_mute"]
    m, reply, a = _run("锁屏")
    assert m["intent"] == "lock_screen" and a.calls == ["lock_screen"]
    m, reply, a = _run("截个图")
    assert m["intent"] == "screenshot" and reply == "已截屏。" and a.calls == ["screenshot"]


def test_volume_false_positives_go_to_brain():
    for phrase in ("音量为什么这么大", "它声音太大了怎么办", "把窗户打开", "这个大模型怎么样"):
        assert qa.match_quick_action(phrase) is None, phrase


def test_open_app_only_clean_single_targets():
    m, reply, a = _run("打开计算器")
    assert m["intent"] == "open_app" and m["arg"] == "计算器"
    assert reply == "好的，先生。" and a.calls == [("open", "计算器")]
    # Compound commands and unknown apps fall through to the brain.
    for phrase in ("打开记事本并输入你好", "打开计算器然后点击五"):
        m = qa.match_quick_action(phrase)
        assert qa.execute_quick_action(m, actions=FakeActions()) is None, phrase
    m = qa.match_quick_action("打开不存在的应用")
    assert qa.execute_quick_action(m, actions=FakeActions()) is None


def test_search_web_and_guards():
    m, reply, a = _run("搜索人工智能")
    assert m["action"] == "search_web" and m["arg"] == "人工智能"
    assert reply == "好的，先生。" and a.calls == [("search", "人工智能")]
    # Connective prompts and high-risk wording are never handled locally.
    for phrase in ("搜索苹果然后打开第一个", "搜索并发送给张三", "查一下今天天气"):
        m = qa.match_quick_action(phrase)
        if m is not None:
            assert qa.execute_quick_action(m, actions=FakeActions()) is None, phrase
    m = qa.match_quick_action("搜索一下")
    assert qa.execute_quick_action(m, actions=FakeActions()) is None


def test_system_actions_resolve_app_unique_match():
    sa = qa.SystemActions()
    sa._apps = lambda: [{"name": "记事本", "path": "n.exe"}, {"name": "计算器", "path": "c.exe"},
                        {"name": "计算器专业版", "path": "cp.exe"}]
    assert sa.resolve_app("计算器") == "c.exe"        # exact wins
    assert sa.resolve_app("计算器专") == "cp.exe"      # unique fuzzy
    assert sa.resolve_app("不存在") is None
    sa._apps = lambda: [{"name": "记事本", "path": "a"}, {"name": "记事本专业版", "path": "b"}]
    assert sa.resolve_app("记事本") == "a"


def test_ack_and_reaction_quick_replies():
    m, r, a = _run("收到")
    assert m["intent"] == "ack_receipt" and r == "嗯。" and a.calls == []
    m, r, a = _run("好的")
    assert m["intent"] == "ack_acceptance" and r == "好的。" and a.calls == []
    assert _run("哈哈")[1] == ""            # silent reaction (handled, not None)
    assert _run("确实")[1] == "嗯。"
    assert _run("不好意思")[1] == "没关系，先生。"
    assert _run("厉害")[1] == ""
    for phrase in ("好的，帮我写份周报", "行吧你去查一下", "哈哈这个笑话真好笑"):
        assert qa.match_quick_action(phrase) is None, phrase
