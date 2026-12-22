from safety_guard import (
    classify_command, classify_confirmation_reply, RiskGuard, confirmation_prompt,
    is_high_risk_text,
)


def test_classify_command_multi_language_and_priority():
    assert classify_command("帮我删除桌面上的文件") == ["delete"]
    assert classify_command("send this email to boss") == ["send"]
    assert classify_command("帮我付款并发送截图") == ["pay", "send"]
    assert classify_command("现在几点") == []
    # declared effect can only add risk
    assert classify_command("点一下这个按钮", declared=["pay"]) == ["pay"]
    assert classify_command("帮我转账 100 元", declared=[]) == ["pay"]
    assert is_high_risk_text("清空回收站")
    assert not is_high_risk_text("打开记事本")


def test_confirmation_reply_classifier():
    for t in ("确认", "确定", "好的，执行吧", "yes", "OK", "可以"):
        assert classify_confirmation_reply(t) == "confirm", t
    for t in ("取消", "不要", "算了", "不执行了", "no", "cancel", "停止"):
        assert classify_confirmation_reply(t) == "cancel", t
    assert classify_confirmation_reply("今天天气怎么样") == "other"


def test_risk_guard_state_machine():
    g = RiskGuard(mode="matters")
    assert g.check("打开浏览器") is None
    effects = g.check("请帮我删除所有照片")
    assert effects == ["delete"] and g.has_pending
    # unrelated reply does not clear pending
    assert g.resolve_reply("等一下") == "other" and g.has_pending
    assert g.resolve_reply("确认执行") == "confirm" and not g.has_pending
    assert g.check("发送邮件给张三") == ["send"]
    assert g.resolve_reply("取消") == "cancel" and not g.has_pending

    never = RiskGuard(mode="never")
    assert never.check("删除所有文件") is None
    all_guard = RiskGuard(mode="all")
    assert all_guard.check("现在几点") == ["all"]


def test_confirmation_prompt_mentions_effect():
    p = confirmation_prompt(["pay", "delete"])
    assert "付款" in p and "删除" in p and "确认" in p
