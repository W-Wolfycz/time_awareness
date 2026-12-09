"""services/adaptive_policy.py 的配置解析、生效策略与并发闸门测试。"""

import asyncio

from time_awareness.services.adaptive_policy import (
    AdaptiveConcurrencyGate,
    AdaptiveGenerationPolicy,
)


def _policy(adaptive=None, runtime=None, ai_daily=None):
    """构造配置并解析策略；adaptive 落到 ai_daily.adaptive，ai_daily 用于旧键场景。"""
    daily_ai = dict(ai_daily or {})
    if adaptive is not None:
        daily_ai["adaptive"] = adaptive
    config = {"daily_schedule": {"ai_daily": daily_ai}}
    if runtime is not None:
        config["runtime"] = runtime
    return AdaptiveGenerationPolicy.from_config(config)


def test_from_config():
    """测 services/adaptive_policy.py:55 `AdaptiveGenerationPolicy.from_config`。

    改错会怎样：钳制失效时越界值直接进上游——候选数 99 就是 99 次 LLM 调用、并发上限 100
    会把上游打满，日志与界面照常显示，只有账单和限流报错能看出来。
    覆盖分支：自适应字段钳制（recent_days/candidate_count/candidate_selection）、
    `_global_concurrency` 的 0/空/超限/负数、`runtime.llm_max_attempts` 透传与上限 5、
    0 与负数收敛到 0。
    """
    # 场景1：自适应字段钳制到合法区间或回退默认值
    assert _policy({"recent_days": 0}).use_recent_schedules is False, "场景1: recent_days=0 关闭近期日程"
    assert _policy({"candidate_count": 99}).candidate_count == 5, "场景1: 候选数上限钳到 5"
    assert _policy({"candidate_count": 0}).candidate_count == 1, "场景1: 候选数下限钳到 1"
    assert _policy({"candidate_selection": "x"}).candidate_selection == "heuristic", (
        "场景1: 未知评选方式回退 heuristic"
    )

    # 场景2：全局并发只认 runtime.llm_max_concurrency，钳制到 1–4
    assert _policy({}, runtime={"llm_max_concurrency": 3}).max_concurrent_llm == 3, (
        "场景2: 合法值透传"
    )
    assert (
        _policy({"max_concurrent_llm": 4}, runtime={"llm_max_concurrency": 0}).max_concurrent_llm
        == 1
    ), "场景2: 0 按 1，旧键 adaptive.max_concurrent_llm 已无回退"
    assert _policy({}, runtime={"llm_max_concurrency": 100}).max_concurrent_llm == 4, (
        "场景2: 超限钳到 4"
    )
    assert _policy({}, runtime={"llm_max_concurrency": ""}).max_concurrent_llm == 1, (
        "场景2: 空串按 1"
    )
    assert _policy({}, runtime={"llm_max_concurrency": -2}).max_concurrent_llm == 1, (
        "场景2: 负数按 1"
    )

    # 场景3：重试次数只认 runtime.llm_max_attempts，0 = 跟随 AstrBot 默认策略
    assert _policy(ai_daily={"max_attempts": 4}).max_attempts == 3, (
        "场景3: 旧键 ai_daily.max_attempts 已无回退，走默认 3"
    )
    assert _policy({}, runtime={"llm_max_attempts": 2}).max_attempts == 2, "场景3: runtime 值透传"
    both = _policy(ai_daily={"max_attempts": 4}, runtime={"llm_max_attempts": 2})
    assert both.max_attempts == 2, "场景3: 两处都配时以 runtime 为准"
    assert _policy({}, runtime={"llm_max_attempts": 99}).max_attempts == 5, "场景3: 上限钳到 5"
    assert _policy({}, runtime={"llm_max_attempts": 0}).max_attempts == 0, (
        "场景3: 0 交给 AstrBot 默认策略"
    )
    assert _policy({}, runtime={"llm_max_attempts": -3}).max_attempts == 0, "场景3: 负数收敛到 0"


def test_acquire_wait():
    """测 services/adaptive_policy.py:162 `AdaptiveConcurrencyGate.acquire_wait`。

    改错会怎样：队列退化成"拿不到就放弃"或直接返回布尔时，调用方把失败当成功继续跑，
    并发上限静默失效（上游被并行打满），或本应排队的生成被静默跳过。
    覆盖分支：容量 3 占满后阻塞、释放一个立刻放行；容量 1 时同样阻塞；返回值是 None。
    """

    async def scenario():
        # 场景1：容量 3 占满后新请求必须等待，释放一个立刻放行
        gate = AdaptiveConcurrencyGate(max_concurrent=3)
        for _ in range(3):
            await gate.acquire_wait(3)
        blocked = asyncio.create_task(gate.acquire_wait(3))
        await asyncio.sleep(0.05)
        assert not blocked.done(), "场景1: 容量占满时 acquire_wait 必须阻塞"
        await gate.release()
        assert await asyncio.wait_for(blocked, 1) is None, "场景1: acquire_wait 不返回布尔"

        # 场景2：容量 1 时队列不设超时，拿不到槽位就一直等
        single = AdaptiveConcurrencyGate(max_concurrent=1)
        await single.acquire_wait(1)
        waiter = asyncio.create_task(single.acquire_wait(1))
        await asyncio.sleep(0.05)
        assert not waiter.done(), "场景2: 容量 1 占满时必须继续等，不能立刻放弃"
        await single.release()
        assert await asyncio.wait_for(waiter, 1) is None, "场景2: acquire_wait 不返回布尔"

    asyncio.run(scenario())


def test_effective():
    """测 services/adaptive_policy.py:114 `effective` 与 :130 `effective_judge`。

    改错会怎样：用户关掉自适应总开关后仍按 3 候选打三次上游、仍去调 LLM 评选，日志与界面
    全正常（策略看起来"已关闭"），只有账单能看出来。
    覆盖分支：enabled=false 时候选数/评选方式/近期日程/状态延续全部打回默认、只保留
    max_concurrent_llm 与 max_attempts；enabled=true 时原样透传（同一个对象）；
    effective_judge 在关闭时与单候选时为 False。
    """
    disabled = _policy(
        {
            "enabled": False,
            "candidate_count": 3,
            "candidate_selection": "llm",
            "recent_days": 7,
            "state_continuity_enabled": True,
        },
        runtime={"llm_max_concurrency": 2, "llm_max_attempts": 4},
    )
    assert disabled.candidate_count == 3 and disabled.candidate_selection == "llm", (
        "前置: 解析结果本身保留了残留子配置"
    )
    effective = disabled.effective()
    assert effective.candidate_count == 1, "场景1: 总开关关闭时候选数打回默认 1"
    assert effective.candidate_selection == "heuristic", "场景1: 关闭时评选方式打回 heuristic"
    assert effective.use_recent_schedules is False, "场景1: 关闭时不得读取最近日程"
    assert effective.recent_days == 0, "场景1: 关闭时 recent_days 打回 0"
    assert effective.state_continuity_enabled is False, "场景1: 关闭时不得启用状态延续"
    assert effective.max_concurrent_llm == 2, "场景1: 全局并发上限不随总开关关闭"
    assert effective.max_attempts == 4, "场景1: 重试次数不随总开关关闭"
    assert disabled.effective_candidate_count == 1, "场景1: 实际生效候选数为 1"
    assert disabled.effective_judge is False, "场景1: 关闭时不得调 LLM 评选"

    enabled = _policy({"enabled": True, "candidate_count": 3, "candidate_selection": "llm"})
    assert enabled.effective() is enabled, "场景2: 开启时原样透传（同一个对象）"
    assert enabled.effective_candidate_count == 3, "场景2: 开启时候选数原样生效"
    assert enabled.effective_judge is True, "场景2: 多候选 + llm 评选才启用评选"
