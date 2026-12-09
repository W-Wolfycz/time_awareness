"""未来 N 天预告：天数规整与逐日渲染的静默失效防护。

预告文本只作为临时 prompt 片段存在，运行期没有人会去读它——写错了不报错、界面也正常，
只表现为模型答错「明天/后天」的安排，所以这里守的是这几类静默失效。
"""

import datetime

from time_awareness.core.calendar_store import CalendarStore
from time_awareness.domain.upcoming import (
    UPCOMING_MAX_DAYS,
    normalize_upcoming_days,
)
from time_awareness.services.time_facts_service import TimeFactsCollector
from time_awareness.tests._shared import FakeLastChatTracker

NOW = datetime.datetime(2026, 9, 25, 23, 30, tzinfo=datetime.timezone.utc)
EVENT = {"year": 2026, "month": 9, "day": 26, "text": "公司团建", "repeat": 0}
BUILTIN_EVENT = {
    "source": "builtin",
    "category": "legal_holiday",
    "year": 2026,
    "month": 9,
    "day": 27,
    "text": "中秋节假期",
}


class _Workday:
    """固定判定（偶数日=节假日），避免测试依赖 chinese_calendar 的年份覆盖。"""

    def classify(self, day):
        kind = "workday" if day.day % 2 else "holiday"
        return (kind, f"{'工作日' if day.day % 2 else '节假日'}（周{'一二三四五六日'[day.weekday()]}）")


class _FlakyWorkday(_Workday):
    """9-27 抛异常，验证单日降级不会让整块预告消失。"""

    def classify(self, day):
        if day.day == 27:
            raise RuntimeError("sensor boom")
        return super().classify(day)


def _collector(config, store=None, workday=None):
    return TimeFactsCollector(
        config=config,
        astrbot_config_provider=lambda: None,
        calendar_store=store or CalendarStore(),
        last_chat_tracker=FakeLastChatTracker(),
        now_provider=lambda: NOW,
        workday=workday or _Workday(),
    )


def test_normalize_upcoming_days_clamps_to_safety_cap():
    """天数规整（domain/upcoming.py:16 `normalize_upcoming_days`）：非法值归 0、超上限按安全上限截断。
    上限失效=每轮 prompt 无限膨胀；非法值失效=用户填了却没生效，两者都没有报错。
    覆盖 0、负数、None、非数字串、正常值与上限 +1 六种输入。
    """
    assert normalize_upcoming_days(0) == 0, "0 未归零"
    assert normalize_upcoming_days(-3) == 0, "负数未归零"
    assert normalize_upcoming_days(None) == 0, "None 未归零"
    assert normalize_upcoming_days("x") == 0, "非数字串未归零"
    assert normalize_upcoming_days(3) == 3, "正常值被改写"
    assert normalize_upcoming_days(UPCOMING_MAX_DAYS + 1) == UPCOMING_MAX_DAYS, "超上限未截断"


def test_upcoming_text():
    """预告文本（services/time_facts_service.py:200 `upcoming_text`）：天数、相对日名与事项段的拼接。
    配置键读错、事项没拼进去、或把「年份不完整」写成「无事项」，注入照常发出但内容为空或
    指错天，模型会据此断言明天的安排。覆盖天数与事件拼接、内置事件与年份不完整整段省略、
    日历关闭既不泄漏也不声称无事项、传感器单日抛错不连累整块。
    """
    store = CalendarStore()
    store.set_events([EVENT])
    config = {
        "time_awareness": {"upcoming_days": 4},
        "calendar": {"enable_calendar": True, "builtin_event_categories": []},
    }
    lines = _collector(config, store).upcoming_text(now=NOW).splitlines()
    assert lines == [
        "明天 09-26 节假日（周六）：公司团建",
        "后天 09-27 工作日（周日）：无事项",
        "大后天 09-28 节假日（周一）：无事项",
        "09-29 工作日（周二）：无事项",
    ], "场景1: 天数、相对日名或事项拼接错位"
    assert _collector({"time_awareness": {}}, store).upcoming_text(now=NOW) == "", (
        "场景1: 未配置天数仍输出预告"
    )

    builtin = CalendarStore()
    builtin.set_builtin_events([BUILTIN_EVENT])
    builtin_config = {
        "time_awareness": {"upcoming_days": 2},
        "calendar": {"enable_calendar": True, "builtin_event_categories": ["legal_holidays"]},
    }
    assert _collector(builtin_config, builtin).upcoming_text(now=NOW).splitlines() == [
        "明天 09-26 节假日（周六）：无事项",
        "后天 09-27 工作日（周日）：中秋节假期",
    ], "场景2: 内置事件未拼进预告"
    # 跨年：库只有 2026，2027 的行整段省略事项（不能把「不知道」写成「无事项」）
    year_end = NOW.replace(month=12, day=31)
    assert _collector(builtin_config, builtin).upcoming_text(now=year_end).splitlines() == [
        "明天 01-01 工作日（周五）",
        "后天 01-02 节假日（周六）",
    ], "场景2: 年份不完整时仍断言事项"
    # 只生成了部分启用分类（chinese_calendar 未覆盖该年 → 无法定节假日）同样不完整
    partial = CalendarStore()
    partial.set_builtin_events([{**BUILTIN_EVENT, "year": 2027, "month": 1, "day": 1}])
    partial_config = {
        "time_awareness": {"upcoming_days": 1},
        "calendar": {
            "enable_calendar": True,
            "builtin_event_categories": ["legal_holidays", "political"],
        },
    }
    assert _collector(partial_config, partial).upcoming_text(now=year_end).splitlines() == [
        "明天 01-01 工作日（周五）",
    ], "场景2: 分类不完整时仍断言事项"

    disabled_store = CalendarStore()
    disabled_store.set_events([EVENT])
    disabled = {
        "time_awareness": {"upcoming_days": 1},
        "calendar": {"enable_calendar": False},
    }
    assert _collector(disabled, disabled_store).upcoming_text(now=NOW) == "明天 09-26 节假日（周六）", (
        "场景3: 日历关闭时泄漏了事件或凭空声称无事项"
    )

    flaky = {
        "time_awareness": {"upcoming_days": 3},
        "calendar": {"enable_calendar": True, "builtin_event_categories": []},
    }
    lines = _collector(flaky, workday=_FlakyWorkday()).upcoming_text(now=NOW).splitlines()
    assert lines == [
        "明天 09-26 节假日（周六）：无事项",
        "后天 09-27：无事项",
        "大后天 09-28 节假日（周一）：无事项",
    ], "场景4: 单日传感器抛错连累整块预告"
