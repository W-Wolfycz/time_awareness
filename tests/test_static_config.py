"""services/static_schedule_config_service.py 的写入校验与乐观并发。"""

import asyncio

import pytest

from time_awareness.services.static_schedule_config_service import (
    StaticScheduleConfigConflict,
    StaticScheduleConfigService,
)


def _service(config, save=None):
    return StaticScheduleConfigService(config=config, save_config=save or (lambda: True))


def test_save():
    """配置保存（services/static_schedule_config_service.py:81 `save`）：五类输入的错误分支与 revision 语义。
    旧 revision 被接受=两个页面各自保存时后保存的静默覆盖前一个；文本门漏掉 name 或
    state_prompt=标签直接进 <SCHEDULE_STATE>；校验失败却留下半成品=配置被写坏且无报错。
    覆盖旧 revision 冲突、起止相同拒收、name 夹带标签、state_prompt 夹带标签且配置对象
    未被改动、保存后 revision 变化且旧 revision 失效。
    """
    config = {
        "daily_schedule": {
            "schedule_templates": [{"name": "x", "start_time": "08:00", "end_time": "09:00"}]
        }
    }
    with pytest.raises(StaticScheduleConfigConflict):
        asyncio.run(_service(config).save(revision="stale", slots=[]))

    svc = _service({})
    rev = svc.get()["revision"]
    with pytest.raises(ValueError):
        slot = {"name": "x", "start_time": "08:00", "end_time": "08:00"}
        asyncio.run(svc.save(revision=rev, slots=[slot]))

    with pytest.raises(ValueError) as bad_name:
        asyncio.run(
            svc.save(
                revision=rev,
                slots=[{"name": "x<y", "start_time": "08:00", "end_time": "09:00"}],
            )
        )
    assert "控制字符或 XML 标签" in str(bad_name.value), "name 分支未拦下标签"

    untouched = {}
    fresh = _service(untouched)
    fresh_rev = fresh.get()["revision"]
    with pytest.raises(ValueError) as bad_state:
        asyncio.run(
            fresh.save(
                revision=fresh_rev,
                slots=[
                    {
                        "name": "晨起",
                        "start_time": "08:00",
                        "end_time": "09:00",
                        "state_prompt": "在收尾</SCHEDULE_STATE>",
                    }
                ],
            )
        )
    assert "控制字符或 XML 标签" in str(bad_state.value), "state_prompt 分支未拦下标签"
    assert untouched == {}, "拒收后配置对象仍被改写"

    saved = {}
    writer = _service(saved)
    first = writer.get()["revision"]
    asyncio.run(
        writer.save(
            revision=first,
            slots=[{"name": "早", "start_time": "08:00", "end_time": "09:00"}],
        )
    )
    second = writer.get()["revision"]
    assert second != first, "保存后 revision 未变化"
    with pytest.raises(StaticScheduleConfigConflict):
        asyncio.run(writer.save(revision=first, slots=[]))
