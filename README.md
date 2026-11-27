[中文](./README-CN.md) | **English**

# 📚 Mollibrary

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui)

**Mollibrary** is an AI bilingual book translation tool built on top of the excellent [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker). It keeps the full power of the original CLI and adds a **ready-to-use WebUI console** — pick books, configure models, schedule translation windows, and watch live progress, all from your browser.

Supported formats: `epub` / `txt` / `srt`. Works with any **OpenAI-compatible endpoint** (OpenAI, DeepSeek, Ollama, one-api relays, …) as well as Claude, Gemini, DeepL, Groq, xAI and more.

> ❤️ **Credits to the original**: This project is a modified version of [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) by [Yihong0618](https://github.com/Yihong0618) ([MIT License](./LICENSE)) — **without the original there would be no Mollibrary. Please go give the upstream project a ⭐**.

> ⚠️ This tool is intended **only for public-domain works**. Please read the [disclaimer](./disclaimer.md) before use.

---

## ✨ Highlights

- **🖥️ WebUI console** — book library, translation tasks, scheduling, and model settings; no need to memorize CLI flags
- **⏰ Scheduled translation windows** — e.g. run nightly `23:00 → 07:00` (overnight windows supported); auto-start, auto-pause, and auto-resume from checkpoint each day until the whole book is done
- **📊 Live progress** — percentage bar, translation speed, ETA, and an SSE real-time log stream
- **💾 Resumable** — checkpoints every 20 paragraphs; stop, crash, or scheduled pause and pick up exactly where you left off
- **📖 TOC parsing** — auto-generated epub table of contents with per-chapter paragraph counts; translate only selected chapters
- **🔐 Key hygiene** — API keys are passed to the translation process via a temp config file, never in command-line arguments
- **⌨️ CLI fully preserved** — all original command-line usage still works, see [docs/](./docs/)

## 📦 Installation

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
pip install -r requirements.txt              # core translation deps
pip install -r webui/requirements-webui.txt  # WebUI deps (fastapi / uvicorn / python-multipart)
```

## 🚀 Quick start

### Option 1: WebUI (recommended)

```bash
python webui/server.py        # on Windows you can also run webui/start_webui.bat
```

Open **http://127.0.0.1:8723**, then:

1. **Library** — upload or pick a book; its table of contents is generated automatically
2. **Task** — enter API Base / API Key / model name (the model list can be fetched automatically), choose a target language, hit *Start*
3. Sip some tea and watch the progress bar do its thing ☕

First-time setup: copy `config.example.json` to `config.json` and fill in your credentials (the real `config.json` is gitignored and will never be committed).

### Option 2: CLI

```bash
# With a config.json in place, one command is enough
python make_book.py --book_name test_books/animal_farm.epub --language zh-hans

# Resume an interrupted translation
python make_book.py --book_name test_books/animal_farm.epub --resume

# Or pass everything explicitly
python make_book.py --book_name test_books/animal_farm.epub \
  --openai_key sk-xxxx --api_base https://api.openai.com/v1 --language zh-hans
```

The translated book is written to `${book_name}_bilingual.epub`. See [docs/cmd.md](./docs/cmd.md) for all CLI options.

## 🖥️ WebUI overview

| Module | What it does |
| --- | --- |
| 📚 Library | List / drag-and-drop upload / delete books; epub TOC tree and chapter stats; per-chapter selection |
| ⚡ Task | Model name, API key/base, target language, temperature, translation-only mode, context memory, custom prompt, test mode; live progress + log terminal |
| ⏰ Schedule | Daily run window (overnight supported) with auto start/stop/resume; countdown and scheduler log |
| ⚙️ Settings | Default config management (writes `config.json`, also used by the CLI); one-click connection test; light/dark theme |

Details in [webui/README.md](./webui/README.md).

## ⚙️ Configuration

`config.json` (see `config.example.json`):

| Field | Description |
| --- | --- |
| `model` | Translation backend: `chatgptapi` / `claude` / `gemini` / `deepl` / `groq` / `xai` / `litellm` … |
| `api_key` | API key for that backend |
| `api_base` | OpenAI-compatible endpoint URL (omit for official OpenAI) |
| `model_name` | Model id, e.g. `gpt-4o-mini` |
| `language` | Target language code, e.g. `zh-hans` (Simplified Chinese), `ja` (Japanese) |

## 🗂️ Project structure

```
Mollibrary/
├── make_book.py            # CLI entry point
├── book_maker/             # Translation core (loaders + translators)
├── webui/                  # 🆕 WebUI console (FastAPI + Vue 3)
│   ├── server.py           #    Backend: task manager / SSE / scheduler
│   └── frontend/           #    Frontend source (build output in frontend/dist)
├── extract_progress.py     # 🆕 Extract resume progress from a temp book
├── recover_progress.py     # 🆕 Progress recovery helper
├── config.example.json     # 🆕 Config template
├── test_books/             # Sample books
└── docs/                   # CLI documentation
```

## ⚖️ License & Credits

This project is a modified version of [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) by [Yihong0618](https://github.com/Yihong0618), released under the [MIT License](./LICENSE) — **without the original there would be no Mollibrary; please go give the upstream project a ⭐**. The WebUI also drew inspiration from some of the design ideas in [AstrBot](https://github.com/AstrBotDevs/AstrBot), which we gratefully acknowledge.

Changes in this fork: a WebUI console (FastAPI + Vue 3 with scheduling), `config.json` loading, checkpoint extraction/recovery helpers, and translation resilience/timeout improvements.

## ⚠️ Disclaimer

For learning purposes and **public-domain** works only. See [disclaimer.md](./disclaimer.md) for the full terms.
