import argparse
import json
import os
import sys
from os import environ as env

from book_maker.checkpoint import CheckpointCorruptedError
from book_maker.keep_awake import KeepAwake
from book_maker.loader import BOOK_LOADER_DICT
from book_maker.translator import MODEL_DICT
from book_maker.utils import LANGUAGES, TO_LANGUAGE_CODE


_CONFIG_KEY_MAP = {
    "openai": "openai_key",
    "chatgptapi": "openai_key",
    "gpt4": "openai_key",
    "gpt4omini": "openai_key",
    "gpt4o": "openai_key",
    "caiyun": "caiyun_key",
    "deepl": "deepl_key",
    "claude": "claude_key",
    "customapi": "custom_api",
    "gemini": "gemini_key",
    "geminipro": "gemini_key",
    "groq": "groq_key",
    "xai": "xai_key",
}


def load_config(config_path):
    """Load settings from a JSON config file and apply them as defaults."""
    if not config_path or not os.path.isfile(config_path):
        return
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    print(f"[config] Loaded config from: {config_path}")
    return cfg


def apply_config(options, cfg):
    """Apply config values to options where CLI args were not provided."""
    if not cfg:
        return

    # model provider
    if "model" in cfg and options.model == "chatgptapi":
        options.model = cfg["model"]

    # api_key → mapped to the correct provider's key field
    if "api_key" in cfg:
        attr = _CONFIG_KEY_MAP.get(options.model, "openai_key")
        current = getattr(options, attr, "") or ""
        if not current:
            setattr(options, attr, cfg["api_key"])

    # api_base (CLI default is "" or env BBM_API_BASE)
    if "api_base" in cfg and not options.api_base:
        options.api_base = cfg["api_base"]

    # model_name → the actual model id sent to the API
    if "model_name" in cfg and not options.ollama_model:
        options.ollama_model = cfg["model_name"]

    # model_list (comma-separated string or list)
    if "model_list" in cfg and not options.model_list:
        ml = cfg["model_list"]
        options.model_list = ",".join(ml) if isinstance(ml, list) else ml

    # language (CLI default is "zh-hans")
    if "language" in cfg:
        options.language = cfg["language"]

    # source_language (CLI default is "auto" = let the model detect it)
    if "source_language" in cfg:
        options.source_language = cfg["source_language"]

    # proxy
    if "proxy" in cfg and not options.proxy:
        options.proxy = cfg["proxy"]

    # test mode
    if "test" in cfg and not options.test:
        options.test = bool(cfg["test"])

    # test_num
    if "test_num" in cfg and options.test_num == 10:
        options.test_num = int(cfg["test_num"])

    # temperature (CLI default is 1.0)
    if "temperature" in cfg and options.temperature == 1.0:
        options.temperature = float(cfg["temperature"])

    if "translation_profile" in cfg and options.translation_profile == "standard":
        options.translation_profile = cfg["translation_profile"]

    if "max_segment_chars" in cfg and options.max_segment_chars == 320:
        options.max_segment_chars = int(cfg["max_segment_chars"])

    if cfg.get("single_sentence") and not options.single_sentence:
        options.single_sentence = True

    # single_translate
    if "single_translate" in cfg and not options.single_translate:
        options.single_translate = bool(cfg["single_translate"])

    # glossary
    if "glossary" in cfg and not options.glossary:
        options.glossary = bool(cfg["glossary"])

    # glossary_refresh
    if "glossary_refresh" in cfg and not options.glossary_refresh:
        options.glossary_refresh = bool(cfg["glossary_refresh"])

    # translation_first
    if "translation_first" in cfg and not options.translation_first:
        options.translation_first = bool(cfg["translation_first"])

    # use_context
    if "use_context" in cfg and not options.context_flag:
        options.context_flag = bool(cfg["use_context"])

    # prompt
    if "prompt" in cfg and options.prompt_arg is None:
        options.prompt_arg = cfg["prompt"]

    # accumulated_num (CLI default is 1)
    if "accumulated_num" in cfg and options.accumulated_num == 1:
        options.accumulated_num = int(cfg["accumulated_num"])


def parse_prompt_arg(prompt_arg):
    prompt = None
    if prompt_arg is None:
        return prompt

    if not any(prompt_arg.endswith(ext) for ext in [".json", ".txt"]):
        try:
            # user can define prompt by passing a json string
            # eg: --prompt '{"system": "You are a professional translator who translates computer technology books", "user": "Translate \`{text}\` to {language}"}'
            prompt = json.loads(prompt_arg)
        except json.JSONDecodeError:
            # if not a json string, treat it as a template string
            prompt = {"user": prompt_arg}

    elif os.path.exists(prompt_arg):
        if prompt_arg.endswith(".txt"):
            # if it's a txt file, treat it as a template string
            with open(prompt_arg, encoding="utf-8") as f:
                prompt = {"user": f.read()}
        elif prompt_arg.endswith(".json"):
            # if it's a json file, treat it as a json object
            # eg: --prompt prompt_template_sample.json
            with open(prompt_arg, encoding="utf-8") as f:
                prompt = json.load(f)
    else:
        raise FileNotFoundError(f"{prompt_arg} not found")

    if prompt is None or any(c not in prompt["user"] for c in ["{text}", "{language}"]):
        raise ValueError("prompt must contain `{text}` and `{language}`")

    if "user" not in prompt:
        raise ValueError("prompt must contain the key of `user`")

    if (prompt.keys() - {"user", "system"}) != set():
        raise ValueError("prompt can only contain the keys of `user` and `system`")

    print("prompt config:", prompt)
    return prompt


def main():
    translate_model_list = list(MODEL_DICT.keys())
    # Default config path: config.json in the project root (same dir as make_book.py)
    _default_config = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"
    )

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        dest="config",
        type=str,
        default=_default_config,
        help="path to a JSON config file (default: config.json in project root)",
    )
    parser.add_argument(
        "--book_name",
        dest="book_name",
        type=str,
        help="path of the epub file to be translated",
    )
    parser.add_argument(
        "--book_from",
        dest="book_from",
        type=str,
        choices=["kobo"],  # support kindle later
        metavar="E-READER",
        help="e-reader type, available: {%(choices)s}",
    )
    parser.add_argument(
        "--device_path",
        dest="device_path",
        type=str,
        help="Path of e-reader device",
    )
    ########## KEYS ##########
    parser.add_argument(
        "--openai_key",
        dest="openai_key",
        type=str,
        default="",
        help="OpenAI api key,if you have more than one key, please use comma"
        " to split them to go beyond the rate limits",
    )
    parser.add_argument(
        "--caiyun_key",
        dest="caiyun_key",
        type=str,
        help="you can apply caiyun key from here (https://dashboard.caiyunapp.com/user/sign_in/)",
    )
    parser.add_argument(
        "--deepl_key",
        dest="deepl_key",
        type=str,
        help="you can apply deepl key from here (https://rapidapi.com/splintPRO/api/dpl-translator",
    )
    parser.add_argument(
        "--claude_key",
        dest="claude_key",
        type=str,
        help="you can find claude key from here (https://console.anthropic.com/account/keys)",
    )

    parser.add_argument(
        "--custom_api",
        dest="custom_api",
        type=str,
        help="you should build your own translation api",
    )

    # for Google Gemini
    parser.add_argument(
        "--gemini_key",
        dest="gemini_key",
        type=str,
        help="You can get Gemini Key from  https://makersuite.google.com/app/apikey",
    )

    # for Groq
    parser.add_argument(
        "--groq_key",
        dest="groq_key",
        type=str,
        help="You can get Groq Key from  https://console.groq.com/keys",
    )

    # for xAI
    parser.add_argument(
        "--xai_key",
        dest="xai_key",
        type=str,
        help="You can get xAI Key from  https://console.x.ai/",
    )

    parser.add_argument(
        "--test",
        dest="test",
        action="store_true",
        help="only the first 10 paragraphs will be translated, for testing",
    )
    parser.add_argument(
        "--test_num",
        dest="test_num",
        type=int,
        default=10,
        help="how many paragraphs will be translated for testing",
    )
    parser.add_argument(
        "-m",
        "--model",
        dest="model",
        type=str,
        default="chatgptapi",
        choices=translate_model_list,  # support DeepL later
        metavar="MODEL",
        help="model to use, available: {%(choices)s}",
    )
    parser.add_argument(
        "--ollama_model",
        dest="ollama_model",
        type=str,
        default="",
        metavar="MODEL",
        help="use ollama",
    )
    parser.add_argument(
        "--translation-profile",
        choices=["standard", "inst_trans", "hymt_fast", "hymt_literary"],
        default="standard",
        help="translation pipeline profile",
    )
    parser.add_argument(
        "--max-segment-chars",
        type=int,
        default=320,
        help="split long plain EPUB paragraphs near this many characters; 0 disables",
    )
    parser.add_argument(
        "--single-sentence",
        action="store_true",
        help="translate each EPUB sentence as a separate segment",
    )
    parser.add_argument(
        "--language",
        type=str,
        choices=sorted(LANGUAGES.keys())
        + sorted([k.title() for k in TO_LANGUAGE_CODE]),
        default="zh-hans",
        metavar="LANGUAGE",
        help="language to translate to, available: {%(choices)s}",
    )
    parser.add_argument(
        "--source_language",
        type=str,
        default="auto",
        metavar="SOURCE_LANGUAGE",
        help="source language of the book: a language code (e.g. en, ja) or "
        "'auto' to let the model detect it (default: auto)",
    )
    parser.add_argument(
        "--resume",
        dest="resume",
        action="store_true",
        help="if program stop unexpected you can use this to resume",
    )
    parser.add_argument(
        "-p",
        "--proxy",
        dest="proxy",
        type=str,
        default="",
        help="use proxy like http://127.0.0.1:7890",
    )
    parser.add_argument(
        "--deployment_id",
        dest="deployment_id",
        type=str,
        help="the deployment name you chose when you deployed the model",
    )
    # args to change api_base
    parser.add_argument(
        "--api_base",
        metavar="API_BASE_URL",
        dest="api_base",
        type=str,
        default=env.get("BBM_API_BASE", ""),
        help="specify base url other than the OpenAI's official API address. Can also be set via BBM_API_BASE env var.",
    )
    parser.add_argument(
        "--exclude_filelist",
        dest="exclude_filelist",
        type=str,
        default="",
        help="if you have more than one file to exclude, please use comma to split them, example: --exclude_filelist 'nav.xhtml,cover.xhtml'",
    )
    parser.add_argument(
        "--only_filelist",
        dest="only_filelist",
        type=str,
        default="",
        help="if you only have a few files with translations, please use comma to split them, example: --only_filelist 'nav.xhtml,cover.xhtml'",
    )
    parser.add_argument(
        "--translate-tags",
        dest="translate_tags",
        type=str,
        default="p",
        help="example --translate-tags p,blockquote",
    )
    parser.add_argument(
        "--exclude_translate-tags",
        dest="exclude_translate_tags",
        type=str,
        default="sup",
        help="example --exclude_translate-tags table,sup",
    )
    parser.add_argument(
        "--allow_navigable_strings",
        dest="allow_navigable_strings",
        action="store_true",
        default=False,
        help="allow NavigableStrings to be translated",
    )
    parser.add_argument(
        "--prompt",
        dest="prompt_arg",
        type=str,
        metavar="PROMPT_ARG",
        help="used for customizing the prompt. It can be the prompt template string, or a path to the template file. The valid placeholders are `{text}` and `{language}`.",
    )
    parser.add_argument(
        "--accumulated_num",
        dest="accumulated_num",
        type=int,
        default=1,
        help="""Wait for how many tokens have been accumulated before starting the translation.
gpt3.5 limits the total_token to 4090.
For example, if you use --accumulated_num 1600, maybe openai will output 2200 tokens
and maybe 200 tokens for other messages in the system messages user messages, 1600+2200+200=4000,
So you are close to reaching the limit. You have to choose your own value, there is no way to know if the limit is reached before sending
""",
    )
    parser.add_argument(
        "--translation_style",
        dest="translation_style",
        type=str,
        help="""ex: --translation_style "color: #808080; font-style: italic;" """,
    )
    parser.add_argument(
        "--batch_size",
        dest="batch_size",
        type=int,
        help="how many lines will be translated by aggregated translation(This options currently only applies to txt files)",
    )
    parser.add_argument(
        "--retranslate",
        dest="retranslate",
        nargs=4,
        type=str,
        help="""--retranslate "$translated_filepath" "file_name_in_epub" "start_str" "end_str"(optional)
        Retranslate from start_str to end_str's tag:
        python3 "make_book.py" --book_name "test_books/animal_farm.epub" --retranslate 'test_books/animal_farm_bilingual.epub' 'index_split_002.html' 'in spite of the present book shortage which' 'This kind of thing is not a good symptom. Obviously'
        Retranslate start_str's tag:
        python3 "make_book.py" --book_name "test_books/animal_farm.epub" --retranslate 'test_books/animal_farm_bilingual.epub' 'index_split_002.html' 'in spite of the present book shortage which'
""",
    )
    parser.add_argument(
        "--single_translate",
        action="store_true",
        help="output translated book, no bilingual",
    )
    parser.add_argument(
        "--translation_first",
        action="store_true",
        help="put the translation before the original text in the bilingual output (has no effect together with --single_translate)",
    )
    parser.add_argument(
        "--glossary",
        action="store_true",
        help="prescan the book with AI to build a per-book terminology database, then inject matched terms into every translation request so names are translated consistently",
    )
    parser.add_argument(
        "--glossary_refresh",
        action="store_true",
        help="force regenerating the per-book terminology database even if one already exists (implies --glossary)",
    )
    parser.add_argument(
        "--use_context",
        dest="context_flag",
        action="store_true",
        help="adds an additional paragraph for global, updating historical context of the story to the model's input, improving the narrative consistency for the AI model (this uses ~200 more tokens each time)",
    )
    parser.add_argument(
        "--context_paragraph_limit",
        dest="context_paragraph_limit",
        type=int,
        default=0,
        help="if use --use_context, set context paragraph limit",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=1.0,
        help="temperature parameter for `chatgptapi`/`gpt4`/`claude`/`gemini`",
    )
    parser.add_argument(
        "--block_size",
        type=int,
        default=-1,
        help="merge multiple paragraphs into one block, may increase accuracy and speed up the process, but disturb the original format, must be used with `--single_translate`",
    )
    parser.add_argument(
        "--model_list",
        type=str,
        dest="model_list",
        help="Rather than using our preset lists of models, specify exactly the models you want as a comma separated list `gpt-4-32k,gpt-3.5-turbo-0125` (Currently only supports: `openai`)",
    )
    parser.add_argument(
        "--batch",
        dest="batch_flag",
        action="store_true",
        help="Enable batch translation using ChatGPT's batch API for improved efficiency",
    )
    parser.add_argument(
        "--batch-use",
        dest="batch_use_flag",
        action="store_true",
        help="Use pre-generated batch translations to create files. Run with --batch first before using this option",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.01,
        help="Request interval in seconds (e.g., 0.1 for 100ms). Currently only supported for Gemini models. Default: 0.01",
    )

    options = parser.parse_args()

    # Load and apply JSON config (CLI args take priority over config file)
    cfg = load_config(options.config)
    apply_config(options, cfg)

    if not options.book_name:
        print(f"Error: please provide the path of your book using --book_name <path>")
        exit(1)
    if not os.path.isfile(options.book_name):
        print(f"Error: the book {options.book_name!r} does not exist.")
        exit(1)

    PROXY = options.proxy
    if PROXY != "":
        from book_maker.network_policy import sync_proxy_env

        sync_proxy_env(PROXY)

    translate_model = MODEL_DICT.get(options.model)
    assert translate_model is not None, "unsupported model"
    API_KEY = ""
    if options.model in ["openai", "chatgptapi", "gpt4", "gpt4omini", "gpt4o"]:
        if OPENAI_API_KEY := (
            options.openai_key
            or env.get(
                "OPENAI_API_KEY",
            )  # XXX: for backward compatibility, deprecate soon
            or env.get(
                "BBM_OPENAI_API_KEY",
            )  # suggest adding `BBM_` prefix for all the bilingual_book_maker ENVs.
        ):
            API_KEY = OPENAI_API_KEY
            # patch
        elif options.ollama_model:
            # any string is ok, can't be empty
            API_KEY = "ollama"
        else:
            raise Exception(
                "OpenAI API key not provided, please google how to obtain it",
            )
    elif options.model == "caiyun":
        API_KEY = options.caiyun_key or env.get("BBM_CAIYUN_API_KEY")
        if not API_KEY:
            raise Exception("Please provide caiyun key")
    elif options.model == "deepl":
        API_KEY = options.deepl_key or env.get("BBM_DEEPL_API_KEY")
        if not API_KEY:
            raise Exception("Please provide deepl key")
    elif options.model == "claude":
        API_KEY = options.claude_key or env.get("BBM_CLAUDE_API_KEY")
        if not API_KEY:
            raise Exception("Please provide claude key")
    elif options.model == "customapi":
        API_KEY = options.custom_api or env.get("BBM_CUSTOM_API")
        if not API_KEY:
            raise Exception("Please provide custom translate api")
    elif options.model in ["gemini", "geminipro"]:
        API_KEY = options.gemini_key or env.get("BBM_GOOGLE_GEMINI_KEY")
    elif options.model == "groq":
        API_KEY = options.groq_key or env.get("BBM_GROQ_API_KEY")
    elif options.model == "xai":
        API_KEY = options.xai_key or env.get("BBM_XAI_API_KEY")
    else:
        API_KEY = ""

    if options.book_from == "kobo":
        from book_maker import obok

        device_path = options.device_path
        if device_path is None:
            raise Exception(
                "Device path is not given, please specify the path by --device_path <DEVICE_PATH>",
            )
        options.book_name = obok.cli_main(device_path)

    book_type = options.book_name.split(".")[-1]
    support_type_list = list(BOOK_LOADER_DICT.keys())
    if book_type not in support_type_list:
        raise Exception(
            f"now only support files of these formats: {','.join(support_type_list)}",
        )

    if options.block_size > 0 and not options.single_translate:
        raise Exception(
            "block_size must be used with `--single_translate` because it disturbs the original format",
        )

    book_loader = BOOK_LOADER_DICT.get(book_type)
    assert book_loader is not None, "unsupported loader"
    language = options.language
    if options.language in LANGUAGES:
        # use the value for prompt
        language = LANGUAGES.get(language, language)

    # auto（默认）不传给 translator —— 源语言由模型自动判断，绝不当作目标语言
    source_language = (options.source_language or "auto").strip()
    if source_language.lower() != "auto":
        source_language = LANGUAGES.get(source_language, source_language)
    else:
        source_language = None

    # change api_base for issue #42
    model_api_base = options.api_base

    if options.ollama_model and not model_api_base:
        # ollama default api_base
        model_api_base = "http://localhost:11434/v1"

    loader_kwargs = {
        "language": language,
        "model_api_base": model_api_base,
        "is_test": options.test,
        "test_num": options.test_num,
        "prompt_config": parse_prompt_arg(options.prompt_arg),
        "single_translate": options.single_translate,
        "context_flag": options.context_flag,
        "temperature": options.temperature,
        "translation_first": options.translation_first,
        "translation_profile": options.translation_profile,
        "max_segment_chars": options.max_segment_chars,
        "source_language": source_language,
    }
    if book_type == "epub":
        loader_kwargs["single_sentence"] = options.single_sentence
    e = book_loader(options.book_name, translate_model, API_KEY, options.resume, **loader_kwargs)
    # other options
    if options.allow_navigable_strings:
        e.allow_navigable_strings = True
    if options.translate_tags:
        e.translate_tags = options.translate_tags
    if options.exclude_translate_tags:
        e.exclude_translate_tags = options.exclude_translate_tags
    if options.exclude_filelist:
        e.exclude_filelist = options.exclude_filelist
    if options.only_filelist:
        e.only_filelist = options.only_filelist
    if options.accumulated_num > 1:
        e.accumulated_num = options.accumulated_num
    if options.translation_style:
        e.translation_style = options.translation_style
    if options.batch_size:
        e.batch_size = options.batch_size
    if options.retranslate:
        e.retranslate = options.retranslate
    if options.deployment_id:
        # only work for ChatGPT api for now
        # later maybe support others
        assert options.model in [
            "chatgptapi",
            "gpt4",
            "gpt4omini",
            "gpt4o",
        ], "only support chatgptapi for deployment_id"
        if not options.api_base:
            raise ValueError("`api_base` must be provided when using `deployment_id`")
        e.translate_model.set_deployment_id(options.deployment_id)
    if options.model in ("openai", "groq"):
        # Currently only supports `openai` when you also have --model_list set
        if options.model_list:
            e.translate_model.set_model_list(options.model_list.split(","))
        else:
            raise ValueError(
                "When using `openai` model, you must also provide `--model_list`. For default model sets use `--model chatgptapi` or `--model gpt4` or `--model gpt4omini`",
            )
    # TODO refactor, quick fix for gpt4 model
    if options.model == "chatgptapi":
        if options.ollama_model:
            e.translate_model.set_gpt35_models(ollama_model=options.ollama_model)
        else:
            e.translate_model.set_gpt35_models()
    if options.model == "claude" and options.ollama_model:
        # Anthropic 兼容端点（WebUI api_style=anthropic）：ollama_model 承载 model_name
        e.translate_model.set_model(options.ollama_model)
    if options.model == "gpt4":
        e.translate_model.set_gpt4_models()
    if options.model == "gpt4omini":
        e.translate_model.set_gpt4omini_models()
    if options.model == "gpt4o":
        e.translate_model.set_gpt4o_models()
    if options.block_size > 0:
        e.block_size = options.block_size
    if options.batch_flag:
        e.batch_flag = options.batch_flag
    if options.batch_use_flag:
        e.batch_use_flag = options.batch_use_flag
    if options.glossary:
        e.glossary_flag = True
    if options.glossary_refresh:
        # refreshing the glossary implies building/using one
        e.glossary_flag = True
        e.glossary_refresh = True

    if options.model in ("gemini", "geminipro"):
        e.translate_model.set_interval(options.interval)
    if options.model == "gemini":
        if options.model_list:
            e.translate_model.set_model_list(options.model_list.split(","))
        else:
            e.translate_model.set_geminiflash_models()
    if options.model == "geminipro":
        e.translate_model.set_geminipro_models()

    if hasattr(e, "model_identifier"):
        model_spec = (
            options.ollama_model
            or options.model_list
            or options.deployment_id
            or ""
        )
        e.model_identifier = (
            f"{options.model}:{model_spec}" if model_spec else str(options.model)
        )

    # 翻译期间阻止熄屏 / 睡眠（进程结束、崩溃、被 WebUI 停止都会自动恢复）
    with KeepAwake():
        try:
            e.make_bilingual_book()
        except CheckpointCorruptedError as exc:
            print(f"\n续译检查点已损坏，已中止以避免覆盖进度：{exc}")
            sys.exit(1)


if __name__ == "__main__":
    main()
