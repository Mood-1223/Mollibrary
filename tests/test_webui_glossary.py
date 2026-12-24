"""Local glossary drafting, saving, and injection. Never contact a real model."""
from types import SimpleNamespace

import pytest
from ebooklib import epub
from fastapi import FastAPI
from fastapi.testclient import TestClient

from book_maker import glossary as g
from book_maker.translator.chatgptapi_translator import ChatGPTAPI
from webui import local_glossary, server

URL = "/api/books/terms"
BASE = "http://127.0.0.1:28123/v1"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local.json")
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", BASE)
    server.CONFIG_PATH.write_text('{"language":"en","model_source":"cloud","api_key":"sk-dummy"}')
    (books / "test.txt").write_text("Orin met Mira Valen. Orin revisited Silver Harbor.")
    app = FastAPI()
    app.add_api_route(URL, server.get_book_terms, methods=["GET"])
    app.add_api_route(URL, server.put_book_terms, methods=["PUT"])
    app.add_api_route(URL + "/suggest", server.suggest_book_terms, methods=["POST"])
    with TestClient(app) as client:
        yield client, books


def test_local_draft_is_read_only_and_uses_server_profile(studio, monkeypatch):
    client, books = studio
    sent = []

    def complete(base, model, messages):
        sent.append((base, model, messages))
        return '[{"src":"Orin","dst":"歐臨"},{"src":"not present","dst":"虚构"},{"src":"Mira","dst":"米拉"}]'

    monkeypatch.setattr(local_glossary, "_complete", complete)
    payload = {"name": "test.txt", "language": "zh-hans", "api_base": "https://ignored.invalid", "model_name": "other"}
    response = client.post(URL + "/suggest", json=payload)
    assert response.is_success
    assert response.json()["terms"] == [{"src": "Orin", "dst": "欧临", "count": 2},
                                        {"src": "Mira", "dst": "米拉", "count": 1}]
    assert len(sent) == 1 and sent[0][:2] == (BASE, "hymt2-local")
    assert "simplified chinese" in sent[0][2][-1]["content"]
    assert "sk-dummy" not in str(sent)
    assert not g.terms_path_for(books / "test.txt").exists()


def test_only_selected_epub_chapters_and_source_tags_are_sent(studio, monkeypatch):
    client, books = studio
    book = epub.EpubBook()
    book.set_title("Test")
    book.set_language("ja")
    pages = []
    for i, body in enumerate(("<p>Skip me</p>", '<h1>Title</h1><p><ruby>東京<rt>とうきょう</rt></ruby>でOrinと会う</p>')):
        item = epub.EpubHtml(title=str(i), file_name=f"{i}.xhtml")
        item.content = f"<html><body>{body}</body></html>"
        book.add_item(item)
        pages.append(item)
    book.toc = pages
    book.spine = ["nav", *pages]
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    epub.write_epub(str(books / "test.epub"), book)
    messages = []

    def complete(_base, _model, request):
        messages.append(request[-1]["content"])
        return '[{"src":"Orin","dst":"欧临"}]'

    monkeypatch.setattr(local_glossary, "_complete", complete)
    data = {"name": "test.epub", "language": "zh-hans", "only_filelist": "1.xhtml"}
    assert client.post(URL + "/suggest", json=data).json()["terms"][0]["src"] == "Orin"
    assert messages[0].endswith("東京でOrinと会う")
    assert not any(word in messages[0] for word in ("Skip me", "Title", "とうきょう"))
    assert client.post(URL + "/suggest", json={**data, "only_filelist": "missing.xhtml"}).status_code == 422
    assert len(messages) == 1


def test_srt_samples_only_dialogue(studio, monkeypatch):
    client, books = studio
    (books / "sub.srt").write_text("1\n00:00:00,100 --> 00:00:00,500\nHi, Orin!\n")
    seen = []

    def complete(_base, _model, request):
        seen.append(request[-1]["content"])
        return "[]"

    monkeypatch.setattr(local_glossary, "_complete", complete)
    assert client.post(URL + "/suggest", json={"name": "sub.srt", "language": "ja"}).json()["terms"] == []
    assert seen[0].endswith("Hi, Orin!") and "-->" not in seen[0]


def test_offline_and_nonlocal_models_never_fall_back_to_cloud(studio, monkeypatch):
    client, _ = studio
    monkeypatch.setattr(local_glossary, "_complete", lambda *a: pytest.fail("should never call completion"))
    for base in ("https://remote.example/v1", "", "http://user@localhost/v1"):
        monkeypatch.setenv("BBM_ACTIVE_LOCAL_MODEL", base)
        assert client.post(URL + "/suggest", json={"name": "test.txt", "language": "ja"}).status_code == 400
    assert client.post(URL + "/suggest", json={"name": "../test.txt", "language": "ja"}).status_code == 404


def test_revision_language_duplicates_and_busy_guard(studio, monkeypatch):
    client, books = studio
    book = books / "test.txt"
    terms = [{"src": "Orin", "dst": "欧临", "count": 2, "note": "人名"}]
    initial = client.get(URL, params={"name": book.name}).json()
    body = {"name": book.name, "language": "zh-hans", "terms": terms, "revision": initial["revision"]}
    assert client.put(URL, json=body).is_success
    assert client.put(URL, json=body).status_code == 409
    current = client.get(URL, params={"name": book.name}).json()
    assert current["terms"] == terms and current["language"] == "simplified chinese"
    body["revision"] = current["revision"]
    assert client.put(URL, json={**body, "language": "ja"}).status_code == 409
    duplicate = {"src": "orin", "dst": "奥林"}
    assert client.put(URL, json={**body, "terms": [*terms, duplicate]}).status_code == 400
    monkeypatch.setattr(server.TASK, "book_name", book.name)
    monkeypatch.setattr(server.TASK, "state", "running")
    assert client.put(URL, json=body).status_code == 409
    assert client.post(URL + "/suggest", json=body).status_code == 409
    monkeypatch.setattr(server.TASK, "state", "idle")
    book.write_text("New edition")
    assert client.put(URL, json=body).status_code == 409
    assert g.load_terms(g.terms_path_for(book)) == terms


def test_prescan_retry_empty_response_and_language_switch(tmp_path):
    path = tmp_path / "book.txt"
    glossary = g.terms_path_for(path)
    responses = iter(["[]", '[{"src":"Orin","dst":"歐臨"}]'])
    model = SimpleNamespace(language="simplified chinese", api_base_is_loopback=True,
                            complete_messages=lambda messages: next(responses))
    assert not g.ensure_glossary(path, model, ["Orin"])
    assert not glossary.exists()
    g.save_terms(glossary, path.name, model.language, [])
    assert g.ensure_glossary(path, model, ["Orin"]) == [{"src": "Orin", "dst": "欧临", "count": 1}]
    saved = glossary.read_bytes()
    model.language = "japanese"
    assert g.ensure_glossary(path, model, ["Orin"]) == []
    assert glossary.read_bytes() == saved
    model.language = "simplified chinese"
    assert g.ensure_glossary(path, model, []) == g.load_terms(glossary)


@pytest.mark.parametrize("profile", ["standard", "inst_trans", "hymt_fast", "hymt_literary"])
def test_local_injection_is_selective_and_reports_first_hit_only(profile, monkeypatch, capsys):
    translator = ChatGPTAPI("local", "simplified chinese", api_base=BASE, translation_profile=profile)
    translator.set_gpt35_models("fixture")
    translator.rotate_model()
    translator.set_glossary([{"src": "Orin", "dst": "欧临"}, {"src": "Other", "dst": "其他"}])
    calls = []
    monkeypatch.setattr(translator.openai_client.chat.completions, "create", lambda **p: calls.append(p))
    translator.create_chat_completion("Morning.")
    assert "首次命中" not in capsys.readouterr().out
    translator.create_chat_completion("Orinは帰った。")
    translator.create_chat_completion("Orin left.")
    report = capsys.readouterr().out
    assert report.count("首次命中") == 1 and "Orin" not in report and "欧临" not in report
    assert "欧临" not in str(calls[0])
    for payload in calls[1:]:
        assert "Orin→欧临" in str(payload["messages"])
        assert "Other" not in str(payload["messages"])


def test_bad_draft_and_busy_local_do_not_overwrite(studio, monkeypatch):
    client, books = studio
    path = g.terms_path_for(books / "test.txt")
    g.save_terms(path, "test.txt", "japanese", [{"src": "Orin", "dst": "オリン"}], source="manual")
    original = path.read_bytes()
    monkeypatch.setattr(local_glossary, "_complete", lambda *args: "invalid")
    payload = {"name": "test.txt", "language": "ja"}
    assert client.post(URL + "/suggest", json=payload).status_code == 422
    with local_glossary._BUSY:
        assert client.post(URL + "/suggest", json=payload).status_code == 409
    assert path.read_bytes() == original


def test_length_limits_never_send_broken_pairs_or_oversized_passages():
    sample = g.sample_passages(["A" * 2000, "B" * 2000, "C" * 2000])
    assert len(sample) <= g.LOCAL_BATCH_CHARS and all(letter in sample for letter in "ABC")
    assert all(len("\n".join(batch)) <= 100 for batch in g._chunk_paragraphs(["x" * 350, "y"], 100))
    entries = [{"src": str(i), "dst": str(i) * 199} for i in range(7)]
    block = g.format_glossary_block(entries)
    assert len(block) <= 1000 and block.endswith("3" * 199)
    assert not g.term_appears("caf", "café")
    assert g.term_appears("AI", "使用AI翻译")


def test_reading_hint_survives_glossary_save_but_stays_out_of_prompt(studio, monkeypatch):
    client, books = studio
    book = books / "test.txt"
    book.write_text("直子はハンブルクに行った。")
    monkeypatch.setattr(local_glossary, "_complete", lambda *a: '[{"src":"直子","dst":"直子"}]')
    payload = {"name": book.name, "language": "zh-hans"}
    row = client.post(URL + "/suggest", json=payload).json()["terms"][0]
    assert row["reading"] == "なおこ"
    row["reading"] = "ナオ"
    assert client.put(URL, json={**payload, "terms": [row]}).is_success
    terms = client.get(URL, params={"name": book.name}).json()["terms"]
    assert terms[0]["reading"] == "なお"
    assert "なお" not in g.format_glossary_block(terms)
    row["reading"] = "<rt>unsafe</rt>"
    assert client.put(URL, json={**payload, "terms": [row]}).status_code == 400
    assert g.load_terms(g.terms_path_for(book)) == terms
