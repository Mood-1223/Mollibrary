"""本地模型清单：固定版本的 llama.cpp 构建与 Hy-MT2 GGUF 下载源与校验和。

所有 URL / sha256 / 字节数均取自官方渠道并在此固化（GitHub release 资产 digest、
HuggingFace LFS sha256）。下载完成后强制校验 sha256，不匹配即删除重下，绝不使用
未通过校验的文件。

升级固定版本时（人工操作）：
  1. GitHub API: repos/ggml-org/llama.cpp/releases/tags/<tag> 核对资产 digest；
  2. HF API:     api/models/tencent/Hy-MT2-1.8B-GGUF?blobs=true 核对 lfs.sha256；
  3. 更新本文件的 LLAMA_TAG / 资产名与哈希 / MODEL 相关常量。
"""

LLAMA_TAG = "b12812"
LLAMA_RELEASE_URL = "https://github.com/ggml-org/llama.cpp/releases/download/%s/%s"

# (os, arch, build_kind) -> 资产文件名。build_kind：
#   vulkan —— Windows/Linux 通用 GPU 路线（AMD/Intel/NVIDIA 均走 Vulkan 驱动）；
#   cpu   —— 显式选择仅 CPU 时的官方 CPU 构建；
#   metal —— macOS Apple Silicon（官方唯一 GPU 路线）。
LLAMA_ASSETS = {
    ("windows", "x64", "vulkan"): "llama-b12812-bin-win-vulkan-x64.zip",
    ("windows", "x64", "cpu"): "llama-b12812-bin-win-cpu-x64.zip",
    ("linux", "x64", "vulkan"): "llama-b12812-bin-ubuntu-vulkan-x64.tar.gz",
    ("linux", "x64", "cpu"): "llama-b12812-bin-ubuntu-x64.tar.gz",
    ("darwin", "arm64", "metal"): "llama-b12812-bin-macos-arm64.tar.gz",
    ("darwin", "x64", "cpu"): "llama-b12812-bin-macos-x64.tar.gz",
}

# 与 LLAMA_ASSETS 一一对应的官方 sha256（来源：GitHub release 资产 digest 字段）。
LLAMA_SHA256 = {
    "llama-b12812-bin-win-vulkan-x64.zip":
        "31248759d44bd239c898d77124ed3641b75b793ee8efb2a487f659432e386fc7",
    "llama-b12812-bin-win-cpu-x64.zip":
        "6dba9b1761a7d088a5a31705c18ff81141308781d70908bd0d5205294b219925",
    "llama-b12812-bin-ubuntu-vulkan-x64.tar.gz":
        "2080632f601ef50812d81b38a48bd4a1e6296b28569df59bdf9f706166bcc2a1",
    "llama-b12812-bin-ubuntu-x64.tar.gz":
        "996b0ba65b1e93dca58f510c3c0d8aa59516b001e11dbb557440b5855e5e2d6c",
    "llama-b12812-bin-macos-arm64.tar.gz":
        "081324ae0342befd9d14694644ee3cda4b1b2b8e2e8e70a44ddb1d88a7bd060b",
    "llama-b12812-bin-macos-x64.tar.gz":
        "3dd8e2f02706c0b8ec9222ef73fdd339db6848e22ddaec5b9e13c7c17db4721d",
}

MODEL_REPO = "tencent/Hy-MT2-1.8B-GGUF"
MODEL_FILE = "Hy-MT2-1.8B-Q4_K_M.gguf"
MODEL_SHA256 = "dc5f44fcf1fa496ee7ad725982c0c8c553a4de00259b53af84c4b89fb0c06699"
MODEL_BYTES = 1133080448

# 可选本地模型目录（下载后强制 sha256 校验）。第一项为默认。
# 4B/7B 模型默认只卸载部分层（ngl），显存不足时可用 BBM_LLM_NGL 调小。
MODEL_CATALOG = {
    "hymt2-1.8b": {
        "label": "Hy-MT2 1.8B（默认，轻量，约 1.1 GB）",
        "repo": "tencent/Hy-MT2-1.8B-GGUF",
        "file": "Hy-MT2-1.8B-Q4_K_M.gguf",
        "sha256": "dc5f44fcf1fa496ee7ad725982c0c8c553a4de00259b53af84c4b89fb0c06699",
        "bytes": 1133080448,
        "ngl": 16,
    },
    "translategemma-4b": {
        "label": "TranslateGemma 4B（Google，约 2.5 GB）",
        "repo": "mradermacher/translategemma-4b-it-GGUF",
        "file": "translategemma-4b-it.Q4_K_M.gguf",
        "sha256": "81200d03e843d2ec1ece6eeafe7d13cb6e5211e1fcd336ade55790b683a08330",
        "bytes": 2489909760,
        "ngl": 24,
    },
    "hunyuan-mt-7b": {
        "label": "Hunyuan-MT 7B（腾讯，约 4.6 GB，质量更高、更吃显存）",
        "repo": "mradermacher/Hunyuan-MT-7B-GGUF",
        "file": "Hunyuan-MT-7B.Q4_K_M.gguf",
        "sha256": "08b4dd8f25002592526194defd2481febcc9008fe37e67accde9bbe29d28cecf",
        "bytes": 4624950272,
        "ngl": 24,
    },
    "index-translate-2b": {
        "label": "Index-Translate 2B（Bilibili，轻量多语，约 1.3 GB）",
        "repo": "IndexTeam/Index-Translate-2B-GGUF",
        "modelscope": True,
        "file": "Index-Translate-2B.Q4_K_M.gguf",
        "vision_ctx": 8192,
        "vision_full_gpu_mib": 4096,
        "mmproj": {
            "file": "Index-Translate-2B.mmproj-Q8_0.gguf",
            "sha256": "b100ca29aaf437461d0b22ada7492d5d2dfeaa15959e329c4267598ddebe446d",
            "bytes": 361518144,
        },
        "sha256": "044b313d29342bd3b2c77cbb64023ca0d209bd9b3247763f9d162767ef2d746a",
        "bytes": 1312164352,
        "ngl": 24,
        "extra_args": ["--jinja", "--chat-template-kwargs", '{"enable_thinking":false}'],
    },
    "index-translate-9b": {
        "label": "Index-Translate 9B（Bilibili，高质量，约 5.8 GB，建议 8G+ 显存）",
        "repo": "IndexTeam/Index-Translate-9B-GGUF",
        "modelscope": True,
        "file": "Index-Translate-9B.Q4_K_M.gguf",
        "vision_ctx": 8192,
        "vision_full_gpu_mib": 10240,
        "mmproj": {
            "file": "Index-Translate-9B.mmproj-Q8_0.gguf",
            "sha256": "0c654bbb219cea5dbb80656ec506e308c82b06aac7287f7636b9b6d06a44b957",
            "bytes": 620690272,
        },
        "sha256": "9cc6758b0007f4cbf42ea3400768cbff91ae74ef8d640e467158348426d33713",
        "bytes": 5780090304,
        "ngl": 28,
        "extra_args": ["--jinja", "--chat-template-kwargs", '{"enable_thinking":false}'],
    },
}
DEFAULT_MODEL_KEY = "hymt2-1.8b"
MODEL_KEY = DEFAULT_MODEL_KEY
MODEL_NGL = 16
MODEL_EXTRA_ARGS = ()

# 依次尝试；任一镜像下载成功且校验通过即用。BBM_HF_MIRROR 环境变量可前置自定义镜像。
MODEL_URLS = [
    "https://huggingface.co/%s/resolve/main/%s" % (MODEL_REPO, MODEL_FILE),
    "https://hf-mirror.com/%s/resolve/main/%s" % (MODEL_REPO, MODEL_FILE),
]


def model_urls(entry, filename):
    repo = entry["repo"]
    urls = ["https://%s/%s/resolve/main/%s" % (host, repo, filename)
            for host in ("huggingface.co", "hf-mirror.com")]
    if entry.get("modelscope"):
        urls.insert(0, "https://modelscope.cn/models/%s/resolve/master/%s" % (repo, filename))
    return urls


def select_model(key):
    """选择目录中的模型，重绑模块级 MODEL_* 常量（其他模块按属性读取）。"""
    global MODEL_KEY, MODEL_REPO, MODEL_FILE, MODEL_SHA256, MODEL_BYTES, MODEL_URLS, MODEL_NGL, MODEL_EXTRA_ARGS
    key = (key or DEFAULT_MODEL_KEY).strip().lower()
    if key not in MODEL_CATALOG:
        raise ValueError("未知本地模型 %r，可选：%s" % (key, ", ".join(MODEL_CATALOG)))
    m = MODEL_CATALOG[key]
    MODEL_KEY, MODEL_REPO, MODEL_FILE = key, m["repo"], m["file"]
    MODEL_SHA256, MODEL_BYTES, MODEL_NGL = m["sha256"], m["bytes"], m["ngl"]
    MODEL_EXTRA_ARGS = tuple(m.get("extra_args") or ())
    MODEL_URLS = model_urls(m, MODEL_FILE)
    return key


MODEL_ALIAS = "hymt2-local"
SERVER_NAME = "llama-server"          # Windows 下自动加 .exe

# 保守运行参数：单并发、小上下文、有限 GPU 层（避免独占显存/算力）。
DEFAULT_HOST = "127.0.0.1"            # 仅本机监听，固定不可改
DEFAULT_PORT = 8724                   # WebUI 默认 8723，本地模型错开一位
DEFAULT_CTX = 4096
DEFAULT_PARALLEL = 1
DEFAULT_NGL = 16                      # 1.8B Q4 全量层约 28，只卸载一部分；BBM_LLM_NGL 可覆盖
HEALTH_TIMEOUT_S = 180                # 首次加载模型的最长等待
TEST_TIMEOUT_S = 120
