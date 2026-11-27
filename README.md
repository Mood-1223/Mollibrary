[中文](./README-CN.md) | **English**

# 📚 Mollibrary

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui)

**Mollibrary** is an AI bilingual book translation tool built on top of the excellent [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker). It keeps the full power of the original CLI and adds a **ready-to-use WebUI console** — pick books, configure models, schedule translation windows, and watch live progress, all from your browser.

Supported formats: `epub` / `txt` / `srt`. Works with any **OpenAI-compatible endpoint** (OpenAI, DeepSeek, Ollama, one-api relays, …) as well as Claude, Gemini, DeepL, Groq, xAI and more.

It also ships a **completely independent** document-processing pipeline: **PDF (including scans) → EPUB / AZW3 / MOBI / TXT**,
with OCR, resumable checkpoints, a per-page human correction screen and a quality report — from the CLI or the WebUI. See [📄 Document processing](#-document-processing--pdf-to-azw3).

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
- **📄 Document processing (independent subsystem)** — PDF → EPUB/AZW3: a 10-stage pipeline, OCR only where needed,
  page-level caching, interrupt/resume at any point, per-page human correction (originals are never overwritten),
  optional LLM proofreading (off by default, one-click revert) and a quality report

## 🚀 Quick start

### Option 1: One-click WebUI launch (recommended, zero setup)

Clone and run the launcher script — **no manual Python setup needed**:

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary

# Linux / macOS
bash webui/start_webui.sh
```

On Windows, just double-click `webui\start_webui.bat`.

On first run the script automatically: finds a suitable Python (**3.10 / 3.11 / 3.12**) → creates a `.venv` inside the project → installs core + WebUI dependencies (~2–5 min) → starts the service. Subsequent runs start **instantly** (install is skipped when dependencies are unchanged).

Open **http://127.0.0.1:8723**, then:

1. **Library** — upload or pick a book; its table of contents is generated automatically
2. **Task** — enter API Base / API Key / model name (the model list can be fetched automatically), choose a target language, hit *Start*
3. Sip some tea and watch the progress bar do its thing ☕

First-time setup: copy `config.example.json` to `config.json` and fill in your credentials (the real `config.json` is gitignored and will never be committed).

> 💡 **Why Python 3.10–3.12?** `requirements.txt` is fully pinned by PDM, and several packages (`pydantic-core` / `tiktoken` / `tokenizers`) don't yet ship prebuilt wheels for Python 3.13, so the launcher skips unsuitable interpreters automatically. If you only have 3.13, install a 3.10–3.12 alongside it, or point `BBM_PYTHON` at one.

**Environment variables & flags supported by the launcher:**

| Variable / flag | Purpose |
| --- | --- |
| `BBM_PYTHON` | Interpreter used to create the venv (path or command name) |
| `BBM_PIP_INDEX` | pip mirror, e.g. `https://pypi.tuna.tsinghua.edu.cn/simple` |
| `BBM_WEBUI_HOST` / `BBM_WEBUI_PORT` | Service host / port (default `127.0.0.1:8723`) |
| `--check` | Diagnose the environment without changing anything |
| `--reinstall` | Force reinstall of dependencies |
| `--recreate-venv` | Delete and recreate `.venv` |

### Option 2: Manual install (if you already have a Python env)

```bash
pip install -r requirements.txt              # core translation deps
pip install -r webui/requirements-webui.txt  # WebUI deps (fastapi / uvicorn / python-multipart)
python webui/server.py
```

### Option 3: CLI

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
| 📄 Documents | PDF upload / processing jobs / 10-stage progress / per-page human correction / EPUB·AZW3 downloads (never blocks translation) |

Details in [webui/README.md](./webui/README.md).

## 📄 Document processing / PDF to AZW3

A pipeline that is **fully isolated from the translation system**, turning a PDF into an ebook you can read on a
device — or feed straight back into the translation library:

```
PDF → analyze → extract → layout → ocr → order → chapters → (proofread) → epub → convert → qc
```

```bash
pip install -r requirements-pdf.txt          # optional deps; translation keeps working without them

python make_ebook.py --pdf mybook.pdf --formats epub,azw3            # end to end
python make_ebook.py --pdf scan.pdf --ocr auto --ocr-dpi 300         # scanned book
python make_ebook.py --pdf scan.pdf --mode review                    # stop for human correction
python make_ebook.py --doc-id <ID> --from-review --formats epub,azw3 # build after correcting
python make_ebook.py --info                                          # capability probe (OCR / Calibre)
```

Or click **「Documents」** in the WebUI sidebar: drag in a PDF → choose options → watch the 10 stages →
(optionally) correct page by page → download EPUB/AZW3 → one click to send the EPUB to the translation library.

Highlights:

- **OCR only where it is needed** — pages with a text layer use native extraction, scans get rendered,
  mixed pages are recognized only in the blank regions.
- **Interrupt at any time** — per-stage checkpoints plus page-level OCR cache; `--resume` (or the *Resume* button)
  continues from the breakpoint and never recomputes finished pages.
- **Recognized text is never overwritten** — originals and corrections live in separate tables joined by a
  `COALESCE` view; the correction UI shows both side by side.
- **LLM proofreading is off by default** — when enabled it writes rows tagged `corrected_by='llm'` that can be
  reverted per page or document-wide without touching human corrections.
- **Calibre is optional** — without it you simply don't get AZW3/MOBI: the EPUB is still produced and the document
  ends in `completed_with_warnings`. Install Calibre later and hit **Resume** — only the `convert` stage re-runs.
- **Never interferes with translation** — separate process, separate SQLite database, separate `/api/doc/*` routes;
  `pdf` was deliberately **not** added to the translation library's format whitelist.
- **Private** — OCR runs entirely on your machine (RapidOCR / tesseract); there is no cloud OCR and no PDF leaves the box.

Full details (dependency-conflict warning, environment variables, data layout, keyboard shortcuts, troubleshooting,
API reference) in [docs/document_processing.md](./docs/document_processing.md).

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
├── make_ebook.py           # 🆕 Document-processing CLI entry (sibling of make_book.py, no interference)
├── document_processing/    # 🆕 PDF → EPUB/AZW3 subsystem (incl. DESIGN.md / CONTRACT.md)
├── doc_library/            # 🆕 Data dir for documents (SQLite + source PDFs + outputs, gitignored)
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
