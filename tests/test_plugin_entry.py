"""插件类入口与事件分支：inject_time_context 的注入链路（静态规则 / 动态片段 / 日程工具）。"""

import asyncio

from time_awareness.tests._shared import FakeContext, FakeEvent, install_astrbot_stubs

install_astrbot_stubs()

from astrbot.api.provider import ProviderRequest  # noqa: E402
from astrbot.api.star import StarTools  # noqa: E402
from time_awareness.constants import DEFAULT_TIME_GUIDANCE_PROMPT  # noqa: E402
from time_awareness.main import TimeAwarenessPlugin  # noqa: E402

GROUP_1 = "aiocqhttp:GroupMessage:10001"
GROUP_2 = "aiocqhttp:GroupMessage:20002"


def _config(*, guidance=True, schedule=False, calendar_write=False):
    daily_schedule = {"enable_schedule": schedule}
    if schedule:
        daily_schedule["ai_daily"] = {"enabled": True, "allow_ai_edit": True}
    calendar = {"builtin_event_categories": []}
    if calendar_write:
        calendar.update({"enable_calendar": True, "allow_ai_write": True})
    return {
        "daily_schedule": daily_schedule,
        "time_awareness": {"time_guidance_enabled": guidance, "time_sensors": []},
        "calendar": calendar,
    }


def test_inject_time_context(tmp_path, monkeypatch):
    """inject_time_context（main.py:280）：静态规则进 system_prompt、动态片段按轮追加、日程工具按配置注入。

    改错会怎样：静态规则不幂等会让 prompt 前缀缓存每轮失效（成本翻倍且旧文本越滚越长）；
    日程工具漏注入模型就没有改写能力，而关掉时笺总开关后仍注入，模型会在看不到时间上下文时改日程。
    覆盖分支：静态规则幂等 + 动态片段每次追加 / 日程不可用不注入工具 / 开启后注入且 handler 透传 /
    日历写入开关决定 calendar_event 工具是否注入且参数透传 / 时笺总开关关闭不注入——
    initialize+terminate 与 _record_ai_sent_time（:385「命令消息不记录」）留作接线证据。
    """
    monkeypatch.setattr(StarTools, "get_data_dir", staticmethod(lambda name: str(tmp_path)))

    async def scenario():
        off_schedule = TimeAwarenessPlugin(FakeContext(), _config())
        await off_schedule.initialize()
        try:
            event = FakeEvent(unified_msg_origin=GROUP_1, message_str="你好")
            req = ProviderRequest(system_prompt="", extra_user_content_parts=[])
            await off_schedule.inject_time_context(event, req)
            assert req.system_prompt == DEFAULT_TIME_GUIDANCE_PROMPT, (
                "场景1: 静态时间规则应整段进 system_prompt"
            )
            assert len(req.extra_user_content_parts) == 1, "场景1: 每轮应追加一段动态临时片段"
            assert "<SCHEDULE_STATE>" in req.extra_user_content_parts[0].text, (
                "场景1: 动态片段应带日程状态标记块"
            )

            # 静态规则幂等，动态临时片段每次追加
            await off_schedule.inject_time_context(event, req)
            assert req.system_prompt.count(DEFAULT_TIME_GUIDANCE_PROMPT) == 1, (
                "场景2: 静态规则必须幂等（重复注入不得叠加）"
            )
            assert len(req.extra_user_content_parts) == 2, "场景2: 动态片段每轮都要追加"

            # 日程不可用（enable_schedule=false）→ 不注入工具
            assert req.func_tool is None or req.func_tool.get_tool("daily_schedule") is None, (
                "场景3: 日程不可用时不得注册 daily_schedule 工具"
            )

            await off_schedule._record_ai_sent_time(
                FakeEvent(unified_msg_origin=GROUP_1, message_str="回复")
            )
            assert off_schedule.last_chat_tracker._sessions[GROUP_1]["ai"], (
                "场景4: 普通回复应记录 ai 发送时间"
            )
            await off_schedule._record_ai_sent_time(
                FakeEvent(unified_msg_origin=GROUP_2, message_str="/x")
            )
            assert GROUP_2 not in off_schedule.last_chat_tracker._sessions, (
                "场景4: 命令消息不得记录发送时间"
            )
        finally:
            await off_schedule.terminate()

        on_schedule = TimeAwarenessPlugin(FakeContext(), _config(schedule=True))
        await on_schedule.initialize()
        try:
            assert on_schedule.daily_schedule_service.enabled() is True, (
                "场景5: 配置开启后日程服务应可用"
            )
            req = ProviderRequest(system_prompt="", extra_user_content_parts=[])
            await on_schedule.inject_time_context(
                FakeEvent(unified_msg_origin=GROUP_1, message_str="你好"), req
            )
            tool = req.func_tool.get_tool("daily_schedule") if req.func_tool else None
            assert tool is not None and callable(tool.handler), (
                "场景5: 日程可用时必须注入带 handler 的 daily_schedule 工具"
            )

            # handler 透传：工具参数真的到达服务层（不是被吞掉或错位）
            event = FakeEvent(unified_msg_origin=GROUP_1, message_str="你好")
            assert "action 非法" in await on_schedule._handle_schedule_tool(event, action="bogus"), (
                "场景5: 非法 action 应原样透传到服务层并返回可读结果"
            )
            assert "过去的日期" in await on_schedule._handle_schedule_tool(
                event, action="add", date="昨天", name="x", start="19:00", end="20:00", state="y"
            ), "场景5: add 的 date 参数应透传到服务层（过去日期被拒绝）"
        finally:
            await on_schedule.terminate()

        # 日历写入开关：开启才注入 calendar_event，且参数直达服务层
        calendar_on = TimeAwarenessPlugin(
            FakeContext(), _config(calendar_write=True)
        )
        await calendar_on.initialize()
        try:
            req = ProviderRequest(system_prompt="", extra_user_content_parts=[])
            await calendar_on.inject_time_context(
                FakeEvent(unified_msg_origin=GROUP_1, message_str="你好"), req
            )
            tool = req.func_tool.get_tool("calendar_event") if req.func_tool else None
            assert tool is not None and callable(tool.handler), (
                "场景7: 开启日历写入时必须注入 calendar_event 工具"
            )
            event = FakeEvent(unified_msg_origin=GROUP_1, message_str="记住这个日子")
            rejected = await calendar_on._handle_calendar_tool(
                event, text="不存在的日子", month=4, day=31, yearly=True
            )
            assert "不是合法日期" in rejected, (
                "场景7: 参数应透传到服务层（4 月 31 日被拒绝）"
            )
            # 只给 text/month/day：yearly 缺省必须是「每年」，接线层不得塞 None 覆盖默认值
            default_call = await calendar_on._handle_calendar_tool(
                event, text="缺省年份事项", month=5, day=21
            )
            assert "每年重复" in default_call, (
                f"场景7: yearly 缺省应写入每年重复，实际：{default_call}"
            )
        finally:
            await calendar_on.terminate()

        calendar_off = TimeAwarenessPlugin(FakeContext(), _config())
        await calendar_off.initialize()
        try:
            req = ProviderRequest(system_prompt="", extra_user_content_parts=[])
            await calendar_off.inject_time_context(
                FakeEvent(unified_msg_origin=GROUP_1, message_str="你好"), req
            )
            assert req.func_tool is None or req.func_tool.get_tool("calendar_event") is None, (
                "场景8: 未开启日历写入时不得注入 calendar_event 工具"
            )
        finally:
            await calendar_off.terminate()

        # 时笺总开关关闭时不注入：模型看不到时间与日程上下文，不该改日程
        muted = TimeAwarenessPlugin(FakeContext(), _config(guidance=False, schedule=True))
        await muted.initialize()
        try:
            req = ProviderRequest(system_prompt="", extra_user_content_parts=[])
            await muted.inject_time_context(
                FakeEvent(unified_msg_origin=GROUP_1, message_str="你好"), req
            )
            assert req.func_tool is None or req.func_tool.get_tool("daily_schedule") is None, (
                "场景6: 时笺总开关关闭时不得注入日程工具"
            )
            assert req.extra_user_content_parts == [], "场景6: 总开关关闭时不得追加动态片段"
        finally:
            await muted.terminate()

    asyncio.run(scenario())
