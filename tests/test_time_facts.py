"""services/time_facts_service.py 的传感器开关、日程解析与作用域隔离。"""

import datetime

from time_awareness.core.calendar_store import CalendarStore
from time_awareness.services.time_facts_service import (
    UNSPECIFIED_SCHEDULE_STATE,
    ScheduleFact,
    TimeFactsCollector,
)
from time_awareness.tests._shared import FakeLastChatTracker

NOW = datetime.datetime(2026, 8, 11, 7, 30, tzinfo=datetime.timezone.utc)
TEMPLATES = [
    {"name": "晨间", "start_time": "07:00", "end_time": "08:00", "state_prompt": "刚起床"}
]


class _Resolution:
    """``daily_schedule_service.resolve`` 的返回值。"""

    def __init__(self, *, state, name, source, snapshot_id):
        self.state_prompt = state
        self.slot_name = name
        self.source = source
        self.snapshot_id = snapshot_id


class _DailySchedule:
    """只实现 ``resolve``：返回固定结果 / None / 抛异常。"""

    def __init__(self, *, resolution=None, error=None):
        self._resolution = resolution
        self._error = error

    def resolve(self, *, now, session):
        if self._error is not None:
            raise self._error
        return self._resolution


class _ChatTracker:
    """有内容的上次对话桩：会话级采集必须读到它，人格级生成必须读不到。"""

    def summary(self, session, now):
        return "3 分钟前刚说过话"


def _collector(config, calendar_store=None, *, last_chat=None):
    return TimeFactsCollector(
        config=config,
        astrbot_config_provider=lambda: None,
        calendar_store=calendar_store or CalendarStore(),
        last_chat_tracker=last_chat or FakeLastChatTracker(),
        now_provider=lambda: NOW,
    )


def test_sensor_selector():
    """传感器选择（services/time_facts_service.py:120）：只由 ``time_sensors`` 多选决定。
    旧布尔键已从 schema 移除，若代码仍回退到它，用户关掉的传感器会悄悄继续注入。
    覆盖多选两项、空列表、以及整个 time_awareness 段缺失三种输入。
    """
    collector = _collector({"time_awareness": {"time_sensors": ["workday", "almanac"]}})
    assert collector.workday_enabled() is True, "选中的 workday 未启用"
    assert collector.lunar_enabled() is False, "未选中的 lunar 被启用"
    assert collector.almanac_enabled() is True, "选中的 almanac 未启用"

    empty = _collector({"time_awareness": {"time_sensors": []}})
    assert empty.workday_enabled() is False and empty.lunar_enabled() is False, "空列表仍启用传感器"
    assert empty.almanac_enabled() is False, "空列表仍启用 almanac"

    missing = _collector({"time_awareness": {}})
    assert missing.workday_enabled() is False and missing.almanac_enabled() is False, (
        "缺少配置键时回退到了旧布尔键"
    )


def test_workday_kind_distinguishes_workday_weekend_and_holiday():
    """工作日判定（core/workday_sensor.py:23 `WorkdaySensor.classify`）：工作日/周末/法定节假日三分类。
    周末判成节假日或节假日判成工作日 → 语气与安排全错，且没有任何报错。
    覆盖周一、周六与国庆三种日期输入。
    """
    from time_awareness.core.workday_sensor import WorkdaySensor

    sensor = WorkdaySensor()
    workday = sensor.classify(datetime.date(2026, 10, 12))[0]  # 周一
    weekend = sensor.classify(datetime.date(2026, 10, 17))[0]  # 周六
    holiday = sensor.classify(datetime.date(2026, 10, 1))[0]  # 国庆
    assert workday == "workday", "周一未判成工作日"
    assert weekend == "weekend", "周六未判成周末"
    assert holiday == "holiday", "国庆未判成节假日"


def test_resolve_schedule():
    """日程解析（services/time_facts_service.py:217 `resolve_schedule`）：AI 快照、静态回退与默认状态。
    改错会让 <SCHEDULE_STATE> 静默变空或残留过期状态，角色语气与安排随之错位而没有任何报错。
    覆盖 AI 命中用快照 state、未命中回退静态 schedule_templates、静态无 state_prompt 落到
    UNSPECIFIED_SCHEDULE_STATE(:259)、服务抛错后仍回退静态(:243-246)。
    """
    config = {"daily_schedule": {"enable_schedule": True, "schedule_templates": TEMPLATES}}

    collector = _collector(config)
    collector.set_daily_schedule_service(
        _DailySchedule(resolution=_Resolution(state="在吃早饭", name="早饭", source="ai",
                                             snapshot_id="snap1"))
    )
    fact = collector.resolve_schedule(now=NOW, session="s")
    assert (fact.state, fact.source, fact.snapshot_id) == ("在吃早饭", "ai", "snap1"), (
        "场景1: AI 命中未用快照 state"
    )

    collector = _collector(config)
    collector.set_daily_schedule_service(_DailySchedule(resolution=None))
    fact = collector.resolve_schedule(now=NOW, session="s")
    assert (fact.state, fact.source) == ("刚起床", "static"), "场景2: AI 未命中未回退静态日程"

    collector = _collector(
        {
            "daily_schedule": {
                "enable_schedule": True,
                "schedule_templates": [{"name": "晨间", "start_time": "07:00", "end_time": "08:00"}],
            }
        }
    )
    fact = collector.resolve_schedule(now=NOW, session="s")
    assert fact.state == UNSPECIFIED_SCHEDULE_STATE, "场景3: 静态无 state_prompt 未落默认状态"

    collector = _collector(config)
    collector.set_daily_schedule_service(_DailySchedule(error=RuntimeError("boom")))
    fact = collector.resolve_schedule(now=NOW, session="s")
    assert (fact.state, fact.source) == ("刚起床", "static"), "场景4: 服务抛错未回退静态日程"


def test_collect_scope():
    """作用域隔离（services/time_facts_service.py:266 `collect`）：persona 级生成不读会话级事实。
    把「用户 3 分钟前说过话」灌进人格级生成 prompt，会让生成的日程围绕某次对话编排，
    而这段文本在生成日志里看起来完全正常。
    覆盖 persona_daily_generation 下 schedule/upcoming/last_chat 全部为空（:279-283、:319、:328），
    以及 conversation 下三者都正常采集。
    """
    config = {
        "time_awareness": {"upcoming_days": 2, "last_chat_enabled": True},
        "calendar": {"enable_calendar": True, "builtin_event_categories": []},
        "daily_schedule": {"enable_schedule": True, "schedule_templates": TEMPLATES},
    }
    collector = _collector(config, last_chat=_ChatTracker())

    generation = collector.collect(scope="persona_daily_generation", session="s", now=NOW)
    assert generation.schedule == ScheduleFact(), "场景1: 人格级生成读到了会话日程"
    assert generation.upcoming.available is False and generation.upcoming.value == "", (
        "场景1: 人格级生成读到了未来预告"
    )
    assert generation.last_chat.available is False and generation.last_chat.value == "", (
        "场景1: 人格级生成读到了上次对话"
    )

    conversation = collector.collect(scope="conversation", session="s", now=NOW)
    assert conversation.schedule.source == "static", "场景2: 会话级未解析日程"
    assert conversation.upcoming.available and conversation.upcoming.value, (
        "场景2: 会话级未采集未来预告"
    )
    assert conversation.last_chat.value == "3 分钟前刚说过话", "场景2: 会话级未采集上次对话"
