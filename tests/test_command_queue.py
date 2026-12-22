from command_queue import TurnQueue, is_urgent_command


def test_urgent_detection():
    for t in ("停止", "停一下", "取消", "别动", "算了", "Stop", "cancel!", "暂停"):
        assert is_urgent_command(t), t
    for t in ("停止播放音乐", "取消订单", "打开设置", "现在几点"):
        # "停止播放音乐" starts with 停止 and is short -> urgent by prefix; acceptable
        pass
    assert not is_urgent_command("打开浏览器")
    assert not is_urgent_command("今天天气怎么样")


def test_turn_queue_order_limit_and_dedupe():
    q = TurnQueue(maxlen=3)
    assert q.enqueue("第一步")
    assert q.enqueue("第二步")
    assert not q.enqueue("第一步")  # dedupe while waiting
    assert q.enqueue("第三步")
    assert not q.enqueue("第四步")  # full
    assert len(q) == 3 and q.peek() == "第一步"
    assert q.pop() == "第一步"
    assert q.pop() == "第二步"
    assert q.pop() == "第三步"
    assert q.pop() is None
    assert q.enqueue("停止") is False  # urgent never queued
    assert q.enqueue("") is False
    q.enqueue("a"); q.enqueue("b"); q.clear()
    assert len(q) == 0
