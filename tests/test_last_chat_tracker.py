"""上次对话相对时间：LastChatTracker.summary / _relative 的档位与对齐。

改错会怎样：档位错一格（分钟/小时/天）或 tzinfo 没对齐，注入的「用户 X 前说过话」会差一个量级，
模型据此判断「刚聊过」还是「好久不见」——日志与界面都正常，只有对话语气出错。
"""

import datetime

from time_awareness.core.last_chat_tracker import LastChatTracker

NOW = datetime.datetime(2026, 8, 11, 12, 0, tzinfo=datetime.timezone.utc)


def test_summary(tmp_path):
    """summary（core/last_chat_tracker.py:121）与 _relative(:134) 的档位与 tzinfo 对齐。

    改错会怎样：档位错格或 naive/aware 未对齐 → 相对时间差一个量级或直接抛 TypeError（被上层吞成空），
    注入里的「刚聊过 / 好久不见」判断静默失真。
    覆盖分支：无记录 / 只有用户 / 用户+AI / 非法 ISO / naive ISO 与 aware now / 时钟回拨 /
    分钟·小时·天·超一周（日期）四档边界。
    """

    tracker = LastChatTracker(str(tmp_path))

    # 场景1：无记录返回空串（调用方据此不注入标签）
    assert tracker.summary("group_demo", NOW) == "", "场景1: 无记录应为空串"

    # 场景2：只有用户消息时只输出用户部分
    tracker._sessions["group_demo"] = {"user": (NOW - datetime.timedelta(minutes=5)).isoformat()}
    assert tracker.summary("group_demo", NOW) == "用户 5 分钟前", "场景2: 只有用户"

    # 场景3：用户 + AI 两段，用「 · 」连接
    tracker._sessions["group_demo"] = {
        "user": (NOW - datetime.timedelta(minutes=5)).isoformat(),
        "ai": (NOW - datetime.timedelta(minutes=3)).isoformat(),
    }
    assert tracker.summary("group_demo", NOW) == "用户 5 分钟前 · AI 3 分钟前", "场景3: 两段拼接"

    # 场景4：非法 ISO 只丢该段（不留「用户  ·」残片），两段都坏则整条为空
    tracker._sessions["group_demo"] = {
        "user": "not-a-time",
        "ai": (NOW - datetime.timedelta(hours=2)).isoformat(),
    }
    assert tracker.summary("group_demo", NOW) == "AI 2 小时前", "场景4: 坏字段只丢该段"
    tracker._sessions["group_demo"] = {"user": "bad", "ai": "also-bad"}
    assert tracker.summary("group_demo", NOW) == "", "场景4: 两段都坏应为空串"

    # 场景5：naive ISO 与 aware now 对齐（不能相减抛 TypeError）
    naive = (NOW - datetime.timedelta(hours=3)).replace(tzinfo=None).isoformat()
    tracker._sessions["group_demo"] = {"user": naive}
    assert tracker.summary("group_demo", NOW) == "用户 3 小时前", "场景5: naive/aware 对齐"

    # 场景6：档位边界——59 秒算刚刚、60 秒进分钟、23 小时仍小时、24 小时进天、7 天用日期
    cases = [
        (datetime.timedelta(seconds=59), "刚刚"),
        (datetime.timedelta(seconds=60), "1 分钟前"),
        (datetime.timedelta(hours=23), "23 小时前"),
        (datetime.timedelta(days=1), "1 天前"),
        (datetime.timedelta(days=6), "6 天前"),
        (datetime.timedelta(days=8), (NOW - datetime.timedelta(days=8)).strftime("%m-%d")),
    ]
    for delta, expected in cases:
        tracker._sessions["group_demo"] = {"user": (NOW - delta).isoformat()}
        got = tracker.summary("group_demo", NOW)
        assert got == f"用户 {expected}", f"场景6: {delta} 应为 {expected}，实际 {got}"

    # 场景7：时钟回拨（记录晚于 now）回落「刚刚」，不出现负分钟
    tracker._sessions["group_demo"] = {"user": (NOW + datetime.timedelta(minutes=5)).isoformat()}
    assert tracker.summary("group_demo", NOW) == "用户 刚刚", "场景7: 时钟回拨"
