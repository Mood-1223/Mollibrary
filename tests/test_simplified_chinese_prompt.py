"""简体中文目标字形约束的提示层回归测试。

背景：真实本地模型把 "simplified chinese" 当普通语言名，一句英文被译成繁体；
同一模型收到「输出中国大陆使用的简体中文，只使用简体汉字，不要使用繁体字」
后输出简体。修复 = 仅对简体目标注入字形约束；小模型（Hy-MT2）会把尾部指令
回显成译文（真实 5 章跑书出现 57 处字面残留）并实测无视置尾指令输出繁体，
因此官方 Hy-MT 模板路径（含修复通道）与本地回环端点上的 standard/自定义
模板都把指令置于载荷之前；云端端点的 standard/自定义模板保持历史行为
（追加在提示末尾）。繁体/其他语言提示完全不变。覆盖：
ChatGPTAPI（默认/Hy-MT/自定义模板、修复通道、glossary 兼容）、
Gemini、Claude、Groq、LiteLLM。
"""

from itertools import cycle
from types import SimpleNamespace

from book_maker.translator import (
    chatgptapi_translator,
    claude_translator,
    gemini_translator,
    groq_translator,
    litellm_translator,
)
from book_maker.translator.base_translator import (
    SIMPLIFIED_CHINESE_DIRECTIVE,
    Base,
    is_simplified_chinese_target,
    target_language_directive,
)

MARKER = "[Target Language Requirement]"


# ---------- 共享 helper ----------


def test_is_simplified_chinese_target_variants():
    for value in (
        "simplified chinese",
        "Simplified Chinese",
        "  SIMPLIFIED   CHINESE  ",
        "chinese (simplified)",
        "chinese simplified",
        "zh-hans",
        "zh",
        "zh-cn",
        "简体中文",
        "简体",
    ):
        assert is_simplified_chinese_target(value), value

    for value in (
        "traditional chinese",
        "Traditional Chinese",
        "zh-hant",
        "繁體中文",
        "cantonese",
        "english",
        "japanese",
        "",
        None,
    ):
        assert not is_simplified_chinese_target(value), value


def test_target_language_directive_only_for_simplified():
    directive = target_language_directive("simplified chinese")
    assert directive == SIMPLIFIED_CHINESE_DIRECTIVE
    assert "简体汉字" in directive and "不要使用繁体字" in directive
    assert target_language_directive("traditional chinese") == ""
    assert target_language_directive("english") == ""
    assert target_language_directive(None) == ""


# ---------- 指令顺序回归：Hy-MT 路径指令必须先于源文，绝不出现在其后 ----------


class _DirectiveProbe(Base):
    """绕开网络客户端、仅测 Base 指令框定逻辑的最小替身。"""

    def rotate_key(self):
        return next(self.keys)

    def translate(self, text):
        return text


def test_apply_target_language_directive_frames_instruction_before_source():
    probe = _DirectiveProbe("key", "simplified chinese")
    payload = "Translate the following text into zh.\nThe source sentence."

    framed = probe.apply_target_language_directive(payload, before_source=True)
    assert framed == f"{SIMPLIFIED_CHINESE_DIRECTIVE}\n\n{payload}"
    # 指令在源文之前
    assert framed.index(MARKER) < framed.index("The source sentence.")
    # 指令绝不出现在源文之后（回显缺陷的核心断言）
    assert MARKER not in framed[framed.index("The source sentence."):]

    # 非简体目标：两种模式都完全不注入
    probe_en = _DirectiveProbe("key", "english")
    assert probe_en.apply_target_language_directive(payload, before_source=True) == payload
    assert probe_en.apply_target_language_directive(payload) == payload


# ---------- ChatGPTAPI（默认 / Hy-MT / 自定义模板 / 修复通道） ----------


class FakeCompletions:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        content = next(self.responses)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class FakeClient:
    def __init__(self, responses):
        self.api_key = "key"
        self.completions = FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


LOCAL_API_BASE = "http://127.0.0.1:9/v1"
CLOUD_API_BASE = "https://api.openai.com/v1"


def make_chatgpt_translator(
    monkeypatch, language, profile="standard", prompt_template=None,
    api_base=LOCAL_API_BASE,
):
    client = FakeClient(["译文"])
    monkeypatch.setattr(
        chatgptapi_translator, "OpenAI", lambda **kwargs: client
    )
    translator = chatgptapi_translator.ChatGPTAPI(
        "key", language, api_base=api_base,
        translation_profile=profile, prompt_template=prompt_template,
    )
    translator.model_list = cycle(["gpt-3.5-turbo"])
    return translator, client


def test_chatgpt_local_standard_simplified_directive_before_payload(monkeypatch):
    """回环端点 + standard 模板：字形约束置于载荷之前（本地模型无视置尾指令）。"""
    translator, _ = make_chatgpt_translator(monkeypatch, "simplified chinese")
    messages = translator.create_messages("Hello world")
    user_content = messages[-1]["content"]
    assert "to simplified chinese" in user_content
    assert MARKER in user_content
    assert "不要使用繁体字" in user_content
    assert user_content.index(MARKER) < user_content.index("Hello world")
    # 指令绝不追加在载荷之后
    assert MARKER not in user_content[user_content.index("Hello world"):]


def test_chatgpt_cloud_standard_simplified_appends_directive(monkeypatch):
    """云端端点 + standard 模板保持历史行为：约束追加在末尾，不替换默认模板。"""
    translator, _ = make_chatgpt_translator(
        monkeypatch, "simplified chinese", api_base=CLOUD_API_BASE
    )
    messages = translator.create_messages("Hello world")
    user_content = messages[-1]["content"]
    assert "to simplified chinese" in user_content
    assert MARKER in user_content
    assert user_content.index("Hello world") < user_content.index(MARKER)


def test_chatgpt_default_prompt_traditional_and_other_unchanged(monkeypatch):
    for language in ("traditional chinese", "english"):
        translator, _ = make_chatgpt_translator(monkeypatch, language)
        messages = translator.create_messages("Hello world")
        user_content = messages[-1]["content"]
        assert MARKER not in user_content
        assert "不要使用繁体字" not in user_content
        assert f"to {language}" in user_content


def test_chatgpt_hymt_simplified_directive_precedes_source_payload(monkeypatch):
    """Hy-MT fast 路径：字形约束作为指令置于源文之前，绝不出现在其后。"""
    translator, client = make_chatgpt_translator(
        monkeypatch, "simplified chinese", profile="hymt_fast"
    )
    assert translator.get_translation("The weather is good today.") == "译文"
    request = client.completions.requests[0]
    content = request["messages"][0]["content"]
    # 官方 Hy-MT 模板原样保留，字形约束整体置于其前
    assert content == (
        f"{SIMPLIFIED_CHINESE_DIRECTIVE}\n\n"
        "Translate the following text into simplified chinese. Note that you "
        "must ONLY output the translated result without any additional "
        "explanation:\nThe weather is good today."
    )
    assert content.index(MARKER) < content.index("The weather is good today.")
    # 回显缺陷回归：源文之后不得再出现指令
    assert MARKER not in content[content.index("The weather is good today."):]
    assert request["messages"][0]["role"] == "user"  # 仍无 system 消息
    assert request["temperature"] == 0.7
    assert request["top_p"] == 0.6


def test_chatgpt_hymt_with_source_directive_precedes_source_payload(monkeypatch):
    """带 source_language 的官方 Hy-MT 模板同样先指令后源文。"""
    client = FakeClient(["译文"])
    monkeypatch.setattr(chatgptapi_translator, "OpenAI", lambda **kwargs: client)
    translator = chatgptapi_translator.ChatGPTAPI(
        "key", "zh-hans", api_base="http://127.0.0.1:9/v1",
        translation_profile="hymt_fast", source_language="en",
    )
    translator.model_list = cycle(["gpt-3.5-turbo"])
    messages = translator.create_messages("The weather is good today.")
    content = messages[-1]["content"]
    assert content.startswith(SIMPLIFIED_CHINESE_DIRECTIVE)
    assert (
        "Translate the following text from en into zh-hans." in content
    )
    assert content.index(MARKER) < content.index("The weather is good today.")
    assert MARKER not in content[content.index("The weather is good today."):]


def test_chatgpt_hymt_traditional_official_prompt_untouched(monkeypatch):
    translator, client = make_chatgpt_translator(
        monkeypatch, "traditional chinese", profile="hymt_fast"
    )
    translator.get_translation("The weather is good today.")
    content = client.completions.requests[0]["messages"][0]["content"]
    assert content == (
        "Translate the following text into traditional chinese. Note that you "
        "must ONLY output the translated result without any additional "
        "explanation:\nThe weather is good today."
    )


CUSTOM_TEMPLATE = "Translate this into {language}, keep it short: {text}"


def test_chatgpt_local_custom_prompt_simplified_directive_before_payload(monkeypatch):
    """回环端点 + 自定义模板：模板正文原样保留，字形约束整体置于其前。"""
    translator, _ = make_chatgpt_translator(
        monkeypatch, "simplified chinese", prompt_template=CUSTOM_TEMPLATE
    )
    messages = translator.create_messages("Hello world")
    user_content = messages[-1]["content"]
    assert user_content == (
        f"{SIMPLIFIED_CHINESE_DIRECTIVE}\n\n"
        "Translate this into simplified chinese, keep it short: Hello world"
    )
    assert user_content.index(MARKER) < user_content.index("Hello world")
    assert MARKER not in user_content[user_content.index("Hello world"):]


def test_chatgpt_cloud_custom_prompt_simplified_appends_directive(monkeypatch):
    """云端端点 + 自定义模板保持历史行为：约束追加在末尾，用户模板正文在前。"""
    translator, _ = make_chatgpt_translator(
        monkeypatch, "simplified chinese", prompt_template=CUSTOM_TEMPLATE,
        api_base=CLOUD_API_BASE,
    )
    user_content = translator.create_messages("Hello world")[-1]["content"]
    assert user_content.startswith(
        "Translate this into simplified chinese, keep it short: Hello world"
    )
    assert user_content.index("Hello world") < user_content.index(MARKER)


def test_chatgpt_hymt_profile_custom_prompt_local_directive_before_payload(monkeypatch):
    """hymt_ 档位 + 自定义模板：仍走自定义模板而非官方 Hy-MT 模板文本；
    回环端点下字形约束同样置于载荷之前。"""
    translator, _ = make_chatgpt_translator(
        monkeypatch, "simplified chinese", profile="hymt_fast",
        prompt_template=CUSTOM_TEMPLATE,
    )
    user_content = translator.create_messages("Hello world")[-1]["content"]
    assert user_content == (
        f"{SIMPLIFIED_CHINESE_DIRECTIVE}\n\n"
        "Translate this into simplified chinese, keep it short: Hello world"
    )
    assert user_content.index(MARKER) < user_content.index("Hello world")
    assert MARKER not in user_content[user_content.index("Hello world"):]


def test_chatgpt_hymt_profile_custom_prompt_cloud_keeps_trailing_directive(monkeypatch):
    """hymt_ 档位 + 自定义模板 + 云端端点：保持末尾追加的历史行为。"""
    translator, _ = make_chatgpt_translator(
        monkeypatch, "simplified chinese", profile="hymt_fast",
        prompt_template=CUSTOM_TEMPLATE, api_base=CLOUD_API_BASE,
    )
    user_content = translator.create_messages("Hello world")[-1]["content"]
    assert user_content.startswith(
        "Translate this into simplified chinese, keep it short: Hello world"
    )
    assert user_content.index("Hello world") < user_content.index(MARKER)


def test_chatgpt_custom_prompt_traditional_no_directive(monkeypatch):
    translator, _ = make_chatgpt_translator(
        monkeypatch, "traditional chinese", prompt_template=CUSTOM_TEMPLATE
    )
    user_content = translator.create_messages("Hello world")[-1]["content"]
    assert user_content == "Translate this into traditional chinese, keep it short: Hello world"
    assert MARKER not in user_content


def test_chatgpt_custom_prompt_with_glossary_compatible(monkeypatch):
    translator, _ = make_chatgpt_translator(
        monkeypatch, "simplified chinese", prompt_template=CUSTOM_TEMPLATE
    )
    translator.set_glossary([{"src": "world", "dst": "世界", "note": "", "count": 1}])
    messages = translator.create_messages("Hello world")
    # glossary 仍在 system 侧，约束仍在用户内容里，两者共存
    assert "世界" in messages[0]["content"]
    assert MARKER in messages[-1]["content"]
    assert "世界" not in messages[-1]["content"]


def test_chatgpt_repair_translation_simplified_directive_before_source(monkeypatch):
    source = "This sentence was not translated and contains the number 1984."
    translator, client = make_chatgpt_translator(
        monkeypatch, "simplified chinese", profile="hymt_fast"
    )
    client.completions.responses = iter([source, "这句话未翻译，并保留数字 1984。"])
    translator.get_translation(source)
    assert len(client.completions.requests) == 2
    repair_prompt = client.completions.requests[1]["messages"][0]["content"]
    assert MARKER in repair_prompt
    assert "The target language is simplified chinese" in repair_prompt
    # 修复通道同样先指令后源文载荷，且指令绝不出现在源文之后
    assert repair_prompt.startswith(SIMPLIFIED_CHINESE_DIRECTIVE)
    assert repair_prompt.index(MARKER) < repair_prompt.index("[Source Text]")
    assert MARKER not in repair_prompt[repair_prompt.index("[Source Text]"):]


def test_chatgpt_repair_translation_traditional_no_directive(monkeypatch):
    source = "This sentence was not translated and contains the number 1984."
    translator, client = make_chatgpt_translator(
        monkeypatch, "traditional chinese", profile="hymt_fast"
    )
    client.completions.responses = iter([source, "这句话未翻译，并保留数字 1984。"])
    translator.get_translation(source)
    repair_prompt = client.completions.requests[1]["messages"][0]["content"]
    assert MARKER not in repair_prompt


# ---------- Groq（继承 ChatGPTAPI 的自定义请求路径） ----------


def test_groq_simplified_directive_and_traditional_unchanged(monkeypatch):
    captured = {}

    class _StubCompletions:
        def create(self, **request):
            captured.update(request)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="译文"))]
            )

    class _StubGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=_StubCompletions())

    monkeypatch.setattr(groq_translator, "Groq", _StubGroq)

    translator = groq_translator.GroqClient("key", "simplified chinese")
    translator.model = "llama3-8b-8192"
    translator.create_chat_completion("Hello world")
    user_content = captured["messages"][1]["content"]
    assert "to simplified chinese" in user_content
    assert MARKER in user_content

    traditional = groq_translator.GroqClient("key", "traditional chinese")
    traditional.model = "llama3-8b-8192"
    captured.clear()
    traditional.create_chat_completion("Hello world")
    assert MARKER not in captured["messages"][1]["content"]


# ---------- LiteLLM（继承 ChatGPTAPI 的自定义请求路径） ----------


def test_litellm_simplified_directive_and_traditional_unchanged(monkeypatch):
    captured = {}

    def _fake_completion(**request):
        captured.update(request)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="译文"))]
        )

    monkeypatch.setattr(litellm_translator, "completion", _fake_completion)

    translator = litellm_translator.liteLLM("key", "simplified chinese")
    translator.create_chat_completion("Hello world")
    user_content = captured["messages"][1]["content"]
    assert MARKER in user_content
    assert user_content.index("Hello world") < user_content.index(MARKER)

    traditional = litellm_translator.liteLLM("key", "traditional chinese")
    captured.clear()
    traditional.create_chat_completion("Hello world")
    assert MARKER not in captured["messages"][1]["content"]


# ---------- Gemini ----------


def make_gemini_translator(monkeypatch, language):
    monkeypatch.setattr(gemini_translator.genai, "configure", lambda **kwargs: None)
    translator = gemini_translator.Gemini("key", language)
    translator.set_interval(0)
    captured = []
    translator.convo = SimpleNamespace(
        send_message=captured.append,
        history=[],
        last=SimpleNamespace(text="译文"),
    )
    return translator, captured


def test_gemini_simplified_appends_directive(monkeypatch):
    translator, captured = make_gemini_translator(monkeypatch, "simplified chinese")
    assert translator.translate("Hello world") == "译文"
    prompt = captured[0]
    assert "to simplified chinese" in prompt
    assert MARKER in prompt
    assert prompt.index("Hello world") < prompt.index(MARKER)


def test_gemini_traditional_and_other_unchanged(monkeypatch):
    for language in ("traditional chinese", "japanese"):
        translator, captured = make_gemini_translator(monkeypatch, language)
        translator.translate("Hello world")
        prompt = captured[0]
        assert MARKER not in prompt
        assert f"to {language}" in prompt


# ---------- Claude ----------


def make_claude_translator(monkeypatch, language):
    captured = {}

    class _StubMessages:
        @staticmethod
        def create(**kw):
            captured.update(kw)

            class _Blk:
                text = "译文"

            return SimpleNamespace(content=[_Blk()])

    class _StubAnthropic:
        def __init__(self, **kw):
            self.messages = _StubMessages()

    monkeypatch.setattr(claude_translator, "Anthropic", _StubAnthropic)
    translator = claude_translator.Claude(
        "key", language, api_base="http://127.0.0.1:9"
    )
    return translator, captured


def test_claude_simplified_appends_directive(monkeypatch):
    translator, captured = make_claude_translator(monkeypatch, "simplified chinese")
    assert translator.translate("Hello world") == "译文"
    prompt = captured["messages"][0]["content"]
    assert "into simplified chinese and provide only" in prompt
    assert MARKER in prompt
    assert prompt.index("Hello world") < prompt.index(MARKER)


def test_claude_custom_prompt_simplified_directive(monkeypatch):
    captured = {}

    class _StubMessages:
        @staticmethod
        def create(**kw):
            captured.update(kw)

            class _Blk:
                text = "译文"

            return SimpleNamespace(content=[_Blk()])

    class _StubAnthropic:
        def __init__(self, **kw):
            self.messages = _StubMessages()

    monkeypatch.setattr(claude_translator, "Anthropic", _StubAnthropic)
    custom = "Translate to {language}: {text}"
    translator = claude_translator.Claude(
        "key", "simplified chinese", api_base="http://127.0.0.1:9",
        prompt_template=custom,
    )
    translator.translate("Hello world")
    prompt = captured["messages"][0]["content"]
    assert prompt.startswith("Translate to simplified chinese: Hello world")
    assert MARKER in prompt


def test_claude_traditional_and_other_unchanged(monkeypatch):
    for language in ("traditional chinese", "english"):
        translator, captured = make_claude_translator(monkeypatch, language)
        translator.translate("Hello world")
        prompt = captured["messages"][0]["content"]
        assert MARKER not in prompt
        assert f"into {language}" in prompt
