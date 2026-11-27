"""End-to-end tests for the document_processing orchestration layer.

**Offline contract:** text-layer PDF only (``--ocr off``), no Calibre, no
network, no LLM.  The whole file runs in a few seconds.

What this file is really guarding:

* stdout is the **JSON event protocol** (DESIGN §5.3) — one object per line,
  nothing else.  ``webui``'s future ``DocumentJobManager`` parses it line by
  line, so a single stray ``print`` is a regression;
* the phase-1 acceptance gate: ``make_ebook.py --pdf sample_text.pdf
  --formats epub --ocr off`` yields a structurally valid EPUB with a correct
  table of contents and no mojibake;
* 书签优先 (R7/R10) actually happens — chapters must come out as
  ``source='bookmark'``, not ``'heuristic'``;
* ``--resume`` / ``--stage`` / ``--mode review`` / ``--from-review`` all read
  the DB instead of reopening the PDF;
* ``ocr_blocks.original_text`` survives every stage (hard requirement #5).
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path

import pytest

from document_processing import analyzer, cli as dp_cli, ebook_builder, models
from document_processing import extractor, pipeline, storage
from document_processing.config import DocConfig, ProofreadConfig

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]

DOC = "e2e-doc"
#: DESIGN §5.3 — the only event names a run may emit
PROTOCOL_EVENTS = frozenset({
    "stage", "progress", "log", "page", "qc", "await_review", "result", "fatal",
})
HEADER_SNIPPET = "测试版"          # 夹具页眉「《雾中来信》 · 测试版」的独有片段
PARA_SNIPPET = "雾从河面上升起来"   # 第一章正文片段
CORRECTED = "【人工校正】这一段被手动改过了。"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def make_cfg(root: Path, pdf: str, **kw) -> DocConfig:
    """A phase-1 config: text layer only, one doc per tmp_path."""
    defaults = dict(pdf=str(pdf), doc_root=str(root / "library"), doc_id=DOC,
                    formats=["epub"], ocr="off")
    defaults.update(kw)
    return DocConfig(**defaults)


def run_capture(cfg: DocConfig) -> tuple[int, list[dict]]:
    """``pipeline.run`` with stdout captured; **every line must be JSON**.

    ``json.loads`` raising here *is* the protocol failure the test is about,
    so no try/except: let it blow up with the offending line in the message.
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = pipeline.run(cfg)
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    events = []
    for line in lines:
        assert line.lstrip().startswith("{"), f"stdout 混入非协议行：{line!r}"
        events.append(json.loads(line))
    return code, events


def stage_events(events: list[dict]) -> dict[str, str]:
    """{stage: 最后一次的 state}。"""
    out: dict[str, str] = {}
    for ev in events:
        if ev["event"] == "stage":
            out[ev["stage"]] = ev["state"]
    return out


def logs(events: list[dict], level: str | None = None) -> list[str]:
    return [e["msg"] for e in events
            if e["event"] == "log" and (level is None or e.get("level") == level)]


def open_conn(cfg: DocConfig) -> sqlite3.Connection:
    return storage.open_db(cfg.db_path())


def epub_paths(cfg: DocConfig) -> list[Path]:
    return [Path(r["path"]) for r in storage.list_outputs(open_conn(cfg), cfg.doc_id)
            if r["fmt"] == "epub"]


def epub_raw_text(epub_path: Path) -> str:
    """All xhtml inside the zip, decoded (raw text, not re-flowed)."""
    with zipfile.ZipFile(str(epub_path)) as zf:
        return "".join(zf.read(n).decode("utf-8")
                       for n in sorted(zf.namelist()) if n.endswith(".xhtml"))


def read_book(epub_path: Path):
    from ebooklib import epub
    return epub.read_epub(str(epub_path), options={"ignore_ncx": True})


def chapter_paragraphs(book) -> tuple[list[str], list[str]]:
    """(headings, <p> texts) across every chap_*.xhtml, in file order."""
    from ebooklib import ITEM_DOCUMENT
    from lxml import html as lhtml
    headings: list[str] = []
    paragraphs: list[str] = []
    items = sorted((i for i in book.get_items_of_type(ITEM_DOCUMENT)
                    if i.get_name().startswith("chap_")), key=lambda x: x.get_name())
    for item in items:
        tree = lhtml.fromstring(item.get_body_content().decode("utf-8"))
        headings += [h.text_content() for h in tree.xpath("//h1 | //h2 | //h3")]
        paragraphs += [p.text_content() for p in tree.xpath("//p")]
    return headings, paragraphs


def bookmark_titles(pdf_path: str) -> list[str]:
    """Top-level PDF outline titles (the ones 书签优先 must honour)."""
    marks = analyzer.get_metadata(pdf_path).bookmarks
    if not marks:
        return []
    top = min(int(level) for level, _t, _p in marks)
    return [str(title) for level, title, _p in marks if int(level) == top]


# ---------------------------------------------------------------------------
# one shared full run for the read-only assertions
# ---------------------------------------------------------------------------


def test_scanned_pdf_without_ocr_degrades_loudly(tmp_path, sample_scanned_pdf):
    """纯扫描件 + ``--ocr off``：仍出合法 EPUB，但必须把「书是空的」说成 warning。"""
    cfg = make_cfg(tmp_path, sample_scanned_pdf)
    code, events = run_capture(cfg)
    assert code == 0, events
    assert stage_events(events)["epub"] == "done"
    assert any("识别文本" in m for m in logs(events, "warn")), events
    conn = open_conn(cfg)
    try:
        assert storage.block_count(conn, cfg.doc_id) == 0
        assert storage.get_document(conn, cfg.doc_id)["state"] == "completed_with_warnings"
        assert [r["page_kind"] for r in storage.list_page_states(conn, cfg.doc_id, limit=None)] \
            == ["scanned"] * storage.get_document(conn, cfg.doc_id)["page_count"]
    finally:
        conn.close()
    out = epub_paths(cfg)
    assert out and zipfile.is_zipfile(str(out[0]))


@pytest.fixture(scope="module")
def sample_text_pdf():
    """本文件内覆盖 conftest 的同名夹具：模块级作用域，让下面那次完整跑
    能被所有只读断言共享（一次跑 ≈2s，重复 8 次会拖慢验收门）。"""
    p = Path(__file__).resolve().parent / "fixtures" / "sample_text.pdf"
    if not p.is_file():
        pytest.skip(f"测试夹具缺失: {p}")
    return str(p)


@pytest.fixture(scope="module")
def built(tmp_path_factory, sample_text_pdf):
    root = tmp_path_factory.mktemp("e2e")
    cfg = make_cfg(root, sample_text_pdf)
    code, events = run_capture(cfg)
    return {"root": root, "cfg": cfg, "code": code, "events": events,
            "pdf": sample_text_pdf}


# ---------------------------------------------------------------------------
# 1. 端到端：EPUB 结构 / 目录 / 中文 / 页眉页脚不混进正文
# ---------------------------------------------------------------------------


def test_end_to_end_epub(built, sample_text_pdf):
    assert built["code"] == 0
    assert not [e for e in built["events"] if e["event"] == "fatal"]

    out = epub_paths(built["cfg"])
    assert len(out) == 1, out
    epub_path = out[0]
    assert epub_path.is_file() and epub_path.suffix == ".epub"
    assert zipfile.is_zipfile(str(epub_path))

    book = read_book(epub_path)
    assert book.toc, "目录为空"
    headings, paragraphs = chapter_paragraphs(book)
    assert len(headings) > 1, "反读章节数应大于 1"
    # 中文不乱码：正文片段原样存在，且没有替换符
    text = epub_raw_text(epub_path)
    assert PARA_SNIPPET in text and "�" not in text
    # 页眉/页码只打标不入库到正文（要求 #7：不删数据，但不进 EPUB）
    body = "\n".join(paragraphs)
    assert HEADER_SNIPPET not in body
    assert not [p for p in paragraphs if re.fullmatch(r"-\s*\d+\s*-", p.strip())]
    # 封面真的在 EPUB 里（缺陷 2：workdir 探测必须一致）
    names = zipfile.ZipFile(str(epub_path)).namelist()
    assert any(re.search(r"cover\.(jpg|png)$", n) for n in names), names


def test_epub_paragraphs_do_not_duplicate_headings(built):
    """缺陷 4：标题只以 <h1>/<h2>/<h3> 出现，不再作为 <p> 重复一遍。"""
    book = read_book(epub_paths(built["cfg"])[0])
    headings, paragraphs = chapter_paragraphs(book)
    assert set(headings) & set(paragraphs) == set()


# ---------------------------------------------------------------------------
# 2. 事件协议严格性（server 能解析的前提）
# ---------------------------------------------------------------------------


def test_event_protocol_is_machine_parseable(built):
    events = built["events"]
    assert events, "stdout 没有任何事件"
    for ev in events:
        assert ev["event"] in PROTOCOL_EVENTS, ev
        assert isinstance(ev["event"], str)
    for ev in events:
        if ev["event"] == "stage":
            assert ev["stage"] in models.STAGES, ev
            assert ev["state"] in ("start", "done", "skip"), ev
        if ev["event"] == "progress":
            assert ev["stage"] in models.STAGES, ev
        if ev["event"] == "page":
            assert isinstance(ev["page_number"], int)

    # 每个真正执行的阶段都 start → done；跳过的阶段只有 skip
    states = stage_events(events)
    order = [s for s in models.STAGES if s in states]
    assert order == sorted(order, key=models.STAGES.index), "阶段事件顺序与 STAGES 不一致"
    assert "result" in [e["event"] for e in events], "缺 result 事件"
    result = [e for e in events if e["event"] == "result"][-1]
    assert [o["format"] for o in result["outputs"]] == ["epub"]
    # 本次运行不该出现 warn 级别以上的事件（ocr/校对/转换都在范围外）
    assert not logs(events, "error"), events


# ---------------------------------------------------------------------------
# 3. run.jsonl 全量事件持久化（DESIGN §3.2）
# ---------------------------------------------------------------------------


def test_run_log_jsonl_written(built):
    cfg = built["cfg"]
    log_path = cfg.run_log_path()
    assert log_path.is_file(), log_path
    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) >= len(built["events"])
    assert all(json.loads(ln)["event"] in PROTOCOL_EVENTS for ln in lines)
    # 配置快照也落了盘（密钥脱敏，DESIGN §5.2）
    assert (cfg.resolved_workdir() / "job.json").is_file()


# ---------------------------------------------------------------------------
# 4. 书签优先（缺陷 1）：DB 章节 + EPUB 目录都要对得上书签
# ---------------------------------------------------------------------------


def test_chapters_come_from_pdf_bookmarks(built, sample_text_pdf):
    cfg = built["cfg"]
    conn = open_conn(cfg)
    try:
        marks = storage.get_bookmarks(conn, cfg.doc_id)
        assert marks == analyzer.get_metadata(sample_text_pdf).bookmarks, "书签快照未落库"
        rows = storage.list_chapters(conn, cfg.doc_id)
    finally:
        conn.close()

    top = bookmark_titles(sample_text_pdf)
    assert len(top) == 3, top
    # ★ 必须是 bookmark，不能退化成 heuristic
    assert {r["source"] for r in rows} == {"bookmark"}, rows
    by_title = [r["title"] for r in rows]
    # 顶层书签逐一对应、顺序一致
    assert [t for t in by_title if t in top] == top, by_title
    # 段落守恒（chapter_detector 的硬断言）要求第一个书签之前的封面页内容
    # 单列一章「前言」，所以章节数 = 书签数 或 书签数 + 1
    extras = [t for t in by_title if t not in top]
    assert all(t == "前言" for t in extras), by_title
    assert len(rows) in (len(top), len(top) + 1)

    book = read_book(epub_paths(cfg)[0])
    toc_titles = [item.title for item in book.toc]
    assert [t for t in toc_titles if t in top] == top, toc_titles


def test_heuristic_chapters_never_leak_when_bookmarks_exist(built):
    """同一份 DB 上重建（不带内存章节）也必须沿用书签章节。"""
    cfg = built["cfg"]
    conn = open_conn(cfg)
    try:
        rows = storage.list_chapters(conn, cfg.doc_id)
        assert rows and all(r["source"] == "bookmark" for r in rows)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 5. checkpoint / resume
# ---------------------------------------------------------------------------


def test_resume_skips_completed_stages(tmp_path, sample_text_pdf):
    cfg = make_cfg(tmp_path, sample_text_pdf)
    first_code, first_events = run_capture(cfg)
    assert first_code == 0
    assert storage.stage_done(cfg, "epub"), "epub 阶段未写 checkpoint"

    second_code, second_events = run_capture(cfg)
    states = stage_events(second_events)
    assert all(states[s] == "skip" for s in models.STAGES), states
    assert second_code == 0
    assert not [m for m in logs(second_events, "warn") if "不适用" not in m], second_events
    # 产物仍然正确，且没有被重复登记
    outs = storage.list_outputs(open_conn(cfg), cfg.doc_id)
    assert [o["fmt"] for o in outs] == ["epub"], outs
    assert read_book(epub_paths(cfg)[0]).toc


def test_stage_start_point_skips_earlier_stages(tmp_path, sample_text_pdf):
    cfg = make_cfg(tmp_path, sample_text_pdf)
    assert run_capture(cfg)[0] == 0

    rebuild = make_cfg(tmp_path, sample_text_pdf, stage="epub", resume=False,
                       formats=["epub", "txt"])
    code, events = run_capture(rebuild)
    states = stage_events(events)
    for stage in ("analyze", "extract", "layout", "ocr", "order", "chapters", "proofread"):
        assert states[stage] == "skip", (stage, states)
    assert states["epub"] == "done" and states["convert"] == "skip"
    assert code == 0
    # 内存里没有章节（chapters 阶段被跳过）→ build_epub 必须从 DB 复原
    assert any("沿用库中已存章节" in m for m in logs(events)), events
    formats = sorted(o["fmt"] for o in storage.list_outputs(open_conn(rebuild), DOC))
    assert formats == ["epub", "txt"]


# ---------------------------------------------------------------------------
# 6/7. mode=review 停住 → 人工校正 → --from-review 建书
# ---------------------------------------------------------------------------


def test_mode_review_halts_before_building(tmp_path, sample_text_pdf):
    cfg = make_cfg(tmp_path, sample_text_pdf, mode="review")
    code, events = run_capture(cfg)
    assert code == 0
    assert any(e["event"] == "await_review" for e in events), events
    states = stage_events(events)
    assert states["chapters"] == "done"
    assert "epub" not in states, "review 模式不该建书"
    assert not [p for p in Path(cfg.resolved_output_dir()).iterdir() if p.suffix == ".epub"]
    conn = open_conn(cfg)
    try:
        assert storage.get_document(conn, cfg.doc_id)["state"] == "awaiting_review"
        assert storage.stage_done(cfg, "chapters")
    finally:
        conn.close()

    # 再跑一次 review（章节已有 checkpoint）也必须停住，不能绕过审核建书
    code2, events2 = run_capture(make_cfg(tmp_path, sample_text_pdf, mode="review"))
    assert code2 == 0
    assert stage_events(events2)["chapters"] == "skip"
    assert any(e["event"] == "await_review" for e in events2), events2
    assert "epub" not in stage_events(events2), events2


def test_from_review_builds_with_human_correction(tmp_path, sample_text_pdf):
    cfg = make_cfg(tmp_path, sample_text_pdf, mode="review")
    assert run_capture(cfg)[0] == 0

    conn = open_conn(cfg)
    try:
        row = next(storage.iter_effective_book(conn, cfg.doc_id, body_only=True))
        storage.upsert_correction(conn, document_id=cfg.doc_id,
                                  page_number=int(row["page_number"]),
                                  block_id=str(row["block_id"]),
                                  corrected_text=CORRECTED, corrected_by="human")
        original = row["original_text"]
    finally:
        conn.close()

    build = make_cfg(tmp_path, sample_text_pdf, from_review=True)
    code, events = run_capture(build)
    assert code == 0
    states = stage_events(events)
    for stage in ("analyze", "extract", "layout", "ocr", "order", "chapters", "proofread"):
        assert states[stage] == "skip", (stage, states)
    assert states["epub"] == "done"
    out = epub_paths(cfg)
    assert out, "from_review 未产出 EPUB"
    text = epub_raw_text(out[0])
    assert CORRECTED in text
    assert "未提取到封面" not in "\n".join(logs(events, "warn"))  # 封面仍在 workdir

    conn = open_conn(cfg)
    try:
        # 原文一字未改（要求 #5/#6）
        blocks = {b["block_id"]: b["original_text"]
                  for b in storage.page_blocks(conn, cfg.doc_id, int(row["page_number"]))}
        assert blocks[row["block_id"]] == original
        # 缺陷 1 的第二条：--from-review 路径下章节来源仍是 bookmark
        assert {c["source"] for c in storage.list_chapters(conn, cfg.doc_id)} == {"bookmark"}
        assert storage.get_document(conn, cfg.doc_id)["state"] == "completed"
    finally:
        conn.close()


def test_manual_chapters_survive_rebuild_and_bad_anchors_conserve(tmp_path, sample_text_pdf):
    """缺陷 1 第 3 条：锚点找不到要钳制并告警，但**段落守恒**，且人工章节不被重算冲掉。"""
    cfg = make_cfg(tmp_path, sample_text_pdf)
    assert run_capture(cfg)[0] == 0

    conn = open_conn(cfg)
    try:
        rows = storage.list_chapters(conn, cfg.doc_id)
        assert rows
        manual = [models.Chapter(title=(f"人工章{k}" if k else rows[k]["title"]),
                                 level=int(rows[k]["level"]), page_start=int(rows[k]["page_start"]),
                                 # 全部换成不存在于当前段落列表的锚点 → 必须钳制
                                 first_block="99:p9999b999" if k else rows[k]["first_block"],
                                 source="manual")
                  for k in range(len(rows))]
        storage.replace_chapters(conn, cfg.doc_id, manual)
        paras = ebook_builder.paragraphs_from_db(conn, cfg.doc_id, join=True, stitch=True)
    finally:
        conn.close()

    code, events = run_capture(make_cfg(tmp_path, sample_text_pdf, stage="epub", resume=False))
    assert code == 0
    assert any("钳制" in m for m in logs(events, "warn")), events
    text = re.sub(r"\s+", "", epub_raw_text(epub_paths(cfg)[0]))
    # 段落守恒：一个都不能少（无遗漏即无重复，建书只切区间）
    missing = [t for t, _a in paras if re.sub(r"\s+", "", t) not in text]
    assert not missing, [m[:40] for m in missing[:3]]
    # 人工章节的标题被沿用，而不是被重新分章覆盖
    assert "人工章1" in text
    conn = open_conn(cfg)
    try:
        assert {c["source"] for c in storage.list_chapters(conn, cfg.doc_id)} == {"manual"}
    finally:
        conn.close()


def test_restored_chapters_never_drop_leading_paragraphs(tmp_path, sample_text_pdf):
    """失效锚点「页号合法但落在更后面」时，首章必须回到第 0 段（评审 #5 复现的丢正文）。"""
    cfg = make_cfg(tmp_path, sample_text_pdf)
    assert run_capture(cfg)[0] == 0

    conn = open_conn(cfg)
    try:
        paras = ebook_builder.paragraphs_from_db(conn, cfg.doc_id, join=True, stitch=True)
        assert len(paras) > 4
        last_page = max(int(a.split(":", 1)[0]) for _t, a in paras)
        # 只留一章，锚点指向**最后一页**的第一块 → 落点远在列表中部
        tail_anchor = [a for _t, a in paras if a.startswith(f"{last_page}:")][0]
        storage.replace_chapters(conn, cfg.doc_id, [
            models.Chapter(title="唯一章", first_block=tail_anchor,
                           page_start=last_page, source="manual")])
        rows = storage.list_chapters(conn, cfg.doc_id)
        rebuilt = ebook_builder._chapters_from_rows(rows, paras)
        got = [p for ch in rebuilt for p in ch.paragraphs]
        assert got == [t for t, _a in paras], f"头部段落被丢弃：{got[:1]} vs {paras[:1]}"
    finally:
        conn.close()


def test_txt_only_format_never_builds_an_epub(tmp_path, sample_text_pdf):
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["txt"])
    code, events = run_capture(cfg)
    assert code == 0
    outs = storage.list_outputs(open_conn(cfg), cfg.doc_id)
    assert [o["fmt"] for o in outs] == ["txt"], outs
    assert Path(outs[0]["path"]).is_file()
    assert not epub_paths(cfg)


# ---------------------------------------------------------------------------
# 7b. 评审回归：优先级倒置 / checkpoint 毒化 / 审核闸位置
# ---------------------------------------------------------------------------


def test_pipeline_does_not_let_env_override_explicit_doc_root(tmp_path, sample_text_pdf,
                                                              monkeypatch):
    """``MOL_DOC_DIR`` 不能反过来压过 ``--doc-root``（run() 里再 apply_env 的老 bug）。"""
    env_root = tmp_path / "from-env"
    want_root = tmp_path / "from-cli"
    monkeypatch.setenv("MOL_DOC_DIR", str(env_root))
    parser = dp_cli.build_parser()
    args = parser.parse_args(["--pdf", sample_text_pdf, "--doc-root", str(want_root),
                              "--formats", "epub", "--ocr", "off", "--doc-id", "prio-doc"])
    cfg = dp_cli.config_from_args(args)
    assert pipeline.run(cfg) == 0
    assert (want_root / "documents.db").is_file(), "数据落到了 env 目录，命令行被覆盖"
    assert not env_root.exists(), "MOL_DOC_DIR 不应参与本次运行"
    assert list((want_root / "jobs" / "prio-doc" / "out").glob("*.epub"))


def test_changed_formats_invalidates_checkpoint(tmp_path, sample_text_pdf):
    """run1 只要 epub、run2 要 txt：旧 checkpoint 必须作废，否则 txt 永远产不出。"""
    cfg1 = make_cfg(tmp_path, sample_text_pdf)
    assert run_capture(cfg1)[0] == 0
    assert storage.stage_done(cfg1, "epub")

    cfg2 = make_cfg(tmp_path, sample_text_pdf, formats=["epub", "txt"])
    code, events = run_capture(cfg2)
    assert code == 0, events
    assert stage_events(events)["epub"] == "done", "范围变化后 epub 阶段应重跑"
    assert any("范围已变化" in m for m in logs(events)), events
    formats = {o["fmt"] for o in storage.list_outputs(open_conn(cfg2), cfg2.doc_id)}
    assert formats == {"epub", "txt"}, formats


def test_deferred_stage_writes_no_checkpoint(tmp_path, sample_text_pdf, monkeypatch):
    """「这层还没实现」≠「这层做完了」：不得留 done 标记毒化后续阶段的续跑。

    ★ CCR-C1（阶段 2 收口）：这条测试原本断言 ``states["ocr"] == "skip"``，那是把
    「OCR 层尚未交付」写死了 —— 层一交付它就必然失败。它真正要测的是 **DEFERRED 语义**，
    不是某一层的交付状态，所以改成 monkeypatch 掉 ``lazy_layer`` 来**制造**缺失场景。
    这样阶段 3/4/5 陆续交付时这条测试不用再改。"""
    monkeypatch.setattr(pipeline, "lazy_layer", lambda _name: None)
    cfg = make_cfg(tmp_path, sample_text_pdf, ocr="auto", formats=["epub", "azw3"])
    code, events = run_capture(cfg)
    assert code == 2, events          # 要了 azw3 没拿到 = 部分失败
    states = stage_events(events)
    assert states["ocr"] == "skip" and states["convert"] == "skip" and states["qc"] == "skip"
    ck = cfg.checkpoint_dir()
    for stage in ("ocr", "convert", "qc"):
        assert not (ck / f"{stage}.done").exists(), f"{stage} 未实现却被记成已完成"
        assert not (ck / f"{stage}.scope").exists(), f"{stage} 未实现却写了范围指纹"
    assert (ck / "epub.done").is_file(), "真做完的阶段仍要有 checkpoint"


def test_ocr_stage_is_done_once_layer_delivered(tmp_path, sample_text_pdf):
    """阶段 2 交付后的真实形态：纯文字 PDF + ``--ocr auto`` = 0 页需识别 → **done**。

    与上面那条互为对照：DEFERRED 只在层真的缺失时出现，不能把「没有页需要 OCR」
    当成「做不了」—— 否则续跑永远要重试这一阶段。"""
    cfg = make_cfg(tmp_path, sample_text_pdf, ocr="auto", formats=["epub"])
    code, events = run_capture(cfg)
    assert code == 0, logs(events, "error")
    assert stage_events(events)["ocr"] == "done", stage_events(events)
    assert (cfg.checkpoint_dir() / "ocr.done").is_file()


def test_review_gate_sits_after_proofread(tmp_path, sample_text_pdf, monkeypatch):
    """CONTRACT 伪代码把 await_review 画在 proofread **之后**：开校对时它必须被尝试过。

    ★ 阶段 3 收口（与 CCR-C1 同类）：这条测试原本靠「proofread 层缺失 ⇒ DEFERRED ⇒
    warn 含『校对』」来*间接*证明停闸点在 proofread 之后。层一交付，``proofread_blocks``
    就会真的去连本机 Ollama（127.0.0.1:11434 在本机可达）——既慢（3 次重试 2/4/8s 退避）
    又会往测试库里写 LLM 校正，是个非密闭陷阱。改成注入一个**假 proofread 层**：只记录
    它被调用过、返回成功 stats，绝不碰网络。断言从「warn 含校对」换成「proofread 阶段
    确实被走到」，这才是测试真正的意图，且阶段 3 交付后无需再改。"""
    called: list[str] = []

    class FakeProofreadModule:
        @staticmethod
        def proofread_blocks(conn, cfg, doc_id):
            called.append(doc_id)
            return {"batches": 1, "changed": 0, "unchanged": 0,
                    "failed_batches": 0, "pages": []}

    real_lazy = pipeline.lazy_layer

    def fake_lazy(name):
        return FakeProofreadModule if name == "proofread_llm" else real_lazy(name)

    monkeypatch.setattr(pipeline, "lazy_layer", fake_lazy)
    cfg = make_cfg(tmp_path, sample_text_pdf, mode="review",
                  proofread=ProofreadConfig(enabled=True))
    code, events = run_capture(cfg)
    assert code == 0
    assert called == [cfg.doc_id], "开校对时 proofread 阶段必须被走到（停闸点在其后）"
    assert any(e["event"] == "await_review" for e in events)
    assert stage_events(events).get("proofread") == "done", "proofread 阶段没被尝试"
    assert "epub" not in stage_events(events), "停闸后不得顺手建书"
    conn = open_conn(cfg)
    try:
        assert storage.get_document(conn, cfg.doc_id)["state"] == "awaiting_review"
    finally:
        conn.close()


def test_stage_epub_with_review_mode_still_builds(tmp_path, sample_text_pdf):
    """``--stage epub`` 就是「现在给我建书」，审核闸不得拦它。"""
    cfg = make_cfg(tmp_path, sample_text_pdf)
    assert run_capture(cfg)[0] == 0
    code, events = run_capture(make_cfg(tmp_path, sample_text_pdf, stage="epub",
                                         mode="review", resume=False))
    assert not [e for e in events if e["event"] == "await_review"], events
    assert stage_events(events)["epub"] == "done"
    assert code == 0


def test_cli_usage_error_and_help_stay_off_stdout(tmp_path, sample_text_pdf):
    """参数写错 / --help 都不能往 stdout 吐人类文本（协议），退出码也不撞 2。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        help_code = dp_cli.main(["--help"])
    assert help_code == 0
    assert buf.getvalue() == "", "帮助文本混进了 stdout"

    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        bad_code = dp_cli.main(["--no-such-option"])
    assert bad_code == 1, bad_code
    lines = [json.loads(ln) for ln in buf2.getvalue().splitlines() if ln.strip()]
    assert all(e["event"] in PROTOCOL_EVENTS for e in lines), lines
    assert any(e["event"] == "fatal" for e in lines), lines


# ---------------------------------------------------------------------------
# 8. 加密 / 不存在的 PDF → 非 0 + fatal 事件，不抛未捕获异常
# ---------------------------------------------------------------------------


def test_missing_pdf_returns_fatal_not_traceback(tmp_path):
    cfg = make_cfg(tmp_path, str(tmp_path / "nope.pdf"))
    code, events = run_capture(cfg)
    assert code == 1
    fatal = [e for e in events if e["event"] == "fatal"]
    assert fatal and "不存在" in fatal[0]["msg"], events


def test_bad_config_value_is_fatal(tmp_path, sample_text_pdf):
    cfg = make_cfg(tmp_path, sample_text_pdf, ocr="not-an-engine")
    code, events = run_capture(cfg)
    assert code == 1
    assert any(e["event"] == "fatal" for e in events), events


@pytest.mark.skipif(not analyzer.pymupdf_available(), reason="需要 pymupdf")
def test_encrypted_pdf_is_fatal(tmp_path, sample_text_pdf):
    import pymupdf

    enc = tmp_path / "encrypted.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 70), "secret text")
    doc.save(str(enc), encryption=pymupdf.PDF_ENCRYPT_AES_256,
             owner_pw="owner", user_pw="secret")
    doc.close()

    cfg = make_cfg(tmp_path, str(enc))
    code, events = run_capture(cfg)
    assert code == 1
    fatal = [e for e in events if e["event"] == "fatal"]
    assert fatal and "加密" in fatal[0]["msg"], events
    assert [e for e in events if e["event"] == "stage" and e["state"] == "done"] == []


# ---------------------------------------------------------------------------
# 9. 原文不可变（端到端证据）
# ---------------------------------------------------------------------------


def test_original_text_survives_the_whole_pipeline(built, sample_text_pdf):
    cfg = built["cfg"]
    conn = open_conn(cfg)
    try:
        assert storage.block_count(conn, cfg.doc_id) > 0
        rows = [b for page in range(0, 4)
                for b in storage.page_blocks(conn, cfg.doc_id, page)]
        assert rows
        # 与「从 PDF 重新提取的同 block_id」逐块比对
        remapped = {}
        for page_no in range(0, 4):
            for blk in extractor.extract_page_blocks(sample_text_pdf, page_no):
                remapped[blk.block_id] = blk.original_text
        for row in rows:
            assert row["block_id"] in remapped, row["block_id"]
            assert row["original_text"] == remapped[row["block_id"]], row["block_id"]
        # 校正表存在也不影响 original_text
        storage.upsert_correction(conn, document_id=cfg.doc_id, page_number=0,
                                  block_id=rows[0]["block_id"], corrected_text="改写测试",
                                  corrected_by="human")
        again = storage.page_blocks(conn, cfg.doc_id, int(rows[0]["page_number"]))
        assert [r for r in again if r["block_id"] == rows[0]["block_id"]][0]["original_text"] \
            == rows[0]["original_text"]
        # 但有效文本视图必须取校正后的值（COALESCE）
        eff = [r for r in storage.effective_blocks(conn, cfg.doc_id, 0)
               if r["block_id"] == rows[0]["block_id"]][0]
        assert eff["effective_text"] == "改写测试" and eff["text_origin"] == "human"
        # 撤销校正 = 回到原文；顺手把共享夹具的库恢复干净
        assert storage.delete_correction(conn, cfg.doc_id, 0, rows[0]["block_id"])
        back = [r for r in storage.effective_blocks(conn, cfg.doc_id, 0)
                if r["block_id"] == rows[0]["block_id"]][0]
        assert back["effective_text"] == rows[0]["original_text"]
        assert back["text_origin"] == "original"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# R5：缝合全链路一致，且关得掉
# ---------------------------------------------------------------------------


def test_stitch_toggle_keeps_txt_characters_identical(built):
    """缝合只接断行、绝不改字：去空白后逐字符相同。"""
    cfg = built["cfg"]
    conn = open_conn(cfg)
    try:
        a = ebook_builder.build_txt(conn, cfg.doc_id, cfg.resolved_output_dir() / "s_on.txt",
                                    stitch=True)
        b = ebook_builder.build_txt(conn, cfg.doc_id, cfg.resolved_output_dir() / "s_off.txt",
                                    stitch=False)
        # 段落数确实不同，否则这条断言等于什么都没测
        on = ebook_builder.paragraphs_from_db(conn, cfg.doc_id, join=True, stitch=True)
        off = ebook_builder.paragraphs_from_db(conn, cfg.doc_id, join=True, stitch=False)
    finally:
        conn.close()
    assert len(on) < len(off), (len(on), len(off))
    text_a = re.sub(r"\s+", "", a.read_text(encoding="utf-8"))
    text_b = re.sub(r"\s+", "", b.read_text(encoding="utf-8"))
    assert text_a == text_b, "缝合改变了正文字符（要求 #7）"
    # R5「全链路一致」：cfg 开着缝合建的书，TXT 的每一个段落都能在 EPUB 里找到
    epub_body = re.sub(r"\s+", "", epub_raw_text(epub_paths(cfg)[0]))
    txt_paras = [re.sub(r"\s+", "", p) for p in a.read_text(encoding="utf-8").split("\n\n")]
    missing = [p for p in txt_paras if p and p not in epub_body]
    assert not missing, f"TXT 与 EPUB 分段不一致：{missing[:2]}"
    assert len(on) == len(txt_paras) - 1, (len(on), len(txt_paras))  # 「前言」章无对应段落


def test_cli_no_stitch_flag_turns_off_stitching(sample_text_pdf):
    parser = dp_cli.build_parser()
    args = parser.parse_args(["--pdf", sample_text_pdf, "--no-stitch"])
    cfg = dp_cli.config_from_args(args)
    assert cfg.stitch_paragraphs is False
    args = parser.parse_args(["--pdf", sample_text_pdf, "--stitch"])
    assert dp_cli.config_from_args(args).stitch_paragraphs is True
    # JSON 配置项（含 stitch 别名）也认
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        raw = Path(td) / "cfg.json"
        raw.write_text(json.dumps({"pdf": sample_text_pdf, "stitch": False,
                                   "formats": ["epub"], "ocr": "off"}), encoding="utf-8")
        loaded = dp_cli.config_from_args(parser.parse_args(["--config", str(raw)]))
        assert loaded.stitch_paragraphs is False and loaded.formats == ["epub"]


# ---------------------------------------------------------------------------
# 要求 #11：Calibre 缺失时 EPUB 照出，只给 warning
# ---------------------------------------------------------------------------


def test_requested_azw3_without_calibre_still_delivers_epub(tmp_path, sample_text_pdf,
                                                            monkeypatch):
    """要求 #11：Calibre 未安装时仍须交付 EPUB，azw3 缺失只降级为部分失败（退出码 2）。

    ★ 阶段 4 收口（与 CCR-C1 / proofread 同类）：这条测试原本靠「calibre_adapter 层缺失
    ⇒ DEFERRED」来*间接*模拟「没有 Calibre」。但本机 /usr/bin/ebook-convert **真的在 PATH
    里**——层一交付，convert_document 就会真去转换、产出 azw3、退出码变 0，测试必炸。
    改成注入一个**假 calibre 层**，确定性地返回「找不到 Calibre」的形状（outputs=[] +
    一条 warning），与真模块在 Calibre 缺失时的返回一致。这样无论层是否交付、本机是否
    装了 Calibre，测试都密闭且语义不变。"""
    class FakeCalibreModule:
        @staticmethod
        def convert_document(conn, cfg, document_id, formats):
            # 模拟 find_ebook_convert() -> None：不产出任何文件，只回一条警告
            return ([], ["未检测到 Calibre ebook-convert，已保留 EPUB；"
                         "安装 Calibre 或设置 MOL_EBOOK_CONVERT 后可导出 AZW3"])

    real_lazy = pipeline.lazy_layer

    def fake_lazy(name):
        return FakeCalibreModule if name == "calibre_adapter" else real_lazy(name)

    monkeypatch.setattr(pipeline, "lazy_layer", fake_lazy)
    cfg = make_cfg(tmp_path, sample_text_pdf)
    assert run_capture(cfg)[0] == 0
    rebuild = make_cfg(tmp_path, sample_text_pdf, formats=["epub", "azw3"],
                       stage="epub", resume=False)
    code, events = run_capture(rebuild)
    warns = logs(events, "warn")
    assert any("azw3" in w for w in warns), events
    assert epub_paths(cfg), "EPUB 被转换失败拖掉了（违反要求 #11）"
    assert read_book(epub_paths(cfg)[0]).toc
    conn = open_conn(cfg)
    try:
        assert storage.get_document(conn, cfg.doc_id)["state"] == "completed_with_warnings"
    finally:
        conn.close()
    assert code == 2  # 部分失败：要了 azw3 没拿到


def test_resume_after_calibre_install_produces_azw3(tmp_path, sample_text_pdf, monkeypatch):
    """CCR-F2 回归：首轮缺 Calibre ⇒ convert 必须 DEFERRED（stage=skip、**不落 convert.done**）；
    「装好 Calibre」后同一 doc_id ``--resume`` 必须补出 azw3，而不是被旧 checkpoint 永久跳过。

    旧代码在缺 Calibre 时仍返回 None ⇒ 写 convert.done ⇒ resume 命中 checkpoint 跳过 convert，
    azw3 再也补不出来（实测必须 --no-resume）。本测试两轮都用注入的假 calibre 层，密闭、
    与本机是否真装 Calibre 无关（与 CCR-C1 / proofread 同类手法）。"""
    real_lazy = pipeline.lazy_layer

    def install(layer):
        monkeypatch.setattr(
            pipeline, "lazy_layer",
            lambda name: layer if name == "calibre_adapter" else real_lazy(name))

    class FakeAbsent:
        @staticmethod
        def convert_document(conn, cfg, document_id, formats):
            return ([], ["未检测到 Calibre ebook-convert，已保留 EPUB；安装后可导出 AZW3"])

    # 首轮：缺 Calibre —— EPUB 照出，convert 零产出 ⇒ DEFERRED，绝不落 checkpoint
    install(FakeAbsent)
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub", "azw3"])
    code1, ev1 = run_capture(cfg)
    assert code1 == 2
    assert epub_paths(cfg), "EPUB 被转换失败拖掉了（违反要求 #11）"
    assert stage_events(ev1).get("convert") == "skip", stage_events(ev1)
    assert not storage.stage_done(cfg, "convert"), "缺 Calibre 却落了 convert.done（CCR-F2 回归）"

    # 「装好 Calibre」：假层真的在 EPUB 同目录写一个 azw3 并返回行（记录仍由 pipeline 做）
    class FakePresent:
        @staticmethod
        def convert_document(conn, cfg, document_id, formats):
            rows = []
            for r in storage.list_outputs(conn, document_id):
                if r["fmt"] != "epub":
                    continue
                epub = Path(str(r["path"]))
                out = epub.parent / f"{epub.stem}.azw3"
                out.write_bytes(b"FAKE-AZW3-KF8-CONTAINER")
                rows.append({"format": "azw3", "path": str(out),
                             "size": out.stat().st_size, "sha256": "0" * 64})
            return (rows, [])

    install(FakePresent)
    resume_cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub", "azw3"], resume=True)
    code2, ev2 = run_capture(resume_cfg)
    assert code2 == 0, [e for e in ev2 if e["event"] == "log"][-6:]
    assert stage_events(ev2).get("convert") == "done", stage_events(ev2)
    conn = open_conn(resume_cfg)
    try:
        fmts = {r["fmt"] for r in storage.list_outputs(conn, resume_cfg.doc_id)}
        assert {"epub", "azw3"} <= fmts, fmts
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 10. CLI
# ---------------------------------------------------------------------------


def test_cli_main_end_to_end(tmp_path, sample_text_pdf):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = dp_cli.main(["--pdf", sample_text_pdf, "--formats", "epub", "--ocr", "off",
                            "--doc-root", str(tmp_path / "lib")])
    assert code == 0
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    events = [json.loads(ln) for ln in lines]
    assert events[-1]["event"] == "result"
    assert all(e["event"] in PROTOCOL_EVENTS | {"stages", "capabilities", "version"}
               for e in events), events


def test_cli_json_config_precedence(tmp_path, sample_text_pdf, monkeypatch):
    """优先级：命令行 > --config JSON > 环境变量 > 默认值。"""
    parser = dp_cli.build_parser()
    env_root = tmp_path / "env-root"
    json_root = tmp_path / "json-root"
    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text(json.dumps({"doc_root": str(json_root), "formats": ["txt"],
                                    "ocr": "off", "proofread": {"enabled": True},
                                    "未知键": 1}), encoding="utf-8")

    monkeypatch.setenv("MOL_DOC_DIR", str(env_root))
    cfg = dp_cli.config_from_args(parser.parse_args(["--pdf", sample_text_pdf]))
    assert cfg.resolved_doc_root() == env_root, "env 应覆盖默认值"

    cfg = dp_cli.config_from_args(parser.parse_args(
        ["--pdf", sample_text_pdf, "--config", str(cfg_file)]))
    assert cfg.resolved_doc_root() == json_root, "JSON 应覆盖 env"
    assert cfg.formats == ["txt"] and cfg.proofread.enabled is True

    cfg = dp_cli.config_from_args(parser.parse_args(
        ["--pdf", sample_text_pdf, "--config", str(cfg_file),
         "--doc-root", str(env_root), "--formats", "epub"]))
    assert cfg.resolved_doc_root() == env_root and cfg.formats == ["epub"], "命令行最高"


def test_cli_list_stages_and_info(tmp_path, sample_text_pdf):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert dp_cli.main(["--list-stages"]) == 0
        assert dp_cli.main(["--info"]) == 0
        assert dp_cli.main(["--version"]) == 0
    events = [json.loads(ln) for ln in buf.getvalue().splitlines() if ln.strip()]
    kinds = [e["event"] for e in events]
    assert kinds == ["stages", "capabilities", "version"], kinds
    assert events[0]["stages"] == list(models.STAGES)
    caps = events[1]
    for key in ("pymupdf", "ebooklib", "calibre", "tesseract", "ocr_layer", "schema_version"):
        assert key in caps, key
    # 严禁硬编码路径：--info 只报告「发现结果」，发现不到就是 None
    assert caps["doc_root"]
    assert dp_cli.main(["--pdf", str(tmp_path / "ghost.pdf")]) == 1


def test_cli_stage_without_doc_id_warns(tmp_path, sample_text_pdf):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = dp_cli.main(["--pdf", sample_text_pdf, "--doc-root", str(tmp_path / "lib"),
                            "--ocr", "off", "--stage", "epub"])
    assert code in (0, 2)
    lines = [json.loads(ln) for ln in buf.getvalue().splitlines() if ln.strip()]
    assert any("doc-id" in e.get("msg", "") for e in lines if e["event"] == "log"), lines


# ---------------------------------------------------------------------------
# 主会话（架构方）追加：R14/R15/R16/R17 的守卫
# ---------------------------------------------------------------------------


def test_build_txt_honours_mode_join_and_explicit_chapters(built):
    """R15：build_txt 不再内部硬编码 mode='auto' / join=True / 自己重算章节。"""
    cfg = built["cfg"]
    conn = open_conn(cfg)
    try:
        out = cfg.resolved_output_dir()
        auto = ebook_builder.build_txt(conn, cfg.doc_id, out / "arch_auto.txt", mode="auto")
        none = ebook_builder.build_txt(conn, cfg.doc_id, out / "arch_none.txt", mode="none")
        joined = ebook_builder.build_txt(conn, cfg.doc_id, out / "arch_join.txt", join=True)
        raw = ebook_builder.build_txt(conn, cfg.doc_id, out / "arch_nojoin.txt", join=False)
        manual = ebook_builder.build_txt(
            conn, cfg.doc_id, out / "arch_manual.txt",
            chapters=[models.Chapter(title="唯一一章", source="manual",
                                     paragraphs=["正文甲。", "正文乙。"])])
    finally:
        conn.close()

    assert auto.read_text(encoding="utf-8").splitlines()[0] == "前言"
    assert none.read_text(encoding="utf-8").splitlines()[0] == "全文", \
        "mode='none' 必须只有一节（以前被硬编码成 auto）"
    # 显式 chapters 直接生效，且不再从 DB 复原
    text = manual.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "唯一一章"
    assert "正文甲。" in text and "正文乙。" in text
    assert "第一章 清晨的雾" not in text
    # join/stitch 只影响断行分段，不影响字符（要求 #7）
    strip = lambda p: re.sub(r"\s+", "", p.read_text(encoding="utf-8"))  # noqa: E731
    assert strip(joined) == strip(raw)


def test_manual_chapters_in_db_beat_an_explicit_mode(built):
    """R15 的另一半：人工调过的章节（``source='manual'``）永远赢过 ``mode``。

    否则 ``--from-review`` 只跑 epub 阶段时会把用户在 review UI 里改好的目录
    用一次重算悄悄冲掉 —— 这正是缺陷 1 要防的事。"""
    cfg = built["cfg"]
    conn = open_conn(cfg)
    try:
        saved = [dict(r) for r in conn.execute(
            "SELECT * FROM chapters WHERE document_id = ?", (cfg.doc_id,))]
        storage.replace_chapters(conn, cfg.doc_id, [
            models.Chapter(title="人工调整过的唯一一章", level=1, source="manual",
                           page_start=0, first_block=saved[0]["first_block"],
                           paragraphs=[])])
        out = ebook_builder.build_txt(conn, cfg.doc_id,
                                      cfg.resolved_output_dir() / "arch_manual_db.txt",
                                      mode="none")
    finally:
        # 复原：built 是模块级 fixture，绝不能把改动留给别的测试
        # （replace_chapters 自己先 DELETE，chapters 表就这 5 列，能无损还原）
        storage.replace_chapters(conn, cfg.doc_id, [
            models.Chapter(title=r["title"], level=r["level"], source=r["source"],
                           page_start=r["page_start"], first_block=r["first_block"],
                           paragraphs=[]) for r in saved])
        conn.close()
    assert out.read_text(encoding="utf-8").splitlines()[0] == "人工调整过的唯一一章"
    # 复原必须干净，否则后面的测试会读到 manual 章节
    conn = open_conn(cfg)
    try:
        after = storage.list_chapters(conn, cfg.doc_id)
    finally:
        conn.close()
    assert [r["title"] for r in after] == [r["title"] for r in saved]
    assert not [r for r in after if r["source"] == "manual"], after


def test_build_txt_join_flag_reaches_reading_order(tmp_path, sample_text_pdf):
    """R15：``join`` 真的传到了 ``reading_order``（块内硬换行被粘回/保留）。

    样本 PDF 一个块就是一行，看不出 join 的差别，所以这里自己插一个块内带换行的块。"""
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub"])
    assert run_capture(cfg)[0] == 0
    conn = open_conn(cfg)
    try:
        storage.insert_blocks(conn, [models.TextBlock(
            page_number=1, block_id="p0001b950",
            original_text="这一行在块内被硬换行\n成了两行。",
            source_type="textlayer", order_index=950)], cfg.doc_id)
        out = cfg.resolved_output_dir()
        tight = ebook_builder.build_txt(conn, cfg.doc_id, out / "arch_tight.txt",
                                        join=True, stitch=False, mode="none")
        loose = ebook_builder.build_txt(conn, cfg.doc_id, out / "arch_loose.txt",
                                        join=False, stitch=False, mode="none")
        rows = conn.execute("SELECT original_text FROM ocr_blocks WHERE block_id = ?",
                            ("p0001b950",)).fetchone()
    finally:
        conn.close()
    # 库里那行原文一字未动（要求 #5/#7）
    assert rows["original_text"] == "这一行在块内被硬换行\n成了两行。"
    tight_t = tight.read_text(encoding="utf-8")
    loose_t = loose.read_text(encoding="utf-8")
    assert "这一行在块内被硬换行成了两行。" in tight_t, tight_t[:400]
    assert "这一行在块内被硬换行\n成了两行。" in loose_t, loose_t[:400]
    assert re.sub(r"\s+", "", tight_t) == re.sub(r"\s+", "", loose_t)


def test_pipeline_txt_and_epub_share_chapter_settings(tmp_path, sample_text_pdf):
    """R15 全链路一致：--chapters none 时 TXT 与 EPUB 的章节必须同源。"""
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub", "txt"], chapters="none")
    code, events = run_capture(cfg)
    assert code == 0, logs(events, "error")
    txt = (cfg.resolved_output_dir() / f"{Path(cfg.pdf).stem}.txt")
    txts = sorted(cfg.resolved_output_dir().glob("*.txt"))
    assert txts, "TXT 未产出"
    book = read_book(epub_paths(cfg)[0])
    headings, _paras = chapter_paragraphs(book)
    assert headings == ["全文"], headings
    assert txts[0].read_text(encoding="utf-8").splitlines()[0] == "全文"


def test_order_stage_degrades_when_image_rects_unavailable(tmp_path, sample_text_pdf,
                                                           monkeypatch):
    """R16：caption 判据要重开源 PDF 取图像矩形；取不到时降级为 warn，不 fatal。"""
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub"])
    code, _events = run_capture(cfg)
    assert code == 0

    conn = open_conn(cfg)
    try:
        # 假装第 1 页有图，逼 _page_image_rects 真的去开 PDF
        storage.upsert_page_state(conn, cfg.doc_id, 1, has_images=True)
    finally:
        conn.close()

    def boom(*_a, **_k):
        raise RuntimeError("PDF 打不开（测试注入）")

    monkeypatch.setattr(pipeline.analyzer, "document", boom)
    # resume=False：指纹一字未变的话 resume 会直接命中 order 的 checkpoint，
    # 注入的 boom 根本不会被调用（这条测试就测不到降级路径了）。
    cfg2 = make_cfg(tmp_path, sample_text_pdf, formats=["epub"], stage="order",
                    resume=False)
    code2, events2 = run_capture(cfg2)
    assert code2 == 0, logs(events2, "error")
    assert not [e for e in events2 if e["event"] == "fatal"]
    warns = logs(events2, "warn")
    assert any("图注" in m or "caption" in m for m in warns), warns
    # 其余工作照常完成：order 重跑、EPUB 重建
    assert stage_events(events2)["order"] == "done"
    assert stage_events(events2)["epub"] == "done"


def test_force_ocr_supersedes_textlayer_and_keeps_original(tmp_path, sample_text_pdf):
    """R17（CCR-10 的裁定）：--ocr force 时文字层块被标注取代，而不是删除或改写。"""
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub"], ocr="off")
    code, _events = run_capture(cfg)
    assert code == 0

    conn = open_conn(cfg)
    try:
        before = {r["block_id"]: r["original_text"] for r in conn.execute(
            "SELECT block_id, original_text FROM ocr_blocks WHERE page_number = 1")}
        assert before
        # OCR 层还没交付：手工塞两个 source_type='ocr' 的块，等价于 force OCR 的产物
        storage.insert_blocks(conn, [
            models.TextBlock(page_number=1, block_id="p0001b900",
                             original_text="【OCR】第一段识别结果。",
                             source_type="ocr", ocr_engine="fake", order_index=900),
            models.TextBlock(page_number=1, block_id="p0001b901",
                             original_text="【OCR】第二段识别结果。",
                             source_type="ocr", ocr_engine="fake", order_index=901),
        ], cfg.doc_id)
    finally:
        conn.close()

    cfg2 = make_cfg(tmp_path, sample_text_pdf, formats=["epub"], ocr="force",
                    stage="order", resume=True)
    code2, events2 = run_capture(cfg2)
    assert code2 == 0, logs(events2, "error")
    assert any("superseded" in m for m in logs(events2)), logs(events2)

    conn = open_conn(cfg2)
    try:
        rows = {r["block_id"]: dict(r) for r in conn.execute(
            "SELECT block_id, original_text, block_kind, source_type FROM ocr_blocks "
            "WHERE page_number = 1")}
        # ① 原文一字未动（要求 #5/#7）
        for block_id, text in before.items():
            assert rows[block_id]["original_text"] == text
        # ② 文字层正文被标注取代；页眉/页码保留原判定
        superseded = {k for k, v in rows.items()
                      if v["block_kind"] == "superseded" and v["source_type"] == "textlayer"}
        assert superseded, rows
        assert all(rows[k]["source_type"] == "textlayer" for k in superseded)
        # ③ OCR 块成为正文
        assert rows["p0001b900"]["block_kind"] == "body"
        assert rows["p0001b901"]["block_kind"] == "body"
        # ④ body_only 读取路径只剩 OCR 文本
        body = [r["effective_text"] for r in storage.iter_effective_book(
            conn, cfg2.doc_id, body_only=True) if r["page_number"] == 1]
        assert "【OCR】第一段识别结果。" in body and "【OCR】第二段识别结果。" in body
        assert not (set(body) & set(before.values())), body
    finally:
        conn.close()

    # ⑤ EPUB 里不再有文字层与 OCR 的成对重复
    raw = epub_raw_text(epub_paths(cfg2)[0])
    assert "【OCR】第一段识别结果。" in raw
    for text in before.values():
        if len(text.strip()) > 12:            # 只查正文块，页眉页码本就被排除
            assert text.strip() not in raw, text


def test_force_ocr_scope_fingerprint_invalidates_order_checkpoint(tmp_path, sample_text_pdf):
    """R17 的续跑陷阱：order 的指纹必须含 ocr，否则 --ocr force 会被旧标记永久跳过。"""
    assert "ocr" in pipeline._SCOPE_KEYS["order"], pipeline._SCOPE_KEYS["order"]
    cfg_off = make_cfg(tmp_path, sample_text_pdf, ocr="off")
    cfg_force = make_cfg(tmp_path, sample_text_pdf, ocr="force")
    assert pipeline.scope_fingerprint(cfg_off, "order") != \
        pipeline.scope_fingerprint(cfg_force, "order")


def test_blank_ocr_page_is_cached_and_not_rescanned(tmp_path, sample_text_pdf, monkeypatch):
    """R20（CCR-C3 裁定）：识别出 **0 块**的页也要进缓存。

    空白页/纯图页「已经识别过、就是没字」是结论，不是「没做」。不缓存的话每轮续跑
    都要为这些页白付一次 OCR（150dpi 约 2s/页），插图多的书能白烧好几分钟。"""
    calls: list[int] = []

    class BlankEngine:
        name = "rapidocr"          # 必须是真引擎名：pipeline 靠它选语言串格式

        def ocr_page(self, pdf, page_number, *, dpi, lang, clip=None):
            calls.append(int(page_number))
            return []              # 整本书都识别不出字

    class FakeOcrModule:
        @staticmethod
        def get_engine(cfg):
            return BlankEngine()

    real_lazy = pipeline.lazy_layer

    def fake_lazy(name):
        return FakeOcrModule if name == "ocr_engine" else real_lazy(name)

    monkeypatch.setattr(pipeline, "lazy_layer", fake_lazy)
    cfg = make_cfg(tmp_path, sample_text_pdf, ocr="force", formats=["epub"])
    assert run_capture(cfg)[0] == 0
    assert calls, "force 应当对每一页都尝试识别"
    first_round = len(calls)

    # 第二轮：清掉阶段 checkpoint 与页级 ocr_state，逼它重新进 ocr 循环。
    # 若空结果没进缓存，这一轮会再付一次全量 OCR；进了缓存则一次都不该调用引擎。
    ck = cfg.checkpoint_dir()
    for name in ("ocr.done", "ocr.scope"):
        (ck / name).unlink(missing_ok=True)
    conn = open_conn(cfg)
    try:
        for row in storage.list_page_states(conn, cfg.doc_id, limit=None):
            storage.upsert_page_state(conn, cfg.doc_id, int(row["page_number"]),
                                      ocr_state="pending")
    finally:
        conn.close()
    code, events = run_capture(make_cfg(tmp_path, sample_text_pdf, ocr="force",
                                        formats=["epub"], resume=True))
    assert code == 0, logs(events, "error")
    assert len(calls) == first_round, f"空白页被重复识别了：{calls}"
    assert any("缓存命中" in m for m in logs(events)), logs(events)


def test_off_again_restores_superseded_blocks(tmp_path, sample_text_pdf):
    """关掉 force 再跑 order，被取代的块应回到 body（标注可逆，无需重跑 OCR）。"""
    cfg = make_cfg(tmp_path, sample_text_pdf, formats=["epub"], ocr="off")
    assert run_capture(cfg)[0] == 0
    conn = open_conn(cfg)
    try:
        storage.insert_blocks(conn, [models.TextBlock(
            page_number=1, block_id="p0001b900", original_text="【OCR】段。",
            source_type="ocr", ocr_engine="fake", order_index=900)], cfg.doc_id)
        storage.update_block_layout(conn, cfg.doc_id, 1, "p0000b000",
                                    block_kind="superseded")
    finally:
        conn.close()

    cfg_force = make_cfg(tmp_path, sample_text_pdf, formats=["epub"], ocr="force",
                         stage="order", resume=True)
    assert run_capture(cfg_force)[0] == 0
    cfg_off = make_cfg(tmp_path, sample_text_pdf, formats=["epub"], ocr="off",
                       stage="order", resume=True)
    code, events = run_capture(cfg_off)
    assert code == 0, logs(events, "error")
    conn = open_conn(cfg_off)
    try:
        kinds = {r["block_id"]: r["block_kind"] for r in conn.execute(
            "SELECT block_id, block_kind FROM ocr_blocks WHERE page_number = 1")}
    finally:
        conn.close()
    assert "superseded" not in kinds.values(), kinds
