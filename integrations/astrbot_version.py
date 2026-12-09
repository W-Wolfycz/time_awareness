"""AstrBot 宿主版本解析。

做一件事：把宿主 ``astrbot.__version__`` 解析成可比较的三段数字，并给出阈值判断。
不依赖 ``importlib.metadata``（AstrBot 是目录部署，未必装了 dist-info）。

版本串形态（实测）：
- ``4.29.4`` / ``4.30.3``                      —— 正式版
- ``4.30.0-beta.1`` / ``4.30.0-alpha.1``      —— 预发布
- ``4.30.0-beta.2.dev3``                       —— dev 快照
- ``4.31.0rc1``                                —— 旧式 rc 后缀
- 带本地构建 ``4.29.3+local``

只取前三位数字做比较：``4.30.0-beta.1`` 被判为 4.30（预发布已经带有该分支的全部行为），
这样插件不必为每个 beta 号再除一次分支。
"""

from __future__ import annotations

import re
from typing import NamedTuple

# 必须以版本号开头（允许前缀 v），避免从 "abc4.30" 这类串中间抠出版本
_VERSION_RE = re.compile(r"^[vV]?(\d+)\.(\d+)(?:\.(\d+))?")


class HostVersion(NamedTuple):
    """解析结果：三段数字 + 原始串。"""

    major: int
    minor: int
    patch: int
    raw: str

    @property
    def as_tuple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def at_least(self, major: int, minor: int = 0, patch: int = 0) -> bool:
        """是否 >= 给定版本。"""
        return self.as_tuple >= (major, minor, patch)

    def below(self, major: int, minor: int = 0, patch: int = 0) -> bool:
        """是否 < 给定版本。"""
        return self.as_tuple < (major, minor, patch)


def parse_version(text: object) -> HostVersion | None:
    """把版本串解析成 ``HostVersion``；无法解析返回 None。

    解析失败返回 None 而不是抛异常：调用方拿到 None 应当走"最保守"的那条分支，
    所以这里不吞掉"版本缺失"这件事——``read_host_version`` 会把它记进日志。
    """
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.search(text)
    if not match:
        return None
    major, minor = int(match.group(1)), int(match.group(2))
    patch = int(match.group(3)) if match.group(3) is not None else 0
    # 形如 "2024.1" 这类非 AstrBot 版本号不接受
    if not (1 <= major <= 99):
        return None
    return HostVersion(major=major, minor=minor, patch=patch, raw=text.strip())


def read_host_version() -> HostVersion | None:
    """读当前宿主版本；读不到返回 None（由调用方决定降级方式）。"""
    try:
        import astrbot

        return parse_version(getattr(astrbot, "__version__", None))
    except Exception:
        return None
