"""「记下某个日子」工具：可用性与写入判定。

改错会怎样：开关失效时模型仍能写日历（污染长期数据、每年重复），或者合法要求被判失败；
写入路径把非法日期/超长名称放进日历后，events_for_date 永不命中且用户看不到提示。
"""

import datetime

from time_awareness.core.calendar_manager import CalendarManager
from time_awareness.core.calendar_store import CalendarStore
from time_awareness.services import calendar_tool_service
from time_awareness.services.calendar_tool_service import CalendarToolService

NOW = datetime.datetime(2026, 12, 9, 21, 0)


class _Event:
    def __init__(self, admin: bool):
        self._admin = admin

    def is_admin(self) -> bool:
        return self._admin


def _service(tmp_path, *, allow=True, enabled=True, requires_admin=False):
    config = {
        "calendar": {
            "enable_calendar": enabled,
            "allow_ai_write": allow,
            "write_requires_admin": requires_admin,
        }
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    manager = CalendarManager(str(tmp_path), store=CalendarStore())
    return CalendarToolService(
        config=config, calendar_manager=manager, now_provider=lambda: NOW
    )


def test_available(tmp_path):
    """CalendarToolService.available（services/calendar_tool_service.py:93）的开关组合。

    改错会怎样：日历关闭或未允许 AI 写入时工具仍被注入，模型就能把闲聊里的日期写进长期日历。
    覆盖分支：两个开关都开 / 只开 enable_calendar / 只开 allow_ai_write / 都关 / 配置缺 calendar 段。
    """

    assert _service(tmp_path / "both").available() is True, "场景1: 两个开关都开"

    assert _service(tmp_path / "only_cal", allow=False).available() is False, (
        "场景2: 未允许 AI 写入"
    )
    assert _service(tmp_path / "only_ai", enabled=False).available() is False, (
        "场景3: 日历未启用"
    )
    assert _service(tmp_path / "none", allow=False, enabled=False).available() is False, (
        "场景4: 都关"
    )

    manager = CalendarManager(str(tmp_path / "empty"), store=CalendarStore())
    bare = CalendarToolService(config={}, calendar_manager=manager)
    assert bare.available() is False, "场景5: 配置缺 calendar 段时按关闭处理"


def test_handle(tmp_path):
    """CalendarToolService.handle（services/calendar_tool_service.py:112）的写入与拒绝判定。

    改错会怎样：每年重复与一次性写反、非法日期或超长名称被写进日历、重复调用产生重复事项，
    都会静默污染长期数据（日历是跨年份资产，写错后 events_for_date 只会少一条或多一条）。
    覆盖分支：每年重复 / 仅当年 / 非法日期 / 名称超长 / 名称缺失 / 重复项不再写 /
    管理员门（需管理员且非管理员拒绝、管理员放行）/ 未启用时的拒绝。
    """

    import asyncio

    async def run(service, **kwargs):
        return await service.handle(event=kwargs.pop("event", _Event(True)), **kwargs)

    # 场景1：每年重复，year 缺省用当年
    service = _service(tmp_path / "yearly")
    text = asyncio.run(run(service, text="她的生日", month=3, day=21, yearly=True))
    assert text.startswith("已记下：2026 年 3 月 21 日 · 她的生日 · 每年重复"), text
    saved = service.calendar_manager.store.events[-1]
    assert saved["repeat"] == -1 and saved["month"] == 3 and saved["day"] == 21, "场景1: 落盘字段"
    assert "year" not in {"year": saved.get("year")} or saved.get("year") == 2026, "场景1: 基准年"

    # 场景2：仅当年，用指定年份
    once = _service(tmp_path / "once")
    text = asyncio.run(run(once, text="毕业典礼", month=6, day=30, yearly=False, year=2027))
    assert text.startswith("已记下：2027 年 6 月 30 日 · 毕业典礼 · 仅当年"), text
    assert once.calendar_manager.store.events[-1]["repeat"] == 0

    # 场景3：只在这一年发生却没给年份 → 拒绝
    text = asyncio.run(run(once, text="没有年份", month=7, day=1, yearly=False))
    assert "需要指定年份" in text, text

    # 场景4：非法日期与超长名称、缺名称都必须拒绝且不落盘
    for name, kwargs in (
        ("4 月 31 日", dict(text="不存在的日子", month=4, day=31, yearly=True)),
        ("13 月", dict(text="越界月", month=13, day=1, yearly=True)),
        ("空名称", dict(text="   ", month=5, day=1, yearly=True)),
        (
            "超长名称",
            dict(text="长" * (calendar_tool_service.MAX_EVENT_TEXT_LENGTH + 1),
                 month=5, day=2, yearly=True),
        ),
    ):
        before = len(service.calendar_manager.store.events)
        text = asyncio.run(run(service, **kwargs))
        assert "没有写入" in text, f"场景4（{name}）应拒绝：{text}"
        assert len(service.calendar_manager.store.events) == before, f"场景4（{name}）不应落盘"

    # 场景5：同一事项第二次调用不再重复写入
    text = asyncio.run(run(service, text="她的生日", month=3, day=21, yearly=True))
    assert "已经记过" in text, text

    # 场景6：需管理员时，普通成员被拒、管理员放行
    guarded = _service(tmp_path / "admin", requires_admin=True)
    text = asyncio.run(run(guarded, event=_Event(False), text="管理员专属", month=8, day=8,
                           yearly=True))
    assert "仅管理员" in text, text
    assert guarded.calendar_manager.store.events == [], "场景6: 被拒时不得落盘"
    text = asyncio.run(run(guarded, event=_Event(True), text="管理员专属", month=8, day=8,
                           yearly=True))
    assert text.startswith("已记下"), text

    # 场景7：未启用时直接拒绝
    off = _service(tmp_path / "off", allow=False)
    text = asyncio.run(run(off, text="不该写", month=9, day=9, yearly=True))
    assert "未启用" in text, text
    assert off.calendar_manager.store.events == []

    # 场景8：模型只给 text/month/day（yearly 未提供）→ 按「每年」写入，不得误拒或降级
    default_service = _service(tmp_path / "default_yearly")
    text = asyncio.run(run(default_service, text="告白纪念日", month=5, day=20))
    assert text.startswith("已记下：2026 年 5 月 20 日 · 告白纪念日 · 每年重复"), text
    assert default_service.calendar_manager.store.events[-1]["repeat"] == -1

    # 场景9：字符串布尔 "false" 不能被 bool() 判成 True
    str_service = _service(tmp_path / "str_bool")
    text = asyncio.run(
        run(str_service, text="一次性活动", month=9, day=1, yearly="false", year=2027)
    )
    assert text.startswith("已记下：2027 年 9 月 1 日 · 一次性活动 · 仅当年"), text
    assert str_service.calendar_manager.store.events[-1]["repeat"] == 0
