"""插件 LLM 调用的请求参数：重试次数按配置钉住；超时交给独立的 provider 条目。

AstrBot 的超时是 provider 级配置，插件不掺和——需要更长后台超时就在 AstrBot 里单独建
一个模型提供商条目（超时时间设长），再把 ai_daily.provider_id 指过去。
"""

import asyncio
import json

from time_awareness.llm.daily_schedule_generator import (
    request_kwargs,
    evaluate_boundary,
    generate_daily_schedule,
)

VALID_JSON = json.dumps(
    [
        {"start": "00:00", "end": "06:00", "name": "睡觉", "state": "睡得很沉，翻身把被子裹紧。"},
        {"start": "06:00", "end": "08:00", "name": "起床", "state": "慢慢醒过来，先喝口水。"},
    ],
    ensure_ascii=False,
)
BOUNDARY_JSON = json.dumps({"energy": 70, "focus": 55}, ensure_ascii=False)


class _Resp:
    def __init__(self, text):
        self.completion_text = text
        self.role = "assistant"


class _Ctx:
    def __init__(self, text=VALID_JSON):
        self.text = text
        self.calls: list[dict] = []

    async def llm_generate(self, **kwargs):
        self.calls.append(kwargs)
        return _Resp(self.text)


def test_request_kwargs_pins_retries_only_when_configured():
    """测 ``request_kwargs``（llm/daily_schedule_generator.py:415）。

    改错会怎样：配了次数却漏钉 ``request_max_retries=1``，重试权悄悄回到 provider 默认策略
    （实测默认 5 次），账单和日志里的调用次数都对不上；反之在 0 上乱钉，就把「跟随 AstrBot
    默认策略」变成固定 1 次，同样是静默的行为变化。
    覆盖分支：max_attempts=2（钉住）、max_attempts=0（不钉）、缺省参数（不钉）。
    """
    assert request_kwargs(2) == {"request_max_retries": 1}, "场景1: 配了次数必须钉 1"
    assert request_kwargs(0) == {}, "场景2: 0 表示跟随 AstrBot，不许钉"
    assert request_kwargs() == {}, "场景3: 缺省参数同 0"


def test_max_attempts_reaches_llm_generate():
    """测 ``generate_daily_schedule`` / ``evaluate_boundary``
    （llm/daily_schedule_generator.py:434 / :459）。

    改错会怎样：配置值漏传到 ``llm_generate`` 时行为与 0 完全一样——重试权悄悄回到 provider
    默认策略，只有账单看得出来；两个调用点各漏一次就是两处静默放大。
    覆盖分支：生成钉住 / 边界评估钉住 / 生成缺省不钉。
    """

    async def scenario():
        ctx = _Ctx(VALID_JSON)
        await generate_daily_schedule(ctx, provider_id="m", prompt="p", max_attempts=2)
        pinned = ctx.calls[-1]

        ctx2 = _Ctx(BOUNDARY_JSON)
        await evaluate_boundary(ctx2, provider_id="m", prompt="p", max_attempts=3)
        eval_call = ctx2.calls[-1]

        ctx3 = _Ctx(VALID_JSON)
        await generate_daily_schedule(ctx3, provider_id="m", prompt="p")
        unpinned = ctx3.calls[-1]
        return pinned, eval_call, unpinned

    pinned, eval_call, unpinned = asyncio.run(scenario())
    assert pinned["request_max_retries"] == 1, "场景1: 生成必须钉住重试"
    assert eval_call["request_max_retries"] == 1, "场景2: 边界评估必须钉住重试"
    assert "request_max_retries" not in unpinned, "场景3: 默认 0 → 跟随 AstrBot"


def test_calendar_generation_retries_per_max_attempts():
    """测 ``generate_calendar_events``（llm/calendar_generator.py:85）。

    改错会怎样：重试次数没按 max_attempts 走或提前放弃，一晚上的 provider 抖动就会让
    /calendar create 直接失败（生成失败是用户可见的，但少打的那一次没人看得出来）。
    覆盖分支：首轮失败、次轮成功 → 打满 2 次并拿到事件。
    """
    from time_awareness.llm.calendar_generator import generate_calendar_events

    class _FlakyCtx:
        def __init__(self, fail_times):
            self.calls = 0
            self.fail_times = fail_times

        async def llm_generate(self, **kwargs):
            self.calls += 1
            if self.calls <= self.fail_times:
                raise RuntimeError("provider blip")
            return _Resp(
                '```json\n[{"month": 1, "day": 1, "text": "开工", "repeat": 0}]\n```'
            )

    async def scenario():
        ctx = _FlakyCtx(fail_times=1)
        events = await generate_calendar_events(
            ctx,
            provider_id="m",
            user_prompt="港区",
            system_prompt="sys",
            current_year=2026,
            max_attempts=2,
        )
        return ctx, events

    ctx, events = asyncio.run(scenario())
    assert ctx.calls == 2, "场景1: 第一次失败后必须再打一次"
    assert events and events[0]["text"] == "开工", "场景1: 第二次成功应拿到事件"
