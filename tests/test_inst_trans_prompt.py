"""Offline unit tests for the inst_trans layered constraint translation profile."""

from __future__ import annotations

import types

from book_maker.translator.chatgptapi_translator import ChatGPTAPI


def _make_translator(**kwargs):
    defaults = dict(
        key="sk-test",
        language="simplified chinese",
        api_base="http://127.0.0.1:8724/v1",
        translation_profile="inst_trans",
        temperature=0.9,
    )
    defaults.update(kwargs)
    return ChatGPTAPI(**defaults)


def test_inst_trans_orders_constraints_before_source_and_includes_glossary():
    tr = _make_translator(source_language="english")
    tr.glossary = [{"src": "Structural Dissociation", "dst": "结构性解离"}]
    msgs = tr.create_messages("Structural Dissociation affects memory.")
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    content = msgs[0]["content"]
    assert "【硬性要求】" in content
    assert "【注意】" in content
    assert "【源文】" in content
    assert content.index("【硬性要求】") < content.index("【注意】") < content.index("【源文】")
    assert "Structural Dissociation" in content and "结构性解离" in content
    assert "english" in content
    assert content.endswith("【源文】\nStructural Dissociation affects memory.")


def test_inst_trans_merges_plain_style_note_into_soft_constraints():
    tr = _make_translator(prompt_template="心理学专著，措辞学术严谨、避免口语化。")
    msgs = tr.create_messages("Hello world.")
    content = msgs[0]["content"]
    assert "【注意】" in content
    assert "心理学专著，措辞学术严谨、避免口语化。" in content
    assert "【源文】\nHello world." in content


def test_inst_trans_respects_full_custom_template_with_text_placeholder():
    tr = _make_translator(prompt_template="CUSTOM({language}): {text}")
    msgs = tr.create_messages("Hello.")
    content = msgs[0]["content"]
    assert "CUSTOM(simplified chinese): Hello." in content
    assert "【硬性要求】" not in content


def test_inst_trans_uses_greedy_decoding_on_loopback_and_keeps_temp_on_cloud():
    captured = []

    def fake_create(**req):
        captured.append(req)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="ok"))]
        )

    local_tr = _make_translator(api_base="http://127.0.0.1:8724/v1", temperature=0.8)
    local_tr.model = "hymt2-local"
    local_tr.openai_client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=fake_create))
    )
    local_tr.create_chat_completion("Hello.")
    assert captured[-1]["temperature"] == 0.0

    cloud_tr = _make_translator(api_base="https://api.openai.com/v1", temperature=0.8)
    cloud_tr.model = "gpt-4o-mini"
    cloud_tr.openai_client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=fake_create))
    )
    cloud_tr.create_chat_completion("Hello.")
    assert captured[-1]["temperature"] == 0.8


def test_local_japanese_draft_only_repairs_one_copied_span():
    tr = _make_translator(source_language="japanese")
    tr.model = "local"
    sent = []

    def create(**req):
        sent.append(req)
        answer = types.SimpleNamespace(message=types.SimpleNamespace(content="非常"), finish_reason="stop")
        return types.SimpleNamespace(choices=[answer])

    tr.openai_client.chat.completions.create = create
    assert tr.check_japanese_draft("空はとても青い。", "天空とても蓝。") == "天空非常蓝。"
    assert sent[0]["messages"][0]["content"].endswith("【源文】\nとても")
    assert tr.quality_repairs == tr.quality_flagged == 1
    assert tr.check_japanese_draft("空は青い。", "天空很蓝。") == "天空很蓝。"
    tr.set_glossary([{"src": "とても", "dst": "とても"}])
    assert tr.check_japanese_draft("空はとても青い。", "天空とても蓝。") == "天空とても蓝。"
    tr.api_base_is_loopback = False
    tr.set_glossary([])
    assert tr.check_japanese_draft("空はとても青い。", "天空とても蓝。") == "天空とても蓝。"
    assert len(sent) == 1
