"""人设预萃取的静默失效面：缓存不命中会反复烧调用、失败必须显式回退而不是空摘要冒充成功。"""

import asyncio
import json
import pathlib

import pytest

from time_awareness.core.persona_summary_store import PersonaSummaryStore
from time_awareness.llm.persona_summary import (
    SUMMARY_REVISION,
    parse_summary,
    persona_fingerprint,
)
from time_awareness.services.daily_schedule_generation import DailyScheduleGeneration
from time_awareness.services.persona_summary_service import PersonaSummaryService

PERSONA = (
    "## 0. 规则\n不要用 emoji，不要堆符号。\n"
    "## 1. 自我认知\n示例角色：夜班灯塔看守，怕热。\n"
    "## 2. 外貌\n深色外套、围巾、帆布包。\n"
    "## 3. 心理机制\n嘴硬行动派，心情不好会一个人待着。\n"
    "## 4. 话术示例\n“灯还亮着。”“别碰我的记录本。”\n"
    "## 5. 好感度\n等级 0 失望 → 等级 5 挚爱。\n"
    "## 6. 人际关系\n同事甲、岸边渔民。\n"
    "## 7. 执行约束\n不越狱、不暴露设定。\n"
)
SUMMARY_JSON = json.dumps(
    {
        "identity": "驱逐领舰",
        "place": "港区、练习场",
        "routine_anchors": ["日常在练习场练习（推断）"],
        "body": "怕热",
        "traits": ["嘴硬"],
        "interests": ["翻旧邮件"],
        "social": ["和同志酱同住"],
        "taboos": ["不能久站"],
        "concrete_props": ["沙发", "邮件"],
    },
    ensure_ascii=False,
)


class _Resp:
    def __init__(self, text, role="assistant"):
        self.completion_text = text
        self.role = role


class _Ctx:
    """记录调用次数；可切换为失败，模拟 provider 异常。"""

    def __init__(self, *, reply=SUMMARY_JSON, fail=False):
        self.calls = 0
        self.reply = reply
        self.fail = fail

    async def llm_generate(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider boom")
        return _Resp(self.reply)


def _config(*, enabled=True, provider="", max_attempts=3):
    return {
        "runtime": {"llm_max_attempts": max_attempts},
        "daily_schedule": {
            "ai_daily": {
                "enabled": True,
                "provider_id": "gen-model@none",
                "persona_summary_enabled": enabled,
                "persona_summary_provider_id": provider,
            }
        },
    }


def _service(tmp_path, ctx, **kwargs):
    store = PersonaSummaryStore(str(tmp_path))
    store.load()
    return PersonaSummaryService(context=ctx, config=_config(**kwargs), store=store), store


def test_fingerprint_ignores_surrounding_whitespace():
    """测 ``persona_fingerprint``（llm/persona_summary.py:75）。

    改错会怎样：写缓存与读缓存对「是否 strip」不一致，缓存就永不命中，每轮重新萃取一次，
    只有账单能看出来（日志里只是多几条「人设摘要已生成」）。
    覆盖分支：前后加了空白与换行的人设 → 指纹必须与原串一致。
    """
    assert persona_fingerprint("  " + PERSONA + "\n") == persona_fingerprint(PERSONA), (
        "场景1: 前后空白不应改变指纹"
    )


def test_parse_summary_tolerates_fence_and_trailing_comma():
    """测 ``parse_summary``（llm/persona_summary.py:84）。

    改错会怎样：解析过严会把能用的摘要判成失败，白烧一次调用再回退全量人设；过松则让
    彻底不是 JSON 的垃圾混进缓存。
    覆盖分支：带解释前缀的 ```json 围栏、字段尾随逗号、完全非 JSON（必须抛 ValueError）。
    """
    fenced = f"好的，结果如下：\n```json\n{SUMMARY_JSON}\n```"
    assert parse_summary(fenced)["identity"] == "驱逐领舰", "场景1: 围栏与前缀要去掉"
    trailing = '{"identity": "x", "traits": ["y",],}'
    assert parse_summary(trailing)["traits"] == ["y"], "场景2: 尾随逗号要能容忍"
    with pytest.raises(ValueError):
        parse_summary("完全不是 JSON")


def test_summary_must_actually_compress():
    """测 ``summary_is_compressed``（llm/persona_summary.py:172）。

    改错会怎样：阈值判反或边界算错时，摘要达到原人设 80% 仍被当成功（只是复述，白花一次
    调用还占缓存），或者正常摘要被判失败、每轮重萃。
    覆盖分支：明显压缩 → True；刚好等于比例上限 → False；上限减一字 → True；空人设 → False。
    """
    from time_awareness.llm.persona_summary import MAX_SUMMARY_RATIO, summary_is_compressed

    persona = "人" * 1000
    assert summary_is_compressed("短" * 100, persona) is True, "场景1: 真压缩应通过"
    assert summary_is_compressed("长" * int(1000 * MAX_SUMMARY_RATIO), persona) is False, (
        "场景2: 触到比例上限就算没压缩"
    )
    assert summary_is_compressed("长" * (int(1000 * MAX_SUMMARY_RATIO) - 1), persona) is True, (
        "场景3: 上限以下一字应通过"
    )
    assert summary_is_compressed("任何内容", "") is False, "场景4: 空人设无压缩可言"


def test_ensure(tmp_path, monkeypatch):
    """测 ``PersonaSummaryService.ensure``（services/persona_summary_service.py:78）。

    改错会怎样：缓存不命中就每轮重新萃取（只有账单看得出来）；失败被伪装成空摘要会让人设
    整段丢失；没压缩的复述被当成功则把废摘要写进缓存且永远命中；写盘失败不报就每次启动都
    重萃。这些分支都不报错，只是行为悄悄错掉。
    覆盖分支：命中缓存不调 LLM / 人设改动与 revision 失配重萃 / provider 异常返回
    status=failed / 过短人设 0 次调用 / 未压缩判失败且不落缓存 / max_attempts=0 至少跑一次 /
    写盘失败 saved=False。每组各用独立目录，避免缓存跨场景串味。
    """
    fp = persona_fingerprint(PERSONA)

    # 场景1：命中缓存不再调 LLM，且落盘有效（重建 store 仍命中）
    async def cache_hit():
        ctx = _Ctx()
        service, store = _service(tmp_path / "cache_hit", ctx)
        first = await service.ensure(PERSONA, fallback_provider_id="gen-model@none")
        second = await service.ensure(PERSONA, fallback_provider_id="gen-model@none")
        reloaded = PersonaSummaryStore(str(tmp_path / "cache_hit"))
        reloaded.load()
        return ctx, first, second, store, reloaded

    ctx, first, second, store, reloaded = asyncio.run(cache_hit())
    assert ctx.calls == 1, "场景1: 第二次命中缓存，不许再调 LLM"
    assert first.status == "created" and second.status == "cache", "场景1: 应是 created → cache"
    assert store.get(fp, SUMMARY_REVISION) is not None, "场景1: 摘要没有落盘"
    assert reloaded.get(fp, SUMMARY_REVISION) is not None, "场景1: 重建 store 后仍应命中"

    # 场景2：人设改了必须重萃；提示词版本不匹配视为未命中
    async def invalidate():
        ctx = _Ctx()
        service, store = _service(tmp_path / "invalidate", ctx)
        await service.ensure(PERSONA, fallback_provider_id="m")
        await service.ensure(PERSONA + "\n新增一句：每天要吃药。", fallback_provider_id="m")
        return ctx, store

    ctx, store = asyncio.run(invalidate())
    assert ctx.calls == 2, "场景2: 人设改了必须重萃"
    assert store.get(fp, "0") is None, "场景2: revision 不匹配必须视为未命中"

    # 场景3：provider 异常必须显式失败，不许返回空摘要冒充成功
    async def provider_down():
        ctx = _Ctx(fail=True)
        service, _ = _service(tmp_path / "provider_down", ctx)
        return await service.ensure(PERSONA, fallback_provider_id="m")

    result = asyncio.run(provider_down())
    assert result.status == "failed" and not result.usable, "场景3: 失败必须显式标记"
    assert "provider boom" in result.error, "场景3: 错误原因要带 provider 异常文本"

    # 场景4：人设过短时不该花一次调用
    async def too_short():
        ctx = _Ctx()
        service, _ = _service(tmp_path / "too_short", ctx)
        return ctx, await service.ensure("人设" * 5, fallback_provider_id="m")

    ctx, result = asyncio.run(too_short())
    assert result.status == "too_short" and not result.usable, "场景4: 过短人设应直接回退"
    assert ctx.calls == 0, "场景4: 过短人设不许花调用"

    # 场景5：模型把原人设复述回来时判失败，且不许把废摘要存进缓存
    class _VerboseCtx(_Ctx):
        async def llm_generate(self, **kwargs):
            self.calls += 1
            return _Resp(
                json.dumps(
                    {
                        "identity": "很长的身份描述" * 40,
                        "place": "很长的场所描述" * 40,
                        "routine_anchors": ["锚点" * 40],
                        "body": "体质" * 40,
                        "traits": ["性格" * 40],
                        "interests": ["兴趣" * 40],
                        "social": ["社交" * 40],
                        "taboos": ["限制" * 40],
                        "concrete_props": ["物件" * 40],
                    },
                    ensure_ascii=False,
                )
            )

    async def uncompressed(attempts):
        ctx = _VerboseCtx()
        service, store = _service(tmp_path / f"uncompressed{attempts}", ctx, max_attempts=attempts)
        result = await service.ensure(PERSONA, fallback_provider_id="m")
        return ctx, result, store

    ctx, result, store = asyncio.run(uncompressed(2))
    assert ctx.calls == 2, "场景5: 重试次数必须跟随 runtime.llm_max_attempts"
    assert not result.usable and "未压缩" in result.error, "场景5: 未压缩必须判失败"
    assert store.entry(fp) is None, "场景5: 废摘要不许落缓存"

    ctx, result, _ = asyncio.run(uncompressed(1))
    assert ctx.calls == 1 and not result.usable, "场景5: 配 1 次就只打 1 次"

    # 场景6：max_attempts=0 表示「跟随 AstrBot 默认重试」，循环至少要跑一次
    async def zero_attempts():
        ctx = _Ctx(fail=True)
        service, _ = _service(tmp_path / "zero_attempts", ctx, max_attempts=0)
        return ctx, await service.ensure(PERSONA, fallback_provider_id="m")

    ctx, result = asyncio.run(zero_attempts())
    assert ctx.calls == 1, "场景6: 0 不是「一次都不打」"
    assert not result.usable, "场景6: 唯一一次也失败时必须标记不可用"

    # 场景7：写盘失败要显式标记 saved=False，磁盘才是真相
    from time_awareness.core import persona_summary_store as store_mod

    async def write_failure():
        ctx = _Ctx()
        service, _ = _service(tmp_path / "write_failure", ctx)
        return await service.ensure(PERSONA, fallback_provider_id="m")

    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "atomic_write_yaml", lambda *a, **k: False)
        result = asyncio.run(write_failure())

    disk = PersonaSummaryStore(str(tmp_path / "write_failure"))
    disk.load()
    assert result.usable is True, "场景7: 本次仍能用摘要"
    assert result.saved is False, "场景7: 写盘失败必须显式标记"
    assert disk.entry(fp) is None, "场景7: 重启后仍是未命中，所以必须报出来"


def test_follows_generation_provider_unless_overridden(tmp_path):
    """测 ``PersonaSummaryService.provider_id``（services/persona_summary_service.py:66）。

    改错会怎样：留空时不跟随生成模型、或填了覆盖却仍用生成模型，萃取就会跑到错误的
    provider 上——行为正常但贵一半，日志里也看不出用的是谁。
    覆盖分支：``persona_summary_provider_id`` 留空 → 跟随 fallback；填了 → 用覆盖值。
    """

    async def scenario():
        ctx = _Ctx()
        follow, _ = _service(tmp_path, ctx)
        override, _ = _service(tmp_path, ctx, provider="extract-model@none")
        return follow.provider_id("gen@none"), override.provider_id("gen@none")

    assert asyncio.run(scenario()) == ("gen@none", "extract-model@none"), "场景1: 覆盖优先于跟随"


def test_generation_uses_summary_and_falls_back_on_failure(tmp_path):
    """测 ``DailyScheduleGeneration._resolve_persona_prompt``
    （services/daily_schedule_generation.py:631）。

    改错会怎样：有摘要却仍喂全量人设（预萃取白做、token 省不下来），或萃取失败/关闭时
    喂空串（本轮直接没有 system prompt，人格静默失效）。
    覆盖分支：摘要在手 → 用压缩摘要；萃取失败 → 回退全量；开关关闭 → 不动人设。
    """

    class _Persona:
        prompt = PERSONA

    def build(summary_service):
        gen = DailyScheduleGeneration(
            context=type("C", (), {"llm_generate": None})(),
            config=_config(),
            time_context=None,
            persona_resolver=None,
        )
        gen.set_persona_summary_service(summary_service)
        return gen

    async def scenario():
        ok_ctx = _Ctx()
        ok_service, _ = _service(tmp_path / "ok", ok_ctx)
        ok_prompt = await build(ok_service)._resolve_persona_prompt("s", _Persona())

        bad_ctx = _Ctx(fail=True)
        bad_service, _ = _service(tmp_path / "bad", bad_ctx)
        bad_prompt = await build(bad_service)._resolve_persona_prompt("s", _Persona())

        off_service, _ = _service(tmp_path / "off", _Ctx(), enabled=False)
        off_prompt = await build(off_service)._resolve_persona_prompt("s", _Persona())
        return ok_prompt, bad_prompt, off_prompt

    ok_prompt, bad_prompt, off_prompt = asyncio.run(scenario())
    assert "作息锚点" in ok_prompt and len(ok_prompt) < len(PERSONA) + 400, "场景1: 应喂压缩摘要"
    assert bad_prompt == PERSONA.strip(), "场景2: 萃取失败必须回退全量人设"
    assert off_prompt == PERSONA.strip(), "场景3: 开关关闭时不动人设"
    assert "不要用 emoji" in bad_prompt, "场景2: 回退的全量人设要保住原文规则段"


def test_store_evicts_oldest_beyond_cap(tmp_path):
    """测 ``PersonaSummaryStore.put`` 的淘汰逻辑（core/persona_summary_store.py:61）。

    改错会怎样：条目上限失效 = 人设每改一次就多一条、永不回收，磁盘静默增长。
    覆盖分支：超过 ``MAX_ENTRIES`` 一条 → 总数被压回上限、最旧被淘汰、最新保留（重启后仍如此）。
    """
    from time_awareness.core.persona_summary_store import MAX_ENTRIES

    store = PersonaSummaryStore(str(tmp_path))
    store.load()
    for i in range(MAX_ENTRIES + 1):
        store.put(f"fp{i:03d}", summary={"identity": str(i)}, revision="1", model="m", chars=1)

    reloaded = PersonaSummaryStore(str(tmp_path))
    reloaded.load()
    assert len(reloaded._entries) == MAX_ENTRIES, "场景1: 条目数必须被压回上限"
    assert reloaded.entry("fp000") is None, "场景1: 最旧的应被淘汰"
    assert reloaded.entry(f"fp{MAX_ENTRIES:03d}") is not None, "场景1: 最新的应保留"


def test_persona_summary_disabled_by_default(tmp_path):
    """测 ``PersonaSummaryService.enabled`` / ``ensure`` 的开关分支
    （services/persona_summary_service.py:62 / :78）。

    改错会怎样：默认值改开会让所有用户多花一次萃取调用；schema 与代码默认值不一致时，
    用户勾选的开关被静默忽略——界面显示已开、实际不生效。
    覆盖分支：配置里没有该键 → ``enabled()`` 为 False、``ensure`` 返回 disabled 且 0 次调用；
    ``_conf_schema.json`` 的 default 必须同为 False。
    """
    schema = json.loads(
        (pathlib.Path(__file__).resolve().parents[1] / "_conf_schema.json").read_text(
            encoding="utf-8"
        )
    )
    schema_default = schema["daily_schedule"]["items"]["ai_daily"]["items"][
        "persona_summary_enabled"
    ]["default"]
    assert schema_default is False, "场景1: schema 默认值必须与代码一致"

    async def scenario():
        ctx = _Ctx()
        service = PersonaSummaryService(
            context=ctx,
            config={"daily_schedule": {"ai_daily": {}}},
            store=None,
        )
        assert service.enabled() is False, "场景2: 缺键即关闭"
        result = await service.ensure(PERSONA, fallback_provider_id="m")
        return ctx, result

    ctx, result = asyncio.run(scenario())
    assert result.status == "disabled" and not result.usable, "场景2: 关闭时应返回 disabled"
    assert ctx.calls == 0, "场景2: 关闭时不花任何 LLM 调用"
