"""core/calendar_store.py 的 repeat 语义与日期生效规则测试。"""


from time_awareness.core.calendar_store import (
    REPEAT_FOREVER,
    CalendarStore,
    event_active_in_year,
    normalize_repeat,
    valid_month_day,
)


def _store(events=None, builtin=None):
    store = CalendarStore()
    if events is not None:
        store.set_events(events)
    if builtin is not None:
        store.set_builtin_events(builtin)
    return store


def test_normalize_repeat_and_valid_month_day():
    """测 core/calendar_store.py:43 `normalize_repeat` 与 :34 `valid_month_day`。

    两个一行式校验函数同属日历写入校验入口：改错会让非法 repeat 或越界日期被当成合法值
    写进日历，事件在错误年份静默出现或永不出现，界面上看不出异常。
    覆盖分支：repeat 的 -1（永久）与 0（仅当年）透传、旧档位 1-4 归永久、None / 非数值 /
    越界 99 回退仅当年；日期校验的无年份（2/29 允许）、闰年/平年 2 月、月份越界与月内天数上限。
    """
    assert normalize_repeat(-1) == REPEAT_FOREVER, "repeat=-1 保持每年"
    assert normalize_repeat(0) == 0, "repeat=0 保持仅当年"
    assert [normalize_repeat(legacy) for legacy in (1, 2, 3, 4)] == [REPEAT_FOREVER] * 4, (
        "旧档位 1-4（连续 N 年）应按永久处理，不能变成仅当年"
    )
    assert normalize_repeat(None) == 0 and normalize_repeat("abc") == 0, "非数值回退仅当年"
    assert normalize_repeat(99) == 0, "越界值回退仅当年"
    assert valid_month_day(2, 29) is True and valid_month_day(2, 30) is False, "无年份按可重复上限"
    assert valid_month_day(2, 29, 2024) is True, "闰年 2/29 合法"
    assert valid_month_day(2, 29, 2025) is False, "平年 2/29 拒绝"
    assert valid_month_day(13, 1) is False and valid_month_day(4, 31) is False, "月越界与月内上限"


def test_events_for_date_repeat_rules():
    """测 core/calendar_store.py:103 `events_for_date`（repeat 规则经 :63 `event_active_in_year`）。

    改错会怎样：repeat 判断算错时事件在错误年份静默出现或消失，日历与日程提示看着正常，
    只有当天的提醒莫名其妙多一条或少一条；把旧档位 1-4 当成仅当年还会让存量纪念日悄悄消失。
    覆盖分支：repeat=0 只当年、repeat=-1 每年、旧档位 repeat=1 按永久、缺基准年的两档、
    以及多事件聚合后的顺序。
    """
    store = _store(
        [
            {"year": 2026, "month": 8, "day": 11, "text": "A", "repeat": 0},
            {"year": 2026, "month": 8, "day": 11, "text": "B", "repeat": 1},
            {"year": 2026, "month": 8, "day": 11, "text": "C", "repeat": -1},
        ]
    )
    assert len(store.events_for_date(2026, 8, 11)) == 3, "当年三条全部生效"
    assert len(store.events_for_date(2025, 8, 11)) == 2, "前一年仅两条永久生效"
    assert len(store.events_for_date(2030, 8, 11)) == 2, "任意后续年份两条永久生效"
    assert [event["text"] for event in store.events_for_date(2030, 8, 11)] == ["B", "C"], (
        "仅当年 A 不得越年出现；旧档位 B 应跟 C 一样永久"
    )

    assert event_active_in_year({"year": 2026, "repeat": -1}, 2030) is True, "永久任意年生效"
    assert event_active_in_year({"repeat": -1}, 2030) is True, "永久不依赖基准年"
    assert event_active_in_year({"year": 2026, "repeat": 0}, 2026) is True, "仅当年基准年生效"
    assert event_active_in_year({"year": 2026, "repeat": 0}, 2027) is False, "仅当年次年不生效"
    assert event_active_in_year({"repeat": 0}, 2026) is False, "仅当年缺基准年不生效"
