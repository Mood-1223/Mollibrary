import importlib.util
import os

import tiktoken

# Borrowed from : https://github.com/openai/whisper
LANGUAGES = {
    "en": "english",
    "zh-hans": "simplified chinese",
    "zh": "simplified chinese",
    "zh-hant": "traditional chinese",
    "zh-yue": "cantonese",
    "de": "german",
    "es": "spanish",
    "ru": "russian",
    "ko": "korean",
    "fr": "french",
    "ja": "japanese",
    "pt": "portuguese",
    "tr": "turkish",
    "pl": "polish",
    "ca": "catalan",
    "nl": "dutch",
    "ar": "arabic",
    "sv": "swedish",
    "it": "italian",
    "id": "indonesian",
    "hi": "hindi",
    "fi": "finnish",
    "vi": "vietnamese",
    "he": "hebrew",
    "uk": "ukrainian",
    "el": "greek",
    "ms": "malay",
    "cs": "czech",
    "ro": "romanian",
    "da": "danish",
    "hu": "hungarian",
    "ta": "tamil",
    "no": "norwegian",
    "th": "thai",
    "ur": "urdu",
    "hr": "croatian",
    "bg": "bulgarian",
    "lt": "lithuanian",
    "la": "latin",
    "mi": "maori",
    "ml": "malayalam",
    "cy": "welsh",
    "sk": "slovak",
    "te": "telugu",
    "fa": "persian",
    "lv": "latvian",
    "bn": "bengali",
    "sr": "serbian",
    "az": "azerbaijani",
    "sl": "slovenian",
    "kn": "kannada",
    "et": "estonian",
    "mk": "macedonian",
    "br": "breton",
    "eu": "basque",
    "is": "icelandic",
    "hy": "armenian",
    "ne": "nepali",
    "mn": "mongolian",
    "bs": "bosnian",
    "kk": "kazakh",
    "sq": "albanian",
    "sw": "swahili",
    "gl": "galician",
    "mr": "marathi",
    "pa": "punjabi",
    "si": "sinhala",
    "km": "khmer",
    "sn": "shona",
    "yo": "yoruba",
    "so": "somali",
    "af": "afrikaans",
    "oc": "occitan",
    "ka": "georgian",
    "be": "belarusian",
    "tg": "tajik",
    "sd": "sindhi",
    "gu": "gujarati",
    "am": "amharic",
    "yi": "yiddish",
    "lo": "lao",
    "uz": "uzbek",
    "fo": "faroese",
    "ht": "haitian creole",
    "ps": "pashto",
    "tk": "turkmen",
    "nn": "nynorsk",
    "mt": "maltese",
    "sa": "sanskrit",
    "lb": "luxembourgish",
    "my": "myanmar",
    "bo": "tibetan",
    "tl": "tagalog",
    "mg": "malagasy",
    "as": "assamese",
    "tt": "tatar",
    "haw": "hawaiian",
    "ln": "lingala",
    "ha": "hausa",
    "ba": "bashkir",
    "jw": "javanese",
    "su": "sundanese",
}

# language code lookup by name, with a few language aliases
TO_LANGUAGE_CODE = {
    **{language: code for code, language in LANGUAGES.items()},
    "burmese": "my",
    "valencian": "ca",
    "flemish": "nl",
    "haitian": "ht",
    "letzeburgesch": "lb",
    "pushto": "ps",
    "panjabi": "pa",
    "moldavian": "ro",
    "moldovan": "ro",
    "sinhalese": "si",
    "castilian": "es",
}


def prompt_config_to_kwargs(prompt_config):
    prompt_config = prompt_config or {}
    return dict(
        prompt_template=prompt_config.get("user", None),
        prompt_sys_msg=prompt_config.get("system", None),
    )


# ref: https://platform.openai.com/docs/guides/chat/introduction
def num_tokens_from_text(text, model="gpt-3.5-turbo-0301"):
    messages = (
        {
            "role": "user",
            "content": text,
        },
    )

    """Returns the number of tokens used by a list of messages."""
    try:
        encoding = tiktoken.encoding_for_model(model)
    except KeyError:
        encoding = tiktoken.get_encoding("cl100k_base")
    if model == "gpt-3.5-turbo-0301":  # note: future models may deviate from this
        num_tokens = 0
        for message in messages:
            num_tokens += (
                4  # every message follows <im_start>{role/name}\n{content}<im_end>\n
            )
            for key, value in message.items():
                num_tokens += len(encoding.encode(value))
                if key == "name":  # if there's a name, the role is omitted
                    num_tokens += -1  # role is always required and always 1 token
        num_tokens += 2  # every reply is primed with <im_start>assistant
        return num_tokens
    else:
        raise NotImplementedError(
            f"""num_tokens_from_messages() is not presently implemented for model {model}.
  See https://github.com/openai/openai-python/blob/main/chatml.md for information on how messages are converted to tokens."""
        )


# ---------------------------------------------------------------------------
# 代理安全的 httpx 客户端构造
# ---------------------------------------------------------------------------
# httpx（<=0.27）的 Proxy 只接受 http/https/socks5 三种 scheme。桌面代理客户端
# （Clash 等）常导出 ``socks://``、``socks5h://``，导致 httpx.Client(trust_env=True)
# 在创建时就抛 ValueError: Unknown scheme for proxy URL —— 模型验证/试译/翻译任务
# 全部立即失败且报错难懂。这里统一解析环境代理并归一化，绝不让客户端创建阶段崩掉。

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_loopback_api_base(api_base: str) -> bool:
    """api_base 指向本机服务（llama-server 等）时为 True：这类请求绝不该走系统代理。"""
    from urllib.parse import urlsplit

    try:
        host = urlsplit(api_base or "").hostname
    except ValueError:
        return False
    return bool(host) and host.strip("[]").lower() in LOOPBACK_HOSTS


def _no_proxy_mount_pattern(entry: str) -> str | None:
    """no_proxy 条目 → 合法的 httpx mount pattern；无法表达时返回 None。

    裸 IPv6（如 ``::1``）必须加方括号：``all://::1`` 会被 httpx 解析成
    空 host + 端口 ``:1``，``Client(mounts=...)`` 在创建阶段即抛
    ``InvalidURL: Invalid port ':1'``，模型验证/试译/翻译全部立即失败。
    """
    host = entry.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].strip()
    if not host:
        return None
    if ":" in host and (host.count(":") > 1 or not host.rsplit(":", 1)[1].isdigit()):
        host = f"[{host}]"  # 裸 IPv6 地址（多冒号或非法端口段）
    return f"all://{host}"


def _env_proxy_map() -> dict[str, str | None]:
    """解析代理相关环境变量为 httpx mounts 语义的映射（不依赖 httpx 私有 API）。
    值为 None 表示该 pattern 直连（no_proxy 语义）。"""
    def pick(*names: str) -> str | None:
        for name in names:
            value = os.environ.get(name)
            if value and value.strip():
                return value.strip()
        return None

    no_proxy = pick("no_proxy", "NO_PROXY")
    if no_proxy and "*" in {h.strip() for h in no_proxy.split(",")}:
        return {}

    out: dict[str, str | None] = {}
    all_proxy = pick("all_proxy", "ALL_PROXY")
    if all_proxy:
        out["all://"] = all_proxy
    http_proxy = pick("http_proxy", "HTTP_PROXY")
    if http_proxy:
        out["http://"] = http_proxy
    https_proxy = pick("https_proxy", "HTTPS_PROXY")
    if https_proxy:
        out["https://"] = https_proxy
    if no_proxy:
        for entry in (h.strip() for h in no_proxy.split(",")):
            pattern = _no_proxy_mount_pattern(entry)
            if pattern is not None:
                out[pattern] = None
    return out


def safe_proxy_desc(url: str) -> str:
    """代理 URL 去掉可能的用户名/密码（用于日志），仅保留 scheme://host:port。"""
    try:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(url)
        if parts.username or parts.password:
            netloc = parts.hostname or ""
            if parts.port:
                netloc = f"{netloc}:{parts.port}"
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        pass
    return url


def _normalize_proxy_url(value: str) -> str | None:
    """归一化代理值；非法（空 host、坏端口、无法解析）返回 None。

    接受的合法形式：``http(s)://host[:port]``、``socks5://host[:port]``
    （``socks``/``socks5h`` 由调用方归一化 scheme），以及缺 scheme 的
    ``host:port``（常见的手填形式，按 http 代理处理）。``:1``、
    ``http://:1`` 这类缺 host 的值返回 None，由调用方降级直连并告警。
    """
    from urllib.parse import urlsplit

    value = value.strip()
    if not value:
        return None
    candidate = value if "://" in value else "http://" + value
    try:
        parts = urlsplit(candidate)
        host = parts.hostname
        parts.port  # 端口非法（如 ':1'）时 urlsplit 抛 ValueError
    except ValueError:
        return None
    if not host:
        return None
    return candidate


def safe_httpx_kwargs(
    timeout=None, *, api_base: str | None = None, trust_env: bool = True
) -> tuple[dict, list[str]]:
    """构建 httpx.Client(**kwargs) 的安全参数，返回 (kwargs, warnings)。

    - api_base 指向本机 → 不挂任何代理（trust_env=False，防 http_proxy 劫持回环请求）；
    - 环境代理为 socks:// / socks5h:// → 归一化为 socks5://（httpx 不识别前两者）；
    - no_proxy 里的裸 IPv6（::1）→ 归一化为 [::1]（否则 ``all://::1`` 在
      Client 创建阶段即抛 InvalidURL: Invalid port ':1'）；
    - mount pattern / 代理值本身非法（空 host、坏端口等）→ 降级直连并通过
      warnings 非静默告知（不悄悄丢弃用户代理设置）；
    - 缺 socksio → 降级直连并通过 warnings 非静默告知；
    - 其他无法识别的 scheme → 忽略该代理并告警（该类请求直连），绝不抛异常。
    挂载了显式代理时返回 trust_env=False（SSL_CERT_FILE 环境此时不生效，属已知取舍）。
    """
    import httpx

    def base_kwargs() -> dict:
        kw: dict = {"trust_env": trust_env}
        if timeout is not None:
            kw["timeout"] = timeout
        return kw

    if api_base and is_loopback_api_base(api_base):
        return {"trust_env": False, **({"timeout": timeout} if timeout is not None else {})}, []

    proxies = _env_proxy_map()
    if not proxies:
        return base_kwargs(), []

    warnings: list[str] = []
    socks_ok = importlib.util.find_spec("socksio") is not None
    mounts: dict[str, httpx.BaseTransport | None] = {}
    for pattern, proxy_url in sorted(proxies.items()):
        # mount 的 pattern 键也会被 httpx 按 URL 解析（Client 创建阶段），
        # 这里先验证，非法条目（如 no_proxy 里的裸 IPv6）降级为告警而非崩溃。
        try:
            httpx.URL(pattern)
        except Exception:
            warnings.append(
                f"代理环境条目 {pattern} 不是合法的 URL"
                "（常见于 no_proxy 含裸 IPv6 地址），该条目已忽略"
            )
            continue
        if proxy_url is None:
            mounts[pattern] = None  # no_proxy → 直连
            continue
        normalized = _normalize_proxy_url(proxy_url)
        if normalized is None:
            # 缺 host（如 ``:1``、``http://:1``）或端口非法：降级直连并明确告警，
            # 绝不让 InvalidURL 冒泡到 httpx.Client 的创建阶段。
            warnings.append(
                f"系统代理 {safe_proxy_desc(proxy_url)} 不是合法的代理地址"
                "（缺少 host 或端口非法），该类请求已降级为直连"
            )
            continue
        proxy_url = normalized
        scheme = proxy_url.split("://", 1)[0].lower()
        if scheme in ("socks", "socks5h"):
            scheme = "socks5"
            proxy_url = "socks5://" + proxy_url.split("://", 1)[1]
        try:
            if scheme in ("http", "https", "socks5"):
                if scheme == "socks5" and not socks_ok:
                    warnings.append(
                        "系统代理为 SOCKS5，但缺少 socksio 依赖"
                        "（pip install socksio），本类请求已降级为直连"
                    )
                    continue
                mounts[pattern] = httpx.HTTPTransport(proxy=httpx.Proxy(proxy_url))
            else:
                warnings.append(
                    f"系统代理协议 {scheme}:// 不受支持（{safe_proxy_desc(proxy_url)}），"
                    "该类请求已降级为直连"
                )
        except Exception:
            warnings.append(
                f"系统代理 {safe_proxy_desc(proxy_url)} 无法解析，该类请求已降级为直连"
            )

    kw: dict = {"trust_env": False}
    if timeout is not None:
        kw["timeout"] = timeout
    if mounts:
        kw["mounts"] = mounts
    return kw, warnings
