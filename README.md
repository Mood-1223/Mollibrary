**English** | [中文](./README-CN.md)

# 📚 Mollibrary

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10--3.12-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui/README.md)

Mollibrary is an AI bilingual book translation tool, built as a modified fork of [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) (MIT). It keeps the full command-line power of the original and adds a ready-to-use **WebUI console** (FastAPI + Vue 3): book library, translation tasks, scheduled run windows, model settings, and document processing — all from your browser.

The new Vue 3 workspace (UI 2.0) is the default interface: after starting the service, open **http://127.0.0.1:8723/** and you will be redirected to `/next/` with the dashboard, library, translation, layout reader, PDF documents, model hub, system monitor, and settings. The previous interface remains available at **http://127.0.0.1:8723/legacy/** (with its deep links and assets), and `/next/` also works directly.

Translation accepts `epub` / `txt` / `srt` input and works with any **OpenAI-compatible endpoint** (OpenAI, DeepSeek, Ollama, one-api relays, …), plus Claude, Gemini, DeepL, Groq, Tencent TranSmart, Caiyun, xAI and more. It can also set up a **local translation model** (llama.cpp + Tencent Hy-MT2-1.8B) on CPU, Vulkan GPU, or Apple Metal with one command.

The repository also ships a document-processing subsystem that is **fully isolated** from the translation system: **PDF (including scans) → reflowable EPUB**, which can then be translated and converted to **AZW3** via Calibre. See [PDF → reflowable EPUB → translate → AZW3](#8-pdf--reflowable-epub--translate--azw3).

> ⚠️ This tool is intended for **public-domain works** or content you have the rights to. Read the [disclaimer](./disclaimer.md) before use.

## Table of contents

1. [Features](#1-features)
2. [Workflow](#2-workflow)
3. [Requirements](#3-requirements)
4. [Installation & one-click launch](#4-installation--one-click-launch)
5. [Quick start](#5-quick-start)
6. [Model settings](#6-model-settings)
7. [Run modes & device selection](#7-run-modes--device-selection)
8. [PDF → reflowable EPUB → translate → AZW3](#8-pdf--reflowable-epub--translate--azw3)
9. [Task history, versions, downloads & logs](#9-task-history-versions-downloads--logs)
10. [Command line (CLI)](#10-command-line-cli)
11. [Testing](#11-testing)
12. [FAQ & limitations](#12-faq--limitations)
13. [Security & privacy](#13-security--privacy)
14. [Contributing](#14-contributing)
15. [License & acknowledgment](#15-license--acknowledgment)
16. [References](#references)

## 1. Features

- **Web console**: five pages — Library (upload / TOC tree / per-chapter selection), Task, Schedule, Settings, Documents — no CLI flags to memorize
- **Scheduled translation windows**: a daily window (e.g. `23:00 → 07:00`, overnight supported) starts and stops automatically; across days it resumes from checkpoint until the whole book is done
- **Live progress**: percentage bar, translation speed, ETA, and an SSE real-time log stream
- **Resumable**: progress is saved every 20 paragraphs; stop, crash, or scheduled pause — pick up exactly where you left off
- **Trial translation**: translate a few paragraphs first, saved separately from the formal run; formal output and checkpoints are untouched
- **Smart segmentation**: long paragraphs are split by sentence into adjacent source/target pairs (about 320 characters by default) for side-by-side reading; paragraphs with links or emphasis keep their structure
- **Output order**: source-first / translation-first / translation-only — pick one per task
- **Glossary**: optional AI pre-scan builds a book-wide glossary for consistent naming, editable on the Task page
- **Local translation model**: a built-in launcher for llama.cpp + Tencent Hy-MT2-1.8B — download, checksum, and service start are automated per device
- **Document processing (independent subsystem)**: PDF → EPUB/AZW3/MOBI/TXT via a ten-stage pipeline with on-demand OCR, page-level caching, interrupt/resume anywhere, and a quality report
- **Default UI 2.0**: the root path `/` opens the new Vue 3 workspace (redirecting to `/next/`); the previous interface stays at `/legacy/` as a fallback
- **CLI fully preserved**: every original command-line usage still works

## 2. Workflow

```
                ┌──────────────────────────────────────────────────┐
  EPUB/TXT/SRT ──▶ Library ──▶ Task (or Schedule) ──▶ *_bilingual.epub ──▶ Kindle / e-reader
                │                                                  │
  PDF ──▶ Documents (10-stage pipeline) ──▶ reflowable EPUB ──┘
                │                       └─▶ AZW3 / MOBI / TXT (Calibre needed for AZW3/MOBI)
                └────── the two subsystems never block each other; their only
                        junction: "send EPUB to the translation library"
```

- Regular translation input is **EPUB / TXT / SRT**; PDF/AZW3/MOBI are never sent to translation directly — a PDF is first converted to EPUB by the document pipeline, then handed over via the bridge (the bridge sends EPUB only).
- For the full PDF → EPUB → translate → AZW3 chain, see section 8.

## 3. Requirements

| Item | Requirement |
| --- | --- |
| OS | Windows 10/11, Linux, macOS |
| Python | **3.10 / 3.11 / 3.12** (auto-detected by the launcher; 3.13 not supported — see FAQ) |
| Network | Cloud models need access to their API; local-model setup downloads about 1.1 GB once |
| GPU (optional) | Only for the local model: Windows/Linux use the Vulkan build (AMD/Intel/NVIDIA cards all go through Vulkan drivers), macOS Apple Silicon uses Metal. No GPU needed otherwise |
| Calibre (optional) | Needed only for AZW3 / MOBI output; EPUB/TXT do not depend on it |
| EPUBCheck (optional) | External EPUB validation before layout export — runs when an `epubcheck` command is on `PATH` or `BBM_EPUBCHECK_JAR` points to a local jar (Java required); without it the built-in validator still runs |
| PDF deps (optional) | `requirements-pdf.txt`, needed for the document subsystem; translation works without it |

## 4. Installation & one-click launch

### Windows

1. Install Python 3.10–3.12: `winget install Python.Python.3.12`, or download from [python.org](https://www.python.org/downloads/) and **check "Add python.exe to PATH"**.
2. Double-click `webui\start_webui.bat`.

The launcher prefers the `py` launcher and automatically skips the fake Microsoft Store python alias.

### Linux / macOS

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
bash webui/start_webui.sh
```

Missing Python on Debian/Ubuntu: `sudo apt install python3.12 python3.12-venv`; Fedora/RHEL: `sudo dnf install python3.12`; macOS: `brew install python@3.12`.

### What the launcher does (bootstrap.py)

On first run it automatically: finds a Python 3.10–3.12 → creates a project-local `.venv` → installs `requirements.txt` and `webui/requirements-webui.txt` (~2–5 min) → pre-checks the port → starts the service. Later runs start instantly (installation is skipped while dependencies are unchanged). The frontends are pre-built — UI 2.0 in `webui/frontend-next/dist` (served at `/next/`) and the previous interface in `webui/frontend/dist` (`/legacy/`); no Node.js needed.

Launcher flags and environment variables:

| Flag / variable | Purpose |
| --- | --- |
| `--check` | Diagnose the environment without changing anything |
| `--reinstall` | Ignore the cache stamp and force-reinstall dependencies |
| `--recreate-venv` | Delete and recreate `.venv` |
| `--python <path>` / `BBM_PYTHON` | Specify the interpreter |
| `--configure-local` / `--setup-local` | Reconfigure the local translation model interactively |
| `--local auto\|cpu\|gpu:N\|skip` | Non-interactive local-model mode |
| `--stop-local` | Stop the llama-server started by this launcher |
| `BBM_PIP_INDEX` | pip mirror, e.g. `https://pypi.tuna.tsinghua.edu.cn/simple` |
| `BBM_WEBUI_HOST` / `BBM_WEBUI_PORT` | Service host / port (default `127.0.0.1:8723`) |
| `BBM_LLM_CACHE` / `BBM_LLM_PORT` / `BBM_LLM_NGL` | Local-model cache dir / port preference (default 8724) / GPU offload layers (default 16) |
| `BBM_HF_MIRROR` / `BBM_GH_PROXY` | HuggingFace mirror / GitHub download proxy prefix |

Manual install (if you already have a Python env):

```bash
pip install -r requirements.txt -r webui/requirements-webui.txt
python webui/server.py
```

Docker (optional): the repo provides `Dockerfile` (CLI, entrypoint `make_book.py`) and `Dockerfile.webui` (WebUI, listening on 8723):

```bash
docker build -f Dockerfile.webui -t mollibrary-webui .
docker run -p 8723:8723 mollibrary-webui
```

## 5. Quick start

1. Start the WebUI and open **http://127.0.0.1:8723**.
2. Configure a model on the **Settings** page: follow the wizard for a local model, or add/select an OpenAI-compatible provider profile with its API Base, model name, and API Key (model list can be fetched automatically; one-click connection test). The active cloud profile is mirrored to `config.json` for the CLI.
3. Upload your own authorized EPUB on the **Library** page (no sample books are shipped with the repository). Convert PDFs to EPUB on the **Documents** page first.
4. On the **Task** page pick source and target languages (source defaults to auto-detect by the model). Run a trial translation to check quality, translate selected chapters only, then start the full task.
5. When done, read online in the Library or download `*_bilingual.epub` and import it to your Kindle via [Send to Kindle](https://www.amazon.co.jp/sendtokindle).

You can also start from the command line:

```bash
python make_book.py --book_name your_book.epub --language zh-hans
```

### Layout Studio and EPUB validation (UI 2.0 preview)

In the UI 2.0 workspace (`/next/`), open **Layout Studio** at `/next/layout` to re-layout a finished bilingual EPUB before it goes to your e-reader:

- **Presets and side-by-side preview**: tune typography (font, size, line height, indent, …), page margins, and reading order (source-first / translation-first / translation-only / source-only); save the draft as a named preset (kept in your browser's local storage, with a built-in "original default" always available), and check the result in the preview reader, which applies the draft live as you edit.
- **Bundled CJK fonts**: choose Noto Sans/Serif CJK SC independently for source and translation. You can optionally embed the full font files in exported EPUBs (about 18.6/25.1 MiB; off by default); TTC support varies by reading system.
- **Zero re-translation**: generating a layout EPUB only re-orders the existing bilingual paragraphs and CSS — no translation model or API is called.
- **Validation**: the built-in EPUB structural validation always runs (on both the source and the generated file). When **Java and a local EPUBCheck** are available, EPUBCheck also runs before the layout EPUB is published; without it, the built-in validation continues and the UI notes that external validation was skipped.
- **How EPUBCheck is found**: an `epubcheck` executable on `PATH`, or a local jar via the `BBM_EPUBCHECK_JAR` environment variable, plus `java` on `PATH`. Mollibrary never downloads or installs anything — get EPUBCheck yourself from the official project: [github.com/w3c/epubcheck](https://github.com/w3c/epubcheck)
- **After export**: the layout EPUB (`*_layout_<id>.epub`) is saved in the library next to the original. Export AZW3/MOBI from the library with Calibre's `ebook-convert`; if Calibre is missing, the EPUB remains fully usable.

## 6. Model settings

The Settings page stores shared defaults in `config.json` in the repo root (template in [config.example.json](./config.example.json)). Named cloud provider profiles are stored in the gitignored `cloud_profiles.json`; the active profile is mirrored to the legacy flat fields in `config.json` for the CLI. **Source and target languages are chosen per task on the Task page**, not in Settings.

### Local model (offline, no cloud needed)

A built-in launcher downloads llama.cpp and the model file (sha256 verified), starts the service, and health-checks it:

- Model: Tencent **Hy-MT2-1.8B** (`Hy-MT2-1.8B-Q4_K_M.gguf`, about 1.1 GB), with two local quality profiles: "Hy-MT2 fast" and "Hy-MT2 literary"
- On first interactive launch it asks: **auto-detect GPU (recommended) / pick a GPU manually / CPU only / skip (use external API)**
- The local service binds **127.0.0.1 only** (port preference 8724, auto-switches if taken) and never touches your external API settings; any failure warns clearly and keeps the external API — it never silently falls back
- Reconfigure with `--configure-local` (interactive) or `--local auto|cpu|gpu:N|skip` (non-interactive); `--stop-local` stops the service
- Related environment variables: `BBM_LLM_CACHE` (cache dir, default `webui/.llm-cache`), `BBM_LLM_PORT`, `BBM_LLM_NGL`, `BBM_HF_MIRROR`, `BBM_GH_PROXY`

### Cloud models (you provide the API keys)

- Manage multiple named **OpenAI-compatible** provider profiles, each with its API Base, model name, API Key, and API style. Settings can fetch the model list from `{api_base}/models` and run a one-click connection test (translates one sentence)
- Schedules persist only the model source and source language — **never keys**
- Dedicated backends are also supported: Claude, Gemini, DeepL, Groq, xAI, Caiyun, Tencent TranSmart (CLI options like `--xxx_key`, or environment variables — see [docs/env_settings.md](./docs/env_settings.md))
- Keys live only in local `config.json` and `cloud_profiles.json` files (both gitignored); API responses return masked keys

## 7. Run modes & device selection

"Run mode" concerns the **local translation model** inference device only. Cloud models are unaffected, and OCR in document processing is chosen separately per document task (it always runs locally on CPU).

| Mode | Platform | Notes |
| --- | --- | --- |
| Vulkan GPU | Windows / Linux x64 | The general GPU route — AMD / Intel / NVIDIA cards all go through Vulkan drivers (no CUDA-specific build). `auto` detects a GPU; `gpu:N` selects one by index (device list comes from llama-server / `vulkaninfo` enumeration) |
| CPU | All platforms | The official CPU build is used when you explicitly choose CPU-only; no GPU offload involved |
| Metal | macOS Apple Silicon | The only GPU route on macOS |

Runtime parameters are deliberately conservative: localhost-only binding, single concurrency, small context, and 16 GPU offload layers by default (tune with `BBM_LLM_NGL`) so it never monopolizes VRAM. After the first start, the launcher verifies GPU offload and runs a short test translation; only then is the contract saved to `webui/local_model.json`. Downloaded llama.cpp builds and model files are sha256-checked and deleted on mismatch.

The CLI translation process itself is an ordinary Python subprocess and needs no GPU; inference happens in the service you connect to (local llama-server or a cloud API).

## 8. PDF → reflowable EPUB → translate → AZW3

Document processing is **fully isolated** from the translation system (separate process, separate SQLite database, separate `/api/doc/*` routes; PDFs never leak into the translation library). The pipeline's **stage order is fixed**, while the OCR engine, parser routing, and output formats are configurable per job. **LLM proofreading is optional and off by default** — tick it per job if you want an LLM pass over the recognized text:

```
PDF → analyze → extract → layout → ocr → order → chapters → (proofread) → epub → convert → qc
      pages/kind  text layer   columns   scans only  order   chapters   optional LLM proofread (off by default)  EPUB/TXT  AZW3/MOBI  report
```

You can also skip the LLM entirely and correct by hand: the WebUI review page lets you **edit text blocks page by page**, save manual corrections and per-page review status, then **rebuild the book from those revisions** without re-running the whole pipeline. The CLI/API additionally provide a review pause mode (`make_ebook.py --mode review`, `mode=review` via the API): the pipeline halts after chapters (and the optional proofread pass), waits for your corrections, and rebuilds on resume (`--from-review`).

- **Parser routing**: pages with a text layer are extracted by **PyMuPDF4LLM** first (falls back to native extraction when it is not installed); complex/low-confidence layouts may optionally fall back to **Docling** structured parsing — when Docling is missing it degrades automatically with a warning and the pipeline never breaks.
- **OCR only where needed**: text-layer pages use native extraction; only fully scanned pages get rendered and recognized (RapidOCR first, tesseract as fallback); on mixed pages only blank regions are recognized. OCR runs entirely on your machine — there is no cloud OCR.
- **Resumable**: per-stage checkpoints plus page-level OCR cache; after an interruption, a stop, or a service restart, hit Resume and finished pages are never recomputed.
- **Reflowable EPUB output**: relative CSS units only, stable paragraph IDs, two-level TOC navigation; an optional `visual_mode` embeds page renders at page boundaries (no promise of semantic understanding of images).
- **AZW3 / MOBI are produced by Calibre's `ebook-convert`**: without Calibre the EPUB is still produced (document marked `completed_with_warnings`); install Calibre later and hit Resume on the same document to get the AZW3. The EPUB is always preserved.
- **Translation bridge**: one click on "send to translation library" in the document details pushes the EPUB into the translation system, aligned by paragraph IDs. Hard rule: **the bridge sends EPUB only** — PDF/AZW3/MOBI are never handed to translation directly.

Command-line equivalent:

```bash
pip install -r requirements-pdf.txt        # optional; translation works without it

python make_ebook.py --pdf mybook.pdf --formats epub,azw3      # text-layer PDF, all the way
python make_ebook.py --pdf scan.pdf --ocr auto --ocr-dpi 300   # scanned book, higher DPI
python make_ebook.py --doc-id <ID> --resume                    # resume after an interruption
python make_ebook.py --info                                    # capability probe (OCR / Calibre)
```

In the WebUI: sidebar **Documents** → drag in a PDF (deduplicated by SHA-256) → optionally tick **AI proofread** (off by default) → create the job → watch the ten stages and live logs → open the **per-page review** page from the document details to edit text blocks and mark page status (optional; per-page AI proofread is available there too) → **rebuild** the finished book from the corrections and download EPUB/AZW3 → optionally "send to translation library".

Full details (dependency-conflict warnings, environment variables, data layout, troubleshooting, API reference) in [docs/document_processing.md](./docs/document_processing.md).

## 9. Task history, versions, downloads & logs

- **Task history**: every translation run is persisted under `webui/runs/<run_id>/` (with its task.log), indexed in `runs.json` and browsable on the Task page
- **Version archive**: finished or stopped outputs are archived under `webui/runs/versions/`; trial and formal translations are saved independently and never overwrite each other, ready to download at any time
- **Downloads**: translations are downloadable from the Library and Task pages (`*_bilingual.epub` and more); document outputs EPUB/AZW3/MOBI/TXT are downloadable from the document details (paths are strictly confined to the data directory)
- **Logs**: translation tasks have an SSE live stream (`/api/task/stream`) and per-run replay (`/api/task/runs/{run_id}/log`); document processing has its own SSE stream and `run.jsonl` event replay
- **Checkpoints**: translation progress is saved every 20 paragraphs; stopping a task triggers a save, and you can resume anytime

### Manual backup

There is no built-in one-click backup/restore; back up the following locations yourself (ideally while the WebUI is idle, with no task running). All paths below are relative to the repository root unless overridden by the listed environment variable:

| Location | Contents |
| --- | --- |
| `test_books/` (`BBM_WEBUI_BOOKS_DIR`) | Library: source books plus every finished output (bilingual, language variants, layout versions) |
| `.<book_stem>.temp.bin`, `.<book_stem>.terms.json` (hidden files next to each book) | Per-book resume checkpoint and glossary — plain file globs like `*.epub` miss these |
| `webui/runs/` (`BBM_WEBUI_RUNS_DIR`) | Task history, logs, version snapshots |
| `webui/schedule.json` (`BBM_WEBUI_SCHEDULE_PATH`); `webui/last_task.json` (fixed path, no override) | Schedule, translation queue, last task state |
| `doc_library/` (`MOL_DOC_DIR`) | Document processing: source PDFs, OCR cache, job SQLite databases, outputs |
| `webui/.llm-cache/` (`BBM_LLM_CACHE`) | llama.cpp build and downloaded models — large but re-downloadable, safe to skip |
| `webui/local_model.json` | Local-model launcher configuration (local paths and device settings, no cloud keys) |
| `config.json`, `cloud_profiles.json` (repo root by default; both follow `BBM_WEBUI_CONFIG_PATH` — `cloud_profiles.json` always sits next to `config.json`) | Settings and cloud provider configuration — **these contain API keys** (both gitignored); store copies securely and never publish them |

Everything else (installed dependencies, frontend builds) is reproducible from the repository.

## 10. Command line (CLI)

Translation (the original bilingual_book_maker usage is fully preserved):

```bash
# Using config.json (written by the Settings page, or copied from config.example.json)
python make_book.py --book_name your_book.epub --language zh-hans

# Everything explicit
python make_book.py --book_name book.epub \
  --openai_key <your-api-key> --api_base https://api.openai.com/v1 \
  --model gpt4o --language zh-hans --source_language auto

# First 10 paragraphs only / resume
python make_book.py --book_name book.epub --test
python make_book.py --book_name book.epub --resume
```

| Common flags | Purpose |
| --- | --- |
| `--book_name` | Input file: `epub` / `txt` / `srt` |
| `--config` | JSON config file (defaults to `config.json` in the repo root) |
| `-m` / `--model` | `chatgptapi` (general OpenAI-compatible route), `claude`, `gemini`, `deepl`, `groq`, `xai`, `google`, `caiyun`, `tencentransmart`, `customapi`, …; Ollama via `--ollama_model` |
| `--language` / `--source_language` | Target language (e.g. `zh-hans`, `ja`; full list in [docs/model_lang.md](./docs/model_lang.md)) / source language (`auto` = model detects it) |
| `--translation-profile` | `standard` / `hymt_fast` (Hy-MT2 fast) / `hymt_literary` (Hy-MT2 literary) |
| `--test` / `--test_num` | Translate only the first N paragraphs for verification |
| `--resume` | Resume from checkpoint |
| `--glossary` | Enable the glossary |

Output is `*_bilingual.epub` (output order, glossary, and segmentation length are also configurable). All flags in [docs/cmd.md](./docs/cmd.md); custom prompts in [docs/prompt.md](./docs/prompt.md).

For the document-processing CLI (`make_ebook.py`), see section 8 and [docs/document_processing.md](./docs/document_processing.md).

## 11. Testing

```bash
# Linux/macOS
.venv/bin/python -m pytest tests/ -q

# Windows
.venv\Scripts\python.exe -m pytest tests/ -q
```

- Document-processing tests run offline; cases needing an OCR engine or Calibre carry pytest markers (`ocr` / `slow` / `calibre`) and skip automatically when the environment lacks them
- Translation integration tests (`tests/test_integration.py`) need a working external translation service and keys
- `tests/fixtures/` contains generated offline fixtures (regenerate them with [tests/gen_test_pdfs.py](./tests/gen_test_pdfs.py)); legacy online tests may optionally use untracked `test_books/` files and are explicitly skipped when those are absent

## 12. FAQ & limitations

**Q: Why Python 3.10–3.12?**
`requirements.txt` is fully pinned by PDM, and packages like `pydantic-core` / `tiktoken` / `tokenizers` have no prebuilt wheels for 3.13 yet, so the launcher skips 3.13. You can point `BBM_PYTHON` at a 3.10–3.12 interpreter.

**Q: Port 8723 is taken?**
`BBM_WEBUI_PORT=8724 bash webui/start_webui.sh` (on Windows, `set BBM_WEBUI_PORT=8724` first). Find the occupant: `lsof -i :8723` (Windows: `netstat -ano | findstr 8723`).

**Q: pip downloads fail or time out?**
Use a mirror: `BBM_PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`; on corporate/campus networks set `HTTP_PROXY` / `HTTPS_PROXY`.

**Q: AZW3 never appears?**
AZW3/MOBI need Calibre's `ebook-convert`. Install it, then hit Resume on the same document — the EPUB is unaffected.

**Q: Google-model translation breaks after installing the PDF deps?**
The project pins protobuf 4.25.9 to satisfy both ONNX Runtime and Google dependencies. On an older environment, run `pip install "protobuf>=4.25.8,<5"`, then `pip check`. Do not loosen the upper bound in `requirements-pdf.txt`.

**Q: Translation quality is poor?**
Validate on a small scope first (`--test` or trial translation); try another model; tune the prompt ([docs/prompt.md](./docs/prompt.md)); note that the local Hy-MT2-1.8B is a small model meant for fast drafts and does not match frontier cloud models.

**Limitations (stated plainly)**:

- The document pipeline targets **plain-text PDFs**; scanned books rely on OCR for text recovery. It makes **no promise** about: semantic understanding of images (illustrations can only be embedded as renders via `visual_mode`), code blocks, complex math formulas, or complex tables.
- OCR quality depends on scan quality and DPI; always proofread recognized text yourself.
- The document→translation bridge sends EPUB only; PDF/AZW3/MOBI are not translated directly (regular translation input: EPUB/TXT/SRT). EPUB TOC navigation is capped at two levels (deeper headings stay in the body).
- A schedule currently binds one book at a time; outside the window it pauses and resumes in the next window.
- Cloud API costs, rate limits, and availability are determined by your provider.

More troubleshooting in [webui/README.md](./webui/README.md) and [docs/document_processing.md](./docs/document_processing.md).

## 13. Security & privacy

- **Key hygiene**: API keys are user-provided and stored only in your local `config.json` and `cloud_profiles.json` (both gitignored, never committed); profile/config APIs return masked keys; the WebUI passes keys to the translation subprocess via a temp config file, **never as command-line arguments**; schedules never persist keys; document-job config snapshots are redacted.
- **Local-first**: OCR (RapidOCR / tesseract) runs entirely on your machine — there is **no cloud OCR**. The source PDF stays local, and the local translation model binds `127.0.0.1` only.
- **Document-text destinations**: cloud translation sends selected source text to your configured provider. Remote LLM proofreading sends recognized text only when you **explicitly enable it** (the review view's per-page action sends only that page). Proofreading is **off by default**; pointing it at local Ollama keeps that step local.
- **Confinement**: document download endpoints are path-restricted to the data directory, and run identifiers are validated.
- **Localhost by default**: the WebUI binds `127.0.0.1` unless you change it; if you expose it via `0.0.0.0`, set up your own access control and key management.

### Local run & proxy configuration

Mollibrary manages all outbound traffic through a unified network-policy module (`book_maker/network_policy.py`), so local runs need no special proxy setup:

- **Local APIs always go direct**: loopback targets (`127.0.0.1` / `localhost` / `::1`) are forced to bypass proxies — even when Clash-style clients export `http_proxy` / `HTTPS_PROXY` globally without `NO_PROXY`, requests to the local model service, health checks, and translation calls never go through a proxy (direct clients with `trust_env=False`, not `NO_PROXY` parsing).
- **Cloud APIs keep your proxy**: requests to OpenAI / Claude and other cloud endpoints still use your system proxy variables (case-insensitive, `socks://` normalized). SOCKS5 dependencies are probed per client (`socksio` for httpx, PySocks for requests); if missing, it falls back to a direct connection with a warning instead of crashing mid-run.
- **NO_PROXY is merged, never overwritten**: your existing `NO_PROXY`/`no_proxy` (including CIDR/domain rules) is preserved as-is; when the WebUI spawns translation subprocesses it only merges in defaults like `127.0.0.1,localhost,::1`.
- **llama-server binds 127.0.0.1 by default**: the local model service listens on `127.0.0.1` only (port preference 8724) and is never exposed on external interfaces.
- **Tailscale is optional**: everything works without Tailscale installed; when present, its ranges (`100.64.0.0/10`) and MagicDNS (`.ts.net`) are recognized and connected directly. Disable with `BBM_TAILSCALE_BYPASS=0`.

### Remote server deployment (planned)

To host the WebUI on a remote server and reach it from your other devices, prefer a private network over public exposure:

- **Option A (recommended) — `tailscale serve`**: keep the WebUI on its default `127.0.0.1:8723` and run `tailscale serve --bg http://127.0.0.1:8723` on the server; Tailscale provides the HTTPS certificate and tailnet authentication, and no external port is opened on the physical NIC.
- **Option B — bind the Tailscale IP explicitly**: start with `BBM_WEBUI_HOST=100.x.y.z` so only the Tailscale interface listens; the "open folder on this machine" button is disabled automatically for non-loopback bindings.
- **Explicit configuration & security warning**: remote mode requires setting `BBM_WEBUI_HOST` explicitly — if you set `0.0.0.0` or `::` (all interfaces), a clear security warning is printed at startup and written to the log. The WebUI has no built-in authentication today; if you expose it publicly, set up your own access control.
- Details and verification records: [docs/reliability/PHASE_1_NETWORK.md](./docs/reliability/PHASE_1_NETWORK.md).

## 14. Contributing

Issues and PRs are welcome:

- Frontend: `cd webui/frontend && npm install && npm run dev` (proxies `/api` to 127.0.0.1:8723); builds output to `frontend/dist` (committed to git and served by the backend), so run `npm run build` after changes
- UI 2.0: `cd webui/frontend-next && npm install && npm run dev`; the `/next/` dev page proxies `/api` to 127.0.0.1:8723. `npm run build` writes `frontend-next/dist` (committed to git and served by the backend at `/next/`); the root path `/` redirects to `/next/` by default and the previous interface stays at `/legacy/`. Run `npm test`, `npm run typecheck`, and `npm run typecheck:e2e`; `npm run test:e2e` builds and runs local Chrome flows for synthetic EPUB upload/detail/layout export, text-PDF upload/analysis/correction/rebuild/download, and scanned-PDF review with local RapidOCR weights when installed. Test data is isolated under `/tmp`; it makes no translation-model API calls.
- Python: install deps into the launcher-maintained `.venv` and run the tests from section 11
- Keep changes focused and include reproduction steps; the document subsystem's design specs live in [document_processing/DESIGN.md](./document_processing/DESIGN.md) and [document_processing/CONTRACT.md](./document_processing/CONTRACT.md)

## 15. License & acknowledgment

This project is a modified version of [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) by [Yihong0618](https://github.com/Yihong0618), released under the [MIT License](./LICENSE) (which retains the original copyright notice) — **without the original there would be no Mollibrary; consider starring the upstream project**.

Main changes in this fork: a WebUI console (FastAPI + Vue 3, with scheduling and task history), `config.json` loading, a local translation-model launcher, translation profiles and checkpoint extract/recovery helpers, and an independent PDF→EPUB document-processing subsystem.

Please read the [disclaimer](./disclaimer.md) before use: this project is for learning purposes and for public-domain or authorized content only.

## References

The projects below are the foundation or components of Mollibrary; only the borrowing is described — no endorsement implied:

- [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) — the upstream this fork is based on; the translation core (loaders/translators/CLI) follows its structure
- [PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm) — the first-choice parser for text-layer pages in document processing
- [Docling](https://github.com/DS4SD/docling) — the optional structured fallback parser for complex/low-confidence layouts
- [Calibre](https://calibre-ebook.com/) — its `ebook-convert` performs the EPUB → AZW3/MOBI conversion
- [EPUBCheck](https://github.com/w3c/epubcheck) — the optional external EPUB validator run before layout export when a local installation (plus Java) is found
- [EbookLib](https://github.com/aerkalov/ebooklib) — the EPUB read/write library used by both the translation and the build layers
- [RapidOCR](https://github.com/RapidAI/RapidOCR) — the local OCR engine for scanned pages
- [AstrBot](https://github.com/AstrBotDevs/AstrBot) — some WebUI console design ideas were drawn from it
