"""Isolated library operations and offline Japanese study editions."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from ebooklib import epub
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import etree

from book_maker import japanese
from webui import library_storage, server


@pytest.fixture
def library(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(server, "_COVER_CACHE_DIR", tmp_path / "covers")
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    app = FastAPI()
    app.include_router(server.study_router(server._source_book))
    for method, route, handler in [
        ("GET", "books", server.list_books),
        ("DELETE", "books", server.delete_book),
        ("POST", "books/trash", server.delete_book),
        ("GET", "books/trash", server.list_trash),
        ("POST", "books/trash/{key}/restore", server.restore_book),
        ("DELETE", "books/trash/{key}", server.purge_book),
        ("GET", "versions", server.versions),
        ("POST", "versions", server.create_version),
        ("GET", "versions/{version_id}/download", server.version_download),
        ("POST", "versions/{version_id}/restore", server.restore_version),
    ]:
        app.add_api_route("/api/" + route, handler, methods=[method])
    with TestClient(app) as client:
        yield books, client


def make_book(path, title="東京の朝"):
    book = epub.EpubBook()
    book.set_title(title)
    book.add_author("山田 花子")
    book.set_language("ja-JP")
    page = epub.EpubHtml(title=title, file_name="story.xhtml", lang="ja")
    page.content = """<html><body>
        <p class="bilingual-source" id="first">東京で<a href="#first">パン</a>を食べる。
        <ruby>今日<rt>きょう</rt></ruby><ruby>春<rt>はる</rt>夏<rt>なつ</rt></ruby><!-- note -->アルバイト。<code>東京</code></p>
        <p class="bilingual-translation">京都のコンピューター。</p>
        </body></html>"""
    book.add_item(page)
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    book.spine = ["nav", page]
    epub.write_epub(str(path), book, {})


def test_index_cached_rebuild_change_and_removal(library, monkeypatch):
    books, client = library
    path = books / "a.epub"
    make_book(path)
    calls = []
    original = library_storage.metadata

    def counted(p):
        calls.append(p)
        return original(p)

    monkeypatch.setattr(library_storage, "metadata", counted)
    row, = client.get("/api/books").json()
    assert (row["title"], row["author"], row["language"]) == ("東京の朝", "山田 花子", "ja-JP")
    assert server.parse_epub(path)["reading_chapters"] == 1
    assert (books / ".mollibrary/library.sqlite3").is_file()
    (books / "a_bilingual.epub").write_bytes(b"live output")
    assert client.get("/api/books").json()[0]["has_bilingual"]
    assert calls == [path]
    client.get("/api/books?reindex=true")
    make_book(path, "別の本")
    assert client.get("/api/books").json()[0]["title"] == "別の本"
    assert calls == [path] * 3
    path.unlink()
    assert client.get("/api/books").json() == []


def test_trash_group_conflicts_and_purge(library):
    books, client = library
    files = ["A.epub", "A_bilingual.epub", "A_bilingual_preview.epub", "A_bilingual_layout.epub",
             ".A.epub.progress.bin", ".A.epub.progress.bin.bak", ".A.epub.glossary.json"]
    others = ["A.txt", "A_bilingual.txt", ".A.txt.progress.bin"]
    for name in files + others:
        (books / name).write_bytes(name.encode())
    old = client.post("/api/versions", json={"book": "A.epub"}).json()
    snapshot = server._version_path(old)
    url = "/api/versions/" + old["version_id"] + "/download"
    key = client.delete("/api/books?name=A.epub").json()["trash_id"]
    trash = "/api/books/trash/" + key
    item, = client.get("/api/books/trash").json()
    assert set(item["files"]) == set(files)
    assert all(not (books / name).exists() for name in files)
    assert all((books / name).read_bytes() == name.encode() for name in others)
    assert client.get(url).status_code == 404
    assert client.get("/api/versions").json()["versions"] == []
    collision = books / files[-1]
    collision.write_bytes(b"new")
    assert client.post(trash + "/restore").status_code == 409
    assert collision.read_bytes() == b"new"
    assert not (books / "A.epub").exists()
    collision.unlink()
    assert client.post(trash + "/restore").is_success
    assert client.get(url).content == b"A_bilingual.epub"
    assert all((books / name).read_bytes() == name.encode() for name in files)
    key = client.delete("/api/books?name=A.epub").json()["trash_id"]
    (books / "A.epub").write_bytes(b"replacement")
    (books / "A_bilingual.epub").write_bytes(b"new translation")
    fresh = client.post("/api/versions", json={"book": "A.epub"}).json()
    assert client.post(f"/api/books/trash/{key}/restore").status_code == 409
    assert client.delete(f"/api/books/trash/{key}").is_success
    assert client.post(f"/api/books/trash/{key}/restore").status_code == 404
    assert not snapshot.exists()
    assert server._version_path(fresh).read_bytes() == b"new translation"
    assert (books / "A.epub").read_bytes() == b"replacement"


def test_rollback_on_version_write_failure(library):
    books, _ = library
    book = books / "x.txt"
    extra = books / "x_bilingual.txt"
    for path in (book, extra):
        path.write_bytes(b"text")

    def fail(_key):
        raise OSError("simulated write error")

    with pytest.raises(OSError):
        library_storage.recycle(book, [extra], fail)
    assert not library_storage.trash_list(books)
    assert book.read_bytes() == extra.read_bytes() == b"text"


def test_versions_restore_oldest_with_backup_and_exact_format(library, monkeypatch):
    books, client = library
    monkeypatch.setattr(server, "VERSIONS_PER_BOOK", 2)
    for ext in ("epub", "txt"):
        (books / f"x.{ext}").write_bytes(b"source")
        (books / f"x_bilingual.{ext}").write_bytes(b"first")
    payload = {"book": "x.epub", "label": "  note  "}
    old = client.post("/api/versions", json=payload).json()
    assert old["label"] == "note"
    url = "/api/versions/" + old["version_id"] + "/restore"
    assert client.post(url, json={"book": "x.txt"}).status_code == 409
    assert client.get("/api/versions?book=x.txt").json()["versions"] == []
    output = books / "x_bilingual.epub"
    output.write_bytes(b"second")
    client.post("/api/versions", json=payload).raise_for_status()
    output.write_bytes(b"current")
    backup = client.post(url, json=payload).json()["backup"]
    assert output.read_bytes() == b"first"
    assert server._version_path(backup).read_bytes() == b"current"
    assert (books / "x.epub").read_bytes() == b"source"
    assert len(client.get("/api/versions?book=x.epub").json()["versions"]) == 2
    assert client.post(url, json=payload).status_code == 404


def test_trash_and_restore_wait_for_active_exports(library):
    books, client = library
    (books / "b.txt").write_text("東京")
    (books / "b_bilingual.txt").write_text("Tokyo")
    entry = client.post("/api/versions", json={"book": "b.txt"}).json()
    with server._publishing("b_bilingual.txt"):
        with server._publishing("b_bilingual.txt"):
            assert client.post("/api/books/trash?name=b.txt").status_code == 409
        url = "/api/versions/" + entry["version_id"] + "/restore"
        assert client.post(url, json={"book": "b.txt"}).status_code == 409
    assert client.post("/api/books/trash?name=b.txt").is_success


def test_busy_guard_and_invalid_paths(library, monkeypatch):
    books, client = library
    (books / "b.txt").write_text("東京")
    monkeypatch.setattr(server, "_REFERENCE_JOBS", {"a": {"stage": "queued", "inputs": ["b.txt"]}})
    assert client.delete("/api/books?name=b.txt").status_code == 409
    assert client.post("/api/versions", json={"book": "b.txt"}).status_code == 409
    assert client.get("/api/books/japanese?name=../b.txt").status_code == 404
    assert client.delete("/api/books/trash/bad-id").status_code == 404
    assert (books / "b.txt").exists()


def test_japanese_segmentation_and_okurigana():
    line = "  東京でパンを食べる。 アルバイトとスマートフォン、東京。\nABC <123>"
    tokens = list(japanese.annotate(line))
    assert "".join(t[0] for t in tokens) == line
    assert tokens.count(("東京", "とうきょう", "kana")) == 2
    assert ("食", "た", "kana") in tokens
    assert ("パン", "pão", "loan") in tokens
    assert ("アルバイト", "Arbeit", "loan") in tokens
    assert ("スマートフォン", "smartphone", "loan") in tokens
    assert ("コーヒー", "koffie", "loan") in list(japanese.annotate("コーヒー"))
    assert not any(t[1] for t in japanese.annotate("カタカナ ひらがな"))


@pytest.mark.parametrize("edition", ["source", "bilingual", "translation"])
def test_ruby_preserves_links_original_annotations_and_sides(library, edition):
    books, client = library
    source = books / "ja.epub"
    translated = books / "ja_bilingual.epub"
    make_book(source)
    translated.write_bytes(source.read_bytes())
    original = source.read_bytes()
    params = {"name": source.name, "edition": edition}
    endpoint = "/api/books/japanese"
    page = client.get(endpoint, params=params).json()
    assert ["今日", "きょう", "existing"] in page["tokens"]
    assert ["夏", "なつ", "existing"] in page["tokens"]
    assert (["東京", "とうきょう", "kana"] in page["tokens"]) == (edition != "translation")
    assert (["京都", "きょうと", "kana"] in page["tokens"]) == (edition == "translation")
    response = client.get(endpoint, params={**params, "download": True, "kana": False})
    with ZipFile(BytesIO(response.content)) as z, ZipFile(source) as src:
        assert z.namelist() == src.namelist()
        assert z.read("EPUB/content.opf") == src.read("EPUB/content.opf")
        body = etree.fromstring(z.read(page["chapters"][0]))
        assert body.find(".//{*}a").get("href") == "#first"
        assert body.find(".//{*}code").text == "東京"
        assert not body.findall(".//{*}ruby//{*}ruby")
        labels = [rt.text for rt in body.findall(".//{*}rt")]
        assert {"きょう", "はる", "なつ"}.issubset(labels)
        added = set(labels) - {"きょう", "はる", "なつ"}
        assert added == ({"computer"} if edition == "translation" else {"pão", "Arbeit"})
    assert translated.read_bytes() == source.read_bytes() == original


def test_japanese_txt_chapters_and_bad_input(library):
    books, client = library
    (books / "test.txt").write_bytes(("東京\n" * 100 + "大阪とパン").encode("cp932"))
    url = "/api/books/japanese?name=test.txt"
    page = client.get(url + "&chapter=1").json()
    assert len(page["chapters"]) == 2
    assert ["大阪", "おおさか", "kana"] in page["tokens"]
    assert client.get(url + "&chapter=2").status_code == 422
    assert client.get(url + "&kana=false&loans=false&download=true").status_code == 400
    (books / "broken.epub").write_bytes(b"bad zip")
    assert client.get("/api/books/japanese?name=broken.epub").status_code == 422


def test_japanese_context_and_candidate_boundaries():
    sentence = "ぶ厚い雲。話し方。そんな風に。ドイツ人。二十歳と一九八四年。ハンブルク。シートベルト。"
    guide = japanese.ReadingGuide(collect=True)
    tokens = list(japanese.annotate(sentence, guide=guide))
    assert "".join(w for w, _, _ in tokens) == sentence
    for word, reading in [("厚", "あつ"), ("方", "かた"), ("風", "ふう"), ("人", "じん"),
                          ("二十歳", "はたち"), ("一九八四年", "せんきゅうひゃくはちじゅうよねん")]:
        assert (word, reading, "kana") in tokens
    assert ("ハンブルク", "Hamburg", "loan") in tokens
    assert ("シートベルト", "seat belt", "loan") in tokens
    assert not guide.questions
    assert ("深", "ぶか", "kana") in list(japanese.annotate("思慮深い。"))
    assert ("深", "ふか", "kana") in list(japanese.annotate("とても深い。"))
    assert ("二十歳", "はたち", "kana") not in list(japanese.annotate("百二十歳。"))


def test_japanese_review_is_opt_in_scoped_and_reused_on_export(library, monkeypatch):
    from book_maker.glossary import save_terms, terms_path_for
    from webui import local_readings
    books, _ = library
    path = books / "reading.txt"
    path.write_text("直子はシートに座る。\nシートを広げる。\nひゅう、ボン！")
    save_terms(terms_path_for(path), path.name, "Chinese", [{"src": "直子", "dst": "直子", "reading": "ナオ"}])
    app = FastAPI()
    app.include_router(server.study_router(server._source_book, lambda: {"api_base": "http://127.0.0.1:1234/v1"}))
    calls = []

    def answers(client, local, batch):
        calls.append(batch)
        return [list(options).index("" if "ボン" in sentence else "seat" if "座る" in sentence else "sheet")
                for sentence, options in batch]

    monkeypatch.setattr(local_readings, "_batch", answers)
    with TestClient(app) as client:
        url = "/api/books/japanese"
        payload = {"name": path.name}
        offline = client.get(url, params=payload).json()
        assert not calls
        assert ["直子", "なお", "kana"] in offline["tokens"]
        page = client.post(url, json={**payload, "review": True}).json()
        assert len(calls) == 1 and len(page["decisions"]) == len(calls[0]) >= 2
        assert ["シート", "seat", "loan"] in page["tokens"]
        assert ["シート", "sheet", "loan"] in page["tokens"]
        assert not any(label == "Bonn" for _, label, _ in page["tokens"])
        payload["decisions"] = page["decisions"]
        assert client.post(url, json=payload).json()["tokens"] == page["tokens"]
        download = client.post(url, json={**payload, "download": True})
        with ZipFile(BytesIO(download.content)) as z:
            doc = etree.fromstring(z.read("EPUB/part-0.xhtml"))
            labels = [r.text for r in doc.findall(".//{*}rt")]
            assert "seat" in labels and "sheet" in labels and "なお" in labels
        assert len(calls) == 1
        assert client.get(url, params={"name": path.name}).json() == offline


def test_local_readings_rejects_remote_and_invalid_choices():
    from fastapi import HTTPException
    from webui import local_readings

    with pytest.raises(HTTPException) as error:
        local_readings.review({}, {"api_base": "https://example.org/v1"})
    assert error.value.status_code == 400

    class Fake:
        def post(self, url, json):
            assert json["response_format"]["type"] == "json_schema"
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": self.result}}]}

    fake = Fake()
    for raw in ('{"0": -1}', '{"0": 2}', '{"0": true}', '{"1": 1}', '{"0": "text"}', "[]"):
        fake.result = raw
        with pytest.raises(ValueError):
            local_readings._batch(fake, {"api_base": "local", "model_name": "test"}, [("word", ["a", "b"])])


def test_japanese_sound_effect_after_elongation_is_not_a_place():
    guide = japanese.ReadingGuide(collect=True)
    tokens = list(japanese.annotate("ひゅうううう、ボン、それで終わり。", guide=guide))
    assert not any(origin == "Bonn" for _, origin, _ in tokens)
    assert not any("【ボン】" in context for context, _ in guide.questions.values())


def test_japanese_skips_explicit_chinese_metadata():
    root = etree.fromstring('<body><p lang="zh-Hans">东京森林</p><p lang="ja">東京</p></body>'.encode())
    japanese._mark(root, True, True, "source", True, japanese.ReadingGuide())
    assert etree.tostring(root[0], encoding="unicode") == '<p lang="zh-Hans">东京森林</p>'
    assert root[1].find("ruby/rt").text == "とうきょう"


@pytest.mark.parametrize("reverse", [False, True])
def test_short_reading_pairs_keep_markup_order_and_anchors(reverse):
    from book_maker.japanese_layout import _base, reflow

    sentence = "海の見える小さな町で、ゆっくり道を歩いた。"
    source = ('<div class="bilingual-source"><p id="original"><ruby>海<rt>うみ</rt></ruby>'
              + sentence[1:] + sentence * 3 + '<a href="#note" id="link">海</a>'
              + sentence[1:] + sentence * 3 + '</p></div>')
    target = '<div class="bilingual-translation"><p>' + '在海边的小镇里，我慢慢走着。' * 8 + '</p></div>'
    root = etree.fromstring(('<body><div class="pair" id="chapter">'
                            + (target + source if reverse else source + target)
                            + '</div><p id="note">注</p></body>').encode())
    original = [_base(n) for n in root[0]]
    assert reflow(root) == 1
    assert len(root) == 3 and root[-1].text == "注"
    assert len(root.xpath('//@id')) == len(set(root.xpath('//@id'))) == 4
    assert root.find(".//rt").text == "うみ"
    assert root.find(".//a").get("href") == "#note"
    for i in range(2):
        assert _base(root[0][i]) + _base(root[1][i]) == original[i]
    assert all(60 <= len(_base(pair[int(reverse)])) <= 120 for pair in root[:2])
    assert reflow(root) == 0


def test_short_reading_skips_unaligned_or_indivisible_pairs():
    from book_maker.japanese_layout import reflow

    s = "海を見た。" * 40
    t = "看到了海。" * 40
    for a, b in ((s, "短い。"), ("短い。", "很短。"), (f'<a href="#all">{s}</a>', t),
                 ("あ" * 140, "海" * 120), ("あ" * 4001, t)):
        doc = etree.fromstring((f'<body><p class="bilingual-source">{a}</p>'
                               f'<p class="bilingual-translation">{b}</p></body>').encode())
        original = etree.tostring(doc)
        assert reflow(doc) == 0
        assert etree.tostring(doc) == original


def test_short_reading_preview_and_download_agree(library):
    books, client = library
    make_book(books / "ja.epub")
    translated = books / "ja_bilingual.epub"
    source = "小さな駅で電車を降りて、海の見える道を歩いた。" * 8
    target = "我在小站下车，沿着能看到海的道路走去。" * 8
    with ZipFile(books / "ja.epub") as z, ZipFile(translated, "w") as out:
        for member in z.infolist():
            content = z.read(member)
            if member.filename.endswith("story.xhtml"):
                content = (f'<html xmlns="http://www.w3.org/1999/xhtml"><body><p class="bilingual-source">{source}</p>'
                           f'<p class="bilingual-translation">{target}</p></body></html>').encode()
            out.writestr(member, content)
    original = translated.read_bytes()
    url = "/api/books/japanese"
    opts = {"name": "ja.epub", "edition": "bilingual"}
    assert client.get(url, params=opts).json()["added_pairs"] == 0
    opts["short_pairs"] = True
    page = client.post(url, json=opts).json()
    assert page["added_pairs"] == 1
    tokens = "".join(t[0] for t in page["tokens"]).splitlines()
    response = client.post(url, json={**opts, "download": True})
    disp = response.headers["content-disposition"]
    assert response.status_code == 200 and ("ruby-s" in disp or "ja-short" in disp)
    with ZipFile(BytesIO(response.content)) as z:
        doc = etree.fromstring(z.read("EPUB/story.xhtml"))
        for rt in doc.findall(".//{*}rt"):
            rt.getparent().remove(rt)
        assert tokens == ["".join(p.itertext()) for p in doc.findall(".//{*}p")]
    assert "".join(tokens[::2]) == source and "".join(tokens[1::2]) == target
    assert original == translated.read_bytes()
