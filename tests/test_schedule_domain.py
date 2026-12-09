"""domain/schedule.py 的边界与不变量测试：时段分钟换算、跨午夜拆分、命中判定。"""

import datetime

import pytest

from time_awareness.domain.schedule import (
    ScheduleValidationError,
    find_active_daily_slot,
    find_active_static_slot,
    is_minute_in_static_range,
    slot_minutes,
    split_cross_midnight,
)


def test_schedule_minute_helpers():
    """slot_minutes（domain/schedule.py:91）、split_cross_midnight（:107）、
    is_minute_in_static_range（:123）。

    改错会怎样：跨午夜段不拆成两段就会被当成 (1320,480) 的倒序区间直接丢掉（历史出现过的静默丢段）；
    右开边界写成闭区间会让相邻时段重叠——命中判定与重叠检测都会跟着错。
    覆盖分支：内部分钟字段优先 / 文本宽松解析（8:00 → 480）/ 非跨日 / 跨午夜两段 / 零长度 /
    起点 24:00 非法 / 左闭右开（结束分钟不命中）/ 跨午夜时刻命中。
    """
    assert slot_minutes({"_start_minute": 100, "_end_minute": 200}) == (100, 200), (
        "场景1: 内部分钟字段优先于文本"
    )
    assert slot_minutes({"start": "8:00", "end": "9:00"}) == (480, 540), (
        "场景2: 宽松解析允许省略前导零（静态配置手填 8:00 也参与渲染）"
    )
    assert split_cross_midnight(480, 540) == ((480, 540),), "场景3: 非跨日段原样返回"
    assert split_cross_midnight(1320, 480) == ((1320, 1440), (0, 480)), (
        "场景4: 跨午夜段必须拆成两段"
    )
    assert split_cross_midnight(480, 480) == (), "场景5: 零长度段不进入时间线"
    with pytest.raises(ScheduleValidationError):
        split_cross_midnight(1440, 100)
    assert is_minute_in_static_range(500, 480, 540), "场景6: 区间内命中"
    assert not is_minute_in_static_range(540, 480, 540), "场景6: 右开——结束分钟不命中"
    assert is_minute_in_static_range(1380, 1320, 480), "场景7: 跨午夜段的后半段命中"


def test_find_active_slots():
    """find_active_static_slot（domain/schedule.py:128）与 find_active_daily_slot（:148）。

    改错会怎样：按配置顺序取第一个命中（重叠时行为有据），改成就近匹配或全量返回会让
    「当前正在做什么」在重叠时段上随机漂移；跨午夜静态段漏判则夜间守岗整段时间无状态。
    覆盖分支：静态时段顺序命中（07:30 → b，不是同分钟边界上的 a）/ 跨午夜时段命中（23:00 → late）/
    单日快照时段命中（每日路径）。
    """
    slots = [
        {"name": "a", "start_time": "06:00", "end_time": "07:00"},
        {"name": "b", "start_time": "07:00", "end_time": "08:00"},
        {"name": "late", "start_time": "22:00", "end_time": "06:00"},
    ]
    assert find_active_static_slot(slots, datetime.datetime(2026, 8, 11, 7, 30))["name"] == "b", (
        "场景1: 07:30 命中 b（左闭右开，a 已结束）"
    )
    late_now = datetime.datetime(2026, 8, 11, 23, 0)
    assert find_active_static_slot(slots, late_now)["name"] == "late", (
        "场景2: 23:00 命中跨午夜的 late"
    )
    daily = [{"start": "07:00", "end": "08:00", "state": "x"}]
    assert find_active_daily_slot(daily, datetime.datetime(2026, 8, 11, 7, 30))["state"] == "x", (
        "场景3: 单日快照时段按同样规则命中"
    )
