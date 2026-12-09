"""domain/timeline.py 的核心不变量（纯逻辑单测）。

只覆盖高风险不变量：合并优先级、冻结不回填、跨午夜拆分、渲染回退与进行中时段合并。
"""

from time_awareness.domain.schedule import normalize_static_slots, parse_time
from time_awareness.domain.timeline import (
    advance_executed,
    merge_active_slot_fragments,
    merge_future_layers,
    render_effective_timeline,
)


def _m(value):
    return parse_time(str(value), allow_24=True, strict=True)


def _slot(name, start, end, state="s", origin=None, source_origin=None):
    slot = {"name": name, "start": start, "end": end, "state": state}
    if origin:
        slot["origin"] = origin
    if source_origin:
        slot["source_origin"] = source_origin
    slot["_start_minute"] = _m(start)
    slot["_end_minute"] = _m(end)
    return slot


def _snapshot(**overrides):
    snapshot = {
        "snapshot_id": "snap-1",
        "executed_until": "00:00",
        "executed_slots": [],
        "user_slots": [],
        "ai_slots": [],
        "static_slots": [],
    }
    snapshot.update(overrides)
    return snapshot


def test_merge_priority_user_ai_static():
    """未来层合并（domain/timeline.py:67 `merge_future_layers`）：user > ai > static，ai_priority 翻转后互换。
    优先级写反不会报错，只表现为角色在用户已占用的时段里报出别的事，或 AI 段落被静态配置吃掉。
    覆盖默认 static 先占、ai_priority=True 时 ai 先占，以及被更高优先级占满的区间被裁掉。
    """
    user = [_slot("用户", "13:00", "15:00", origin="user")]
    ai = [
        _slot("AI段", "12:00", "14:00", origin="ai"),
        _slot("AI晚", "18:00", "20:00", origin="ai"),
    ]
    static = [_slot("静态午", "11:00", "13:00", origin="static")]

    merged = merge_future_layers(user, ai, static, ai_priority=False)
    by_origin = [(s["origin"], s["start"], s["end"]) for s in merged]
    assert ("static", "11:00", "13:00") in by_origin, "场景1: 静态段未先占"
    assert ("user", "13:00", "15:00") in by_origin, "场景1: 用户段未最高优先"
    assert ("ai", "18:00", "20:00") in by_origin, "场景1: 不冲突的 AI 段被丢掉"
    assert ("ai", "12:00", "13:00") not in by_origin, "场景1: AI 段未被静态占满"

    merged_ai = merge_future_layers(user, ai, static, ai_priority=True)
    by_origin_ai = [(s["origin"], s["start"], s["end"]) for s in merged_ai]
    assert ("ai", "12:00", "13:00") in by_origin_ai, "场景2: ai_priority 未让 AI 先占"
    assert ("static", "11:00", "12:00") in by_origin_ai, "场景2: 静态段未让位给用户/AI"


def test_advance_executed():
    """冻结推进（domain/timeline.py:127 `advance_executed`）：[00:00,cutoff) 固化、空档不回填、内部标记不落盘。
    回填或漏裁会让已过去的时间在下一轮又被当成未来段，内部 `_executed` 标记一旦落盘会被
    渲染层当作内容读出来——两者都不报错，只让注入的日程错位。
    覆盖 cutoff 前的裁剪与 executed_until、`_executed` 占位标记剥离，以及跨午夜静态段在
    存储边界拆成 (0,480)+(1320,1380) 且合并/冻结/渲染三处一致。
    """
    snapshot = _snapshot(
        ai_slots=[_slot("AI", "08:00", "10:00", origin="ai")],
        static_slots=[_slot("静态", "09:00", "09:30", origin="static")],
    )
    updated = advance_executed(snapshot, cutoff=540, ai_priority=False)
    frozen = updated["executed_slots"]
    assert all(_m(s["start"]) < 540 and _m(s["end"]) <= 540 for s in frozen), "场景1: 冻结段越过冻结点"
    ai_parts = [s for s in frozen if s.get("_source_origin") == "ai"]
    assert [(_m(s["start"]), _m(s["end"])) for s in ai_parts] == [(480, 540)], "场景1: AI 段未裁到冻结点"
    assert not any(s.get("_source_origin") == "static" for s in frozen), "场景1: 静态段被回填进历史"
    assert updated["executed_until"] == "09:00", "场景1: executed_until 未前移"
    assert [(_m(s["start"]), _m(s["end"])) for s in updated["ai_slots"]] == [(540, 600)], (
        "场景1: 未来 AI 层未裁剪"
    )
    assert [(_m(s["start"]), _m(s["end"])) for s in updated["static_slots"]] == [(540, 570)], (
        "场景1: 未来静态层未裁剪"
    )

    snapshot = _snapshot(
        executed_slots=[
            {**_slot("已冻结", "07:00", "08:00", origin="executed"), "_source_origin": "ai"}
        ],
    )
    updated = advance_executed(snapshot, cutoff=700, ai_priority=False)
    assert updated["executed_slots"], "场景2: 已有冻结段被清空"
    assert all("_executed" not in s for s in updated["executed_slots"]), "场景2: 内部标记落进持久化数据"
    rendered = render_effective_timeline(
        {**snapshot, **updated}, cutoff=700, current_static=[], ai_priority=False
    )
    assert all("_executed" not in s for s in rendered), "场景2: 内部标记泄漏到渲染结果"

    static = normalize_static_slots(
        [{"name": "夜间", "start_time": "22:00", "end_time": "08:00", "origin": "static"}]
    )
    merged = merge_future_layers([], [], static, ai_priority=False)
    merged_parts = [(s["origin"], s["start"], s["end"]) for s in merged]
    assert ("static", "22:00", "24:00") in merged_parts, "场景3: 跨午夜段未拆出当日尾段"
    assert ("static", "00:00", "08:00") in merged_parts, "场景3: 跨午夜段未拆出次日头段"

    snapshot = _snapshot(
        static_slots=[
            {"name": "夜间", "start_time": "22:00", "end_time": "08:00", "origin": "static"}
        ]
    )
    updated = advance_executed(snapshot, cutoff=23 * 60, ai_priority=False)
    frozen = sorted(
        (s["_start_minute"], s["_end_minute"]) for s in updated["executed_slots"]
    )
    assert frozen == [(0, 480), (1320, 1380)], "场景3: 存储边界拆分不正确"
    assert [(_m(s["start"]), _m(s["end"])) for s in updated["static_slots"]] == [(1380, 1440)], (
        "场景3: 未来静态层未从冻结点起裁"
    )

    rendered = render_effective_timeline(
        _snapshot(),
        cutoff=0,
        current_static=[
            {"name": "夜间", "start_time": "22:00", "end_time": "08:00", "origin": "static"}
        ],
        ai_priority=False,
    )
    parts = [(s["origin"], s["start"], s["end"]) for s in rendered]
    assert ("static", "00:00", "08:00") in parts, "场景3: 渲染未拆出次日头段"
    assert ("static", "22:00", "24:00") in parts, "场景3: 渲染未拆出当日尾段"


def test_merge_active_slot_fragments():
    """进行中时段合并（domain/timeline.py:199 `merge_active_slot_fragments`）：executed 半段与未来半段接回一段。
    不合并时注入里会同时出现「07:00-07:30 已结束」和「07:30-08:00 即将开始」，
    模型会以为当前活动已经结束，语气与安排随即错位。
    覆盖同一段两半合并且起点取前段、不同 user_slot_id 不得合并、用户段身份一致时才合并。
    """
    def _half(start, end, *, origin, source_origin, slot_id=""):
        return {
            "name": "阅读",
            "start": start,
            "end": end,
            "state": "在看书",
            "origin": origin,
            "source_origin": source_origin,
            "user_slot_id": slot_id,
            "_start_minute": _m(start),
            "_end_minute": _m(end),
        }

    slots = [
        _half("07:00", "07:30", origin="executed", source_origin="ai"),
        _half("07:30", "08:00", origin="ai", source_origin="ai"),
    ]
    merged = merge_active_slot_fragments(slots, now_minute=440)
    assert len(merged) == 1, "场景1: 同一活动被拆成两段"
    assert (merged[0]["start"], merged[0]["end"]) == ("07:00", "08:00"), "场景1: 合并后区间不对"

    slots = [
        _half("07:00", "07:30", origin="executed", source_origin="user", slot_id="u1"),
        _half("07:30", "08:00", origin="user", source_origin="user", slot_id="u2"),
    ]
    merged = merge_active_slot_fragments(slots, now_minute=440)
    assert len(merged) == 2, "场景2: 不同用户段被错误合并"
    assert [slot["start"] for slot in merged] == ["07:00", "07:30"], "场景2: 区间被改写"

    slots = [
        _half("07:00", "07:30", origin="executed", source_origin="user", slot_id="u1"),
        _half("07:30", "08:00", origin="user", source_origin="user", slot_id="u1"),
    ]
    merged = merge_active_slot_fragments(slots, now_minute=440)
    assert len(merged) == 1, "场景3: 同一用户段两半未合并"
    assert merged[0]["start"] == "07:00", "场景3: 合并后起点未取前段"


def test_render_user_overrides_ai_with_executed_and_static():
    """动态渲染（domain/timeline.py:235 `render_effective_timeline`）：executed + 静态 + 用户覆盖 AI 的未来层。
    回退顺序写错会让已冻结的历史被未来层覆盖，或用户改的时段在注入里被 AI 原样顶掉。
    覆盖 executed 段原样保留、静态段并入、用户段裁掉与之重叠的 AI 段。
    """
    snapshot = _snapshot(
        executed_until="09:00",
        executed_slots=[
            _slot("已执行", "08:00", "09:00", origin="executed", source_origin="ai")
        ],
        user_slots=[_slot("用户", "12:00", "13:00", origin="user")],
        ai_slots=[_slot("AI午", "12:30", "14:00", origin="ai")],
    )
    slots = render_effective_timeline(
        snapshot,
        cutoff=540,
        current_static=[_slot("静态", "11:00", "11:30", origin="static")],
        ai_priority=False,
    )
    by_origin = [(s["origin"], s["start"], s["end"]) for s in slots]
    assert ("executed", "08:00", "09:00") in by_origin, "已冻结段未原样保留"
    assert ("static", "11:00", "11:30") in by_origin, "静态段未并入渲染"
    assert ("user", "12:00", "13:00") in by_origin, "用户段未覆盖 AI"
    assert ("ai", "13:00", "14:00") in by_origin, "被用户裁剩的 AI 段未保留"
