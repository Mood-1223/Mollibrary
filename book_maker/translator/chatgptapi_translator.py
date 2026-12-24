import re
import time
import os
import shutil
from copy import copy
from os import environ
from itertools import cycle
import json

from openai import AzureOpenAI, DefaultHttpxClient, OpenAI, RateLimitError
from rich import print

from .base_translator import Base
from ..config import config
from ..errors import ServiceUnavailableError
from ..network_policy import is_loopback_api_base
from ..translation_quality import inspect_translation
from ..simplified_chinese import is_simplified_chinese_target
from ..glossary import select_terms

CHATGPT_CONFIG = config["translator"]["chatgptapi"]

PROMPT_ENV_MAP = {
    "user": "BBM_CHATGPTAPI_USER_MSG_TEMPLATE",
    "system": "BBM_CHATGPTAPI_SYS_MSG",
}

GPT35_MODEL_LIST = [
    "gpt-3.5-turbo",
    "gpt-3.5-turbo-1106",
    "gpt-3.5-turbo-16k",
    "gpt-3.5-turbo-0613",
    "gpt-3.5-turbo-16k-0613",
    "gpt-3.5-turbo-0301",
    "gpt-3.5-turbo-0125",
]
GPT4_MODEL_LIST = [
    "gpt-4-1106-preview",
    "gpt-4",
    "gpt-4-32k",
    "gpt-4o-2024-05-13",
    "gpt-4-0613",
    "gpt-4-32k-0613",
]

GPT4oMINI_MODEL_LIST = [
    "gpt-4o-mini",
    "gpt-4o-mini-2024-07-18",
]
GPT4o_MODEL_LIST = [
    "gpt-4o",
    "gpt-4o-2024-05-13",
    "gpt-4o-2024-08-06",
    "chatgpt-4o-latest",
]


class ChatGPTAPI(Base):
    DEFAULT_PROMPT = "Please help me to translate,`{text}` to {language}, please return only translated content not include the origin text"
    DEFAULT_PROMPT_WITH_SOURCE = (
        "Please help me to translate,`{text}` from {source_language} to {language}, "
        "please return only translated content not include the origin text"
    )
    HYMT_PROMPT = (
        "Translate the following text into {language}. Note that you must ONLY "
        "output the translated result without any additional explanation:\n{text}"
    )
    HYMT_PROMPT_WITH_SOURCE = (
        "Translate the following text from {source_language} into {language}. "
        "Note that you must ONLY output the translated result without any "
        "additional explanation:\n{text}"
    )
    # {source_language} 在「自动识别」下的占位文案（绝不能把 auto 当成语言名传给目标语言）
    AUTO_SOURCE_DISPLAY = "the auto-detected source language"

    def __init__(
        self,
        key,
        language,
        api_base=None,
        prompt_template=None,
        prompt_sys_msg=None,
        temperature=1.0,
        context_flag=False,
        context_paragraph_limit=0,
        translation_profile="standard",
        source_language=None,
        **kwargs,
    ) -> None:
        super().__init__(key, language)
        self.key_len = len(key.split(","))
        # Set timeout: 60s connect, 120s read (default was no timeout → hangs)
        import httpx
        _timeout = httpx.Timeout(60.0, read=120.0, write=60.0, connect=30.0)
        # 代理安全客户端：系统代理为 socks:// 等时归一化挂载，避免 OpenAI SDK
        # 默认 trust_env=True 的客户端在创建阶段即抛 Unknown scheme。
        from ..utils import safe_httpx_kwargs
        _client_kwargs, _proxy_warnings = safe_httpx_kwargs(timeout=_timeout, api_base=api_base)
        for _warning in _proxy_warnings:
            print(f"[proxy] {_warning}")
        self.openai_client = OpenAI(
            api_key=next(self.keys),
            base_url=api_base,
            timeout=_timeout,
            max_retries=0,  # we handle retries ourselves with exponential backoff
            http_client=httpx.Client(**_client_kwargs),
        )
        self.api_base = api_base
        # 本地回环端点（本机 llama-server 等）上的小模型会无视尾部追加的指令
        # （实测 hymt2-local 对简体字形约束置尾的提示输出繁体），需要前置；
        # 云端端点保持末尾追加的历史行为。
        self.api_base_is_loopback = is_loopback_api_base(api_base)
        # Track consecutive failures to detect persistent problems
        self.consecutive_failures = 0
        self.max_consecutive_failures = 50
        self.total_translated = 0
        self.total_failures = 0
        self._glossary_matched = False
        self._glossary_sent = False
        self.quality_flagged = 0
        self.quality_repairs = 0
        self.translation_profile = translation_profile or "standard"
        if self.translation_profile not in {"standard", "inst_trans", "hymt_fast", "hymt_literary"}:
            raise ValueError(f"unsupported translation profile: {self.translation_profile}")
        self.source_language = (source_language or "").strip() or None
        if self.source_language and self.source_language.lower() == "auto":
            self.source_language = None  # auto = 交给模型自动判断，不写进提示
        self.custom_prompt = bool(prompt_template)

        self.prompt_template = (
            prompt_template
            or environ.get(PROMPT_ENV_MAP["user"])
            or self.DEFAULT_PROMPT
        )
        self.prompt_sys_msg = (
            prompt_sys_msg
            or environ.get(
                "OPENAI_API_SYS_MSG",
            )  # XXX: for backward compatibility, deprecate soon
            or environ.get(PROMPT_ENV_MAP["system"])
            or ""
        )
        self.system_content = environ.get("OPENAI_API_SYS_MSG") or ""
        self.deployment_id = None
        self.temperature = temperature
        self.model_list = None
        self.context_flag = context_flag
        self.context_list = []
        self.context_translated_list = []
        if context_paragraph_limit > 0:
            # not set by user, use default
            self.context_paragraph_limit = context_paragraph_limit
        else:
            # set by user, use user's value
            self.context_paragraph_limit = CHATGPT_CONFIG["context_paragraph_limit"]
        self.batch_text_list = []
        self.batch_info_cache = None
        self.result_content_cache = {}

    def rotate_key(self):
        self.openai_client.api_key = next(self.keys)

    def rotate_model(self):
        self.model = next(self.model_list)

    def _build_inst_trans_content(self, text, glossary_block="", extra_note=""):
        """Index-Translate 风格的分层约束模板（硬性要求/注意前置，源文置尾）。
        硬性要求前置既契合 Index-Translate 指令遵循格式，也避免小模型回显尾随指令，
        同时最大化 llama.cpp KV 前缀缓存命中率。"""
        if self.source_language:
            header = (
                f"请将以下{self.source_language}文本翻译为{self.language}，"
                "直接输出翻译结果，不要进行任何解释。"
            )
        else:
            header = (
                f"请将以下文本翻译为{self.language}，"
                "直接输出翻译结果，不要进行任何解释。"
            )
        hard_rules = [
            "仅输出译文，不要复述源文、不要添加任何说明或标签；",
            "严格保留源文中的数字、专有名词、脚注编号、代码与行内标点结构；",
        ]
        directive = self.build_target_language_directive()
        if directive:
            hard_rules.append(directive.strip())
        if glossary_block:
            hard_rules.append(f"严格遵循以下术语对照：\n{glossary_block}")
        soft_notes = ["保持行文自然流畅，贴合原文语域与文风。"]
        if extra_note:
            soft_notes.append(extra_note.strip())
        hard_section = "\n".join(f"- {r}" for r in hard_rules)
        soft_section = "\n".join(f"- {n}" for n in soft_notes)
        return (
            f"{header}\n"
            f"【硬性要求】\n{hard_section}\n"
            f"【注意】\n{soft_section}\n"
            f"【源文】\n{text}"
        )

    def create_messages(self, text, intermediate_messages=None):
        sys_content = self.system_content or self.prompt_sys_msg.format(crlf="\n")
        glossary_block = self.build_glossary_block(text)
        self._glossary_matched = bool(glossary_block)
        # inst_trans 分层约束模式：若用户未填含 {text} 的完整模板，使用分层结构；
        # 若用户填了不含 {text} 的纯文字（如文风说明），自动并入【注意】。
        if self.translation_profile == "inst_trans" and not (
            self.custom_prompt and "{text}" in self.prompt_template
        ):
            extra_note = self.prompt_template if self.custom_prompt else ""
            content = self._build_inst_trans_content(
                text, glossary_block=glossary_block, extra_note=extra_note
            )
        else:
            # Hy-MT2 会把尾部追加的指令回显成译文（真实跑书出现 57 处字面
            # 「[目标语言要求]」残留），并实测无视置尾的简体字形约束输出繁体；
            # 官方 Hy-MT 模板路径与本地回环端点因此都把字形约束作为指令放在
            # 载荷之前。云端端点的 standard/自定义模板保持原有末尾追加。
            before_source = False
            if self.translation_profile.startswith("hymt_") and not self.custom_prompt:
                template = (
                    self.HYMT_PROMPT_WITH_SOURCE if self.source_language else self.HYMT_PROMPT
                )
                before_source = True
            else:
                template = self.prompt_template
                if not self.custom_prompt and self.source_language:
                    template = self.DEFAULT_PROMPT_WITH_SOURCE
                # 非简体目标没有指令可注入，此标志不改变任何提示内容
                before_source = self.api_base_is_loopback
            content = template.format(
                text=text,
                language=self.language,
                crlf="\n",
                # 自定义模板含 {source_language} 时在此替换；不含则此参数被忽略（继续兼容）
                source_language=self.source_language or self.AUTO_SOURCE_DISPLAY,
            )
            content = self.apply_target_language_directive(content, before_source=before_source)

            if glossary_block and self.translation_profile.startswith("hymt_"):
                # Hy-MT2 is trained without a system prompt.  Its official
                # terminology instruction places the term pairs before the task.
                content = f"Reference the following translations:\n{glossary_block}\n\n{content}"
            elif glossary_block:
                sys_content = (
                    f"{sys_content}\n\n{glossary_block}" if sys_content else glossary_block
                )
        messages = []
        if sys_content:
            messages.append({"role": "system", "content": sys_content})

        if intermediate_messages:
            messages.extend(intermediate_messages)

        messages.append({"role": "user", "content": content})
        return messages

    def create_context_messages(self):
        messages = []
        if self.context_flag:
            messages.append({"role": "user", "content": "\n".join(self.context_list)})
            messages.append(
                {
                    "role": "assistant",
                    "content": "\n".join(self.context_translated_list),
                }
            )
        return messages

    def create_chat_completion(self, text):
        messages = self.create_messages(text, self.create_context_messages())
        request = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if self.translation_profile.startswith("hymt_"):
            request.update({"temperature": 0.7, "top_p": 0.6, "max_tokens": 4096})
        elif self.translation_profile == "inst_trans" and self.api_base_is_loopback:
            # Index-Translate 官方推荐本地贪心解码（temperature=0）
            request.update({"temperature": 0.0, "max_tokens": 4096})
        completion = self.openai_client.chat.completions.create(
            **request,
        )
        if self._glossary_matched and not self._glossary_sent:
            self._glossary_sent = True
            print("[术语] 首次命中，匹配的术语对照已随原文发送给翻译模型")
        return completion

    def _repair_translation(self, source, draft, issues, literary=False):
        instruction = (
            "Revise the draft into natural literary prose while preserving the "
            "meaning, tone, names, numbers, punctuation, and paragraph structure."
            if literary
            else "Correct the draft so no information, numbers, or punctuation are lost."
        )
        prompt = (
            f"[Source Text]\n{source}\n\n[Current Translation]\n{draft}\n\n"
            f"[Detected Problems]\n{', '.join(issues) or 'fluency'}\n\n"
            f"[Task]\n{instruction} The target language is {self.language}. "
            "Output ONLY the revised translation."
        )
        # 修复通道仅用于 hymt_* 档位：指令同样置于源文载荷之前，防止 Hy-MT2 回显
        prompt = self.apply_target_language_directive(prompt, before_source=True)
        glossary_block = self.build_glossary_block(source)
        if glossary_block:
            prompt = f"Reference the following translations:\n{glossary_block}\n\n{prompt}"
        completion = self.openai_client.chat.completions.create(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            top_p=0.6,
            max_tokens=4096,
        )
        content = completion.choices[0].message.content
        return content.strip() if content else ""

    def check_japanese_draft(self, source, draft):
        """One local retry for Japanese prose copied mid-sentence into a Chinese draft."""
        if (self.translation_profile != "inst_trans" or not self.api_base_is_loopback
                or self.custom_prompt or not is_simplified_chinese_target(self.language)
                or (self.source_language or "").lower() not in {"japanese", "ja", "jpn", ""}):
            return draft
        hits = list(re.finditer(r"(?<=[一-鿿])[ぁ-ゖ]{3,}(?=[一-鿿])", draft))
        if not hits:
            return draft
        terms = select_terms(self.glossary, source)
        hits = [m for m in hits if m.group() in source and not any(m.group() in t["dst"] for t in terms)]
        if not hits:
            return draft
        self.quality_flagged += 1
        # Repair only an unambiguous span, preserving the surrounding prose exactly.
        if len(hits) != 1:
            return draft
        hit = hits[0]
        start, end = hit.span()
        fragment = hit.group()
        context = draft[max(start-20, 0):start] + "___" + draft[end:end+20]
        prompt = self._build_inst_trans_content(
            fragment, extra_note=f"结合上下文「{context}」，只输出适合填入空缺处的简短中文词语。",
        )
        try:
            answer = self.openai_client.chat.completions.create(
                model=self.model, messages=[{"role": "user", "content": prompt}], temperature=0, max_tokens=32,
            ).choices[0]
            result = (answer.message.content or "").strip()
        except Exception:
            print("[dim]Japanese quality retry unavailable, keeping original draft[/dim]")
            return draft
        if (getattr(answer, "finish_reason", None) != "stop"
                or not re.fullmatch(r"[一-鿿]{1,12}", result) or len(result) > len(fragment) * 2):
            return draft
        self.quality_repairs += 1
        return draft[:start] + result + draft[end:]

    def get_translation(self, text):
        self.rotate_key()
        self.rotate_model()  # rotate all the model to avoid the limit

        completion = self.create_chat_completion(text)

        # Check if content is not None before encoding
        if completion.choices[0].message.content is not None:
            t_text = completion.choices[0].message.content.encode("utf8").decode() or ""
        else:
            t_text = ""
            print("[yellow]Warning: API returned empty content (possible content filter)[/yellow]")

        if self.translation_profile.startswith("hymt_"):
            report = inspect_translation(text, t_text)
            literary = self.translation_profile == "hymt_literary"
            if report.hard_failure or (literary and report.should_polish):
                self.quality_flagged += 1
                repaired = self._repair_translation(text, t_text, report.issues, literary)
                repaired_report = inspect_translation(text, repaired)
                if repaired and (not repaired_report.hard_failure or report.hard_failure):
                    t_text = repaired
                    self.quality_repairs += 1
                    print(f"[dim]Quality pass repaired: {', '.join(report.issues) or 'literary polish'}[/dim]")

        t_text = self.check_japanese_draft(text, t_text)
        if self.context_flag:
            self.save_context(text, t_text)

        return t_text

    def save_context(self, text, t_text):
        if self.context_paragraph_limit > 0:
            self.context_list.append(text)
            self.context_translated_list.append(t_text)
            # Remove the oldest context
            if len(self.context_list) > self.context_paragraph_limit:
                self.context_list.pop(0)
                self.context_translated_list.pop(0)

    def translate(self, text, needprint=True):
        start_time = time.time()
        # todo: Determine whether to print according to the cli option
        if needprint:
            print(re.sub("\n{3,}", "\n\n", text))

        max_attempts = 5  # total attempts across all error types
        base_sleep = 2  # base sleep time for exponential backoff
        t_text = ""
        last_error = ""

        for attempt in range(max_attempts):
            is_last = attempt == max_attempts - 1
            try:
                t_text = self.get_translation(text)
                # Success: reset failure counter
                self.consecutive_failures = 0
                self.total_translated += 1
                break
            except RateLimitError as e:
                # Exponential backoff: 2, 4, 8, 16, 32...
                sleep_time = min(base_sleep * (2 ** attempt), 120)
                last_error = str(e)[:200]
                print(f"[yellow]Rate limit error (attempt {attempt+1}/{max_attempts}): {e}[/yellow]")
                print(f"[yellow]Sleeping {sleep_time}s before retry...[/yellow]")
                self.rotate_key()
                self.rotate_model()
                if is_last:
                    self.consecutive_failures += 1
                    self.total_failures += 1
                    print(f"[red]Rate limit: all {max_attempts} attempts exhausted[/red]")
                    break  # 末次失败不再无意义 sleep，直接快速失败
                time.sleep(sleep_time)
            except Exception as e:
                err_msg = str(e)[:200]
                sleep_time = min(base_sleep * (2 ** attempt), 60)
                last_error = err_msg
                print(f"[yellow]API error (attempt {attempt+1}/{max_attempts}): {err_msg}[/yellow]")
                print(f"[yellow]Sleeping {sleep_time}s before retry...[/yellow]")
                self.rotate_key()
                if is_last:
                    self.consecutive_failures += 1
                    self.total_failures += 1
                    print(f"[red]Translation failed after {max_attempts} attempts: {err_msg}[/red]")
                    break  # 末次失败不再无意义 sleep，直接快速失败
                time.sleep(sleep_time)

        # 任何原因导致的空译文都不允许静默返回：服务/网络故障时译文与原文无关，
        # 静默写入检查点会持久化空译文并破坏续译。这里抛出带
        # SERVICE_UNAVAILABLE:: 标记的服务错误（loader 会先保存检查点再退出）。
        if not t_text or not t_text.strip():
            self.consecutive_failures += 1
            self.total_failures += 1
            raise ServiceUnavailableError(
                f"translation service returned no usable text after "
                f"{max_attempts} attempts: {last_error or 'empty response'}"
            )

        # Log failures to file for debugging
        if self.consecutive_failures >= self.max_consecutive_failures:
            print(f"[red]CRITICAL: {self.consecutive_failures} consecutive failures! API may be down.[/red]")
            raise RuntimeError(
                f"Too many consecutive translation failures ({self.consecutive_failures}). "
                f"Please check your API key, network connection, and API base URL. "
                f"You can resume later with --resume flag."
            )

        # todo: Determine whether to print according to the cli option
        if needprint and t_text:
            print("[bold green]" + re.sub("\n{3,}", "\n\n", t_text) + "[/bold green]")

        elapsed = time.time() - start_time
        if elapsed > 30:
            print(f"[dim]Translation took {elapsed:.1f}s[/dim]")

        return t_text if t_text else ""

    def complete_messages(self, messages, temperature=None):
        """Single-shot chat completion, used by the glossary prescan.

        Deliberately independent of translate()'s retry/backoff loop: one
        attempt only, and it never touches ``consecutive_failures``, so
        prescan hiccups cannot poison the real translation run.
        """
        self.rotate_key()
        self.rotate_model()
        options = {}
        if self.api_base_is_loopback:
            options["max_tokens"] = 512
            if temperature is None:
                temperature = 0
        completion = self.openai_client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=self.temperature if temperature is None else temperature,
            **options,
        )
        content = completion.choices[0].message.content
        return content.strip() if content else ""

    def translate_and_split_lines(self, text):
        result_str = self.translate(text, False)
        lines = result_str.splitlines()
        lines = [line.strip() for line in lines if line.strip() != ""]
        return lines

    def get_best_result_list(
        self,
        plist_len,
        new_str,
        sleep_dur,
        result_list,
        max_retries=15,
    ):
        if len(result_list) == plist_len:
            return result_list, 0

        best_result_list = result_list
        retry_count = 0

        while retry_count < max_retries and len(result_list) != plist_len:
            print(
                f"bug: {plist_len} -> {len(result_list)} : Number of paragraphs before and after translation",
            )
            print(f"sleep for {sleep_dur}s and retry {retry_count+1} ...")
            time.sleep(sleep_dur)
            retry_count += 1
            result_list = self.translate_and_split_lines(new_str)
            if (
                len(result_list) == plist_len
                or len(best_result_list) < len(result_list) <= plist_len
                or (
                    len(result_list) < len(best_result_list)
                    and len(best_result_list) > plist_len
                )
            ):
                best_result_list = result_list

        return best_result_list, retry_count

    def log_retry(self, state, retry_count, elapsed_time, log_path="log/buglog.txt"):
        if retry_count == 0:
            return
        print(f"retry {state}")
        with open(log_path, "a", encoding="utf-8") as f:
            print(
                f"retry {state}, count = {retry_count}, time = {elapsed_time:.1f}s",
                file=f,
            )

    def log_translation_mismatch(
        self,
        plist_len,
        result_list,
        new_str,
        sep,
        log_path="log/buglog.txt",
    ):
        if len(result_list) == plist_len:
            return
        newlist = new_str.split(sep)
        with open(log_path, "a", encoding="utf-8") as f:
            print(f"problem size: {plist_len - len(result_list)}", file=f)
            for i in range(len(newlist)):
                print(newlist[i], file=f)
                print(file=f)
                if i < len(result_list):
                    print("............................................", file=f)
                    print(result_list[i], file=f)
                    print(file=f)
                print("=============================", file=f)

        print(
            f"bug: {plist_len} paragraphs of text translated into {len(result_list)} paragraphs",
        )
        print("continue")

    def join_lines(self, text):
        lines = text.splitlines()
        new_lines = []
        temp_line = []

        # join
        for line in lines:
            if line.strip():
                temp_line.append(line.strip())
            else:
                if temp_line:
                    new_lines.append(" ".join(temp_line))
                    temp_line = []
                new_lines.append(line)

        if temp_line:
            new_lines.append(" ".join(temp_line))

        text = "\n".join(new_lines)
        # try to fix #372
        if not text:
            return ""

        # del ^M
        text = text.replace("^M", "\r")
        lines = text.splitlines()
        filtered_lines = [line for line in lines if line.strip() != "\r"]
        new_text = "\n".join(filtered_lines)

        return new_text

    def translate_list(self, plist):
        sep = "\n\n\n\n\n"
        # new_str = sep.join([item.text for item in plist])

        new_str = ""
        i = 1
        for p in plist:
            temp_p = copy(p)
            for sup in temp_p.find_all("sup"):
                sup.extract()
            new_str += f"({i}) {temp_p.get_text().strip()}{sep}"
            i = i + 1

        if new_str.endswith(sep):
            new_str = new_str[: -len(sep)]

        new_str = self.join_lines(new_str)

        plist_len = len(plist)

        print(f"plist len = {len(plist)}")

        result_list = self.translate_and_split_lines(new_str)

        start_time = time.time()

        result_list, retry_count = self.get_best_result_list(
            plist_len,
            new_str,
            6,  # WTF this magic number here?
            result_list,
        )

        end_time = time.time()

        state = "fail" if len(result_list) != plist_len else "success"
        log_path = "log/buglog.txt"

        self.log_retry(state, retry_count, end_time - start_time, log_path)
        self.log_translation_mismatch(plist_len, result_list, new_str, sep, log_path)

        # del (num), num. sometime (num) will translated to num.
        result_list = [re.sub(r"^(\(\d+\)|\d+\.|(\d+))\s*", "", s) for s in result_list]
        return result_list

    def set_deployment_id(self, deployment_id):
        self.deployment_id = deployment_id
        from ..utils import safe_httpx_kwargs
        client_kwargs, proxy_warnings = safe_httpx_kwargs(api_base=self.api_base)
        for warning in proxy_warnings:
            print(f"[proxy] {warning}")
        self.openai_client = AzureOpenAI(
            api_key=next(self.keys),
            azure_endpoint=self.api_base,
            api_version="2023-07-01-preview",
            azure_deployment=self.deployment_id,
            http_client=DefaultHttpxClient(**client_kwargs),
        )

    def set_gpt35_models(self, ollama_model=""):
        if ollama_model:
            self.model_list = cycle([ollama_model])
            return
        # gpt3 all models for save the limit
        if self.deployment_id:
            self.model_list = cycle(["gpt-35-turbo"])
        else:
            my_model_list = [
                i["id"] for i in self.openai_client.models.list().model_dump()["data"]
            ]
            model_list = list(set(my_model_list) & set(GPT35_MODEL_LIST))
            print(f"Using model list {model_list}")
            self.model_list = cycle(model_list)

    def set_gpt4_models(self):
        # for issue #375 azure can not use model list
        if self.deployment_id:
            self.model_list = cycle(["gpt-4"])
        else:
            my_model_list = [
                i["id"] for i in self.openai_client.models.list().model_dump()["data"]
            ]
            model_list = list(set(my_model_list) & set(GPT4_MODEL_LIST))
            print(f"Using model list {model_list}")
            self.model_list = cycle(model_list)

    def set_gpt4omini_models(self):
        # for issue #375 azure can not use model list
        if self.deployment_id:
            self.model_list = cycle(["gpt-4o-mini"])
        else:
            my_model_list = [
                i["id"] for i in self.openai_client.models.list().model_dump()["data"]
            ]
            model_list = list(set(my_model_list) & set(GPT4oMINI_MODEL_LIST))
            print(f"Using model list {model_list}")
            self.model_list = cycle(model_list)

    def set_gpt4o_models(self):
        # for issue #375 azure can not use model list
        if self.deployment_id:
            self.model_list = cycle(["gpt-4o"])
        else:
            my_model_list = [
                i["id"] for i in self.openai_client.models.list().model_dump()["data"]
            ]
            model_list = list(set(my_model_list) & set(GPT4o_MODEL_LIST))
            print(f"Using model list {model_list}")
            self.model_list = cycle(model_list)

    def set_model_list(self, model_list):
        model_list = list(set(model_list))
        print(f"Using model list {model_list}")
        self.model_list = cycle(model_list)

    def batch_init(self, book_name):
        self.book_name = self.sanitize_book_name(book_name)

    def add_to_batch_translate_queue(self, book_index, text):
        self.batch_text_list.append({"book_index": book_index, "text": text})

    def sanitize_book_name(self, book_name):
        # Replace any characters that are not alphanumeric, underscore, hyphen, or dot with an underscore
        sanitized_book_name = re.sub(r"[^\w\-_\.]", "_", book_name)
        # Remove leading and trailing underscores and dots
        sanitized_book_name = sanitized_book_name.strip("._")
        return sanitized_book_name

    def batch_metadata_file_path(self):
        return os.path.join(os.getcwd(), "batch_files", f"{self.book_name}_info.json")

    def batch_dir(self):
        return os.path.join(os.getcwd(), "batch_files", self.book_name)

    def custom_id(self, book_index):
        return f"{self.book_name}-{book_index}"

    def is_completed_batch(self):
        batch_metadata_file_path = self.batch_metadata_file_path()

        if not os.path.exists(batch_metadata_file_path):
            print("Batch result file does not exist")
            raise Exception("Batch result file does not exist")

        with open(batch_metadata_file_path, "r", encoding="utf-8") as f:
            batch_info = json.load(f)

        for batch_file in batch_info["batch_files"]:
            batch_status = self.check_batch_status(batch_file["batch_id"])
            if batch_status.status != "completed":
                return False

        return True

    def batch_translate(self, book_index):
        if self.batch_info_cache is None:
            batch_metadata_file_path = self.batch_metadata_file_path()
            with open(batch_metadata_file_path, "r", encoding="utf-8") as f:
                self.batch_info_cache = json.load(f)

        batch_info = self.batch_info_cache
        target_batch = None
        for batch in batch_info["batch_files"]:
            if batch["start_index"] <= book_index < batch["end_index"]:
                target_batch = batch
                break

        if not target_batch:
            raise ValueError(f"No batch found for book_index {book_index}")

        if target_batch["batch_id"] in self.result_content_cache:
            result_content = self.result_content_cache[target_batch["batch_id"]]
        else:
            batch_status = self.check_batch_status(target_batch["batch_id"])
            if batch_status.output_file_id is None:
                raise ValueError(f"Batch {target_batch['batch_id']} is not completed")
            result_content = self.get_batch_result(batch_status.output_file_id)
            self.result_content_cache[target_batch["batch_id"]] = result_content

        result_lines = result_content.text.split("\n")
        custom_id = self.custom_id(book_index)
        for line in result_lines:
            if line.strip():
                result = json.loads(line)
                if result["custom_id"] == custom_id:
                    return result["response"]["body"]["choices"][0]["message"][
                        "content"
                    ]

        raise ValueError(f"No result found for custom_id {custom_id}")

    def create_batch_context_messages(self, index):
        messages = []
        if self.context_flag:
            if index % CHATGPT_CONFIG[
                "batch_context_update_interval"
            ] == 0 or not hasattr(self, "cached_context_messages"):
                context_messages = []
                for i in range(index - 1, -1, -1):
                    item = self.batch_text_list[i]
                    if len(item["text"].split()) >= 100:
                        context_messages.append(item["text"])
                        if len(context_messages) == self.context_paragraph_limit:
                            break

                if len(context_messages) == self.context_paragraph_limit:
                    print("Creating cached context messages")
                    self.cached_context_messages = [
                        {"role": "user", "content": "\n".join(context_messages)},
                        {
                            "role": "assistant",
                            "content": self.get_translation(
                                "\n".join(context_messages)
                            ),
                        },
                    ]

            if hasattr(self, "cached_context_messages"):
                messages.extend(self.cached_context_messages)

        return messages

    def make_batch_request(self, book_index, text):
        messages = self.create_messages(
            text, self.create_batch_context_messages(book_index)
        )
        return {
            "custom_id": self.custom_id(book_index),
            "method": "POST",
            "url": "/v1/chat/completions",
            "body": {
                # model shuould not be rotate
                "model": self.batch_model,
                "messages": messages,
                "temperature": self.temperature,
            },
        }

    def create_batch_files(self, dest_file_path):
        file_paths = []
        # max request 50,000 and max size 100MB
        lines_per_file = 40000
        current_file = 0

        for i in range(0, len(self.batch_text_list), lines_per_file):
            current_file += 1
            file_path = os.path.join(dest_file_path, f"{current_file}.jsonl")
            start_index = i
            end_index = i + lines_per_file

            # TODO: Split the file if it exceeds 100MB
            with open(file_path, "w", encoding="utf-8") as f:
                for text in self.batch_text_list[i : i + lines_per_file]:
                    batch_req = self.make_batch_request(
                        text["book_index"], text["text"]
                    )
                    json.dump(batch_req, f, ensure_ascii=False)
                    f.write("\n")
            file_paths.append(
                {
                    "file_path": file_path,
                    "start_index": start_index,
                    "end_index": end_index,
                }
            )

        return file_paths

    def batch(self):
        self.rotate_model()
        self.batch_model = self.model
        # current working directory
        batch_dir = self.batch_dir()
        batch_metadata_file_path = self.batch_metadata_file_path()
        # cleanup batch dir and result file
        if os.path.exists(batch_dir):
            shutil.rmtree(batch_dir)
        if os.path.exists(batch_metadata_file_path):
            os.remove(batch_metadata_file_path)
        os.makedirs(batch_dir, exist_ok=True)
        # batch execute
        batch_files = self.create_batch_files(batch_dir)
        batch_info = []
        for batch_file in batch_files:
            file_id = self.upload_batch_file(batch_file["file_path"])
            batch = self.batch_execute(file_id)
            batch_info.append(
                self.create_batch_info(
                    file_id, batch, batch_file["start_index"], batch_file["end_index"]
                )
            )
        # save batch info
        batch_info_json = {
            "book_id": self.book_name,
            "batch_date": time.strftime("%Y-%m-%d %H:%M:%S"),
            "batch_files": batch_info,
        }
        with open(batch_metadata_file_path, "w", encoding="utf-8") as f:
            json.dump(batch_info_json, f, ensure_ascii=False, indent=2)

    def create_batch_info(self, file_id, batch, start_index, end_index):
        return {
            "input_file_id": file_id,
            "batch_id": batch.id,
            "start_index": start_index,
            "end_index": end_index,
            "prefix": self.book_name,
        }

    def upload_batch_file(self, file_path):
        batch_input_file = self.openai_client.files.create(
            file=open(file_path, "rb"), purpose="batch"
        )
        return batch_input_file.id

    def batch_execute(self, file_id):
        current_time = time.strftime("%Y-%m-%d %H:%M:%S")
        res = self.openai_client.batches.create(
            input_file_id=file_id,
            endpoint="/v1/chat/completions",
            completion_window="24h",
            metadata={
                "description": f"Batch job for {self.book_name} at {current_time}"
            },
        )
        if res.errors:
            print(res.errors)
            raise Exception(f"Batch execution failed: {res.errors}")
        return res

    def check_batch_status(self, batch_id):
        return self.openai_client.batches.retrieve(batch_id)

    def get_batch_result(self, output_file_id):
        return self.openai_client.files.content(output_file_id)

    def get_stats(self):
        """Return translation statistics summary."""
        return {
            "total_translated": self.total_translated,
            "total_failures": self.total_failures,
            "consecutive_failures": self.consecutive_failures,
            "quality_flagged": self.quality_flagged,
            "quality_repairs": self.quality_repairs,
        }
