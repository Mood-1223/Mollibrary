import httpx
from groq import Groq
from .chatgptapi_translator import ChatGPTAPI
from ..network_policy import safe_httpx_kwargs
from os import linesep
from itertools import cycle


GROQ_MODEL_LIST = [
    "llama3-8b-8192",
    "llama3-70b-8192",
    "mixtral-8x7b-32768",
    "gemma-7b-it",
]


class GroqClient(ChatGPTAPI):
    def rotate_model(self):
        if not self.model_list:
            model_list = list(set(GROQ_MODEL_LIST))
            print(f"Using model list {model_list}")
            self.model_list = cycle(model_list)
        self.model = next(self.model_list)

    def create_chat_completion(self, text):
        target = getattr(self, "api_base", None) or "https://api.groq.com"
        client_kwargs, proxy_warnings = safe_httpx_kwargs(api_base=target)
        for warning in proxy_warnings:
            print(f"[proxy] {warning}")
        http_client = httpx.Client(**client_kwargs)
        try:
            groq_kwargs = {
                "api_key": next(self.keys),
                "http_client": http_client,
            }
            if getattr(self, "api_base", None):
                groq_kwargs["base_url"] = self.api_base
            self.groq_client = Groq(**groq_kwargs)

            content = f"{self.prompt_template.format(text=text, language=self.language, crlf=linesep)}"
            content = self.apply_target_language_directive(content)
            sys_content = self.system_content or self.prompt_sys_msg.format(crlf="\n")

            messages = [
                {"role": "system", "content": sys_content},
                {"role": "user", "content": content},
            ]

            if self.deployment_id:
                return self.groq_client.chat.completions.create(
                    engine=self.deployment_id,
                    messages=messages,
                    temperature=self.temperature,
                    azure=True,
                )
            return self.groq_client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
            )
        finally:
            http_client.close()
