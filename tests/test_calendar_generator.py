"""日历事项解析：_coerce_event / parse_generated_events 的守卫。

改错会怎样：非法日期或超长文本被放过，就会写进 calendar 并永久不命中（events_for_date 静默少一条），
或把模型返回的脏字段原样落盘；解析失败被当成「空结果」也会让 /calendar create 静默清空既有事项。
"""

import json

from time_awareness.llm.calendar_generator import parse_generated_events


def test_parse_generated_events():
    """parse_generated_events（llm/calendar_generator.py:64）与 _coerce_event(:31) 的规整规则。

    改错会怎样：非法日期/缺 text 的事项被放进日历 → 写入后 events_for_date 永不命中，静默丢事件；
    非数组或坏 JSON 被当成空列表 → /calendar create 会把既有自定义事项替换成空；
    repeat 没收敛到两档 → 模型给的 2 会让事项只在少数年份出现，界面上看不出来。
    覆盖分支：合法数组 / {"events": [...]} 包装 / 非法月日 / 缺 text / 超长文本截断 /
    repeat 缺省与非整数 / 旧档位 1-4 / repeat=0 / year 透传 / 非数组 / 坏 JSON / 空输入。
    """

    def parse(text):
        return parse_generated_events(text)

    # 场景1：合法数组逐条规整，repeat 收敛到 -1/0、year 透传
    events = parse(
        json.dumps(
            [
                {"month": 1, "day": 1, "text": "元旦", "repeat": 9, "year": 2027},
                {"month": 2, "day": 29, "text": "闰日", "repeat": "oops"},
                {"month": 12, "day": 31, "text": "跨年"},
                {"month": 3, "day": 21, "text": "旧写法", "repeat": 2},
                {"month": 7, "day": 1, "text": "仅当年", "repeat": 0},
            ],
            ensure_ascii=False,
        )
    )
    assert events is not None and len(events) == 5, "场景1: 合法事项应全部保留"
    assert events[0] == {"month": 1, "day": 1, "text": "元旦", "repeat": -1, "year": 2027}
    assert events[1]["repeat"] == -1, "场景1: 非整数 repeat 应回落 -1"
    assert "year" not in events[1], "场景1: 无 year 时不得凭空补字段"
    assert events[2]["repeat"] == -1, "场景1: 缺 repeat 应回落 -1"
    assert events[3]["repeat"] == -1, "场景1: 旧档位 1-4 应归 -1，不能落成 2"
    assert events[4]["repeat"] == 0, "场景1: repeat=0 必须保留仅当年"

    # 场景2：{"events": [...]} 包装同样接受
    wrapped = parse(json.dumps({"events": [{"month": 5, "day": 1, "text": "劳动节"}]}))
    assert wrapped == [{"month": 5, "day": 1, "text": "劳动节", "repeat": -1}], "场景2: 包装格式"

    # 场景3：非法月日、缺 text、非 dict 一律丢弃（而不是补 0 或写 1 月 1 日）
    rejected = parse(
        json.dumps(
            [
                {"month": 13, "day": 1, "text": "越界月"},
                {"month": 2, "day": 30, "text": "2 月 30 日"},
                {"month": 4, "day": 31, "text": "4 月 31 日"},
                {"month": 1, "day": 1, "text": "   "},
                {"month": "x", "day": 1, "text": "月份非数字"},
                "不是字典",
            ],
            ensure_ascii=False,
        )
    )
    assert rejected == [], f"场景3: 非法事项必须全部丢弃，实际 {rejected}"

    # 场景4：超长 text 截到 200 字（写入层另有长度校验，这里只保证不无限长）
    long_event = parse(json.dumps([{"month": 3, "day": 3, "text": "长" * 500}]))
    assert len(long_event[0]["text"]) == 200, "场景4: 超长 text 应截到 200"

    # 场景5：非数组 / 坏 JSON / 空输入 → None（不是空列表，调用方据此区分「失败」与「确认无事项」）
    for bad in (json.dumps({"foo": 1}), "not json", "", None):
        assert parse(bad) is None, f"场景5: {bad!r} 应返回 None"
