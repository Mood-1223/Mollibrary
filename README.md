[简体中文](README-CN.md) | English

# Mollibrary

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10–3.12](https://img.shields.io/badge/Python-3.10--3.12-blue.svg)](https://www.python.org/)

Mollibrary is a tool for translating books and preparing bilingual editions. Use the WebUI to manage a library, translate with a local model or cloud API, process scanned PDFs, and prepare EPUBs for e-readers. The project builds on [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) and retains its command-line workflow.

[Installation](#installation) · [Translate a book](#translate-a-book) · [Process a PDF](#process-a-pdf) · [Model setup](#model-setup) · [Command line](#command-line)

## Installation

Use **Python 3.10, 3.11, or 3.12** on Windows, Linux, or macOS. On Linux, install your Python version's `venv` package if your distribution provides it separately. Initial setup needs a network connection to download dependencies and any selected models. The repository includes prebuilt WebUI assets, so running the WebUI does not require Node.js.

If you already have the project, run the launcher commands from its root directory. For a fresh checkout, clone it first.

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
```

**Windows (PowerShell)**

```powershell
.\webui\start_webui.bat
```

You can also double-click `webui\start_webui.bat` in File Explorer.

**Linux and macOS**

```bash
bash webui/start_webui.sh
```

Open [the WebUI](http://127.0.0.1:8723/) when the server is ready. The root URL opens UI 2.0 at [`/next/`](http://127.0.0.1:8723/next/). The previous interface is available at [`/legacy/`](http://127.0.0.1:8723/legacy/).

### First launch

The launcher creates a project-local `.venv` and installs the base dependencies. The interactive setup then asks you to choose four things:

| Step | Choices |
| --- | --- |
| 1. PDF components | `1` installs PyMuPDF for text extraction. `2` adds RapidOCR and ONNX Runtime for OCR. `s` skips PDF components. |
| 2. Local text models | Select one or more translation models with comma-separated numbers, such as `1,3`. Press Enter to skip. |
| 3. Local vision models | Select Index-Translate 2B, 9B, or both. This adds the corresponding vision projector. If you skipped step 1, selecting a vision model also adds the base PDF component. |
| 4. Model to start | Start one selected or cached model using `auto`, `cpu`, or `gpu:N`. Press Enter or enter `s` to prepare the selected files and leave models unloaded. |

Review the download estimate before confirming. The launcher verifies and reuses cached downloads and can retry unfinished setup on the next interactive launch. For cloud-only book translation, skip the optional components and configure the provider in **Model center** after the WebUI starts.

| Launcher option | Purpose |
| --- | --- |
| `--setup` | Reopen the full setup wizard in an interactive terminal. |
| `--check` | Diagnose the environment without installing anything. |
| `--extras pdf` / `--extras ocr` | Install the basic PDF components or add OCR. |
| `--reinstall` | Reinstall the base dependencies. |

For example, use `bash webui/start_webui.sh --setup` on Linux or macOS and `.\webui\start_webui.bat --setup` in PowerShell.

If port `8723` is in use, set `BBM_WEBUI_PORT` to another port before launching. To select a specific Python installation, set `BBM_PYTHON` to its executable path. If dependency downloads time out, set `BBM_PIP_INDEX` to your package mirror's simple index URL. The repository also provides a [WebUI Dockerfile](Dockerfile.webui) for the base installation.

## Translate a book

1. In **Model center**, start a local translation model or save and test an OpenAI-compatible cloud profile. Enter the provider's API base, model name, and API key for a cloud profile.
2. In **Library**, upload an EPUB, TXT, SRT, MOBI, or AZW3 file. DRM-free MOBI and AZW3 files are converted to EPUB with Calibre on the WebUI server. EPUBs support chapter selection.
3. In **Translation**, choose the source and target languages, model, and which chapters to translate when available. Start with a trial to check a few paragraphs. Trial output is saved separately from the full translation.
4. Start the translation or add books to **Queue and schedule**. Scheduled runs use the server's clock, support overnight windows, and resume from a checkpoint in the next window. Keep the WebUI and the selected model service available during scheduled runs.
5. Read or download the result from the library. In **Layout studio**, adjust typography, margins, and reading order for a bilingual EPUB, preview the changes, and export a new copy using the existing translation.

Translation options include a glossary, segmentation for long paragraphs, and source-first, translation-first, or translation-only output. The dashboard shows active jobs, and the translation workspace provides progress, logs, and run history.

**Import an existing translation.** Uploading `A_bilingual.epub` shows a link to Layout Studio. The library treats this filename as a bilingual edition and keeps it out of the source list. Remove the `_bilingual` suffix before uploading if you want to translate it as a source.

**Books with the same title.** Cache cleanup and deletion apply to the selected format. For example, `A.epub` and `A.txt` have separate progress and glossaries. New files use the full name, such as `.A.epub.progress.bin` and `.A.epub.glossary.json`. With a single matching source, Mollibrary continues using legacy files such as `.A.temp.bin` and `.A.terms.json`. When you upload a second format through the WebUI, the first book keeps its progress under the new names.

If an older library already contains multiple matching sources, shared legacy files are left unused. Deleting one source or importing another matching book moves those files to a hidden `.legacy-recovery-*` folder in the library for manual review. A failed export preserves the previous successful file.

### Use a book glossary with a local model

In **Translation**, select the local model and target language. For EPUBs, you can also select chapters. **Generate locally** samples up to 1,600 characters from the first 1,500 paragraphs in the selected range. It makes one request to the local model for up to 12 suggestions. If the model is offline, the request fails without contacting a cloud provider.

1. Check names, edit translations, and remove common words. Use **Review and edit** to add terms by hand. Cancel discards the draft.
2. Select **Save and enable**, then try a passage containing the names. Each translation request includes up to 12 matching pairs. The first match message in the log confirms that the terms were sent. Check the output to see whether the model used them.
3. For long books, select another chapter and generate again. Existing translations are kept. Each book has one glossary. Switching the target language disables an incompatible glossary.

Starting with **Use this book’s glossary** checked and no saved glossary runs a slower batch scan with the selected model. Use **Generate locally** first to review suggestions before translation.

### Resume a translation or restart it

Open the **original source** in Translation. Check the saved paragraph count, language, segmentation and chapters before selecting **Continue translation**. For example, a saved 160-character setting takes precedence over a new global default of 640.

- **Continue.** The workspace restores available settings. Use **Restore settings** to undo incompatible segmentation, language, strategy or chapter changes. Select the original model and provider yourself. The workspace does not change endpoints or restore credentials. Check older checkpoints manually when settings are missing. A partial translated file alone cannot resume a task.
- **Restart.** Choose **Start from the beginning** and confirm **Back up and restart**. The existing full translation and unfinished work are backed up separately. A backup failure cancels the restart. The full translation is replaced only after a new one is ready. Use a quick trial to compare settings without changing progress.
- **Recover.** In **Version history**, choose **Restore progress**, then return to Translation. Current unfinished work is backed up first. The source, full translation and current glossary stay unchanged. Use **Save progress** to add a named checkpoint. Each book keeps the latest 20 progress snapshots and 20 full translations separately. Progress ZIPs may contain source text, translations and custom prompts. Keep them private.
- **Move the library.** Copy the source together with its hidden checkpoint, settings (e.g. `.A.epub.resume.json`), glossary and any partial translation. Also copy `webui/runs/versions/` for version history. Restoring progress checks that the source still matches.

### Library index, versions and trash

Search by title, author, filename or language. The library shows 20 books per page and caches EPUB metadata and cover availability locally. Changes are picked up on refresh. **Rebuild index** rereads metadata for the entire library. The **Japanese** filter uses EPUB language tags.

- In **Version history**, save a snapshot of the full translation with an optional note, download it or restore it. The latest 20 snapshots are kept per source filename, including the extension. Restoring first backs up the current translation and leaves the source, checkpoint and other exports unchanged.
- **Move to trash** keeps the source together with its translations, checkpoints, glossary and version history. Undo immediately or inspect and restore the files from **Trash**. Restoration stops on filename conflicts. Items remain in the trash until you confirm permanent deletion.
- Back up the hidden library directory `.mollibrary/` and `webui/runs/versions/` together. The former contains the index and trash, and the latter holds snapshots and their ownership records.

### Japanese reading aids

Open **Japanese reading aids** in an EPUB or TXT book. Toggle **Hiragana readings** and **Loanword origins** separately. In a bilingual EPUB, choose the original or translated side. Export creates a complete copy and preserves existing ruby. TXT supports UTF-8 and CP932 with sections of 100 lines each.

- Offline preview uses UniDic Lite. To use a compatible UniDic version, set `MOLLIBRARY_UNIDIC_DIR` to the dictionary directory containing `sys.dic` before starting the service.
- In the translation glossary, enable **Japanese reading aids** to set a book-wide reading or original spelling for a source term. Saved readings apply to the original and the bilingual source side. Leave ambiguous words unset.
- **Review chapter locally** sends short excerpts to the local model to choose among candidates. Review up to 120 choices at a time and repeat if needed. On failure, the dictionary preview remains available. Export before leaving the page or changing editions. Existing ruby, confirmed terms and grammatical rules take precedence. Names and sound effects still need review.
- The local Index-Translate layered profile checks Japanese-to-Simplified-Chinese drafts for an isolated untranslated hiragana span inside Chinese prose. It retries the span once while keeping surrounding text intact. Cloud and custom prompts are unaffected.

Fugashi and UniDic-lite run locally without a translation model. Readings follow word boundaries and leave okurigana in place, so only 食 in 食べる gets タ. Loanword labels use dictionary entries and a small supplementary list, including [パン → pão](https://kotobank.jp/word/%E3%81%B1%E3%82%93-362590) and [コーヒー → koffie](https://kotobank.jp/word/%E7%8F%88%E7%90%B2-498320). Unmatched words stay unchanged. Names, ambiguous readings and origins can be inaccurate.

### Merge an English original and a published Chinese edition

Open **Library → Merge bilingual book → Automatic merge**. Upload or select both EPUBs, choose a quality level and display granularity, then try the first two chapters or merge the whole book. The workflow matches chapters and passages, reuses published text where supported, and translates recoverable gaps when a model is available. Unresolved passages retain the English original. Download the EPUB and a quality report with each passage's origins, or open the result in Layout Studio. Unfinished jobs resume from their latest saved chapter.

Install an embedding model in the WebUI's Python environment from the project root:

```sh
python -m pip install -r requirements-alignment.txt
python -m webui.local_llm.reference_setup                   # E5, about 135 MB
python -m webui.local_llm.reference_setup --model labse     # Optional LaBSE, about 488 MB
```

E5 is the default. High quality mode uses paragraph boundaries and a bounded model review for uncertain matches. Start a local translation model in Model Center for review and gap translation. If you have a local Ollama instruction model, setting `BBM_MERGE_REVIEW_MODEL` before starting WebUI uses it for semantic review. Keep **Local only** for offline use. Choosing a configured cloud profile explicitly sends the selected excerpts to that provider for review or translation. Embeddings still run locally. The existing assisted and manual modes are also available.

Layout Studio checks EPUB structure before export. It can also run [EPUBCheck](https://github.com/w3c/epubcheck) if the `epubcheck` command is available, or if `BBM_EPUBCHECK_JAR` points to an EPUBCheck JAR and Java is available. To export AZW3 or MOBI, make Calibre's `ebook-convert` available on the machine running the WebUI. EPUB export works independently of Calibre.

### Access from another device on Tailscale

1. Connect the server and the client to Tailscale. Start Mollibrary with the launcher from a terminal on the server.
2. Open the local WebUI at `http://127.0.0.1:8723/`, then select **Settings → Network → Enable Tailscale access**. Restart using the same launcher, or restart the WebUI service if you run it as a service.
3. On the client, open the Tailscale URL shown in Settings. From there, choose a model, upload a book, and translate in the WebUI.

This adds an HTTP listener on the server's Tailscale IPv4 address. Access is governed by your Tailscale rules, since Mollibrary has no separate sign-in. The local URL remains available and the setting is reused on later launches.

## Process a PDF

Upload the PDF in **Document processing** and choose the workflow by what you want to produce.

| Workflow | Use it for | Requirements | Output |
| --- | --- | --- | --- |
| **Text extraction / OCR** | Convert a PDF into a reflowable ebook. Extract the existing text layer or run local OCR on scanned content. | PyMuPDF. Enable OCR for pages without usable text. | EPUB or TXT. Calibre adds AZW3 and MOBI. |
| **Local vision translation (Index-Translate)** | Translate scanned pages directly with a local model. The model can also use the text layer where it is reliable. | PyMuPDF and a running Index-Translate 2B or 9B with its vision projector enabled. | Translation-only or bilingual EPUB. Calibre adds AZW3 and MOBI. |

**Text extraction / OCR.** Review and edit extracted text page by page, then rebuild the ebook from your saved corrections. If you want a separate book translation, send the resulting EPUB to the translation library. Optional AI proofreading is off by default.

**Local vision translation.** Enable vision when starting Index-Translate in **Model center**. In **Document processing**, switch to the vision workflow and wait for the model check to pass. Choose a target language and select **Try the first 5 pages**, or enter a range such as `15-17`. The numbers refer to physical PDF pages starting at 1. Leave the range blank to run the full PDF. Completed pages can be reused when you keep the same translation settings.

Use the page review screen to edit the Markdown translation, retry a page, or rebuild the ebook from saved results. You can send a bilingual result to **Layout studio**. Review representative pages for complex formulas, tables, illustrations, and poor scans before processing an entire book. Exported ebooks use reflowable text, so their layout can differ from the PDF.

See the [document processing guide](docs/document_processing.md) for parser options, storage, and troubleshooting.

## Model setup

The local launcher downloads checked GGUF weights and runs them with llama.cpp. The sizes below are approximate downloads in decimal GB and exclude llama.cpp and other dependencies. One set of Index-Translate weights can serve both text and vision when the matching projector is installed.

| Model | Text weights | With vision projector |
| --- | ---: | ---: |
| Hy-MT2 1.8B | 1.13 GB | — |
| TranslateGemma 4B | 2.49 GB | — |
| Hunyuan-MT 7B | 4.62 GB | — |
| Index-Translate 2B | 1.31 GB | 1.67 GB |
| Index-Translate 9B | 5.78 GB | 6.40 GB |

- **Devices.** CPU mode is available. On Windows and Linux x64, GPU acceleration uses Vulkan. On Apple Silicon it uses Metal.
- **Vulkan vision models.** The launcher can attempt full GPU offload when the selected device reports at least 4 GiB of free VRAM for 2B or 10 GiB for 9B. Below those thresholds it uses the model's default layer count. `BBM_LLM_NGL` overrides the layer count. Check the runtime status for the actual offload.
- **Cloud profiles.** Edit provider settings in **Model center** and choose the source for each job in **Translation**. The active cloud profile is also reflected in `config.json` for the CLI.

The default WebUI port is `8723` (`BBM_WEBUI_PORT`). The managed local model service prefers `8724` (`BBM_LLM_PORT`). Model downloads are cached under `webui/.llm-cache/` unless `BBM_LLM_CACHE` is set.

## Command line

Run these examples from the project root with the launcher's Python environment active. For book translation, set up a provider in `config.json` using the [example configuration](config.example.json).

```bash
# Translate a small sample before starting the book
python make_book.py --book_name book.epub --language zh-hans --test --test_num 10

# Convert a PDF with a text layer to EPUB
python make_ebook.py --pdf book.pdf --ocr off --formats epub

# Translate five PDF pages using the running local vision model
python make_ebook.py --pdf scan.pdf --doc-id my-scan --vlm --vlm-pages 1-5 --vlm-target zh-hans --formats epub
```

See the [CLI reference](docs/cmd.md), [language codes](docs/model_lang.md), and [prompt guide](docs/prompt.md). Use `python make_ebook.py --info` to check the installed PDF, OCR, and export tools.

## Data and privacy

Back up these paths if you plan to move your library or retain job history.

| Default location | Contents |
| --- | --- |
| `test_books/` | Source books, translations, layout versions, and hidden checkpoints and glossaries. |
| `doc_library/` | Source PDFs, document jobs, page results, and exports. |
| `webui/runs/`, `webui/schedule.json`, `webui/last_task.json` | Translation history, logs, scheduled jobs, and the last task's state. |
| `config.json`, `cloud_profiles.json`, `webui/local_model.json` | Provider and local model settings. Cloud API keys may be present in the first two files. |

OCR and managed local vision inference run on your machine. A remote provider receives selected source text when you use cloud translation or enable remote AI proofreading. The WebUI binds to loopback by default and has no built-in authentication. Put it behind access control if you make it reachable from other devices. See the [network notes](docs/reliability/PHASE_1_NETWORK.md).

## Development

The default Vue 3 frontend lives under `webui/frontend-next/`, and the backend uses FastAPI. See the [WebUI API overview](webui/README.md#主要-api), [document design](document_processing/DESIGN.md), and [document API contract](document_processing/CONTRACT.md).

Backend checks use `pytest`. From `webui/frontend-next/`, use `npm ci` to install frontend dependencies, `npm test` to run Vitest, `npm run typecheck` to check types, and `npm run build` to rebuild assets. Some integration tests require an external translation service, an OCR engine, or Calibre.

## License and credits

Mollibrary is distributed under the [MIT License](LICENSE) and retains the original copyright notice from [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker). The project uses [llama.cpp](https://github.com/ggml-org/llama.cpp), [EbookLib](https://github.com/aerkalov/ebooklib), [PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm), [RapidOCR](https://github.com/RapidAI/RapidOCR), and [Calibre](https://calibre-ebook.com/), with optional support for [Docling](https://github.com/docling-project/docling) and [EPUBCheck](https://github.com/w3c/epubcheck). Some WebUI design ideas came from [AstrBot](https://github.com/AstrBotDevs/AstrBot).

Use Mollibrary for public domain works or content you have permission to process. Read the [disclaimer](disclaimer.md) before use.
