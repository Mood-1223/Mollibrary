import re
import time
from rich import print
from anthropic import Anthropic, DefaultHttpxClient

from .base_translator import Base
from ..utils import safe_httpx_kwargs


class Claude(Base):
    def __init__(
        self,
        key,
        language,
        api_base=None,
        prompt_template=None,
        temperature=1.0,
        model_name=None,
        **kwargs,
    ) -> None:
        super().__init__(key, language)
        self.api_url = f"{api_base}" if api_base else "https://api.anthropic.com"
        # 代理安全客户端：与 ChatGPTAPI 同一套 safe_httpx_kwargs——系统代理
        # socks://、no_proxy 裸 IPv6、空 host 等环境不再在创建阶段崩掉，
        # 降级以 [proxy] 前缀打印告警（不悄悄绕过用户配置的代理）。
        client_kwargs, proxy_warnings = safe_httpx_kwargs(timeout=20, api_base=self.api_url)
        for warning in proxy_warnings:
            print(f"[proxy] {warning}")
        self.client = Anthropic(
            base_url=api_base,
            api_key=key,
            timeout=20,
            http_client=DefaultHttpxClient(**client_kwargs),
        )

        self.language = language
        self.translate_model_name = str(model_name or "").strip() or "claude-3-haiku-20240307"
        self.prompt_template = (
            prompt_template
            or "\n\nHuman: Help me translate the text within triple backticks into {language} and provide only the translated result.\n```{text}```\n\nAssistant: "
        )

    def set_model(self, model_name):
        """覆盖请求的模型 id（与 ChatGPTAPI.set_gpt35_models 同风格的注入口）。"""
        name = str(model_name or "").strip()
        if name:
            self.translate_model_name = name

    def rotate_key(self):
        pass

    def translate(self, text):
        print(text)
        self.rotate_key()
        prompt = self.prompt_template.format(
            text=text,
            language=self.language,
        )
        prompt = self.apply_target_language_directive(prompt)
        message = [{"role": "user", "content": prompt}]
        r = self.client.messages.create(
            max_tokens=4096,
            messages=message,
            model=self.translate_model_name,
        )
        t_text = r.content[0].text
        # api limit rate and spider rule
        time.sleep(1)

        print("[bold green]" + re.sub("\n{3,}", "\n\n", t_text) + "[/bold green]")
        return t_text
