"""Offline smoke test for the WebUI worker, previews, and nightly EPUB export."""

import asyncio
import pickle
import time
from datetime import datetime as RealDatetime

from book_fixtures import build_epub
from test_order import _read_chapter_paragraphs
from webui import server


def test_nightly_epub_flow(tmp_path, monkeypatch):
    class Clock(RealDatetime):
        current = RealDatetime(2026, 11, 27, 12, 0)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(server, "datetime", Clock)
    monkeypatch.setattr(server, "BOOKS_DIR", tmp_path)
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path)
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last-task.json")
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    # The real CLI and EPUB writer run in the subprocess with an offline translator.
    (tmp_path / "sitecustomize.py").write_text(
        "from pathlib import Path\n"
        "import time\n"
        "from book_maker.translator import ChatGPTAPI\n"
        "def translate(self, text, *args, **kwargs):\n"
        "    control = Path(__file__).parent\n"
        "    if (control / 'pause').exists():\n"
        "        (control / 'worker-ready').touch()\n"
        "        time.sleep(60)\n"
        "    return 'ZH:' + text\n"
        "ChatGPTAPI.translate = translate\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", f"{tmp_path}{server.os.pathsep}{server.PROJECT_ROOT}")
    book = tmp_path / "双语样书.epub"
    sentences = build_epub(book, n=5)
    checkpoint = server.bin_path_for(book)
    checkpoint.write_bytes(pickle.dumps(["ZH:" + s for s in sentences[:2]]))
    original_checkpoint = checkpoint.read_bytes()
    payload = {
        "book": book.name,
        "model_name": "offline-test",
        "api_base": "http://127.0.0.1:11434/v1",
    }

    async def run():
        loop = asyncio.get_running_loop()

        async def run_worker_io(executor, operation, *args):
            return operation(*args)

        # Inline worker I/O for this tiny fixture so the test can run in
        # environments that disable asyncio's cross-thread wakeup socket.
        monkeypatch.setattr(loop, "run_in_executor", run_worker_io)
        task = server.TASK
        scheduler = server.SCHEDULER
        await server.task_start(server.StartPayload(**payload, test=True, test_num=1))
        await asyncio.wait_for(task._reader_task, timeout=30)
        assert task.state == "completed", list(task.logs)
        assert not server.book_row(book)["has_bilingual"]
        preview = server.find_preview_output(book)
        assert preview is not None and preview.name == "[test][en-zh] 双语样书.epub"
        assert _read_chapter_paragraphs(preview)[:2] == [sentences[0], "ZH:" + sentences[0]]
        assert sum(p.startswith("ZH:") for p in _read_chapter_paragraphs(preview)) == 1
        assert checkpoint.read_bytes() == original_checkpoint
        reading_sample = server.read_translation(book.name, preview=True)
        assert [b["text"] for b in reading_sample["blocks"][:2]] == [
            sentences[0], "ZH:" + sentences[0],
        ]

        await server.put_schedule(server.SchedulePayload(enabled=True, task=payload))
        await scheduler.tick()
        assert not task.started_by_scheduler
        Clock.current = RealDatetime(2026, 11, 28, 1, 0)
        assert scheduler.next_edge() == ("stop", RealDatetime(2026, 11, 28, 7, 0))
        (tmp_path / "pause").touch()
        await scheduler.tick()
        assert task.started_by_scheduler and task.resume_used
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / "worker-ready").exists():
                assert task.proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
        finally:
            Clock.current = RealDatetime(2026, 11, 28, 7, 0)
            await scheduler.tick()
            await asyncio.wait_for(task._reader_task, timeout=30)
        assert task.state == "idle"
        assert server.read_bin_count(book) == 2
        assert not scheduler.completed
        (tmp_path / "pause").unlink()

        Clock.current = RealDatetime(2026, 11, 28, 23, 0)
        await scheduler.tick()
        assert task.resume_used
        await asyncio.wait_for(task._reader_task, timeout=30)
        assert task.state == "completed", list(task.logs)
        output = server.find_canonical_output(book)
        assert output is not None and output.name == "[en-zh] 双语样书.epub"
        expected = [paragraph for s in sentences for paragraph in (s, "ZH:" + s)]
        assert _read_chapter_paragraphs(output) == expected
        assert (await server.download(output.name)).path == output
        edition = server.read_translation(book.name, chapter="c1.xhtml")
        assert edition["chapters"][0]["value"] == "c1.xhtml"
        assert [b["text"] for b in edition["blocks"]] == expected
        restored = server.ScheduleManager()
        assert restored.completed
        task.state = "idle"
        await restored.tick()
        assert task.state == "idle"

    asyncio.run(run())


def test_real_worker_resumes_restored_progress_with_an_existing_edition(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    for key, value in (("BOOKS_DIR", tmp_path), ("RUNS_DIR", runs), ("CONFIG_PATH", tmp_path / "config.json"),
                       ("LAST_TASK_PATH", tmp_path / "last.json"), ("TASK", server.TaskManager())):
        monkeypatch.setattr(server, key, value)
    (tmp_path / "sitecustomize.py").write_text(
        "from pathlib import Path\n"
        "from book_maker.translator import ChatGPTAPI\n"
        "def translate(self, text, *a, **kw):\n"
        "    work = Path(__file__).parent\n"
        "    calls = work / 'calls.txt'\n"
        "    if (work / 'pause').exists() and calls.exists() and len(calls.read_text().splitlines()) == 2:\n"
        "        raise RuntimeError('simulated interruption')\n"
        "    with calls.open('a') as f: f.write(text+'\\n')\n"
        "    return 'ZH:' + text\n"
        "ChatGPTAPI.translate = translate\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", f"{tmp_path}{server.os.pathsep}{server.PROJECT_ROOT}")
    book = tmp_path / "volume.epub"
    source = build_epub(book, n=5)
    payload = dict(book=book.name, model_name="offline", api_base="http://127.0.0.1:9/v1",
                   max_segment_chars=160, language="zh-hans", source_language="en", temperature=0.35)

    async def translate(**kwargs):
        task = server.TASK
        await server.task_start(server.StartPayload(**{**payload, **kwargs}))
        await asyncio.wait_for(task._reader_task, timeout=35)
        return task.state

    (tmp_path / "pause").touch()
    assert asyncio.run(translate()) == "failed"
    state = server.book_progress(book.name)
    assert state["active"] and state["count"] == 2
    assert state["settings"]["max_segment_chars"] == 160
    assert state["settings"]["temperature"] == 0.35
    (tmp_path / "pause").unlink()
    assert asyncio.run(translate(restart=True, max_segment_chars=320)) == "completed"
    version = next(v for v in server.load_versions_index() if v["status"] == "progress")
    assert version["count"] == 2
    asyncio.run(server.restore_version(version["version_id"], server.SnapshotRequest(book=book.name)))
    restored = server.book_progress(book.name)
    assert restored["active"] and restored["has_output"]
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    assert asyncio.run(translate(**restored["settings"])) == "completed"
    assert server.TASK.resume_used and calls.read_text().splitlines() == source[2:]
    assert not server.book_progress(book.name)["active"]
