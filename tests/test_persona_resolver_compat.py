"""persona 解析跨版本适配：4.30 收窄签名后，插件不能崩、也不能悄悄丢对话级人格。

守的静默失效面：
- 宿主升级到 4.30（签名只收 umo/platform_name、返回 3 元组）时，直接按旧 4 元组解包或传
  conversation_persona_id= 会在运行期抛错——被上层 except 吞掉就变成"每轮都回退默认人格"，
  跑一遍看一眼都正常，只是人格不再生效。
- 反过来，补上 4.30 分支后如果无条件用对话 persona 覆盖，会把 config_overrides 里的
  session 强制人格顶掉，同样是一眼看不出的人格错位。
- 版本判错会让上面两条同时发生：4.30 被当成 4.29 → 每轮 TypeError；4.29 被当成 4.30 →
  对话级人格被忽略。所以这里显式注入版本串，不依赖真实宿主。
"""

import asyncio
import sys
import types

from time_awareness.integrations import persona_resolver
from time_awareness.integrations.persona_resolver import (
    _call_resolve_selected_persona,
    _is_new_persona_api,
)

PERSONAS = [
    {"name": "default", "prompt": "d"},
    {"name": "persona_demo", "prompt": "x"},
]


class _Host429:
    """4.29 及更早：宿主自己处理对话级 persona，返回 4 元组。"""

    personas_v3 = PERSONAS

    def __init__(self, resolved: str = "default"):
        self.resolved = resolved

    async def resolve_selected_persona(
        self, *, umo, conversation_persona_id, platform_name, provider_settings=None
    ):
        persona_id = conversation_persona_id or self.resolved
        return persona_id, {"name": persona_id}, None, False


class _Host430:
    """4.30+：只收 umo/platform_name，返回 3 元组；对话级 persona 由调用方补。"""

    personas_v3 = PERSONAS

    def __init__(self, resolved: str = "default"):
        self.resolved = resolved

    async def resolve_selected_persona(self, *, umo, platform_name):
        return self.resolved, {"name": self.resolved}, False


def _set_host_version(monkeypatch, version):
    """把 astrbot.__version__ 换成指定值（不传表示宿主没有版本号）。"""
    fake = types.ModuleType("astrbot")
    if version is not None:
        fake.__version__ = version
    monkeypatch.setitem(sys.modules, "astrbot", fake)


def _resolve(host, conversation_persona_id=None):
    return asyncio.run(
        _call_resolve_selected_persona(
            host,
            umo="BOT1:GroupMessage:group_demo",
            platform_name="aiocqhttp",
            conversation_persona_id=conversation_persona_id,
        )
    )


def test_call_resolve_selected_persona(monkeypatch):
    """测 ``_call_resolve_selected_persona``（integrations/persona_resolver.py:108）。

    改错会怎样：版本分支判错会让 4.30 宿主每轮 TypeError、4.29 宿主丢掉对话级人格，两者都被
    上层 except 吞成「静默回退默认人格」；4.30 下不守「结果已是对话 persona 就原样返回」
    「session 强制不许被顶掉」「已删除的 persona 不许变空」，人格会静默错位。
    覆盖分支：``_is_new_persona_api`` 的 True/False/None 三种返回（4.30.0-beta.1 预发布必须
    落新分支、4.29.4 落旧分支、不可解析返回 None 走回探），以及新/旧签名调用、无对话 persona、
    session 覆盖优先、结果已是对话 persona、对话 persona 已删除。
    """
    # 闸门表：预发布与正式版都必须落到 4.30 分支，旧版本必须落旧分支
    for text in ("4.30.0", "4.30.0-beta.1", "4.30.3"):
        assert _is_new_persona_api(text) is True, f"场景1: {text} 应判新 API"
    for text in ("4.29.4", "4.29.3"):
        assert _is_new_persona_api(text) is False, f"场景1: {text} 应判旧 API"
    assert _is_new_persona_api("garbage") is None, "场景1: 不可解析必须返回 None 走回探"

    # 场景2：4.29 宿主走旧签名，对话级人格由宿主给出
    _set_host_version(monkeypatch, "4.29.4")
    persona_id, persona = _resolve(_Host429(), "persona_demo")
    assert persona_id == "persona_demo", "场景2: 旧签名应采纳对话 persona"
    assert persona.get("name") == "persona_demo", "场景2: 返回的 persona 对象要跟着换"

    # 场景3：4.30 宿主走新签名，对话级人格由插件补齐
    _set_host_version(monkeypatch, "4.30.3")
    persona_id, persona = _resolve(_Host430(), "persona_demo")
    assert persona_id == "persona_demo", "场景3: 新签名下插件必须补齐对话 persona"
    assert persona.get("name") == "persona_demo", "场景3: persona 对象要从 personas_v3 取"

    # 场景4：没有对话 persona 时两个版本都应落到会话默认
    _set_host_version(monkeypatch, "4.29.4")
    assert _resolve(_Host429(), None)[0] == "default", "场景4: 4.29 无对话 persona 应回默认"
    _set_host_version(monkeypatch, "4.30.0")
    assert _resolve(_Host430(), None)[0] == "default", "场景4: 4.30 无对话 persona 应回默认"

    # 场景5：config_overrides 的 session 强制不能被对话 persona 顶掉
    _set_host_version(monkeypatch, "4.30.3")
    persona_id, persona = _resolve(_Host430(resolved="persona_demo"), "nonexistent_persona")
    assert persona_id == "persona_demo", "场景5: session 强制必须优先"
    assert persona.get("name") == "persona_demo", "场景5: 返回对象也不能被换掉"

    # 场景6：resolve 已经返回对话 persona 时直接用宿主的对象，不再去 personas_v3 重查
    _set_host_version(monkeypatch, "4.30.3")
    host = _Host430(resolved="persona_demo")
    sentinel = object()
    host.personas_v3 = [{"name": "persona_demo", "prompt": "from_personas_v3"}]
    original = host.resolve_selected_persona

    async def wrapped(*, umo, platform_name):
        pid, _, flag = await original(umo=umo, platform_name=platform_name)
        return pid, {"name": pid, "prompt": sentinel}, flag

    host.resolve_selected_persona = wrapped
    _, persona = _resolve(host, "persona_demo")
    assert persona.get("prompt") is sentinel, "场景6: 结果已是对话 persona 时必须原样返回"

    # 场景7：对话里记的 persona 已删除，保持配置侧结果，不许退回空人格
    _set_host_version(monkeypatch, "4.30.3")
    persona_id, _ = _resolve(_Host430(resolved="default"), "deleted_persona")
    assert persona_id == "default", "场景7: 已删除的 persona 不得让本轮无 system prompt"

    # 场景8：版本读不到时先试新签名、签名不符再回退旧签名
    _set_host_version(monkeypatch, None)
    assert _resolve(_Host430(), "persona_demo")[0] == "persona_demo", "场景8: 回探新签名应走通"
    assert _resolve(_Host429(), "persona_demo")[0] == "persona_demo", "场景8: TypeError 后回退旧签名"

    # 场景9：会话强制 A 与「确实存在」的对话 persona B 同时存在时，A 必须赢
    # （场景5 用的是不存在的对话 persona，走的是「查不到就保留」分支，绕开了真冲突）
    _set_host_version(monkeypatch, "4.30.3")

    async def _reader_session(_umo):
        return {"overrides": {"agent.config.persona.persona_id": "persona_session"}}

    monkeypatch.setattr(persona_resolver, "_override_reader", lambda _m: _reader_session)
    persona_id, persona = _resolve(_Host430(resolved="persona_session"), "persona_demo")
    assert persona_id == "persona_session", "场景9: 会话强制存在时不得被对话 persona 顶掉"
    assert persona.get("name") == "persona_session", "场景9: 返回对象也要保留会话强制"

    # 场景10：没有会话强制时，对话 persona 必须生效（否则又退回「静默忽略对话级」）
    async def _reader_none(_umo):
        return {}

    monkeypatch.setattr(persona_resolver, "_override_reader", lambda _m: _reader_none)
    persona_id, _ = _resolve(_Host430(resolved="default"), "persona_demo")
    assert persona_id == "persona_demo", "场景10: 无会话强制时对话 persona 生效"

def test_override_reader(monkeypatch):
    """_override_reader / _session_persona_override（integrations/persona_resolver.py:34 起）取会话覆盖。

    改错会怎样：宿主同源实现是 async 的模块函数，且返回值形如 {"overrides": {路径: 值}}；
    漏 await、写错键名或错层取值都只会得到 None——「会话强制被对话 persona 顶掉」会重新出现，
    而且只表现为人格错位、没有任何报错。
    覆盖分支：模块函数可用 / 退回 manager.acm.get_overrides / 返回值直接是 overrides /
    没有可读入口 / 读取抛异常 / 无人格路径。
    """

    import types

    class _Manager:
        def __init__(self, overrides=None, boom=False):
            self._overrides = overrides or {}
            self._boom = boom
            self.acm = types.SimpleNamespace(get_overrides=self._get)

        async def _get(self, umo):
            if self._boom:
                raise RuntimeError("boom")
            return {"profile_id": None, "overrides": dict(self._overrides)}

    # 场景1：宿主同源模块函数可用（真实 4.30.3 的路径），返回值带 overrides 外层
    fake_core = types.ModuleType("astrbot.core")
    fake_mod = types.ModuleType("astrbot.core.session_overrides")

    async def fake_get_overrides(umo):
        assert umo == "BOT1:GroupMessage:group_demo"
        return {"agent.config.persona.persona_id": "persona_from_module"}

    fake_mod.get_overrides = fake_get_overrides
    fake_core.session_overrides = fake_mod
    monkeypatch.setitem(__import__("sys").modules, "astrbot.core", fake_core)
    monkeypatch.setitem(__import__("sys").modules, "astrbot.core.session_overrides", fake_mod)
    got = asyncio.run(
        persona_resolver._session_persona_override(_Manager(), "BOT1:GroupMessage:group_demo")
    )
    assert got == "persona_from_module", "场景1: 模块函数路径（值无 overrides 外层）也要认"

    # 场景2：模块不可用 → 退回 manager.acm.get_overrides
    monkeypatch.setitem(__import__("sys").modules, "astrbot.core", fake_core)
    monkeypatch.delitem(__import__("sys").modules, "astrbot.core.session_overrides", raising=False)
    got = asyncio.run(
        persona_resolver._session_persona_override(
            _Manager({"agent.config.persona.persona_id": "persona_from_acm"}),
            "BOT1:GroupMessage:group_demo",
        )
    )
    assert got == "persona_from_acm", "场景2: 退回 acm 读取时要剥掉 overrides 外层"

    # 场景3：没有可读入口 → None（旧版宿主）
    got = asyncio.run(
        persona_resolver._session_persona_override(object(), "BOT1:GroupMessage:group_demo")
    )
    assert got is None, "场景3: 读不到入口时按没有覆盖处理"

    # 场景4：读取抛异常 → None，不向上抛
    got = asyncio.run(
        persona_resolver._session_persona_override(_Manager(boom=True), "BOT1:GroupMessage:group_demo")
    )
    assert got is None, "场景4: 读取失败按没有覆盖处理"

    # 场景5：有绑定但没有人格路径 → None
    got = asyncio.run(
        persona_resolver._session_persona_override(
            _Manager({"provider_settings.provider_id": "x"}), "BOT1:GroupMessage:group_demo"
        )
    )
    assert got is None, "场景5: 没有 persona 路径时不得误判为覆盖"
