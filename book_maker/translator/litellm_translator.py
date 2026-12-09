from contextlib import contextmanager
import os
from os import linesep

from litellm import completion

from book_maker.network_policy import merge_no_proxy, should_bypass_proxy
from book_maker.translator.chatgptapi_translator import ChatGPTAPI

PROMPT_ENV_MAP = {
    "user": "BBM_CHATGPTAPI_USER_MSG_TEMPLATE",
    "system": "BBM_CHATGPTAPI_SYS_MSG",
}

_PROXY_ENV_KEYS = (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "no_proxy",
    "NO_PROXY",
)


@contextmanager
def _litellm_network_context(api_base: str | None):
    """为 litellm 调用提供安全的代理环境上下文（调用后原样恢复 os.environ）。"""
    saved = {k: os.environ.get(k) for k in _PROXY_ENV_KEYS}
    try:
        merged = merge_no_proxy(env=os.environ)
        os.environ["NO_PROXY"] = merged
        os.environ["no_proxy"] = merged
        if api_base and should_bypass_proxy(api_base, env=os.environ):
            for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                os.environ.pop(key, None)
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class liteLLM(ChatGPTAPI):
    def create_chat_completion(self, text):
        # content = self.prompt_template.format(
        #     text=text, language=self.language, crlf="\n"
        # )

        content = f"{self.context if self.context_flag else ''} {self.prompt_template.format(text=text, language=self.language, crlf=linesep)}"
        content = self.apply_target_language_directive(content)

        sys_content = self.system_content or self.prompt_sys_msg.format(crlf="\n")

        context_sys_str = "For each passage given, you may be provided a summary of the story up until this point (wrapped in tags '<summary>' and '</summary>') for context within the query, to provide background context of the story up until this point. If it's provided, use the context summary to aid you in translation with deeper comprehension, and write a new summary above the returned translation, wrapped in '<summary>' HTML-like tags, including important details (if relevant) from the new passage, retaining the most important key details from the existing summary, and dropping out less important details. If the summary is blank, assume it is the start of the story and write a summary from scratch. Do not make the summary longer than a paragraph, and smaller details can be replaced based on the relative importance of new details. The summary should be formatted in straightforward, inornate text, briefly summarising the entire story (from the start, including information before the given passage, leading up to the given passage) to act as an instructional payload for a Large-Language AI Model to fully understand the context of the passage."

        sys_content = f"{self.system_content or self.prompt_sys_msg.format(crlf=linesep)} {context_sys_str if self.context_flag else ''} "

        messages = [
            {"role": "system", "content": sys_content},
            {"role": "user", "content": content},
        ]

        with _litellm_network_context(getattr(self, "api_base", None)):
            if self.deployment_id:
                return completion(
                    engine=self.deployment_id,
                    messages=messages,
                    temperature=self.temperature,
                    azure=True,
                )

            return completion(
                model="gpt-3.5-turbo",
                messages=messages,
                temperature=self.temperature,
            )
