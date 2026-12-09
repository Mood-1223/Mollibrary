"""``document_processing/api.py``（``/api/doc/*`` 路由）的闭环测试。

★ 纪律：
* **不 import ``webui/server.py`` 来建 TestClient**（它会启动 scheduler、依赖 dist、
  有全局副作用）—— 新建最小 ``FastAPI()`` 只 ``include_router(doc_router)``；
* **不起真子进程**（/start /resume /build 只测「闸门拒绝」路径，断言 DOCTASK 没被动过）；
* **不跑真 OCR、不转 AZW3、不碰外部服务**（``/api/doc/info`` 的能力探测只 import 探测；
  Ollama 探测走本地回环 TCP 1s 超时，DESIGN §6 允许）；
* 每个测试独立 ``MOL_DOC_DIR`` → tmp_path，全部 DB/文件互不污染。

没有装 ``pytest-asyncio``；TestClient 自带事件循环驱动 async 路由，无需 asyncio.run。
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from document_processing import api as doc_api
from document_processing import models, storage
from document_processing.job_manager import DOCTASK

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PDF = ROOT / "tests" / "fixtures" / "sample_text.pdf"

#: ``/api/doc/info`` 必须对外承诺的能力键（DESIGN §6；phase5 任务书要点）
INFO_KEYS = {
    "pymupdf", "rapidocr", "onnxruntime", "tesseract", "calibre", "calibre_version",
    "ollama_reachable", "ebooklib", "doc_root", "ocr_langs", "formats",
    "max_upload_mb", "stages", "proofread",
}

#: 共享契约第一节的 status() 键集（与 test_doc_job_manager.py 同一口径）
CONTRACT_STATUS_KEYS = {
    "state", "doc_id", "title", "pid", "stage", "stage_index", "stage_total",
    "done", "total", "pct", "rate", "eta", "msg", "started_at", "finished_at",
    "exit_code", "stop_requested", "resume_used", "outputs", "pages_flagged",
    "warnings", "speed",
}


# ---------------------------------------------------------------------------
# 夹具 / 辅助
# ---------------------------------------------------------------------------


@pytest.fixture
def doc_root(tmp_path):
    d = tmp_path / "doc_library"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def client(tmp_path, doc_root):
    """最小 app：只挂文档路由；``MOL_DOC_DIR`` 指向本测试私有目录。

    ★ 顺序很重要：monkeypatch 走 ``os.environ`` 直改（fixture 结束自动还原），
    api.py 的 ``_base_cfg()`` 每请求新建 DocConfig → 实时尊重 MOL_DOC_DIR。
    """
    import os
    old = os.environ.get("MOL_DOC_DIR")
    os.environ["MOL_DOC_DIR"] = str(doc_root)
    try:
        app = FastAPI()
        app.include_router(doc_api.router)
        with TestClient(app) as c:
            yield c
    finally:
        if old is None:
            os.environ.pop("MOL_DOC_DIR", None)
        else:
            os.environ["MOL_DOC_DIR"] = old


@pytest.fixture
def sample_bytes():
    if not SAMPLE_PDF.is_file():
        pytest.skip(f"测试夹具缺失: {SAMPLE_PDF}")
    return SAMPLE_PDF.read_bytes()


def upload(client, data: bytes, name: str = "sample_text.pdf"):
    return client.post("/api/doc/upload",
                       files={"file": (name, data, "application/pdf")})


def upload_sample(client, sample_bytes, name="sample_text.pdf") -> str:
    r = upload(client, sample_bytes, name)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["duplicate"] is False
    return str(body["doc_id"])


def conn_for(doc_root: Path):
    return storage.open_db(doc_root / "documents.db")


def seed_pages_and_blocks(doc_root: Path, doc_id: str, pages: int = 3,
                          blocks_per_page: int = 2) -> None:
    """模拟 analyze/extract 之后的库内状态（不跑真流水线，直接按 D 层 DAO 写）。"""
    with contextlib.closing(conn_for(doc_root)) as conn:
        for p in range(pages):
            storage.upsert_page_state(conn, doc_id, p, page_kind="text",
                                      char_count=100 + p, needs_review=(p == 1))
            blocks = [
                models.TextBlock(
                    page_number=p,
                    block_id=models.TextBlock.make_block_id(p, i),
                    original_text=f"原文 页{p} 块{i}",
                    confidence=1.0, source_type="textlayer", order_index=i)
                for i in range(blocks_per_page)
            ]
            storage.insert_blocks(conn, blocks, doc_id)


def raw_original(doc_root: Path, doc_id: str, page: int, block_id: str) -> str:
    """直查 ``ocr_blocks`` 表本体（绕开一切视图），验证要求 #5 的不可变性。"""
    with contextlib.closing(conn_for(doc_root)) as conn:
        row = conn.execute(
            "SELECT original_text FROM ocr_blocks WHERE document_id=? "
            "AND page_number=? AND block_id=?", (doc_id, page, block_id)).fetchone()
    return row["original_text"] if row else None


# ---------------------------------------------------------------------------
# 0. 集成点：server.py 里 include_router(doc_router) 必须先于全部前端静态路由
#    （新前端 / 根入口 / 旧前端 /legacy/ / SPA catch-all；/assets 与 /legacy/assets
#    mount 本体在 webui/routers/frontend_legacy.py）
# ---------------------------------------------------------------------------


def test_server_py_registers_doc_router_before_frontend_routes():
    """★ 不 import server.py（有全局副作用），用源码索引比较证明注册顺序。

    /assets 等静态 mount 已迁入 ``webui/routers/frontend_legacy.py``，server.py
    只剩前端注册调用（register_frontend_next / register_default_entry /
    register_frontend_legacy）与 SPA catch-all。若 ``app.include_router(doc_router)``
    落在任一前端注册或 ``/{full_path:path}`` catch-all **之后**，
    /api/doc/* 就会被 SPA 吞成 index.html。
    """
    src = (ROOT / "webui" / "server.py").read_text(encoding="utf-8")
    i_reg = src.index("app.include_router(doc_router)")
    i_next = src.index("register_frontend_next(app,")
    i_root = src.index("register_default_entry(app,")
    i_legacy = src.index("register_frontend_legacy(app,")
    i_catch = src.index('@app.get("/{full_path:path}")')
    assert i_reg < i_next, "doc_router 必须注册在新前端路由之前"
    assert i_reg < i_root, "doc_router 必须注册在根入口之前"
    assert i_reg < i_legacy, "doc_router 必须注册在旧前端路由之前"
    assert i_reg < i_catch, "doc_router 必须注册在 SPA catch-all 之前"

    legacy_src = (ROOT / "webui" / "routers" / "frontend_legacy.py").read_text(
        encoding="utf-8")
    assert 'app.mount("/assets"' in legacy_src, "frontend_legacy.py 必须注册 /assets 资源"
    assert '"/legacy/assets"' in legacy_src, "frontend_legacy.py 必须注册 /legacy/assets 资源"


# ---------------------------------------------------------------------------
# 1. GET /api/doc/info —— 200 且字段齐全
# ---------------------------------------------------------------------------


def test_doc_info_200_fields_complete(client, doc_root):
    r = client.get("/api/doc/info")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (INFO_KEYS - {"versions"}) <= set(body), \
        f"info 缺键: {sorted(INFO_KEYS - set(body))}"
    assert body["ok"] is True
    # 能力位必须是布尔（不是 None/字符串——前端多选直接 truthy 判断）
    for k in ("pymupdf", "rapidocr", "onnxruntime", "tesseract", "calibre", "ebooklib",
              "ollama_reachable"):
        assert isinstance(body[k], bool), f"{k} 不是 bool: {body[k]!r}"
    assert isinstance(body["max_upload_mb"], int) and body["max_upload_mb"] > 0
    assert body["doc_root"] == str(doc_root)
    assert body["stages"] == list(models.STAGES)
    assert set(body["formats"]) <= set(models.OUTPUT_FORMATS)
    assert isinstance(body["ocr_langs"], list) and body["ocr_langs"]
    # 版本信息以扁平键暴露（pymupdf_version / calibre_version），与前端 docstore 一致
    assert "pymupdf_version" in body and "calibre_version" in body


# ---------------------------------------------------------------------------
# 2. POST /api/doc/upload —— 校验与落盘位置
# ---------------------------------------------------------------------------


def test_upload_rejects_non_pdf(client, doc_root):
    r = upload(client, b"plain text not a pdf", name="notes.txt")
    assert r.status_code == 400, r.text
    assert "pdf" in r.json()["detail"].lower()
    # 没有任何 documents 行被创建
    with contextlib.closing(conn_for(doc_root)) as conn:
        assert storage.list_documents(conn, limit=10) == []


def test_upload_rejects_oversize(client, doc_root, sample_bytes, monkeypatch):
    """monkeypatch 上限到 0MB → 任何非空文件都超限（413），且不留下残盘。"""
    class ZeroCfg(doc_api.DocConfig):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.max_upload_mb = 0

    monkeypatch.setattr(doc_api, "DocConfig", ZeroCfg)
    r = upload(client, sample_bytes)
    assert r.status_code == 413, r.text
    assert "过大" in r.json()["detail"]
    sources = doc_root / "sources"
    leftovers = list(sources.rglob("*.pdf")) if sources.is_dir() else []
    assert not leftovers, f"超限文件未清理: {leftovers}"


def test_upload_ok_lands_in_sources_not_books_dir(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    assert len(doc_id) == 32 and all(c in "0123456789abcdef" for c in doc_id)
    pdfs = list((doc_root / "sources" / doc_id).glob("*.pdf"))
    assert len(pdfs) == 1, f"源 PDF 应落在 sources/<doc_id>/ 恰好一份: {pdfs}"
    assert pdfs[0].read_bytes() == sample_bytes           # 逐字节落盘
    assert pdfs[0].is_relative_to(doc_root.resolve())     # 在文档库内
    # ★ 绝不落 BOOKS_DIR：翻译侧书库在仓库 books/（tmp 隔离下本就不该有任何触碰）
    books_dir = ROOT / "webui"  # server.py 的 BOOKS_DIR 由 env 决定；tmp 隔离已保证
    assert not any(p.is_relative_to(books_dir) for p in pdfs)
    # DB 行：DOC_STATES 没有 uploaded 态 → 新文档必须是 pending
    with contextlib.closing(conn_for(doc_root)) as conn:
        row = storage.get_document(conn, doc_id)
    assert row is not None
    assert row["state"] == "pending"
    assert row["source_sha256"]                         # R21 查重键已落库
    # 响应体：document 载荷 + outputs 已按 CCR-D4 归一（此处为空列表）
    # （再传一次同一份文件 → duplicate，见下一个测试）


def test_upload_duplicate_sha256_merges(client, doc_root, sample_bytes):
    """R21：同一 doc_root 内同一份 PDF 再上传 → duplicate=true，不新建。"""
    doc_id = upload_sample(client, sample_bytes)
    r = upload(client, sample_bytes, name="换个名字.pdf")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["duplicate"] is True
    assert body["doc_id"] == doc_id
    assert body["document"]["state"] == "pending"
    # sources/ 下仍然只有第一个 doc_id 的目录（重复落盘的副本已删除）
    dirs = sorted(p.name for p in (doc_root / "sources").iterdir() if p.is_dir())
    assert dirs == [doc_id], f"重复上传堆出了多余目录: {dirs}"
    with contextlib.closing(conn_for(doc_root)) as conn:
        assert len(storage.list_documents(conn, limit=10)) == 1


# ---------------------------------------------------------------------------
# 3. GET /api/doc/documents —— 列表
# ---------------------------------------------------------------------------


def test_documents_list_contains_uploaded(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    r = client.get("/api/doc/documents")
    assert r.status_code == 200, r.text
    rows = r.json()["documents"]
    hit = [d for d in rows if d["doc_id"] == doc_id]
    assert len(hit) == 1
    d = hit[0]
    assert {"title", "mode", "state", "outputs", "created_at", "updated_at",
           "job_count", "source_pdf"} <= set(d)
    assert d["outputs"] == []      # CCR-D4：对前端统一 list[dict]，且此时确实没有产物


# ---------------------------------------------------------------------------
# 4. pages / blocks 分页
# ---------------------------------------------------------------------------


def test_pages_pagination(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    seed_pages_and_blocks(doc_root, doc_id, pages=3, blocks_per_page=2)
    r = client.get(f"/api/doc/pages?id={doc_id}&limit=2")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["doc_id"] == doc_id
    assert len(body["pages"]) == 2
    assert body["page_count"] == 3
    assert [p["page_number"] for p in body["pages"]] == [0, 1]
    assert {"total", "unreviewed", "in_progress", "approved", "flagged",
            "pct_approved", "needs_review_auto"} <= set(body["progress"])
    assert body["progress"]["total"] == 3
    r2 = client.get(f"/api/doc/pages?id={doc_id}&limit=2&offset=2")
    assert [p["page_number"] for p in r2.json()["pages"]] == [2]
    # needs_review 过滤（p==1 被种成 needs_review）
    r3 = client.get(f"/api/doc/pages?id={doc_id}&filter=needs_review")
    assert [p["page_number"] for p in r3.json()["pages"]] == [1]


def test_blocks_bundle_shape(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    seed_pages_and_blocks(doc_root, doc_id, pages=2, blocks_per_page=2)
    r = client.get(f"/api/doc/blocks?id={doc_id}&page=1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert {"doc_id", "page_number", "page_state", "blocks", "diff",
            "prev_page", "next_page", "stats"} <= set(body)
    assert body["page_number"] == 1
    assert body["prev_page"] == 0 and body["next_page"] is None
    assert len(body["blocks"]) == 2
    b0 = body["blocks"][0]
    assert b0["block_id"] == models.TextBlock.make_block_id(1, 0)
    assert b0["original_text"] == "原文 页1 块0"
    assert b0["text_origin"] == "original"
    assert body["stats"]["total"] == 2 and body["stats"]["corrected"] == 0
    assert body["page_state"]["page_kind"] == "text"
    # 未知文档 → 404
    r404 = client.get("/api/doc/blocks?id=" + "f" * 32 + "&page=0")
    assert r404.status_code == 404


# ---------------------------------------------------------------------------
# 5. ★ correction 端到端不可变性（要求 #5/#6）
# ---------------------------------------------------------------------------


def test_correction_preserves_original_text(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    seed_pages_and_blocks(doc_root, doc_id, pages=1, blocks_per_page=2)
    bid = models.TextBlock.make_block_id(0, 0)
    before = raw_original(doc_root, doc_id, 0, bid)
    assert before == "原文 页0 块0"

    r = client.put("/api/doc/correction", json={
        "doc_id": doc_id, "page_number": 0, "block_id": bid,
        "text": "人工修订后的文本", "note": "错别字"})
    assert r.status_code == 200, r.text
    body = r.json()
    # 响应必须同时带 original_text 与 effective_text（前端立即显示对比）
    assert body["original_text"] == before
    assert body["effective_text"] == "人工修订后的文本"

    # ★ 表本体逐字节不变——校正只进 corrections 表，绝不覆盖 original_text
    assert raw_original(doc_root, doc_id, 0, bid) == before

    # 读侧视图：effective 已更新，另一块不受影响
    rb = client.get(f"/api/doc/blocks?id={doc_id}&page=0")
    blocks = {b["block_id"]: b for b in rb.json()["blocks"]}
    assert blocks[bid]["effective_text"] == "人工修订后的文本"
    assert blocks[bid]["original_text"] == before
    other = models.TextBlock.make_block_id(0, 1)
    assert blocks[other]["effective_text"] == "原文 页0 块1"
    assert rb.json()["stats"]["by_human"] == 1

    # DELETE 撤销 → effective 回到原文；original 仍纹丝不动
    rd = client.delete(f"/api/doc/correction?id={doc_id}&page=0&block_id={bid}")
    assert rd.status_code == 200, rd.text
    assert rd.json()["reverted"] == 1
    assert raw_original(doc_root, doc_id, 0, bid) == before
    rb2 = client.get(f"/api/doc/blocks?id={doc_id}&page=0")
    assert {b["block_id"]: b for b in rb2.json()["blocks"]}[bid]["effective_text"] == before

    # 不存在的块 → 400（save_correction 抛 KeyError，路由翻译）
    rbad = client.put("/api/doc/correction", json={
        "doc_id": doc_id, "page_number": 0, "block_id": "p9999b999", "text": "x"})
    assert rbad.status_code == 400, rbad.text


def test_bulk_corrections_skip_bad_rows(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    seed_pages_and_blocks(doc_root, doc_id, pages=1, blocks_per_page=2)
    good = models.TextBlock.make_block_id(0, 0)
    r = client.post("/api/doc/corrections", json={"doc_id": doc_id, "rows": [
        {"page_number": 0, "block_id": good, "text": "批量修订"},
        {"page_number": 0, "block_id": "p9999b999", "text": "坏块"},
    ]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["saved"] == 1 and body["requested"] == 2
    assert len(body["skipped"]) == 1          # 坏块进 skipped 不抛
    assert raw_original(doc_root, doc_id, 0, good) == "原文 页0 块0"


# ---------------------------------------------------------------------------
# 6. page_status —— 非法值与非法迁移
# ---------------------------------------------------------------------------


def test_page_status_invalid_value(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    seed_pages_and_blocks(doc_root, doc_id, pages=1)
    r = client.put("/api/doc/page_status", json={
        "doc_id": doc_id, "page_number": 0, "status": "banana"})
    assert r.status_code == 400, r.text
    assert "banana" in r.json()["detail"]


def test_page_status_transition_machine(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    seed_pages_and_blocks(doc_root, doc_id, pages=1)
    ok = client.put("/api/doc/page_status", json={
        "doc_id": doc_id, "page_number": 0, "status": "approved"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["progress"]["approved"] == 1
    # approved → unreviewed 是非法迁移（unreviewed 只能由分析阶段产生）→ 400
    bad = client.put("/api/doc/page_status", json={
        "doc_id": doc_id, "page_number": 0, "status": "unreviewed"})
    assert bad.status_code == 400, bad.text
    # flagged 从任何状态都合法，reason 落 review_note（CCR-D1）
    fl = client.put("/api/doc/page_status", json={
        "doc_id": doc_id, "page_number": 0, "status": "flagged", "reason": "字迹模糊"})
    assert fl.status_code == 200, fl.text
    with contextlib.closing(conn_for(doc_root)) as conn:
        ps = storage.get_page_state(conn, doc_id, 0)
    assert ps["review_status"] == "flagged" and ps["review_note"] == "字迹模糊"


# ---------------------------------------------------------------------------
# 7. download —— 越权路径与正常下载
# ---------------------------------------------------------------------------


def test_download_rejects_traversal(client, doc_root, sample_bytes):
    # (a) doc_id 本体越权：../../etc/passwd 不是合法身份串 → 400
    r = client.get("/api/doc/download",
                   params={"id": "../../etc/passwd", "fmt": "epub"})
    assert r.status_code == 400, r.text
    # (b) DB 登记的产物路径逃出文档库 → _safe_doc_path 拦截 → 400
    doc_id = upload_sample(client, sample_bytes)
    outside = doc_root.parent / "sneaky.epub"
    outside.write_bytes(b"evil")
    with contextlib.closing(conn_for(doc_root)) as conn:
        storage.record_output(conn, document_id=doc_id, fmt="epub",
                              path=str(outside))
    r2 = client.get(f"/api/doc/download?id={doc_id}&fmt=epub")
    assert r2.status_code == 400, r2.text
    assert "文档库" in r2.json()["detail"] or "非法路径" in r2.json()["detail"]


def test_download_ok_within_doc_library(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)
    out = doc_root / "jobs" / doc_id / "out"
    out.mkdir(parents=True, exist_ok=True)
    epub = out / "book.epub"
    epub.write_bytes(b"fake-epub-bytes")
    with contextlib.closing(conn_for(doc_root)) as conn:
        storage.record_output(conn, document_id=doc_id, fmt="epub",
                              path=str(epub), size_bytes=epub.stat().st_size)
    r = client.get(f"/api/doc/download?id={doc_id}&fmt=epub")
    assert r.status_code == 200, r.text
    assert r.content == b"fake-epub-bytes"
    # 未登记的格式 → 404
    r404 = client.get(f"/api/doc/download?id={doc_id}&fmt=azw3")
    assert r404.status_code == 404
    # documents 列表里的 outputs 已按 CCR-D4 归一成 format/path/size
    rows = client.get("/api/doc/documents").json()["documents"]
    hit = [d for d in rows if d["doc_id"] == doc_id][0]
    assert hit["outputs"] and set(hit["outputs"][0]) >= {"format", "path", "size"}
    assert hit["outputs"][0]["format"] == "epub"


# ---------------------------------------------------------------------------
# 8. delete —— 默认保留源 PDF，purge=1 才删（要求 #4）
# ---------------------------------------------------------------------------


def test_delete_keeps_source_unless_purged(client, doc_root, sample_bytes):
    keep_id = upload_sample(client, sample_bytes, name="keep.pdf")
    purge_id = upload(client, sample_bytes + b"%%tail-differs\n", name="purge.pdf")
    assert purge_id.status_code == 200, purge_id.text
    purge_id = purge_id.json()["doc_id"]
    for d in (keep_id, purge_id):
        assert (doc_root / "sources" / d).is_dir()

    r = client.delete(f"/api/doc/document?id={keep_id}")
    assert r.status_code == 200, r.text
    assert r.json()["purged"] is False
    with contextlib.closing(conn_for(doc_root)) as conn:
        assert storage.get_document(conn, keep_id) is None
    assert (doc_root / "sources" / keep_id / "keep.pdf").is_file(), \
        "默认删除必须保留源 PDF（要求 #4）"

    r2 = client.delete(f"/api/doc/document?id={purge_id}&purge=1")
    assert r2.status_code == 200, r2.text
    assert r2.json()["purged"] is True
    assert not (doc_root / "sources" / purge_id).exists(), \
        "purge=1 才删 sources/<doc_id>/ 整目录"

    # 不存在的文档 → 404
    r404 = client.delete(f"/api/doc/document?id={'e' * 32}")
    assert r404.status_code == 404


# ---------------------------------------------------------------------------
# 9. build —— can_build 为假时 409，且绝不起子进程
# ---------------------------------------------------------------------------


def test_build_409_when_can_build_false(client, doc_root, sample_bytes):
    doc_id = upload_sample(client, sample_bytes)     # 无 blocks → 必然拒绝
    r = client.post("/api/doc/build", json={"doc_id": doc_id})
    assert r.status_code == 409, r.text
    assert "尚无" in r.json()["detail"]
    # ★ 闸门拒绝路径绝不拉子进程（DOCTASK 仍是 idle）
    assert DOCTASK.proc is None and DOCTASK.state == "idle"


def test_qc_readonly_no_report(client, doc_root, sample_bytes):
    """★ 同 _download_sync 的调用方式回归：qc 也是自管连接的 sync 函数。"""
    doc_id = upload_sample(client, sample_bytes)
    r = client.get(f"/api/doc/qc?id={doc_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["doc_id"] == doc_id and body["report"] is None   # 未跑过 qc → 只读返回 null


# ---------------------------------------------------------------------------
# 10. status —— 契约键集 + 无任务时 idle
# ---------------------------------------------------------------------------


def test_status_idle_contract_keys(client):
    r = client.get("/api/doc/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert CONTRACT_STATUS_KEYS <= set(body), f"缺键: {sorted(CONTRACT_STATUS_KEYS - set(body))}"
    assert body["state"] == "idle" and body["pid"] is None
