"""ScheduleManager 调度逻辑的离线测试：每日窗口 / 跨天 / 去重 / 自动启停。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不起整个 webui app、不拉起后台 loop —— 直接调用方法；
* 时间用注入的 FixedDatetime 固定（本地时区口径，不依赖测试机的钟点）；
* TASK 用 stub 记录 start/stop，绝不真的起翻译子进程。
"""

from __future__ import annotations

import asyncio
import json
import pickle
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from webui import server

BASE = datetime(2026, 3, 10)  # 周二，无 DST 切换


class FixedDatetime(datetime):
    """server.datetime 的替身：now() 返回冻结时刻。"""

    frozen: datetime | None = None

    @classmethod
    def now(cls, tz=None):
        assert tz is None
        return cls.frozen


def set_now(dt: datetime) -> None:
    FixedDatetime.frozen = dt


def day(h, m, base=BASE):
    return base.replace(hour=h, minute=m, second=0, microsecond=0)


class FakeTask:
    def __init__(self):
        self.state = "idle"
        self.started_by_scheduler = False
        self.starts: list[dict] = []
        self.stops = 0

    async def start(self, payload, resume=None, on_complete=None):
        self.starts.append({"payload": payload, "resume": resume,
                            "on_complete": on_complete})
        self.state = "running"
        self.started_by_scheduler = on_complete is not None
        return {}

    async def stop(self):
        self.stops += 1
        self.state = "idle"
        return {}


def make_env(tmp_path, monkeypatch) -> server.ScheduleManager:
    """隔离的调度器环境：schedule/config 落 tmp，书库放一本书，TASK 为 stub。"""
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    books = tmp_path / "books"
    books.mkdir()
    (books / "book.epub").write_bytes(b"x")
    (books / ".book.temp.bin").write_bytes(pickle.dumps(["p1"]))  # 有断点 → resume=True
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "datetime", FixedDatetime)
    monkeypatch.setattr(server, "TASK", FakeTask())
    set_now(day(12, 0))
    mgr = server.ScheduleManager()
    mgr.enabled = True
    mgr.task = {"book": "book.epub"}
    return mgr


@pytest.fixture
def sched(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


# ---------------------------------------------------------------------------
# in_window：同日 / 跨天窗口的边界口径（含端点：start 在窗内、end 在窗外）
# ---------------------------------------------------------------------------

def test_in_window_same_day(sched):
    sched.start_hm, sched.end_hm = "08:00", "22:00"
    cases = {
        (7, 59): False, (8, 0): True, (12, 0): True, (21, 59): True, (22, 0): False,
    }
    for (h, m), expected in cases.items():
        assert sched.in_window(day(h, m)) is expected, (h, m)


def test_in_window_cross_day(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"
    cases = {
        (22, 59): False, (23, 0): True, (23, 30): True,
        (0, 0): True, (3, 0): True, (6, 59): True, (7, 0): False, (12, 0): False,
    }
    for (h, m), expected in cases.items():
        assert sched.in_window(day(h, m)) is expected, (h, m)


def test_in_window_equal_bounds_never_true(sched):
    sched.start_hm, sched.end_hm = "08:00", "08:00"
    assert sched.in_window(day(8, 0)) is False


# ---------------------------------------------------------------------------
# next_edge：窗口内 → 收工时刻；窗口外 → 下一次开工时刻
# ---------------------------------------------------------------------------

def test_next_edge_stop_before_midnight(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"
    action, when = sched.next_edge(day(23, 30))
    assert action == "stop"
    assert when == day(7, 0, base=datetime(2026, 3, 11))  # 次日收工


def test_next_edge_stop_after_midnight(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"
    action, when = sched.next_edge(day(3, 0))
    assert action == "stop"
    assert when == day(7, 0)  # 当天早上收工


def test_next_edge_start_same_evening(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"
    for now in (day(8, 0), day(12, 0), day(22, 59)):
        action, when = sched.next_edge(now)
        assert (action, when) == ("start", day(23, 0)), now


def test_next_edge_start_next_day_after_window_passed(sched):
    sched.start_hm, sched.end_hm = "08:00", "10:00"
    action, when = sched.next_edge(day(11, 0))  # 当天窗口已过
    assert (action, when) == ("start", day(8, 0, base=datetime(2026, 3, 11)))


# ---------------------------------------------------------------------------
# tick：自动开工 / 窗口内去重 / 跨天不重复开工 / 次日续跑
# ---------------------------------------------------------------------------

def test_tick_starts_once_and_dedupes_across_midnight(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"

    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    # 跨天进入凌晨部分：仍是同一个窗口，不重复开工
    set_now(day(0, 10, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    set_now(day(6, 30, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1


def test_tick_next_day_restarts_after_window_cycle(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"

    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1
    assert server.TASK.state == "running"

    # 次日早 7 点离开窗口 → 自动停止调度启动的任务
    set_now(day(7, 0, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert server.TASK.stops == 1
    assert server.TASK.state == "idle"

    # 次日晚再进窗口 → 新窗口；有断点 + auto_resume → 带上 --resume
    set_now(day(23, 5, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 2
    assert server.TASK.starts[-1]["resume"] is True


def test_tick_respects_completed_latch(sched):
    sched.start_hm, sched.end_hm = "23:00", "07:00"
    set_now(day(23, 5))
    asyncio.run(sched.tick())
    on_complete = server.TASK.starts[0]["on_complete"]
    on_complete()  # 任务在窗口内正常译完
    assert sched.completed is True

    # 完成后同一窗口 / 次日窗口都不再启动
    asyncio.run(sched.tick())
    set_now(day(23, 5, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1


def test_tick_does_not_stop_manual_task_outside_window(sched):
    sched.start_hm, sched.end_hm = "08:00", "10:00"
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = False  # 用户手动启动
    set_now(day(12, 0))  # 窗口外
    asyncio.run(sched.tick())
    assert server.TASK.stops == 0


def test_tick_stops_scheduler_task_on_disable(sched):
    sched.start_hm, sched.end_hm = "08:00", "22:00"
    set_now(day(9, 0))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    sched.enabled = False  # 中途停用计划
    set_now(day(9, 1))
    asyncio.run(sched.tick())
    assert server.TASK.stops == 1


def test_tick_skips_when_task_already_running(sched):
    sched.start_hm, sched.end_hm = "08:00", "22:00"
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = False
    set_now(day(8, 5))
    asyncio.run(sched.tick())
    assert server.TASK.starts == []  # 不抢占，也不消费本窗口

    # 手动任务结束后，同窗口内仍会自动开工
    server.TASK.state = "idle"
    set_now(day(8, 30))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1


def test_tick_records_start_failure_and_retries_next_window(sched, monkeypatch):
    sched.start_hm, sched.end_hm = "23:00", "07:00"

    async def boom(payload, resume=None, on_complete=None):
        raise RuntimeError("no book")

    server.TASK.start = boom
    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert "自动启动失败" in "".join(sched.events)

    # 同一窗口内不反复重试
    set_now(day(23, 6))
    asyncio.run(sched.tick())
    assert server.TASK.starts == []

    # 换回可用的 TASK 后，下个窗口重试
    monkeypatch.setattr(server, "TASK", FakeTask())
    set_now(day(23, 5, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1


# ---------------------------------------------------------------------------
# 持久化 / put_schedule 校验
# ---------------------------------------------------------------------------

def test_schedule_persists_and_reloads(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    mgr = server.ScheduleManager()
    mgr.enabled = True
    mgr.start_hm, mgr.end_hm = "22:30", "06:30"
    mgr.task = {"book": "book.epub"}
    mgr.save()

    reloaded = server.ScheduleManager()
    assert (reloaded.enabled, reloaded.start_hm, reloaded.end_hm) == (True, "22:30", "06:30")
    assert reloaded.task["book"] == "book.epub"
    data = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert data["start"] == "22:30" and data["enabled"] is True


def test_legacy_single_task_loads_as_one_item_queue(tmp_path, monkeypatch):
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps({
        "task": {"book": "book.epub", "api_key": "legacy-secret",
                 "api_base": "https://user:pass@api.example.test/v1"},
        "completed": False,
    }), encoding="utf-8")
    monkeypatch.setattr(server, "SCHEDULE_PATH", path)

    manager = server.ScheduleManager()

    assert manager.queue[0]["book"] == "book.epub"
    assert "api_key" not in manager.queue[0]
    assert "user:pass@" not in manager.queue[0]["api_base"]
    assert manager.queue_index == 0
    assert manager.task["book"] == "book.epub"
    assert "legacy-secret" not in json.dumps(manager.status())


def test_put_schedule_validates_time_format(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    for bad in ("24:00", "7:30", "ab:cd", "12:60"):
        with pytest.raises(HTTPException) as e:
            asyncio.run(server.put_schedule(server.SchedulePayload(start=bad, end="08:00")))
        assert e.value.status_code == 400, bad

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.put_schedule(server.SchedulePayload(start="08:00", end="08:00")))
    assert e.value.status_code == 400


def test_put_schedule_rejects_test_task(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    with pytest.raises(HTTPException) as e:
        asyncio.run(server.put_schedule(server.SchedulePayload(
            task={"book": "book.epub", "test": True})))
    assert e.value.status_code == 400


def test_put_schedule_binds_task_and_resets_completed(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    mgr = server.ScheduleManager()
    mgr.completed = True
    mgr.attempted_window = "2026-03-10"
    revision_before = mgr.revision
    monkeypatch.setattr(server, "SCHEDULER", mgr)

    st = asyncio.run(server.put_schedule(server.SchedulePayload(
        task={"book": "book.epub", "test": False})))
    assert st["has_task"] is True and st["task_book"] == "book.epub"
    assert mgr.completed is False
    assert mgr.attempted_window is None
    assert mgr.revision == revision_before + 1
    # 任务里的 key 与 resume 标志不入档
    assert "api_key" not in mgr.task and "resume" not in mgr.task


def test_put_schedule_saves_sanitized_ordered_queue(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    (tmp_path / "books" / "book2.epub").write_bytes(b"x")
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)

    status = asyncio.run(server.put_schedule(server.SchedulePayload(queue=[
        {"book": "book.epub", "api_key": "secret", "proxy": "http://user:pass@proxy.test:8080"},
        {"book": "book2.epub", "api_key": "secret-2"},
    ])))

    assert [item["book"] for item in mgr.queue] == ["book.epub", "book2.epub"]
    assert mgr.queue_index == 0
    assert status["queue_length"] == 2
    assert status["queue"][0]["state"] == "current"
    assert status["queue"][1]["state"] == "pending"
    assert "secret" not in json.dumps(status)
    serialized = json.dumps(json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8")))
    assert "secret" not in serialized
    assert "user:pass@" not in serialized


def test_put_schedule_preserves_completed_books_when_queue_order_changes(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    books = tmp_path / "books"
    (books / "book2.epub").write_bytes(b"x")
    (books / "book3.epub").write_bytes(b"x")
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)
    asyncio.run(server.put_schedule(server.SchedulePayload(queue=[
        {"book": "book.epub"}, {"book": "book2.epub"},
    ])))
    mgr.completed_books.add("book.epub")
    mgr.queue_index = 1
    mgr.task = mgr.queue[1]
    mgr.save()

    status = asyncio.run(server.put_schedule(server.SchedulePayload(queue=[
        {"book": "book2.epub"}, {"book": "book.epub"}, {"book": "book3.epub"},
    ])))

    assert mgr.queue_index == 0
    assert [item["state"] for item in status["queue"]] == ["current", "completed", "pending"]
    assert status["completed"] is False


def test_put_schedule_rejects_book_with_existing_bilingual_output(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    books = tmp_path / "books"
    (books / "book_bilingual.epub").write_bytes(b"finished")
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.put_schedule(server.SchedulePayload(queue=[{"book": "book.epub"}])))

    assert exc.value.status_code == 409


def test_put_schedule_allows_reordering_completed_book_with_existing_output(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    books = tmp_path / "books"
    (books / "book_bilingual.epub").write_bytes(b"finished")
    (books / "book2.epub").write_bytes(b"source")
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)
    mgr.queue = [{"book": "book.epub"}, {"book": "book2.epub"}]
    mgr.completed_books = {"book.epub"}
    mgr.queue_index = 1
    mgr.task = mgr.queue[1]
    mgr.save()

    status = asyncio.run(server.put_schedule(server.SchedulePayload(queue=[
        {"book": "book2.epub"}, {"book": "book.epub"},
    ])))

    assert [item["book"] for item in mgr.queue] == ["book2.epub", "book.epub"]
    assert [item["state"] for item in status["queue"]] == ["current", "completed"]


def test_put_schedule_rejects_duplicate_books(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.put_schedule(server.SchedulePayload(queue=[
            {"book": "book.epub"}, {"book": "book.epub"},
        ])))
    assert exc.value.status_code == 400


def test_put_schedule_queue_cannot_be_replaced_while_scheduled_task_runs(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = True
    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.put_schedule(server.SchedulePayload(queue=[])))
    assert exc.value.status_code == 409


def test_scheduler_advances_queue_after_each_success(tmp_path, monkeypatch):
    manager = make_env(tmp_path, monkeypatch)
    (tmp_path / "books" / "book2.epub").write_bytes(b"x")
    manager.queue = [{"book": "book.epub", "model_source": "cloud"},
                     {"book": "book2.epub", "model_source": "cloud"}]
    manager.queue_index = 0
    manager.task = manager.queue[0]
    manager.enabled = True
    set_now(day(23, 0))

    asyncio.run(manager.tick())
    first = server.TASK.starts[-1]
    assert first["payload"]["book"] == "book.epub"
    first["on_complete"]()
    assert manager.queue_index == 1 and manager.completed is False
    recovered = server.ScheduleManager()
    assert recovered.queue_index == 1
    assert recovered.task["book"] == "book2.epub"
    assert recovered.completed_books == {"book.epub"}

    server.TASK.state = "completed"
    asyncio.run(manager.tick())
    second = server.TASK.starts[-1]
    assert second["payload"]["book"] == "book2.epub"
    second["on_complete"]()
    assert manager.completed is True


def test_scheduler_skips_existing_output_without_overwriting_it(tmp_path, monkeypatch):
    manager = make_env(tmp_path, monkeypatch)
    books = tmp_path / "books"
    (books / "book_bilingual.epub").write_bytes(b"keep me")
    (books / "book2.epub").write_bytes(b"source")
    manager.queue = [{"book": "book.epub"}, {"book": "book2.epub"}]
    manager.queue_index = 0
    manager.task = manager.queue[0]
    manager.enabled = True
    set_now(day(23, 0))

    asyncio.run(manager.tick())

    assert manager.completed_books == {"book.epub"}
    assert manager.queue_index == 1
    assert (books / "book_bilingual.epub").read_bytes() == b"keep me"
    assert server.TASK.starts == []

    asyncio.run(manager.tick())
    assert server.TASK.starts[-1]["payload"]["book"] == "book2.epub"
