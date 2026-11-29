from openai import DefaultHttpxClient, OpenAI
from .chatgptapi_translator import ChatGPTAPI
from os import linesep
from itertools import cycle

from ..utils import safe_httpx_kwargs


XAI_MODEL_LIST = [
    "grok-beta",
]


class XAIClient(ChatGPTAPI):
    def __init__(self, key, language, api_base=None, **kwargs) -> None:
        super().__init__(key, language)
        self.model_list = XAI_MODEL_LIST
        self.api_url = str(api_base) if api_base else "https://api.x.ai/v1"
        # 代理安全客户端：显式注入 http_client，避免 SDK 默认 trust_env=True
        # 的内部客户端在遇到非法代理环境时于创建阶段抛 InvalidURL/Unknown scheme。
        client_kwargs, proxy_warnings = safe_httpx_kwargs(api_base=self.api_url)
        for warning in proxy_warnings:
            print(f"[proxy] {warning}")
        self.openai_client = OpenAI(
            api_key=key,
            base_url=self.api_url,
            http_client=DefaultHttpxClient(**client_kwargs),
        )

    def rotate_model(self):
        self.model = self.model_list[0]
