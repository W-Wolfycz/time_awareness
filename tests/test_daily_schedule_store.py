"""core/daily_schedule_store.py 的隐私化持久化测试（tmp_path）。"""

import datetime
import pathlib


from time_awareness.core.daily_schedule_store import DailyScheduleSnapshotStore

TODAY = datetime.date(2026, 8, 11)


def _snapshot(local_date="2026-08-11"):
    return {
        "persona_hash": "persona_hash_1",
        "local_date": local_date,
        "timezone": "UTC",
        "snapshot_id": "snap1",
        "status": "ready",
        "slots": [{"name": "早", "start": "07:00", "end": "08:00"}],
    }


def _store(tmp_path):
    return DailyScheduleSnapshotStore(str(tmp_path))


def test_load_save_get_and_round_trip(tmp_path):
    """测 core/daily_schedule_store.py:34 `load`、:206 `save_ready`、:186 `get`、:99 `list_snapshots`。

    改错会怎样：快照写不进磁盘或 get 返回缓存里的同一份 dict，调用方改返回值就污染了内存
    快照；重启后快照读不回来，日程在次日静默重生成，日志只显示"已加载 0 份快照"。
    覆盖分支：空库 load、save_ready 落盘、get 返回深拷贝、新实例重新 load 读回同一份快照。
    """
    store = _store(tmp_path)
    assert store.load() is True and store.list_snapshots() == [], "前置: 空库 load 成功且无快照"
    assert store.save_ready(_snapshot(), retention_days=30, today=TODAY) is True, "save_ready 落盘"
    fetched = store.get("persona_hash_1", "2026-08-11", "UTC")
    fetched["slots"][0]["name"] = "改"
    assert store.get("persona_hash_1", "2026-08-11", "UTC")["slots"][0]["name"] == "早", (
        "get 必须返回深拷贝，改返回值不能污染内存快照"
    )

    reloaded = _store(tmp_path)
    reloaded.load()
    assert reloaded.get("persona_hash_1", "2026-08-11", "UTC")["snapshot_id"] == "snap1", (
        "新实例重新 load 必须读回同一份快照"
    )


def test_record_failure(tmp_path):
    """测 core/daily_schedule_store.py:232 `record_failure` 与 :196 `get_failure`。

    改错会怎样：失败记录写不进去或覆盖掉同日 ready 快照，状态接口静默显示"无失败/无快照"，
    运维看不出当天生成其实已经挂了，用户只会觉得日程莫名没更新。
    覆盖分支：已有 ready 快照时记录失败、失败详情（error_type/detail）读回、ready 快照保留。
    """
    store = _store(tmp_path)
    store.load()
    store.save_ready(_snapshot(), retention_days=30, today=TODAY)
    ok = store.record_failure(
        persona_hash="persona_hash_1",
        local_date="2026-08-11",
        failed_at="x",
        error_type="llm_error",
        retention_days=30,
        today=TODAY,
        timezone="UTC",
        detail="boom",
    )
    assert ok is True, "失败记录必须落盘成功"
    failure = store.get_failure("persona_hash_1", "2026-08-11", "UTC")
    assert failure["error_type"] == "llm_error" and failure["detail"] == "boom", (
        "失败详情必须完整读回"
    )
    assert store.get("persona_hash_1", "2026-08-11", "UTC") is not None, (
        "记录失败不得覆盖同日 ready 快照"
    )


def test_cleanup_retention_days(tmp_path):
    """测 core/daily_schedule_store.py:263 `cleanup`。

    改错会怎样：过期快照不清理则快照文件无限增长；反向切成多删一天，保留期内的快照被删，
    次日静默重生成，日志只有"已加载 0 份快照"。
    覆盖分支：超出保留期的快照被删除、恰好落在保留期内（TODAY-2，retention_days=3）的保留。
    """
    store = _store(tmp_path)
    store.load()
    store.save_ready(_snapshot(local_date="2026-08-08"), retention_days=30, today=TODAY)
    store.save_ready(_snapshot(local_date="2026-08-09"), retention_days=30, today=TODAY)
    assert store.cleanup(retention_days=3, today=TODAY) is True, "cleanup 返回成功"
    assert store.get("persona_hash_1", "2026-08-08", "UTC") is None, "超出保留期的快照必须删除"
    assert store.get("persona_hash_1", "2026-08-09", "UTC") is not None, "保留期内的快照必须保留"


def test_snapshot_key_includes_timezone():
    """测 core/daily_schedule_store.py:171 `snapshot_key`。

    改错会怎样：key 丢时区 → 同一 persona/日期在两个时区下互相串用快照，读写静默错位；
    丢日期则所有日期共用一份快照，日程永远显示同一天。
    覆盖分支：同一 persona/日期不同时区、同一 persona/时区不同日期。
    """
    store = _store(pathlib.Path("."))
    utc = store.snapshot_key("persona_hash_1", TODAY, "UTC")
    shifted = store.snapshot_key("persona_hash_1", TODAY, "UTC+08:00")
    other_day = store.snapshot_key("persona_hash_1", TODAY + datetime.timedelta(days=1), "UTC")
    assert utc != shifted, "不同时区必须得到不同的 key"
    assert utc != other_day, "不同日期必须得到不同的 key"


def test_persona_hash_stable(tmp_path):
    """测 core/daily_schedule_store.py:158 `persona_hash`。

    secret 落盘失败或每次重载重建 → 同一 persona 的 hash 每天变，全部历史快照失效、每天
    重新生成，日志只有"已加载 0 份快照"，看不出是 secret 没持久化。
    覆盖分支：同一 data_dir 建两个实例后同一 persona 的 hash 相等（secret 复用）、
    不同 persona 的 hash 不等、返回值不含 persona 原文。
    """
    first = _store(tmp_path)
    assert first.load() is True, "前置: 首个实例 load 成功（创建 secret）"
    second = _store(tmp_path)
    assert second.load() is True, "前置: 第二个实例 load 成功（读回 secret）"

    base = first.persona_hash("persona_demo")
    assert base.startswith("persona_"), "返回值带 persona_ 前缀"
    assert second.persona_hash("persona_demo") == base, (
        "场景1: secret 落盘复用 → 重载后同一 persona 的 hash 必须相同"
    )
    other = second.persona_hash("persona_demo_2")
    assert other != base, "场景2: 不同 persona 的 hash 必须不同"
    assert "persona_demo" not in base and "persona_demo" not in other, (
        "场景3: 返回值不得包含 persona 原文"
    )
