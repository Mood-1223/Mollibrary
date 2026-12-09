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


# ---------------------------------------------------------------------------
# 星期 + 多窗口：旧数据/API 迁移、归属、边界、回绕、重叠、按窗口启停
# ---------------------------------------------------------------------------

# BASE = 2026-03-10 是周二（ISO 2）；周一=03-09/03-16，周日=03-15，周三=03-11
MON = datetime(2026, 3, 16)
TUE = datetime(2026, 3, 17)
WED = datetime(2026, 3, 18)
SUN = datetime(2026, 3, 15)


def test_legacy_json_migrates_to_single_daily_window(tmp_path, monkeypatch):
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps({"enabled": True, "start": "22:00", "end": "06:00"}),
                    encoding="utf-8")
    monkeypatch.setattr(server, "SCHEDULE_PATH", path)

    mgr = server.ScheduleManager()
    assert mgr.windows == [("22:00", "06:00")]
    assert mgr.weekdays == set(server.WEEKDAYS_ALL)
    assert (mgr.start_hm, mgr.end_hm) == ("22:00", "06:00")

    st = mgr.status()
    assert st["windows"] == [{"start": "22:00", "end": "06:00"}]
    assert st["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    assert (st["start"], st["end"]) == ("22:00", "06:00")

    mgr.save()
    reloaded = server.ScheduleManager()
    assert reloaded.windows == [("22:00", "06:00")]
    assert reloaded.weekdays == set(server.WEEKDAYS_ALL)


def test_put_schedule_legacy_start_end_creates_single_window(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)

    st = asyncio.run(server.put_schedule(server.SchedulePayload(start="21:30", end="05:10")))
    assert mgr.windows == [("21:30", "05:10")]
    assert st["windows"] == [{"start": "21:30", "end": "05:10"}]
    assert st["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    assert (st["start"], st["end"]) == ("21:30", "05:10")


def test_windows_only_put_keeps_default_weekdays(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)

    st = asyncio.run(server.put_schedule(server.SchedulePayload(
        windows=[{"start": "08:00", "end": "10:00"}])))
    assert mgr.windows == [("08:00", "10:00")]
    assert mgr.weekdays == set(server.WEEKDAYS_ALL)
    assert st["windows"] == [{"start": "08:00", "end": "10:00"}]


def test_weekday_cross_day_window_belongs_to_start_day(sched):
    sched.weekdays = {1}  # 仅周一
    sched.windows = [("23:00", "07:00")]
    cases = {
        (MON, 23, 0): True,          # 周一晚段
        (TUE, 3, 0): True,           # 跨天凌晨尾段归属周一
        (TUE, 6, 59): True,
        (TUE, 23, 0): False,         # 周二未选
        (WED, 3, 0): False,          # 周三凌晨归属周二
        (MON, 6, 59): False,         # 周一凌晨归属周日
    }
    for (day_base, h, m), expected in cases.items():
        assert sched.in_window(day(h, m, base=day_base)) is expected, (day_base, h, m)


def test_weekday_only_next_edge_skips_unselected_days(sched):
    sched.weekdays = {1}
    sched.windows = [("23:00", "07:00")]
    action, when = sched.next_edge(TUE.replace(hour=10, minute=0))
    assert (action, when) == ("start", MON.replace(hour=23, minute=0) + timedelta(days=7))


def test_multi_window_boundaries_and_next_edge(sched):
    sched.weekdays = set(server.WEEKDAYS_ALL)
    sched.windows = [("08:00", "10:00"), ("12:00", "14:00")]
    cases = {
        (7, 59): False, (8, 0): True, (9, 59): True, (10, 0): False,
        (11, 0): False, (12, 0): True, (13, 59): True, (14, 0): False,
    }
    for (h, m), expected in cases.items():
        assert sched.in_window(day(h, m)) is expected, (h, m)

    assert sched.next_edge(day(11, 0)) == ("start", day(12, 0))
    assert sched.next_edge(day(13, 30)) == ("stop", day(14, 0))
    assert sched.next_edge(day(15, 0)) == ("start", day(8, 0, base=datetime(2026, 3, 11)))


def test_multi_window_each_starts_once_pauses_between(sched):
    sched.weekdays = set(server.WEEKDAYS_ALL)
    sched.windows = [("08:00", "09:00"), ("10:00", "11:00")]

    set_now(day(8, 5))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    set_now(day(8, 30))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    set_now(day(9, 0))  # 第一窗口结束 → 暂停
    asyncio.run(sched.tick())
    assert server.TASK.stops == 1

    set_now(day(10, 5))  # 第二窗口 → 再次启动；有断点 + auto_resume → 带上 --resume
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 2
    assert server.TASK.starts[-1]["resume"] is True

    set_now(day(10, 30))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 2


def test_disabled_schedule_reports_in_window_false(sched):
    sched.weekdays = set(server.WEEKDAYS_ALL)
    sched.windows = [("08:00", "22:00")]
    sched.enabled = False
    set_now(day(12, 0))
    assert sched.in_window() is True  # 时间上在窗内
    assert sched.status()["in_window"] is False  # 停用时对外恒为 false


def test_put_schedule_rejects_overlaps_but_allows_adjacent(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    overlapping = [
        ({"start": "23:00", "end": "01:00"}, {"start": "00:30", "end": "02:00"}, [7, 1]),  # 周日→周一回绕
        ({"start": "08:00", "end": "10:00"}, {"start": "09:30", "end": "11:00"}, [1]),
        ({"start": "22:00", "end": "02:00"}, {"start": "23:30", "end": "01:30"}, [3]),
        ({"start": "22:00", "end": "02:00"}, {"start": "01:00", "end": "03:00"}, [3, 4]),  # 溢出撞上周四窗
    ]
    for w1, w2, weekdays in overlapping:
        with pytest.raises(HTTPException) as e:
            asyncio.run(server.put_schedule(server.SchedulePayload(
                windows=[w1, w2], weekdays=weekdays)))
        assert e.value.status_code == 400, (w1, w2)

    # 相邻（前窗结束 = 后窗开始）合法，含跨天与回绕；同一天早晚两段互不相交也合法
    adjacent = [
        ({"start": "23:00", "end": "01:00"}, {"start": "01:00", "end": "03:00"}, [7, 1]),
        ({"start": "08:00", "end": "10:00"}, {"start": "10:00", "end": "12:00"}, [2]),
        ({"start": "22:00", "end": "02:00"}, {"start": "02:00", "end": "04:00"}, [5]),
        ({"start": "22:00", "end": "02:00"}, {"start": "01:00", "end": "03:00"}, [6]),
    ]
    for w1, w2, weekdays in adjacent:
        st = asyncio.run(server.put_schedule(server.SchedulePayload(
            windows=[w1, w2], weekdays=weekdays)))
        assert len(st["windows"]) == 2, (w1, w2)


def test_put_schedule_rejects_invalid_windows_and_weekdays(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    def expect_400(payload):
        with pytest.raises(HTTPException) as e:
            asyncio.run(server.put_schedule(payload))
        assert e.value.status_code == 400

    expect_400(server.SchedulePayload(windows=[]))
    expect_400(server.SchedulePayload(windows=[{"start": "08:00", "end": "08:00"}]))
    expect_400(server.SchedulePayload(windows=[{"start": "24:00", "end": "09:00"}]))
    expect_400(server.SchedulePayload(windows=[{"start": "08:00"}, {"start": "09:00", "end": "10:00"}]))
    expect_400(server.SchedulePayload(weekdays=[]))
    expect_400(server.SchedulePayload(weekdays=[0]))
    expect_400(server.SchedulePayload(weekdays=[1, 8]))
    expect_400(server.SchedulePayload(windows=[{"start": "08:00", "end": "10:00"}], weekdays=[9]))


def test_put_schedule_windows_weekdays_persist_and_reload(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    mgr = server.ScheduleManager()
    monkeypatch.setattr(server, "SCHEDULER", mgr)

    st = asyncio.run(server.put_schedule(server.SchedulePayload(
        windows=[{"start": "09:00", "end": "11:00"}, {"start": "20:00", "end": "01:00"}],
        weekdays=[1, 3, 5])))
    assert mgr.windows == [("09:00", "11:00"), ("20:00", "01:00")]
    assert mgr.weekdays == {1, 3, 5}
    assert (st["start"], st["end"]) == ("09:00", "11:00")  # 对外镜像第一窗口

    reloaded = server.ScheduleManager()
    assert reloaded.windows == [("09:00", "11:00"), ("20:00", "01:00")]
    assert reloaded.weekdays == {1, 3, 5}
    st2 = reloaded.status()
    assert st2["windows"] == st["windows"]
    assert st2["weekdays"] == [1, 3, 5]

    data = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert data["weekdays"] == [1, 3, 5]
    assert data["windows"] == [{"start": "09:00", "end": "11:00"},
                               {"start": "20:00", "end": "01:00"}]
    assert (data["start"], data["end"]) == ("09:00", "11:00")


# ---------------------------------------------------------------------------
# manual_stop：用户手动停止调度任务后挂起自动调度。
# 与 tick 的窗口结束自动暂停严格区分：后者不设标记、下个窗口照常续译；
# 只有明确的用户操作（保存 enabled=true 的计划 / 替换队列）才清除。
# ---------------------------------------------------------------------------

def test_manual_stop_defaults_false_for_legacy_json(tmp_path, monkeypatch):
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps({"enabled": True, "start": "23:00", "end": "07:00"}),
                    encoding="utf-8")
    monkeypatch.setattr(server, "SCHEDULE_PATH", path)

    mgr = server.ScheduleManager()
    assert mgr.manual_stop is False
    assert mgr.status()["manual_stop"] is False


def test_user_stop_of_scheduler_task_sets_persistent_manual_stop(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", sched)
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = True

    asyncio.run(server.task_stop())

    assert server.TASK.stops == 1
    assert sched.manual_stop is True
    # save_json 是 tmp+replace 原子写；落盘内容与服务重启后的 reload 都保留该意图
    data = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert data["manual_stop"] is True
    reloaded = server.ScheduleManager()
    assert reloaded.manual_stop is True
    assert reloaded.status()["manual_stop"] is True


def test_manual_stop_visible_and_persisted_during_stop(tmp_path, monkeypatch):
    # 竞态回归：manual_stop 必须在 await TASK.stop() 之前原子落盘，
    # 让调度器在停止过程任何时刻（tick / 崩溃重启）都看见挂起标记
    sched = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", sched)
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = True

    real_stop = server.TASK.stop
    during: list[tuple[bool, object]] = []

    async def stop_with_yield():
        # 模拟真实 stop 等待子进程退出的十几秒：让出事件循环后，
        # 在 stop 协程尚未返回时观察 manual_stop 与落盘状态
        await asyncio.sleep(0)
        path = tmp_path / "schedule.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        during.append((sched.manual_stop, data.get("manual_stop")))
        return await real_stop()

    monkeypatch.setattr(server.TASK, "stop", stop_with_yield)

    asyncio.run(server.task_stop())

    assert server.TASK.stops == 1
    assert during == [(True, True)]


def test_user_stop_of_manual_task_does_not_set_manual_stop(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", sched)
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = False  # 与调度器无关的手动任务

    asyncio.run(server.task_stop())

    assert server.TASK.stops == 1
    assert sched.manual_stop is False


def test_manual_stop_blocks_every_later_window(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    sched.start_hm, sched.end_hm = "23:00", "07:00"
    sched.manual_stop = True
    sched.save()

    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert server.TASK.starts == []  # 有断点 + auto_resume 也不续译

    set_now(day(23, 5, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert server.TASK.starts == []  # 后续窗口同样不自动启动


def test_user_stop_mid_window_blocks_next_window_until_reenabled(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", sched)
    sched.start_hm, sched.end_hm = "23:00", "07:00"

    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    # 用户经 /api/task/stop 手动停止调度器启动的任务
    server.TASK.state = "running"
    server.TASK.started_by_scheduler = True
    asyncio.run(server.task_stop())
    assert sched.manual_stop is True

    # 同窗口稍后与次日窗口都不再自动启动
    set_now(day(23, 30))
    asyncio.run(sched.tick())
    set_now(day(23, 5, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    # 明确的用户操作：重新保存 enabled=true 的计划 → 清除 → 本窗口立即恢复
    asyncio.run(server.put_schedule(server.SchedulePayload(enabled=True)))
    assert sched.manual_stop is False
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 2
    assert server.TASK.starts[-1]["resume"] is True


def test_replacing_queue_clears_manual_stop(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", sched)
    sched.manual_stop = True

    asyncio.run(server.put_schedule(server.SchedulePayload(queue=[{"book": "book.epub"}])))
    assert sched.manual_stop is False

    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1


def test_disabling_or_editing_plan_keeps_manual_stop(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(server, "SCHEDULER", sched)
    sched.manual_stop = True

    # 停用计划不是恢复自动调度的操作
    asyncio.run(server.put_schedule(server.SchedulePayload(enabled=False)))
    assert sched.manual_stop is True

    # 仅修改窗口时间（不带 enabled=true）也不清除
    asyncio.run(server.put_schedule(server.SchedulePayload(start="22:00", end="06:00")))
    assert sched.manual_stop is True
    assert (sched.start_hm, sched.end_hm) == ("22:00", "06:00")

    reloaded = server.ScheduleManager()
    assert reloaded.manual_stop is True


def test_window_end_auto_pause_never_sets_manual_stop_and_still_resumes(tmp_path, monkeypatch):
    sched = make_env(tmp_path, monkeypatch)
    sched.start_hm, sched.end_hm = "23:00", "07:00"

    set_now(day(23, 5))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 1

    # 窗口结束 → 调度器自动暂停（不经 /api/task/stop，绝不设 manual_stop）
    set_now(day(7, 0, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert server.TASK.stops == 1
    assert sched.manual_stop is False

    # 下个窗口照常基于检查点续译
    set_now(day(23, 5, base=datetime(2026, 3, 11)))
    asyncio.run(sched.tick())
    assert len(server.TASK.starts) == 2
    assert server.TASK.starts[-1]["resume"] is True
    assert sched.manual_stop is False
