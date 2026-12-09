"""utils/time_utils.py 的时区与规整逻辑测试。"""


from zoneinfo import ZoneInfo

from time_awareness.utils.time_utils import (
    get_now,
    get_tz,
)


class _TzConfig:
    def __init__(self, tz):
        self.timezone = tz


def test_get_tz_precedence():
    """时区优先级（utils/time_utils.py:37 `get_tz`）：AstrBot 全局时区 > 插件时区 > None（系统本地）。
    顺序写反会让「跟随 AstrBot 时区」静默失效，整份日程与天气种子都按另一条时区算，
    差一天或差几小时而界面正常。覆盖插件时区、use_astrbot_timezone + AstrBot 时区、
    AstrBot 缺失时回退插件时区、未配置时区返回 None、以及无效时区名返回 None。
    """
    assert get_tz({"time_awareness": {"timezone": "Asia/Shanghai"}}) == ZoneInfo("Asia/Shanghai"), (
        "插件时区未生效"
    )
    cfg = {"time_awareness": {"timezone": "Asia/Shanghai", "use_astrbot_timezone": True}}
    assert get_tz(cfg, _TzConfig("UTC")) == ZoneInfo("UTC"), "AstrBot 时区未优先"
    assert get_tz(cfg, None) == ZoneInfo("Asia/Shanghai"), "astrbot 缺失未回退插件时区"
    assert get_tz({}) is None, "未配置时区应返回 None"
    assert get_tz({"time_awareness": {"timezone": "Bad/Zone"}}) is None, "无效时区名应返回 None"


def test_get_now():
    """当前时间口径（utils/time_utils.py:101 `get_now`）：配置了时区返回 aware，未配置返回 naive。
    口径混用会让「今天/按日种子」按 OS 本地时区算，与插件时区差一天；`get_now({})` 的 naive
    返回是有意降级（交给调用方按本地时区解释），不能改成抛错或强制 aware。
    覆盖 aware 与 naive 两种返回。
    """
    assert get_now({"time_awareness": {"timezone": "UTC"}}).tzinfo is not None, "配置时区后未返回 aware"
    assert get_now({}).tzinfo is None, "未配置时区的有意降级口径被改掉"
