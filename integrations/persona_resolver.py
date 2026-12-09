"""当前会话 Persona 解析适配：session 强制 > conversation persona > 会话默认。

AstrBot 4.30 改了 ``PersonaManager.resolve_selected_persona`` 的签名与返回值：

===========  ===================================================  ==========================
             4.29 及更早                                         4.30+
===========  ===================================================  ==========================
签名         (umo, conversation_persona_id, platform_name,        (umo, platform_name)
             provider_settings=)
返回         4 元组 (id, persona, force_id, use_webchat)          3 元组 (id, persona, use_webchat)
对话级       ���主内部处理                                         需调用方自行补齐
===========  ===================================================  ==========================

按宿主版本分支，而不是靠 TypeError 试探——版本解析函数有单测，分支差异一眼可读。
4.30 的 resolve 会把会话级覆盖（session_overrides）折进返回值，因此只要该覆盖存在，
就不再拿对话级 persona 覆盖它。
"""

from typing import Any

from ..log import logger, tag
from .astrbot_version import parse_version, read_host_version

#: 引入新签名（收窄参数、3 元组返回）的版本。
PERSONA_API_CHANGED_AT = (4, 30, 0)

#: 4.30 后会话覆盖里可能出现的 persona 路径（两种 runner 的键都看）。
_PERSONA_OVERRIDE_KEYS = (
    "agent.config.persona.persona_id",
    "agent.config.persona_id",
)


def _override_reader(manager: Any) -> Any | None:
    """选一个能读会话覆盖的入口；读不到返回 None。

    优先用宿主内部同源实现 ``astrbot.core.session_overrides.get_overrides``（语义与
    ``resolve_selected_persona`` 一致）；宿主没有该模块时退回 ``manager.acm.get_overrides``。
    """
    try:
        from astrbot.core.session_overrides import get_overrides  # type: ignore
    except Exception as exc:
        logger.debug(f"{tag()} session_overrides 不可用（{type(exc).__name__}）")
    else:
        return get_overrides

    getter = getattr(getattr(manager, "acm", None), "get_overrides", None)
    return getter if callable(getter) else None


async def _session_persona_override(manager: Any, umo: str) -> str | None:
    """读 4.30 的会话级强制人格；读不到（旧版/结构变化/异常）一律当没有。

    4.30 的 resolve 会把这份覆盖折进返回值，所以只要它存在，对话级 persona 就不该再覆盖。
    """
    if not umo:
        return None
    reader = _override_reader(manager)
    if reader is None:
        return None
    try:
        raw = await reader(str(umo))
    except Exception as exc:
        # 读不到会话覆盖时按「没有强制人格」继续，不能因它崩掉整条解析链路
        logger.debug(f"{tag()} 读取会话覆盖失败 umo={umo}（{type(exc).__name__}）")
        return None
    if not isinstance(raw, dict):
        return None
    overrides = raw.get("overrides") if isinstance(raw.get("overrides"), dict) else raw
    for key in _PERSONA_OVERRIDE_KEYS:
        value = overrides.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _platform_name(context: Any, umo: str, event: Any = None) -> str:
    """取得与 event.get_platform_name() 一致的平台名称（无事件时经 UMO 平台 id 查找实例）。"""
    if event is not None:
        try:
            return (event.get_platform_name() or "").strip()
        except Exception:
            pass

    platform_id = umo.split(":", 1)[0] if umo else ""
    if not platform_id:
        return ""
    try:
        platform = context.get_platform_inst(platform_id)
        if platform is not None:
            return (platform.meta().name or "").strip()
    except Exception as e:
        logger.debug(f"{tag()} platform name 查询失败 umo={umo}: {e}")
    return platform_id


def _is_new_persona_api(host_version: str | None = None) -> bool | None:
    """宿主是否使用 4.30+ 的 resolve_selected_persona 签名。

    ``host_version`` 传版本串可覆盖宿主探测（测试与诊断用）；不传则读真实宿主。
    返回 None 表示版本不可知——调用方应走"先试新签名、失败回退旧签名"的保守路径，
    并把这件事记进日志（版本读不到本身就是要在运维侧可见的降级）。
    """
    if host_version is not None:
        version = parse_version(host_version)
        if version is None:
            logger.warning(f"{tag()} 传入的版本串无法解析: {host_version!r}")
            return None
        return version.at_least(*PERSONA_API_CHANGED_AT)
    version = read_host_version()
    if version is None:
        logger.warning(f"{tag()} 读不到 AstrBot 版本，persona 解析走试探分支")
        return None
    return version.at_least(*PERSONA_API_CHANGED_AT)


async def _call_new_api(
    manager: Any,
    *,
    umo: str,
    platform_name: str,
    conversation_persona_id: str | None,
) -> tuple[str | None, Any | None]:
    """4.30+：签名只收 umo/platform_name，返回 3 元组；对话级 persona 需自己补。"""
    result = await manager.resolve_selected_persona(
        umo=umo,
        platform_name=platform_name,
    )
    persona_id, persona = result[0], result[1]
    if conversation_persona_id:
        override = await _session_persona_override(manager, umo)
        if override:
            # 会话级强制优先于对话级：resolve 已经把覆盖折进结果，这里不再用对话 persona 覆盖
            logger.debug(
                f"{tag()} 会话级 persona 覆盖生效（{override}），跳过对话级补齐 umo={umo}"
            )
            return persona_id, persona
        persona_id, persona = _apply_conversation_persona(
            manager,
            persona_id=persona_id,
            persona=persona,
            conversation_persona_id=conversation_persona_id,
        )
    return persona_id, persona


async def _call_old_api(
    manager: Any,
    *,
    umo: str,
    platform_name: str,
    conversation_persona_id: str | None,
) -> tuple[str | None, Any | None]:
    """4.29 及更早：宿主自己处理对话级 persona，返回 4 元组。"""
    result = await manager.resolve_selected_persona(
        umo=umo,
        conversation_persona_id=conversation_persona_id,
        platform_name=platform_name,
    )
    return result[0], result[1]


async def _call_resolve_selected_persona(
    manager: Any,
    *,
    umo: str,
    platform_name: str,
    conversation_persona_id: str | None,
) -> tuple[str | None, Any | None]:
    """按宿主版本选择调用方式，返回 (persona_id, persona) 二元组。"""
    use_new = _is_new_persona_api()
    if use_new is True:
        return await _call_new_api(
            manager,
            umo=umo,
            platform_name=platform_name,
            conversation_persona_id=conversation_persona_id,
        )
    if use_new is False:
        return await _call_old_api(
            manager,
            umo=umo,
            platform_name=platform_name,
            conversation_persona_id=conversation_persona_id,
        )
    # 版本不可知：先按新签名试，签名不符再回退旧签名
    try:
        return await _call_new_api(
            manager,
            umo=umo,
            platform_name=platform_name,
            conversation_persona_id=conversation_persona_id,
        )
    except TypeError:
        return await _call_old_api(
            manager,
            umo=umo,
            platform_name=platform_name,
            conversation_persona_id=conversation_persona_id,
        )


def _apply_conversation_persona(
    manager: Any,
    *,
    persona_id: str | None,
    persona: Any | None,
    conversation_persona_id: str,
) -> tuple[str | None, Any | None]:
    """4.30 下补齐对话级 persona：仅当解析结果还不是它时才覆盖。

    4.30 的 resolve 已经把 session 强制（config_overrides）折进了配置值，所以这里只在
    "结果与对话 persona 不同"时才让对话级生效，避免顶掉会话级强制。
    对话里记的 persona 已删除时保持配置侧结果，不许静默变空人格。
    """
    if persona_id == conversation_persona_id:
        return persona_id, persona
    personas_v3 = getattr(manager, "personas_v3", None)
    if not personas_v3:
        return persona_id, persona
    matched = next(
        (item for item in personas_v3 if item.get("name") == conversation_persona_id),
        None,
    )
    if matched is None:
        return persona_id, persona
    return conversation_persona_id, matched


async def resolve_effective_persona(
    context: Any,
    umo: str,
    event: Any = None,
) -> tuple[str, Any | None]:
    """按 chat_memory 方式解析生效 Persona；None/[%None]/异常返回 ("", None)。"""
    try:
        conversation_persona_id = None
        try:
            conversation_manager = context.conversation_manager
            conversation_id = await conversation_manager.get_curr_conversation_id(umo)
            if conversation_id:
                conversation = await conversation_manager.get_conversation(
                    umo,
                    conversation_id,
                )
                conversation_persona_id = getattr(conversation, "persona_id", None) or None
        except Exception as e:
            logger.debug(f"{tag()} conversation persona 查询失败 umo={umo}: {e}")

        resolved, persona = await _call_resolve_selected_persona(
            context.persona_manager,
            umo=umo,
            platform_name=_platform_name(context, umo, event),
            conversation_persona_id=conversation_persona_id,
        )
        if not resolved or resolved == "[%None]":
            return "", None
        return str(resolved), persona
    except Exception as e:
        logger.warning(f"{tag()} ⚠️ resolve_selected_persona 失败 umo={umo}: {e}")
        return "", None


def extract_persona_prompt(persona: Any | None) -> str:
    """从 ``resolve_selected_persona`` 返回对象中提取 prompt。"""
    if not persona:
        return ""
    if isinstance(persona, dict):
        return (persona.get("prompt") or "").strip()
    return (getattr(persona, "prompt", "") or "").strip()
