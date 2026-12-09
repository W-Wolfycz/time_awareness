"""domain/plan.py 的纯逻辑测试：预生成天数、按天裁剪与渲染、计划窗口配置。"""

import datetime

from time_awareness.domain.plan import (
    PLAN_MAX_PRE_GENERATE_DAYS,
    clip_day_slots,
    day_bounds,
    plan_days_ahead,
    plan_deadline,
    render_plan_block,
    resolve_plan_horizon,
)

NOW = datetime.datetime(2026, 10, 20, 10, 0, tzinfo=datetime.timezone.utc)
SLOTS = [
    {"start": "08:00", "end": "09:00", "name": "早饭"},
    {"start": "14:00", "end": "16:00", "name": "开会"},
]


def test_plan_days_ahead():
    """plan_days_ahead（domain/plan.py:39）：ceil(horizon/24)+1，horizon<=0 也只生成 1 天。

    少一天时窗口末端一旦跨过午夜就断档（计划块缺「明天」），多一天则每天白烧一次生成调用；
    覆盖分支：精确表（0/6/12/24/25/36/48 与 240 触顶回落到 PLAN_MAX_PRE_GENERATE_DAYS）
    加 15 分钟步长采样——任一时刻的窗口末端都落在已生成的最远一天之内。
    """
    expected = {0: 1, 6: 2, 12: 2, 24: 2, 25: 3, 36: 3, 48: 3, 240: PLAN_MAX_PRE_GENERATE_DAYS}
    for horizon, days in expected.items():
        assert plan_days_ahead(horizon) == days, f"场景1: horizon={horizon} 应预生成 {days} 天"

    trigger = datetime.datetime(2026, 10, 20, 0, 5, tzinfo=datetime.timezone.utc)
    for horizon in (6, 12, 24, 36, 48):
        last_day = trigger.date() + datetime.timedelta(days=plan_days_ahead(horizon) - 1)
        for minutes in range(0, 24 * 60, 15):
            moment = trigger + datetime.timedelta(minutes=minutes)
            assert last_day >= (moment + datetime.timedelta(hours=horizon)).date(), (
                f"场景2: horizon={horizon}h 在 {moment:%H:%M} 的窗口末端超出已生成的最远一天"
            )


def test_plan_block():
    """render_plan_block（domain/plan.py:88）与其裁剪链 plan_deadline:119 → day_bounds:124 →
    clip_day_slots:52。

    不裁左端会把已经过去的时段列进计划、不挡窗外日会凭空多一天「（未规划）」、
    跨午夜段不先拆段会被 slot_minutes 解析成 (1320,480) 再裁就整段消失（v2.3.3 引入过这个静默回归）；
    覆盖分支：今天从此刻起算 / 明天收边到 deadline / 窗外日整段不出现 / 全空返回 None /
    跨午夜静态段在 [1200,1440) 与 [0,1380) 两种边界下的拆段结果。
    """
    tomorrow = NOW.date() + datetime.timedelta(days=1)
    per_day = {
        NOW.date(): SLOTS,
        tomorrow: [
            {"start": "01:00", "end": "07:30", "name": "睡觉"},
            {"start": "09:30", "end": "11:00", "name": "外出"},
        ],
    }
    deadline = plan_deadline(NOW, 24)  # 次日 10:00
    days = []
    day = NOW.date()
    while day <= deadline.date():
        bounds = day_bounds(day, NOW, deadline)
        slots = clip_day_slots(per_day.get(day, []), start_bound=bounds[0], end_bound=bounds[1])
        days.append((day, slots))
        day += datetime.timedelta(days=1)

    block = render_plan_block(days, NOW) or ""
    lines = block.splitlines()
    # 今天从"此刻"（10:00）起算：08:00 的早饭消失、14:00 的会议保留
    assert lines[0].startswith("今天 10-20 周二"), "场景1: 今天应有相对日名与日期表头"
    assert "  14:00-16:00 开会" in block and "早饭" not in block, (
        "场景1: 今天的窗口左端必须裁到此刻（已过去的早饭不得出现）"
    )
    # 明天截止到 deadline（10:00）：09:30-11:00 被裁成 09:30-10:00
    assert lines[2].startswith("明天 10-21 周三"), "场景2: 明天应为独立的相对日名表头"
    assert "  01:00-07:30 睡觉" in block and "  09:30-10:00 外出" in block, (
        "场景2: 明天的窗口右端必须收边到 deadline（09:30-10:00）"
    )
    # 窗口之外的日子整段不出现
    assert "后天" not in block, "场景3: 窗口外的日子不得凭空出现"
    # 全空 → 不产生块（调用方据此省略标签）
    assert render_plan_block([(NOW.date(), [])], NOW) is None, "场景4: 全空时必须返回 None"

    # 跨午夜静态段：先拆段再裁，否则整段消失
    raw = [{"name": "夜间守岗", "start": "22:00", "end": "08:00"}]
    clipped = clip_day_slots(raw, start_bound=1200, end_bound=1440)
    assert [(slot["start"], slot["end"], slot["name"]) for slot in clipped] == [
        ("22:00", "24:00", "夜间守岗")
    ], "场景5: 22:00-08:00 在 [1200,1440) 里应保留 22:00-24:00 这一段"
    both_ends = clip_day_slots(raw, start_bound=0, end_bound=1380)
    assert [(slot["start"], slot["end"]) for slot in both_ends] == [
        ("22:00", "23:00"),
        ("00:00", "08:00"),
    ], "场景5: 跨午夜段必须拆成 (1320,1380)+(0,480)，不能剩半段或整段丢弃"


def test_plan_horizon_reads_config():
    """resolve_plan_horizon（domain/plan.py:29）：读 ai_daily.plan_horizon_hours，非法/缺失回 24、上限 48。

    配置键被忽略时窗口永远是 24h——注入变长变短都无感受，预生成天数也跟着错（少天=断档、多天=白烧）。
    覆盖分支：缺省 / 0（关闭注入）/ 48（上限）/ 999（截断到上限）/ 负数（归 0）/ 非数字字符串（回落默认）。
    """
    assert resolve_plan_horizon({}) == 24, "场景1: 缺省应为 24h"
    assert resolve_plan_horizon(
        {"daily_schedule": {"ai_daily": {"plan_horizon_hours": 0}}}
    ) == 0, "场景2: 0 表示不注入计划"
    assert resolve_plan_horizon(
        {"daily_schedule": {"ai_daily": {"plan_horizon_hours": 48}}}
    ) == 48, "场景3: 48h 是上限内的合法值"
    assert resolve_plan_horizon(
        {"daily_schedule": {"ai_daily": {"plan_horizon_hours": 999}}}
    ) == 48, "场景4: 超上限必须截断到 48"
    assert resolve_plan_horizon(
        {"daily_schedule": {"ai_daily": {"plan_horizon_hours": -5}}}
    ) == 0, "场景5: 负数归 0"
    assert resolve_plan_horizon(
        {"daily_schedule": {"ai_daily": {"plan_horizon_hours": "x"}}}
    ) == 24, "场景6: 非数字回落默认 24"
