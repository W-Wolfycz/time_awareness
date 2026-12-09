"""宿主版本解析：版本判错会让 persona 解析走错分支，且现场看不出来。

守的静默失效面：
- 预发布号（`4.30.0-beta.1`）如果被判成 4.29，会去调旧签名 → TypeError 被吞成"没人格"；
- 解析失败返回 None 后，如果调用方默认成"旧版本"，4.30 上同样静默失效；
- 因此解析必须对正式版/预发布/dev/带后缀都稳定，且阈值判断是闭区间（4.30.0 算到新分支）。
"""

import sys
import types

from time_awareness.integrations.astrbot_version import parse_version, read_host_version


def test_parse_version():
    """测 integrations/astrbot_version.py:47 `parse_version`。

    改错会怎样：宿主版本串被判错或判成 None 后落到"旧版本"分支，4.30 上按旧签名调 persona
    API，TypeError 被吞成"没人格"，日志与界面全正常。
    覆盖分支：正式版/预发布/dev 快照/旧式 rc/带本地构建/前缀 v/两位版本号共 9 个合法形态；
    None/空串/unknown/dev/2024.1/abc4.30/字典共 7 个垃圾输入（含从串中间抠版本）。
    """
    for text, expected in (
        ("4.29.4", (4, 29, 4)),
        ("4.30.3", (4, 30, 3)),
        ("4.30.0-beta.1", (4, 30, 0)),
        ("4.30.0-alpha.1", (4, 30, 0)),
        ("4.30.0-beta.2.dev3", (4, 30, 0)),
        ("4.31.0rc1", (4, 31, 0)),
        ("4.29.3+local", (4, 29, 3)),
        ("v4.30.0", (4, 30, 0)),
        ("4.30", (4, 30, 0)),
    ):
        parsed = parse_version(text)
        assert parsed is not None, text
        assert parsed.as_tuple == expected, text

    for text in (None, "", "unknown", "dev", "2024.1", "abc4.30", {}):
        assert parse_version(text) is None, repr(text)


def test_version_threshold():
    """测 `HostVersion.at_least`（integrations/astrbot_version.py:38）与 `below`（:42）。

    改错会怎样：4.30.0 与预发布必须落"新分支"这一条是 persona 解析分支的唯一依据；阈值
    写成开区间会把 4.30.0 判成旧版本，于是 4.30 宿主上静默走旧签名。
    覆盖分支：at_least 的恰好等于/预发布/更高版本/更低版本，以及 below 与 at_least 互补。
    """
    changed = (4, 30, 0)
    for text in ("4.30.0", "4.30.0-beta.1", "4.30.3", "4.31.0"):
        assert parse_version(text).at_least(*changed) is True, text
    for text in ("4.29.4", "4.29.3", "4.28.0"):
        assert parse_version(text).at_least(*changed) is False, text
    for text in ("4.29.4", "4.30.0", "4.30.0-beta.1"):
        version = parse_version(text)
        assert version.at_least(4, 30, 0) != version.below(4, 30, 0), text


def test_read_host_version(monkeypatch):
    """测 integrations/astrbot_version.py:66 `read_host_version`。

    改错会怎样：读不到版本时抛异常或伪造一个默认版本，调用方拿不到"未知"这个显式标记，
    只能按旧分支继续跑，4.30 宿主上静默用错 persona API。
    覆盖分支：宿主模块带 `__version__` 时解析成功；模块存在但缺 `__version__` 时返回 None。
    """
    fake = types.ModuleType("astrbot")
    fake.__version__ = "4.30.3"
    monkeypatch.setitem(sys.modules, "astrbot", fake)
    assert read_host_version().as_tuple == (4, 30, 3), "场景1: 有 __version__ 时解析宿主版本"

    bare = types.ModuleType("astrbot")
    monkeypatch.setitem(sys.modules, "astrbot", bare)
    assert read_host_version() is None, "场景2: 缺 __version__ 时返回 None 交给调用方降级"
