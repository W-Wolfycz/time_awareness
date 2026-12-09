"""P0 回归：候选评选真的调 LLM 且不泄漏闸门槽位；/calendar create 拿到槽位必须归还。"""

import asyncio
import datetime
import json
import types

from time_awareness.services import daily_schedule_generation as dsg
from time_awareness.services.adaptive_policy import AdaptiveConcurrencyGate
from time_awareness.services.daily_schedule_generation import DailyScheduleGeneration

VALID_JSON = json.dumps(
    [
        {"start": "00:00", "end": "06:00", "name": "睡觉", "state": "睡得很沉，翻身把被子裹紧。"},
        {"start": "06:00", "end": "08:00", "name": "起床", "state": "慢慢醒过来，先喝口水。"},
    ],
    ensure_ascii=False,
)
JUDGE_FENCED = '```json\n{"choice": 0, "reason": "更贴合人设"}\n```'


class _Resp:
    def __init__(self, text):
        self.completion_text = text
        self.role = "assistant"


class _Ctx:
    def __init__(self, text):
        self.text = text
        self.calls: list[dict] = []

    async def llm_generate(self, **kwargs):
        self.calls.append(kwargs)
        return _Resp(self.text)


async def _no_sleep(_seconds):
    return None


def _config():
    return {
        "runtime": {"llm_max_attempts": 2, "llm_max_concurrency": 1},
        "daily_schedule": {"ai_daily": {"enabled": True, "provider_id": "m"}},
    }


def test_judge_calls_llm_and_pins_provider_retries(monkeypatch):
    """测 ``DailyScheduleGeneration._judge``（services/daily_schedule_generation.py:541）。

    改错会怎样：``except`` 分支不走 ``finally: release()`` 时槽位永不归还，并发上限 1 下
    整个插件的 LLM 调用会永久排队（跑一遍看不出异常，只是全都卡住）；漏传
    ``request_max_retries=1`` 则 provider 层自己再重试 5 次，账单与日志次数都对不上。
    覆盖分支：首轮即选中（成功路径直接返回下标）、每轮都抛异常（异常被 WARNING 记录后继续
    重试、耗尽返回 None），两路都必须归还槽位。
    """

    def make_gen():
        return DailyScheduleGeneration(
            context=_Ctx(JUDGE_FENCED),
            config=_config(),
            time_context=type(
                "T", (), {"now": staticmethod(lambda: datetime.datetime(2026, 11, 20, 0, 0))}
            )(),
            persona_resolver=None,
            sleep=_no_sleep,
        )

    async def scenario():
        gen = make_gen()
        choice, calls = await gen._judge(
            provider_id="m",
            valid=[{"slots": json.loads(VALID_JSON)}, {"slots": json.loads(VALID_JSON)}],
            prompt_hint="",
            max_concurrent_llm=1,
            max_attempts=2,
        )
        pinned = gen.context.calls[-1]["request_max_retries"]

        async def _boom(*args, **kwargs):
            raise RuntimeError("judge boom")

        monkeypatch.setattr(dsg, "select_candidate_with_llm", _boom)
        failing = make_gen()
        failed_choice, failed_calls = await failing._judge(
            provider_id="m",
            valid=[{"slots": json.loads(VALID_JSON)}],
            prompt_hint="",
            max_concurrent_llm=1,
            max_attempts=2,
        )
        return gen, choice, calls, pinned, failing, failed_choice, failed_calls

    gen, choice, calls, pinned, failing, failed_choice, failed_calls = asyncio.run(scenario())
    assert choice == 0 and calls == 1, "场景1: 首轮选中应直接返回下标 0 且只调一次"
    assert pinned == 1, "场景1: provider 层不许自己重试"
    assert gen._gate._active == 0, "场景1: 成功路径槽位未归还"
    assert failed_choice is None and failed_calls == 2, "场景2: 重试耗尽应返回 None 且打满次数"
    assert failing._gate._active == 0, "场景2: 异常路径槽位未归还（并发上限 1 时全插件哑掉）"


def test_calendar_generate(monkeypatch):
    """测 ``CalendarCommands.generate``（commands/calendar_commands.py:248）。

    改错会怎样：``held`` 在 acquire 之后漏标、或 ``finally`` 不按 held 释放，槽位就永久泄漏，
    并发上限 1 时整个插件再也拿不到配额；provider 抖动走异常路径时同样必须归还。
    覆盖分支：生成成功 → 回报导入条数；生成抛异常 → 异常向外传播，两路都要归还槽位。
    """
    from time_awareness.tests._shared import install_astrbot_stubs

    install_astrbot_stubs()
    from time_awareness.commands import calendar_commands as cc

    config = {"calendar": {"ai_generate_worldview": "港区", "ai_generate_provider_id": "m"}}

    def build(gate, manager):
        return cc.CalendarCommands(
            context=types.SimpleNamespace(),
            config=config,
            calendar_store=None,
            calendar_manager=manager,
            builtin_manager=None,
            now_provider=lambda: datetime.datetime(2026, 11, 20, 0, 0),
            enabled_builtin_categories=lambda: [],
            concurrency_gate=gate,
        )

    calls = []

    async def _fake_generate(context, **kwargs):
        calls.append(kwargs)
        return [{"month": 1, "day": 1, "text": "事项", "category": "custom"}]

    class _Manager:
        def import_events(self, events, mode="replace"):
            return len(events)

    monkeypatch.setattr(cc, "generate_calendar_events", _fake_generate)
    ok_gate = AdaptiveConcurrencyGate(max_concurrent=1)
    cmds = build(ok_gate, _Manager())

    async def success():
        return [chunk async for chunk in cmds.generate("s")]

    text = "\n".join(asyncio.run(success()))
    assert "已重新生成 1 条" in text, "场景1: 成功路径应回报导入条数"
    assert ok_gate._active == 0, "场景1: 成功路径槽位未归还"
    assert calls and calls[0]["provider_id"] == "m", "场景1: 配置里的 provider 必须传到生成器"

    async def _boom(context, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(cc, "generate_calendar_events", _boom)
    error_gate = AdaptiveConcurrencyGate(max_concurrent=1)
    broken = build(error_gate, None)

    async def failure():
        try:
            return [chunk async for chunk in broken.generate("s")]
        except RuntimeError:
            return None

    assert asyncio.run(failure()) is None, "场景2: provider 异常应原样向外传播"
    assert error_gate._active == 0, "场景2: 异常路径槽位未归还"
