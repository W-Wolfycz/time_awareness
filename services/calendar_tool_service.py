"""「记下某个日子」工具后端：把用户明确要记住的日期写进日历事项。

什么时候记由角色自己判断（有意义的日子才记，无具体日期的说法不折算）；
写入后只返回一行确认文字，是否转述、怎么转述由主模型决定（本工具不发消息）。
"""

from __future__ import annotations

import datetime
from typing import Any, Callable

from ..core.calendar_manager import MAX_EVENT_TEXT_LENGTH, MAX_YEAR, MIN_YEAR
from ..core.calendar_store import valid_month_day
from ..log import logger, tag

TOOL_NAME = "calendar_event"
TOOL_ARG_NAMES = ("text", "month", "day", "yearly", "year")

TOOL_DESCRIPTION = """把某个日子写进角色的日历事项（长期数据：按公历月日每年出现，或只在某一年出现）。

什么时候记由你自己判断：对话里出现了对角色有意义的日子（生日、纪念日、约定、每年固定会做的事），
就可以记下来，不必等用户开口说"记住"。但只记明确的月日——"过几天""下周""到时候"这类没有具体日期的
说法不要自己折算成某月某日；也不要为了记录而记录。text 是事项名称（简短、有辨识度）；
month/day 为公历月日；yearly=true 表示每年重复，false 表示只在 year 这一年发生。

写入成功只返回一行确认文字，不要自己另发消息、也不要描述内部机制；失败时如实说明原因，
不要重复调用同一组参数。"""

TOOL_PARAMETERS = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": f"事项名称，简短有辨识度（不超过 {MAX_EVENT_TEXT_LENGTH} 字）",
        },
        "month": {"type": "integer", "description": "公历月份 1-12"},
        "day": {"type": "integer", "description": "公历日（须符合该月实际天数）"},
        "yearly": {
            "type": "boolean",
            "description": "true=每年重复；false=只在 year 指定的那一年发生",
        },
        "year": {
            "type": "integer",
            "description": "基准年份；yearly=false 时必填，yearly=true 时可不填（默认今年）",
        },
    },
    "required": ["text", "month", "day"],
}


class CalendarToolService:
    """「记下某个日子」工具的服务层。"""

    def __init__(
        self,
        *,
        config: dict,
        calendar_manager,
        now_provider: Callable[[], Any] | None = None,
    ):
        self.config = config
        self.calendar_manager = calendar_manager
        self._now_provider = now_provider

    # ==================== 可用性 ====================

    def _calendar_config(self) -> dict:
        section = self.config.get("calendar", {})
        return section if isinstance(section, dict) else {}

    def allow_ai_write(self) -> bool:
        return bool(self._calendar_config().get("allow_ai_write", False))

    def write_requires_admin(self) -> bool:
        return bool(self._calendar_config().get("write_requires_admin", False))

    def available(self) -> bool:
        """日历感知本身要开启（否则用户没在用日历），且允许 AI 写入。"""
        return self.allow_ai_write() and bool(
            self._calendar_config().get("enable_calendar", False)
        )

    def _now(self) -> datetime.datetime:
        if self._now_provider is not None:
            return self._now_provider()
        return datetime.datetime.now()

    @staticmethod
    def _is_admin(event) -> bool:
        try:
            return bool(event.is_admin())  # type: ignore[union-attr]
        except Exception as exc:  # 取不到角色时 fail-closed
            logger.warning(f"{tag(event)} ⚠️ 日历工具：角色判定失败（{type(exc).__name__}），按非管理员处理（fail-closed）")
            return False

    # ==================== 工具入口 ====================

    async def handle(
        self,
        *,
        event=None,
        text: str = "",
        month: Any = None,
        day: Any = None,
        yearly: Any = None,  # None = 未提供，按「每年」处理
        year: Any = None,
    ) -> str:
        """执行一次工具调用；已知失败都转成给模型的可读结果。"""
        if not self.available():
            return "当前未启用日历事项（或未允许 AI 记录），本次没有写入；不要声称已经记下。"

        if self.write_requires_admin() and not self._is_admin(event):
            logger.info(f"{tag(event)} 🚫 AI 记录日历被拒：发送者不是管理员")
            return "已拒绝：仅管理员可以让 AI 记录日历事项。不要声称已经记下。"

        title = str(text or "").strip()
        if not title:
            return "缺少事项名称，本次没有写入。"
        if len(title) > MAX_EVENT_TEXT_LENGTH:
            return (
                f"事项名称过长（上限 {MAX_EVENT_TEXT_LENGTH} 字），本次没有写入；"
                "请换一个更短的名称再试一次。"
            )

        try:
            month_value = int(month)
            day_value = int(day)
        except (TypeError, ValueError):
            return "月份或日期不是整数，本次没有写入。"
        if not valid_month_day(month_value, day_value):
            return (
                f"{month_value} 月 {day_value} 日不是合法日期，本次没有写入；"
                "请确认该月是否真有这一天。"
            )

        now = self._now()
        repeat_yearly = self._parse_bool(yearly, default=True)
        year_value = self._resolve_year(year, now, required=not repeat_yearly)
        if year_value is None:
            return "只在这一年发生的事项需要指定年份，本次没有写入。"

        existing = self._find_event(month_value, day_value, title)
        if existing is not None and existing.get("repeat") == (-1 if repeat_yearly else 0):
            return f"「{title}」这条已经记过了（{'每年重复' if repeat_yearly else '仅当年'}），本次没有重复写入。"
        if existing is not None:
            logger.debug(
                f"{tag(event)} 日历工具：同月同日同名事项已存在但档位不同，按新档位追加"
            )

        event_dict = self.calendar_manager.add_event(
            {
                "text": title,
                "month": month_value,
                "day": day_value,
                "year": year_value,
                "repeat": -1 if repeat_yearly else 0,
            }
        )
        if event_dict is None:
            logger.warning(
                f"{tag(event)} ⚠️ 日历工具写入失败：month={month_value} day={day_value} "
                f"repeat={'yearly' if repeat_yearly else 'once'}"
            )
            return "写入失败（可能已达事项上限或存储不可写），本次没有记下；不要重复调用。"

        rule = "每年重复" if repeat_yearly else "仅当年"
        return f"已记下：{year_value} 年 {month_value} 月 {day_value} 日 · {title} · {rule}"

    # ==================== 内部 ====================

    @staticmethod
    def _parse_bool(value: Any, *, default: bool) -> bool:
        """工具参数可能是 "false"/"0"/"no" 这类字符串，直接 bool() 会判成 True。"""
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"false", "0", "no", "off", "否"}:
            return False
        if text in {"true", "1", "yes", "on", "是"}:
            return True
        return default

    @staticmethod
    def _resolve_year(value: Any, now: datetime.datetime, *, required: bool) -> int | None:
        if value in (None, ""):
            return None if required else now.year
        try:
            year_value = int(value)
        except (TypeError, ValueError):
            if required:
                return None
            logger.debug(f"{tag()} 日历工具：年份不可解析（{value!r}），按当年 {now.year} 处理")
            return now.year
        if not (MIN_YEAR <= year_value <= MAX_YEAR):
            if required:
                return None
            logger.debug(f"{tag()} 日历工具：年份 {year_value} 越界，按当年 {now.year} 处理")
            return now.year
        return year_value

    def _find_event(self, month: int, day: int, title: str) -> dict | None:
        try:
            events = self.calendar_manager.store.events
        except Exception as exc:
            logger.debug(f"{tag()} 日历工具：读取既有事项失败（{type(exc).__name__}），跳过查重")
            return None
        for item in events or []:
            if not isinstance(item, dict):
                continue
            if (
                item.get("month") == month
                and item.get("day") == day
                and str(item.get("text", "")).strip() == title
            ):
                return item
        return None
