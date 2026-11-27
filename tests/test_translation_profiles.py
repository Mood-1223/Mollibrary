from itertools import cycle
from types import SimpleNamespace

from book_maker.translator import chatgptapi_translator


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


def make_translator(monkeypatch, responses, profile):
    client = FakeClient(responses)
    monkeypatch.setattr(chatgptapi_translator, "OpenAI", lambda **kwargs: client)
    translator = chatgptapi_translator.ChatGPTAPI(
        "key", "Simplified Chinese", api_base="http://local/v1",
        translation_profile=profile,
    )
    translator.model_list = cycle(["hy-mt2"])
    return translator, client


def test_hymt_profile_uses_official_prompt_without_system_message(monkeypatch):
    translator, client = make_translator(monkeypatch, ["今天天气很好。"], "hymt_fast")
    assert translator.get_translation("The weather is good today.") == "今天天气很好。"
    request = client.completions.requests[0]
    assert request["messages"][0]["role"] == "user"
    assert "ONLY output the translated result" in request["messages"][0]["content"]
    assert request["temperature"] == 0.7
    assert request["top_p"] == 0.6


def test_fast_profile_repairs_structural_failure(monkeypatch):
    source = "This sentence was not translated and contains the number 1984."
    translator, client = make_translator(
        monkeypatch,
        [source, "这句话已经翻译，并保留数字 1984。"],
        "hymt_fast",
    )
    assert translator.get_translation(source) == "这句话已经翻译，并保留数字 1984。"
    assert len(client.completions.requests) == 2
    assert translator.quality_repairs == 1


def test_literary_profile_selectively_polishes_long_prose(monkeypatch):
    source = "A long atmospheric sentence moves through the night. " * 5
    translator, client = make_translator(
        monkeypatch,
        ["一段很长的夜景描写。" * 8, "夜色流动，悠长的句子穿行其中。" * 8],
        "hymt_literary",
    )
    result = translator.get_translation(source)
    assert result.startswith("夜色流动")
    assert len(client.completions.requests) == 2

