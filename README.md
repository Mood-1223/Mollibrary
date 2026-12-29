[简体中文](README-CN.md) | English

# Mollibrary

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10–3.12](https://img.shields.io/badge/Python-3.10--3.12-blue.svg)](https://www.python.org/)

A local-first WebUI and CLI toolkit for translating books, building bilingual EPUB/Kindle editions, adding Japanese reading aids, and converting or vision-translating PDFs.

Built on top of [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) with its full command-line workflow retained.

[Quick Start](#quick-start) · [Features](#features) · [Japanese Reading Aids](#japanese-reading-aids) · [Bilingual Merge](#bilingual-merge) · [PDF Processing](#pdf-processing) · [Models](#models) · [CLI](#command-line)

---

## Features

- **Per-book workspaces & library management** — Searchable metadata index, cover cache, 20-book pagination, version snapshots, progress recovery, and trash with restore. Each book owns a dedicated subdirectory holding its source, editions, reading-aid copies, layout snapshots, and hidden caches (legacy flat libraries remain supported).
- **Translation Studio** — Translate EPUB, TXT, SRT, MOBI, and AZW3 (DRM-free via Calibre) with local GGUF models or OpenAI/Anthropic-compatible cloud APIs. Supports chapter selection, trials, paragraph segmentation, source/translation ordering, local glossary generation, safe resume/restart, and overnight scheduled queues.
- **Japanese reading aids & one-click ruby** — Offline hiragana furigana and loanword origin annotations powered by Fugashi + UniDic-lite, optional book-wide readings and constrained local AI review, adjacent JA/ZH dialogue reflow, short-pair export (`*_ja-short.epub`), and one-click ruby generation + optional auto AZW3 export straight from Translation Studio.
- **Layout Studio & reader** — Built-in EPUB previewer and typography editor (fonts, optional Noto CJK embedding, margins, reading order) that exports new copies without retranslating. Validates structure internally and optionally with EPUBCheck; exports AZW3/MOBI via Calibre.
- **Bilingual book merge** — Align an English original with a published Chinese edition using local E5/LaBSE embeddings, reuse reliable published prose, fill gaps when a model is available, and export an EPUB with a provenance quality report.
- **PDF processing** — Extract text layers or run local RapidOCR on scanned PDFs with page-by-page review, or run end-to-end local vision translation using Index-Translate 2B/9B with its vision projector.
- **Remote access over Tailscale** — Optional HTTP listener on your Tailscale IPv4 address for accessing the WebUI from other devices on your private tailnet.

---

## Quick Start

Use **Python 3.10, 3.11, or 3.12** on Windows, Linux, or macOS (install your distro's matching `venv` package on Linux if split out). Prebuilt WebUI assets are included, so **Node.js is not required** to run Mollibrary.

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
```

**Windows (PowerShell)** — or double-click `webui\start_webui.bat`:

```powershell
.\webui\start_webui.bat
```

**Linux / macOS**:

```bash
bash webui/start_webui.sh
```

Open **http://127.0.0.1:8723/** once ready. The root path opens the default UI at [`/next/`](http://127.0.0.1:8723/next/); the legacy interface remains at [`/legacy/`](http://127.0.0.1:8723/legacy/).

### First-Launch Setup Wizard

The launcher creates a project-local `.venv`, installs base dependencies, and walks through four optional steps:

| Step | Options |
| --- | --- |
| 1. PDF components | `1` PyMuPDF text extraction · `2` add RapidOCR + ONNX Runtime · `s` skip |
| 2. Local text models | Multi-select by number (e.g. `1,3`), or Enter to skip |
| 3. Local vision models | Index-Translate 2B, 9B, or both (adds the vision projector and base PDF support) |
| 4. Model to start | Launch one selected/cached model on `auto`, `cpu`, or `gpu:N`, or Enter/`s` to leave unloaded |

Downloads are verified and cached for reuse. For cloud-only translation, skip all optional steps and add your API profile in **Model Center** after launch.

### Launcher Options & Environment Variables

| Option / Env Var | Purpose |
| --- | --- |
| `--setup` | Reopen the full interactive setup wizard |
| `--check` | Diagnose the environment without installing anything |
| `--extras pdf` / `--extras ocr` | Install basic PDF extraction or add OCR |
| `--reinstall` | Reinstall base dependencies |
| `BBM_WEBUI_PORT` | Override default WebUI port (`8723`) |
| `BBM_LLM_PORT` | Override default managed local model port (`8724`) |
| `BBM_LLM_CACHE` | Override local model cache directory (`webui/.llm-cache/`) |
| `BBM_PYTHON` | Point to a specific Python executable |
| `BBM_PIP_INDEX` | Set a custom pip simple index URL |

A [WebUI Dockerfile](Dockerfile.webui) is also provided for containerized base deployments.

---

## Using the WebUI

### 1. Translate a Book

1. In **Model Center**, start a local model or save and test a cloud profile (API base, model name, API key).
2. In **Library**, upload an EPUB, TXT, SRT, MOBI, or AZW3 file. DRM-free MOBI/AZW3 files are converted to EPUB via Calibre; EPUBs support chapter selection.
3. In **Translation Studio**, pick source/target languages, model, segmentation, ordering (source-first, translation-first, or translation-only), and chapters. Run a quick **trial** first—trial output is kept separate from the full edition.
4. Start immediately or add books to **Queue & Schedule**. Scheduled runs follow the server clock, handle overnight windows, and pause/resume cleanly at checkpoints.
5. Open results in the built-in reader, **Layout Studio**, or download them directly.

**Tips:**
- Uploading `A_bilingual.epub` routes you to **Layout Studio** rather than adding it as a translation source. Remove the `_bilingual` suffix if you want to translate it as a source book.
- **Per-book workspaces & same-title isolation:** Each book's source, bilingual editions, Japanese ruby editions, layout snapshots, Kindle exports, and hidden caches live together in its workspace folder under `test_books/`. Same-title files in different formats (e.g. `A.epub` vs `A.txt`) keep separate checkpoints and glossaries (`.A.epub.progress.bin`, `.A.epub.glossary.json`). Unassigned legacy shared caches in older libraries are moved safely to `.legacy-recovery-*` for manual inspection instead of guessed.
- **One-click Japanese ruby & auto AZW3:** Translation Studio includes options to generate Japanese ruby reading aids (hiragana, loanword origins, short-pair mode) right after translation—leaving the canonical bilingual EPUB untouched—and optionally trigger automatic AZW3 export when Calibre is installed.

### 2. Local Glossary Workflow

Select a local model and target language in **Translation Studio** (and chapters for EPUBs), then click **Generate locally**. Mollibrary samples up to 1,600 characters from the first 1,500 paragraphs in the selected range and asks the local model for up to 12 candidate pairs (never falling back to cloud if offline).

1. Edit translations, remove common words, or add terms manually via **Review and edit**.
2. Click **Save and enable**. Each translation request attaches up to 12 matching term pairs, logged as matched when sent.
3. Re-run on later chapters of long books—existing confirmed terms are preserved. Switching target language disables incompatible glossaries.

Checking **Use this book's glossary** without a saved glossary triggers a slower full-batch pre-scan instead.

### 3. Resume, Restart & Recovery

- **Continue translation:** Opening the original source restores saved settings (language, segmentation, strategy, chapters). Incompatible edits can be undone with **Restore settings**. Endpoints and API keys are never auto-switched—select the desired model yourself.
- **Start from the beginning:** Backs up unfinished progress and the existing full edition first (cancelling if backup fails). The full edition is replaced only after the new one finishes.
- **Version history & progress snapshots:** Each book keeps up to 20 full-translation snapshots and 20 progress snapshots separately. Progress ZIPs can contain source text, translations, and custom prompts—keep them private.
- **Trash:** Moving a book to trash keeps its source, editions, checkpoints, glossary, and versions together with immediate undo and conflict-checked restore. Items stay until permanently deleted.
- **Back up or migrate:** Copy `test_books/` (including `.mollibrary/` for the index and trash, plus hidden sidecar files) together with `webui/runs/versions/`.

### 4. Japanese Reading Aids

Open **Japanese reading aids** on any EPUB or TXT book (UTF-8 / CP932, 100 lines per section). Toggle **Hiragana readings** and **Loanword origins** independently; on bilingual EPUBs, choose either the original or translated side, and optionally enable **short pairs** to reflow adjacent JA/ZH blocks and export `*_ja-short.epub` alongside `*_ja-reading.epub`.

- Runs completely offline via **Fugashi** and **UniDic-lite**. Readings respect word boundaries and keep okurigana intact (e.g. only `食` in `食べる` receives `タ`). Loanword labels draw from dictionary metadata plus a small supplementary list (e.g. [パン → pão](https://kotobank.jp/word/%E3%81%B1%E3%82%93-362590), [コーヒー → koffie](https://kotobank.jp/word/%E7%8F%88%E7%90%B2-498320)). Names, ambiguous readings, and origins may still need manual review.
- Override UniDic by setting `MOLLIBRARY_UNIDIC_DIR` to a compatible directory containing `sys.dic`.
- Add book-wide readings or original spellings in the translation glossary (applied to sources and the bilingual source side; leave ambiguous words unset).
- **Review chapter locally** sends short excerpts to the local model to pick among candidates (up to 120 choices per run). Existing ruby, confirmed terms, and grammatical rules take precedence.
- The local Index-Translate layered profile checks Japanese-to-Simplified-Chinese drafts for isolated untranslated hiragana spans and retries once without touching surrounding text. Cloud and custom prompts are unaffected.

### 5. Layout Studio & Exports

Preview and adjust typography, margins, reading order, and optional embedded **Noto CJK** fonts, then export a new layout copy without retranslating. Mollibrary validates EPUB structure before publishing and automatically runs [EPUBCheck](https://github.com/w3c/epubcheck) when `epubcheck` is on `PATH` (or when `BBM_EPUBCHECK_JAR` and `java` are configured). Exporting AZW3/MOBI requires Calibre's `ebook-convert`; EPUB export works standalone.

### 6. Tailscale Remote Access

1. Connect both server and client to your Tailscale tailnet and start Mollibrary via the launcher on the server.
2. Open `http://127.0.0.1:8723/`, go to **Settings → Network → Enable Tailscale access**, and restart Mollibrary.
3. Access the Tailscale URL shown in Settings from your client device.

This adds an HTTP listener bound only to your Tailscale IPv4 address. Mollibrary has no separate login system, so access is governed by your Tailscale ACLs.

---

## Bilingual Merge

Go to **Library → Merge bilingual book → Automatic merge** to combine an English original EPUB with a published Chinese edition. Try the first two chapters or merge the full book: passages are matched and aligned, published Chinese prose is reused where confident, gaps are translated if a model is available, and unresolved passages keep the original English. Output includes the merged EPUB and a provenance quality report; interrupted jobs resume from the latest saved chapter.

Install the optional local embedding model inside the WebUI Python environment:

```bash
python -m pip install -r requirements-alignment.txt
python -m webui.local_llm.reference_setup               # Default E5 (~135 MB)
python -m webui.local_llm.reference_setup --model labse # Optional LaBSE (~488 MB)
```

Keep **Local only** for offline alignment and gap translation (optional `BBM_MERGE_REVIEW_MODEL` lets a local Ollama instruction model review uncertain pairs). Selecting a cloud profile sends only excerpts needing review or gap translation to that provider; embeddings stay local. Assisted and manual pairing modes are also available.

---

## PDF Processing

Upload PDFs under **Document Processing** and choose the workflow:

| Workflow | Best For | Requirements | Output |
| --- | --- | --- | --- |
| **Text extraction / OCR** | Reflowable conversion of text-layer or scanned PDFs | PyMuPDF (+ RapidOCR for scans) | EPUB, TXT (+ AZW3/MOBI via Calibre) |
| **Local vision translation (Index-Translate)** | End-to-end translation of scanned pages with optional text-layer reuse | PyMuPDF + running Index-Translate 2B/9B with vision projector | Translation-only or bilingual EPUB (+ AZW3/MOBI via Calibre) |

- **Text extraction / OCR:** Inspect and edit extracted text page by page, rebuild the ebook, and optionally send it to the translation library. Remote AI proofreading is off by default.
- **Local vision translation:** Enable vision when starting Index-Translate in **Model Center**. Test with **Try the first 5 pages** or enter a 1-based physical page range (e.g. `15-17`); leave blank for the whole PDF. Review Markdown translations page by page, retry individual pages, rebuild, or send bilingual output to **Layout Studio**. Completed pages are reused when settings match.

See the [document processing guide](docs/document_processing.md) for parser options, storage, and troubleshooting.

---

## Models

The launcher downloads checksum-verified GGUF weights and serves them via `llama.cpp`. Sizes below are decimal GB excluding runtime dependencies.

| Model | Text Weights | With Vision Projector |
| --- | ---: | ---: |
| Hy-MT2 1.8B | 1.13 GB | — |
| TranslateGemma 4B | 2.49 GB | — |
| Hunyuan-MT 7B | 4.62 GB | — |
| Index-Translate 2B | 1.31 GB | 1.67 GB |
| Index-Translate 9B | 5.78 GB | 6.40 GB |

- **Acceleration:** CPU, Vulkan (Windows / Linux x64), and Metal (Apple Silicon).
- **Vulkan vision offload:** Attempts full GPU offload when free VRAM reports at least 4 GiB (2B) or 10 GiB (9B); otherwise uses the model default layer count. Override with `BBM_LLM_NGL`.
- **Cloud profiles:** Manage OpenAI/Anthropic-compatible providers in **Model Center**. The active cloud profile syncs to `config.json` for CLI use.

---

## Command Line

Run from the project root with the launcher's `.venv` active. Copy [config.example.json](config.example.json) to `config.json` to configure a cloud provider for `make_book.py`.

```bash
# Trial-translate the first 10 paragraphs
python make_book.py --book_name book.epub --language zh-hans --test --test_num 10

# Convert a text-layer PDF to EPUB
python make_ebook.py --pdf book.pdf --ocr off --formats epub

# Vision-translate pages 1–5 of a scanned PDF using the local model
python make_ebook.py --pdf scan.pdf --doc-id my-scan --vlm --vlm-pages 1-5 --vlm-target zh-hans --formats epub

# Check installed PDF, OCR, and conversion tools
python make_ebook.py --info
```

References: [CLI flags](docs/cmd.md) · [Language codes](docs/model_lang.md) · [Prompt guide](docs/prompt.md)

---

## Data & Privacy

| Default Path | Contents |
| --- | --- |
| `test_books/` | Per-book workspaces, sources, bilingual & ruby editions, layout snapshots, hidden caches, and `.mollibrary/` (index & trash) |
| `doc_library/` | Source PDFs, document jobs, per-page results, and exports |
| `webui/runs/`, `webui/schedule.json`, `webui/last_task.json` | Run history, logs, version snapshots, scheduled queue, and last task state |
| `config.json`, `cloud_profiles.json`, `webui/local_model.json` | Provider and local model settings (first two may contain API keys—gitignored) |

OCR, embeddings, Japanese annotations, and managed local model inference run entirely locally. Cloud providers only receive text when you choose a cloud profile or enable remote AI proofreading. By default, the WebUI binds to `127.0.0.1` with no built-in authentication—add access control before exposing it beyond loopback. See the [network policy notes](docs/reliability/PHASE_1_NETWORK.md).

---

## Development

- **Frontend:** Vue 3 + TypeScript + Vite under `webui/frontend-next/`
- **Backend:** FastAPI under `webui/`, core engine under `book_maker/`, PDF pipeline under `document_processing/`

```bash
# Backend tests
pytest

# Frontend checks & rebuild (from webui/frontend-next/)
npm ci
npm test
npm run typecheck
npm run build
```

Docs: [WebUI API overview](webui/README.md#主要-api) · [PDF subsystem design](document_processing/DESIGN.md) · [Document API contract](document_processing/CONTRACT.md)

---

## License & Credits

Mollibrary is released under the [MIT License](LICENSE), preserving the original copyright notice from [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker). Built with [llama.cpp](https://github.com/ggml-org/llama.cpp), [EbookLib](https://github.com/aerkalov/ebooklib), [PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm), [RapidOCR](https://github.com/RapidAI/RapidOCR), and [Calibre](https://calibre-ebook.com/), with optional support for [Docling](https://github.com/docling-project/docling) and [EPUBCheck](https://github.com/w3c/epubcheck).

Use Mollibrary only for public domain works or content you have permission to process. Please read the [disclaimer](disclaimer.md) before use.
