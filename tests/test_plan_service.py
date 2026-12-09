"""服务层「取数规则 + 排队闸门」测试：计划/已过各取哪一层、未来日走哪份静态、限速与补天循环。

断言的是规则本身（来源选择 + 已执行排除 + 限速闸门），用对照场景而不是单一样例：
同一个 now，分别给「有快照」「无快照」「快照里静态副本过期」三种输入。
"""

import asyncio
import datetime

from time_awareness.core.daily_schedule_store import DailyScheduleSnapshotStore
from time_awareness.services.adaptive_policy import AdaptiveGenerationPolicy
from time_awareness.services.daily_schedule_generation import (
    PROMPT_REVISION,
    GeneratedDailySchedule,
)
from time_awareness.services.daily_schedule_service import (
    GENERATION_RETRY_GAP_MINUTES,
    DailyScheduleService,
)
from time_awareness.tests._shared import FakeContext

NOW = datetime.datetime(2026, 10, 20, 10, 0, tzinfo=datetime.timezone.utc)
TODAY = NOW.date()
TOMORROW = TODAY + datetime.timedelta(days=1)
SESSION = "aiocqhttp:GroupMessage:10001"
PERSONA_ID = "persona_demo"
STATIC_TEMPLATES = [{"name": "晨会", "start_time": "08:00", "end_time": "09:00"}]


class _FakeTime:
    def __init__(self, now):
        self._now = now

    def now(self):
        return self._now


async def _resolver(context, session, event=None):
    return PERSONA_ID, None


def _config(horizon=24, templates=None, enabled=True):
    return {
        "daily_schedule": {
            "enable_schedule": True,
            "ai_daily": {"enabled": enabled, "plan_horizon_hours": horizon},
            "schedule_templates": list(templates or []),
        }
    }


def _snapshot(
    persona_hash,
    day,
    *,
    executed=(),
    ai=(),
    static=(),
    user=(),
    executed_until="00:00",
    prompt_revision=PROMPT_REVISION,
):
    return {
        "persona_hash": persona_hash,
        "local_date": day.isoformat(),
        "timezone": "UTC",
        "snapshot_id": f"snap-{day.isoformat()}",
        "status": "ready",
        "source": "ai",
        "generated_at": f"{day.isoformat()}T00:05:00+00:00",
        "prompt_revision": prompt_revision,
        "executed_until": executed_until,
        "executed_slots": [dict(slot) for slot in executed],
        "ai_slots": [dict(slot) for slot in ai],
        "user_slots": [dict(slot) for slot in user],
        "static_slots": [dict(slot) for slot in static],
        "boundary_state": None,
        "slots": [],
    }


async def _service(tmp_path, config, *, generation_service=None):
    store = DailyScheduleSnapshotStore(str(tmp_path))
    store.load()
    service = DailyScheduleService(
        context=FakeContext(),
        config=config,
        store=store,
        time_context=_FakeTime(NOW),
        persona_resolver=_resolver,
        generation_service=generation_service,
    )
    await service.register_session_async(SESSION, trigger=False)
    return service, store


def test_plan_summary(tmp_path):
    """plan_summary（services/daily_schedule_service.py:533）走 _plan_slots_for_day:552 →
    _unexecuted_slots_for_day:570；已过摘要由 done_summary:518 承担。

    改错会怎样：把已执行层也列进计划，模型会重复「安排」已经发生的事；未来日若读快照里的静态副本，
    用户改过静态作息后计划仍是旧副本（且没有任何报错）；没有快照却返回空，模型会以为那天「未规划」。
    覆盖分支：今天=未执行层（executed 不进计划、done 只取 executed）/ 明天有快照时静态取当前配置 /
    明天无快照时静态模板兜底。
    """

    async def scenario(name, *, horizon=24, with_tomorrow_snapshot):
        service, store = await _service(
            tmp_path / name, _config(horizon=horizon, templates=STATIC_TEMPLATES)
        )
        persona_hash = service._identity_for(SESSION)
        store.save_ready(
            _snapshot(
                persona_hash,
                TODAY,
                executed=[{"name": "早饭", "start": "07:00", "end": "08:00", "state": "在吃"}],
                ai=[{"name": "开会", "start": "14:00", "end": "15:00", "state": "在开会"}],
            ),
            retention_days=30,
            today=TODAY,
        )
        if with_tomorrow_snapshot:
            store.save_ready(
                _snapshot(
                    persona_hash,
                    TOMORROW,
                    ai=[{"name": "排练", "start": "14:00", "end": "15:00", "state": "在排练"}],
                    static=[],  # 快照里的静态副本是空的（生成时还没有晨会）
                ),
                retention_days=30,
                today=TODAY,
            )
        plan = service.plan_summary(SESSION, now=NOW)
        done = service.done_summary(SESSION, now=NOW)
        return plan or "", done or ""

    plan, done = asyncio.run(scenario("no-tomorrow", with_tomorrow_snapshot=False))
    # 未执行才进计划，已执行的段不能出现在计划里
    assert "14:00-15:00 开会" in plan and "早饭" not in plan, (
        "场景1: 计划只取未执行层，已执行的早饭不得出现"
    )
    # 已过只取 executed
    assert "07:00-08:00 早饭" in done and "开会" not in done, (
        "场景1: done_summary 只取 executed 层，未执行的会议不得计入已过"
    )
    # 明天没有快照 → 静态模板兜底（日程是拼出来的，不是"未规划"）
    assert "明天" in plan and "08:00-09:00 晨会" in plan, (
        "场景2: 明天无快照时必须用静态模板兜底，而不是留空"
    )

    plan, _done = asyncio.run(
        scenario("with-tomorrow", horizon=48, with_tomorrow_snapshot=True)
    )
    # 只看"明天"那一段：今天的静态兜底也会出现晨会，整体 in 会被它蒙混过去
    tomorrow_part = plan.split("明天", 1)[-1].split("后天", 1)[0]
    assert "14:00-15:00 排练" in tomorrow_part, "场景3: 明天快照里的 AI 层应出现在明天段"
    assert "08:00-09:00 晨会" in tomorrow_part, (
        "场景3: 明天有快照时静态仍取当前配置（快照里的旧副本不得回放）"
    )


def test_horizon_increase_fills_missing_days_once(tmp_path, monkeypatch):
    """watch_plan_horizon（services/daily_schedule_service.py:1263）→ _fill_missing_days:1281。

    改错会怎样：窗口调大后不立刻补天，新窗口的前几天就一直是「（未规划）」直到下一次定时触发；
    每轮都视作变更则反复重跑同样的补天（白烧生成调用，还会把用户层反复覆盖）。
    覆盖分支：窗口未变化不补 / 调大后按新窗口天数补齐 / 补完后窗口再未变化不再重跑。
    """
    config = _config(horizon=24)

    async def scenario():
        service, _ = await _service(tmp_path, config)
        seen = []

        async def fake_queue(*, target_date=None):
            seen.append(target_date)
            return 1

        monkeypatch.setattr(service, "queue_known_profiles", fake_queue)
        service._observed_horizon = 24          # 启动时观察到的窗口
        config["daily_schedule"]["ai_daily"]["plan_horizon_hours"] = 48
        service.watch_plan_horizon()            # 调大 → 补 3 天
        await asyncio.sleep(0)
        filled = list(seen)
        seen.clear()
        service.watch_plan_horizon()            # 窗口未变 → 不再补
        await asyncio.sleep(0)
        return filled, list(seen)

    filled, repeated = asyncio.run(scenario())
    assert filled == [TODAY, TOMORROW, TODAY + datetime.timedelta(days=2)], (
        "场景1: 窗口调大后必须补齐新窗口的三天"
    )
    assert repeated == [], "场景2: 窗口未变时不得重复补天"


def test_queue_known_profiles(tmp_path):
    """queue_known_profiles（services/daily_schedule_service.py:741）：扫描直接排队 queue_generation。

    改错会怎样：扫描也吃消息路径的 30 分钟限速（:760 的 throttle=False 被删）→ 窗口覆盖失灵，
    未来几天的快照永远补不上，而日志里只有一条 debug，外部看不出断档。
    覆盖分支：目标日已有失败记录仍排队（未来日未过完）/ 目标日今天且消息路径刚限速过，扫描仍照排。
    """

    async def scenario():
        service, store = await _service(tmp_path, _config(horizon=48))
        persona_hash = service._identity_for(SESSION)
        store.record_failure(
            persona_hash=persona_hash,
            local_date=TOMORROW,
            failed_at=(NOW - datetime.timedelta(minutes=5)).isoformat(),
            error_type="llm_error",
            retention_days=30,
            today=TODAY,
            timezone="UTC",
            detail="Request timed out.",
        )
        future = await service.queue_known_profiles(target_date=TOMORROW)
        await service._wait_pending_generations()
        from_message = service.queue_generation(SESSION, target_date=TODAY)
        await service._wait_pending_generations()
        # 同一目标日、几分钟内：消息路径已受限速，扫描仍须照排
        from_scan = await service.queue_known_profiles(target_date=TODAY)
        await service._wait_pending_generations()
        return future, from_message, from_scan

    future, from_message, from_scan = asyncio.run(scenario())
    assert future >= 1, "场景1: 未来日即使上次失败，定时扫描也必须重新排队"
    assert from_message is True, "场景2: 消息路径首次触发应排队"
    assert from_scan >= 1, "场景2: 扫描不得受消息路径限速影响（throttle=False）"


def test_queue_generation(tmp_path):
    """queue_generation（services/daily_schedule_service.py:641）：_attempt_at 限速是消息路径的唯一闸门。

    改错会怎样：闸门失效则每条消息都打一次上游（配额与成本失控）；闸门写成"有记录就跳过"则当天
    永远不再重试（_attempt_at 全仓只在 :686 读、:718-722 写，没有第二处兜底）。
    覆盖分支：已有失败记录仍排队（失败记录不参与判定）/ 首次 True / 窗内 False /
    过 GENERATION_RETRY_GAP_MINUTES 后 True / 过去日期 False。
    """

    async def scenario():
        service, store = await _service(tmp_path, _config())
        persona_hash = service._identity_for(SESSION)
        key = service.store.snapshot_key(persona_hash, TODAY, "UTC")
        store.record_failure(
            persona_hash=persona_hash,
            local_date=TODAY,
            failed_at=(NOW - datetime.timedelta(minutes=5)).isoformat(),
            error_type="llm_error",
            retention_days=30,
            today=TODAY,
            timezone="UTC",
        )
        first = service.queue_generation(SESSION, target_date=TODAY)
        await service._wait_pending_generations()
        second = service.queue_generation(SESSION, target_date=TODAY)
        service.time_context._now = NOW + datetime.timedelta(
            minutes=GENERATION_RETRY_GAP_MINUTES + 1
        )
        third = service.queue_generation(SESSION, target_date=TODAY)
        await service._wait_pending_generations()
        past = service.queue_generation(SESSION, target_date=TODAY - datetime.timedelta(days=1))
        return first, second, third, past, sorted(service._attempt_at), key

    first, second, third, past, attempt_keys, key = asyncio.run(scenario())
    assert first is True, "场景1: 已有失败记录（不参与判定）也必须重新排队"
    assert second is False, "场景2: 限速窗口内不再打上游"
    assert third is True, "场景3: 过窗后必须重新尝试"
    assert past is False, "场景4: 过去的日期没有补生成的意义"
    assert attempt_keys == [key], "场景5: 限速表只按 persona/date/tz 一个键累积，不得按会话膨胀"


def test_scan_targets_follow_generation_mode(tmp_path):
    """_scan_target_dates（services/daily_schedule_service.py:1213）与 _parse_generation_time:1199。

    改错会怎样：丢掉 generation_time 的 ``-`` 偏移 → 今天被重复生成、明天永远缺快照（计划断档）；
    非法值不回落 00:05 则扫描时刻漂移，预生成天数与触发日对不上。
    覆盖分支：``-23:30``（次日起）/ ``00:05``（当天起）/ 非法值回落 00:05（当天起，天数不变）。
    """

    async def scenario(generation_time):
        config = _config()
        config["daily_schedule"]["ai_daily"]["generation_time"] = generation_time
        suffix = generation_time.replace(":", "").replace("-", "m")
        service, _store = await _service(tmp_path / suffix, config)
        return service._scan_target_dates(NOW)

    prefetch = asyncio.run(scenario("-23:30"))
    same_day = asyncio.run(scenario("00:05"))
    invalid = asyncio.run(scenario("bogus"))
    assert prefetch[0] == TOMORROW, "场景1: -HH:MM 应从明天起（今天由昨天那轮负责）"
    assert same_day[0] == TODAY, "场景2: HH:MM 应从当天起"
    assert len(prefetch) == len(same_day), "场景3: 偏移不改变预生成天数"
    assert invalid == same_day, "场景4: generation_time 非法时必须回落 00:05（当天起）"


def test_message_entry_is_throttled_and_targets_today(tmp_path):
    """register_session_async（services/daily_schedule_service.py:317）：真实消息入口只补今天。

    改错会怎样：入口改为按未来日排队会天天把整窗口重打一遍；漏掉 queue_generation 则消息来了也不生成，
    只有在下一轮定时扫描前都看不到当天日程（且没有任何报错）。
    覆盖分支：两次连续触发都返回注册成功 / target_date 恒为今天（_attempt_at 只有一个键）/
    第二次被限速后没有新任务。
    """

    async def scenario():
        service, _store = await _service(tmp_path, _config())
        first = await service.register_session_async(SESSION, trigger=True)
        await service._wait_pending_generations()
        keys_after_first = len(service._attempt_at)
        second = await service.register_session_async(SESSION, trigger=True)
        tasks_before_wait = dict(service._tasks)
        await service._wait_pending_generations()
        return first, second, keys_after_first, tasks_before_wait, service

    first, second, keys_after_first, tasks_before_wait, service = asyncio.run(scenario())
    assert first and second, "场景1: 两次都注册成功"
    assert keys_after_first == 1, "场景2: target_date 恒为今天"
    assert tasks_before_wait == {}, "场景3: 第二次被限速，没有新任务"
    assert list(service._attempt_at) == [
        f"{service._identity_for(SESSION)}:{TODAY.isoformat()}:UTC"
    ], "场景4: 限速键必须是 persona:date:tz"


def test_generate_for_session(tmp_path):
    """generate_for_session（services/daily_schedule_service.py:777）：用户层与落盘结果的判定。

    改错会怎样：force 漏清用户层会让 /schedule regenerate 静默留着用户手改的时段（AI 生成被覆盖却报成功）；
    save_ready 失败被当成成功，就是「生成了但没落盘」记成 ready——用户永远看不到日程，也没有失败记录。
    覆盖分支：非 force 保留 user_slots（走 advance_executed 的旧快照）/ force=True 清空用户层（:908）/
    已有可用快照走 reused 早返回（:841）/ save_ready 返回 False 时返回 persistence_error（:923-933）。
    """

    class _FakeGeneration:
        """生成器桩：产出固定时段并记录调用次数（不建 provider）。"""

        def __init__(self):
            self.calls = 0

        async def policy(self):
            return AdaptiveGenerationPolicy()

        def max_slots(self):
            return 12

        def set_persona_summary_service(self, service):
            pass

        async def generate(self, **_kwargs):
            self.calls += 1
            return GeneratedDailySchedule(
                slots=[{"name": "开会", "start": "14:00", "end": "15:00", "state": "在开会"}],
                source="ai",
                provider_id="provider_demo",
            )

    async def scenario(name, *, force=False, existing=None, save_ok=True):
        store = DailyScheduleSnapshotStore(str(tmp_path / name))
        store.load()
        fake = _FakeGeneration()
        service = DailyScheduleService(
            context=FakeContext(),
            config=_config(),
            store=store,
            time_context=_FakeTime(NOW),
            persona_resolver=_resolver,
            generation_service=fake,
        )
        await service.register_session_async(SESSION, trigger=False)
        persona_hash = service._identity_for(SESSION)
        if existing is not None:
            store.save_ready(
                _snapshot(persona_hash, TODAY, **existing), retention_days=30, today=TODAY
            )
        if not save_ok:
            store.save_ready = lambda *_args, **_kwargs: False
        result = await service.generate_for_session(SESSION, force=force)
        saved = store.get(persona_hash, TODAY, "UTC")
        failure = store.get_failure(persona_hash, TODAY, "UTC")
        return result, fake.calls, saved, failure

    # 旧快照（prompt_revision 过期 → 不可复用）带着用户手改的时段
    stale_user = {
        "executed_until": "09:00",
        "user": [{"name": "加班", "start": "20:00", "end": "21:00", "state": "在加班"}],
        "prompt_revision": "p_demo_stale",
    }
    kept, _calls, saved, _failure = asyncio.run(scenario("keep-user", existing=stale_user))
    assert kept.success, "场景1: 非 force 补生成应成功"
    assert [slot["name"] for slot in saved["user_slots"]] == [
        "加班"
    ], "场景1: 非 force 补生成必须保留用户手改的时段"

    cleared, _calls, saved, _failure = asyncio.run(
        scenario("force", force=True, existing=stale_user)
    )
    assert cleared.success, "场景2: force 重生成应成功"
    assert saved["user_slots"] == [], "场景2: force=True 必须清空用户层（/schedule regenerate 语义）"

    reused_result, reused_calls, _saved, _failure = asyncio.run(scenario("reused", existing={}))
    assert reused_result.success and reused_result.reused is True, "场景3: 快照可用时应走 reused 早返回"
    assert reused_calls == 0, "场景3: 快照可用时不得再打上游"

    failed, _calls, saved, failure = asyncio.run(scenario("persist", save_ok=False))
    assert failed.success is False and failed.error_type == "persistence_error", (
        "场景4: 落盘失败必须返回 persistence_error，不得记成成功"
    )
    assert failed.retryable is True, "场景4: 落盘失败可重试（下一轮扫描要能补上）"
    assert saved is None, "场景4: 落盘失败不得留下半成品快照"
    assert failure is not None and failure["error_type"] == "persistence_error", (
        "场景4: 落盘失败必须写进失败记录，供用户/运维看见"
    )


def test_run_daily_loop(tmp_path, monkeypatch):
    """run_daily_loop（services/daily_schedule_service.py:1227）：一轮补满窗口天数，异常后退避继续。

    改错会怎样：少补一天计划就断档；异常直接跳出循环则窗口永久不补，而唯一的痕迹只有日志——
    :1245-1261 的 60s 退避与「下一轮继续」一旦删掉，外部完全观察不到「今天没有生成」。
    覆盖分支：正常一轮按 _scan_target_dates 逐日排队（今天 + 明天）/ 扫描抛异常后 60s 退避、
    下一轮仍继续排队 / CancelledError 正常退出。
    """

    async def scenario():
        service, _store = await _service(tmp_path, _config(horizon=24))
        seen = []
        sleeps = []
        calls = {"scan": 0}

        async def fake_queue(*, target_date=None):
            calls["scan"] += 1
            if calls["scan"] == 3:
                raise RuntimeError("boom")
            seen.append(target_date)
            return 0

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 5:
                raise asyncio.CancelledError

        monkeypatch.setattr(service, "queue_known_profiles", fake_queue)
        service._sleep = fake_sleep
        await service.run_daily_loop()
        return seen, sleeps

    seen, sleeps = asyncio.run(scenario())
    assert seen[:2] == [TODAY, TOMORROW], "场景1: 24h 窗口一轮应补 2 天（今天 + 明天）"
    assert seen[-2:] == [TODAY, TOMORROW], "场景2: 异常后下一轮仍按同样目标日排队"
    assert 60.0 in sleeps, "场景2: 异常后必须短暂退避（60s）再继续"


def test_snapshot_usable(tmp_path):
    """_snapshot_usable（services/daily_schedule_service.py:448）的复用条件。

    改错会怎样：条件放宽后，换过提示词版本的旧快照、别的 Persona 或别的时区的快照都会被当成可用，
    表现为「日程内容像是没生效 / 串了别人的日程」，而日志只会说「快照已可用」。
    覆盖分支：ready 全匹配 / prompt_revision 失配 / persona 失配 / 日期失配 / 时区失配 / status 非 ready / None。
    """

    async def scenario():
        service, _store = await _service(tmp_path, _config())
        persona_hash = service._identity_for(SESSION)
        good = _snapshot(persona_hash, TODAY)
        cases = {
            "全匹配": (good, True),
            "revision 失配": ({**good, "prompt_revision": "0"}, False),
            "persona 失配": ({**good, "persona_hash": "persona_other"}, False),
            "日期失配": ({**good, "local_date": TOMORROW.isoformat()}, False),
            "时区失配": ({**good, "timezone": "Asia/Tokyo"}, False),
            "status 非 ready": ({**good, "status": "failed"}, False),
            "None": (None, False),
        }
        return service, persona_hash, cases

    service, persona_hash, cases = asyncio.run(scenario())
    for label, (snapshot, expected) in cases.items():
        got = service._snapshot_usable(snapshot, NOW, persona_hash)
        assert got is expected, f"场景「{label}」期望 {expected}，实际 {got}"
