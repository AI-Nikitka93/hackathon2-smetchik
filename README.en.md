# Smetchik — Engineering Documentation Parser (PDF → `answer.json`)

[![Release](https://img.shields.io/badge/release-v1.4.0-blue)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0)
[![Portable EXE](https://img.shields.io/badge/windows-portable%20EXE-2ea44f)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT%20(v1.3.0%20base)-green)](LICENSE)
[![Offline](https://img.shields.io/badge/mode-offline%20%C2%B7%20zero--LLM-success)](#performance--resources)
[![Tests](https://img.shields.io/badge/tests-147%20passed-brightgreen)](#running-tests)
[![Built with](https://img.shields.io/badge/built%20with-Gemini%20Helium-8E75B2)](#development)

[Русский](README.md) | **English**

Deterministic, offline pipeline for extracting structured tables from scanned GOST/SPDS engineering PDFs (Russian/Belarusian working documentation):
1. **Materials & equipment** from the Specification table (`materials`: `page`, `pos`, `name`, `mark`, `unit`, `qty`).
2. **Works & quantities** from the Bill of Quantities (`works`: `page`, `name`, `unit`, `qty`).

Zero LLMs/VLMs, zero cloud APIs, and zero outbound network calls at runtime.

<p align="center">
  <img src="docs/demo_overlay.png" alt="Synthetic GOST grid detection overlay (Bill of Quantities and Specification)" width="100%" />
</p>
<p align="center"><em><code>--debug-dir</code> overlay generated from the synthetic <code>demo_sample.pdf</code> attached to Release <a href="https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.2.0">v1.2.0</a> (no private contest PDFs are published).</em></p>

## Download `v1.4.0` Portable EXE (Windows 10/11 x64, No Python)

> **Status:** latest stable release (`Latest`). Verified across **273 real documents** (`228` corpus PDFs + `45` stressed files): **`0` new errors**, **`0` dropped rows**, **`0` PUA characters**, **`147 passed`**.

**[⬇ Download `Smetchik-1.4.0-win64-Portable.zip` (129.92 MiB)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/download/v1.4.0/Smetchik-1.4.0-win64-Portable.zip)** · [Release page `v1.4.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0) · [`.sha256`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/download/v1.4.0/Smetchik-1.4.0-win64-Portable.zip.sha256)

1. **Extract the entire archive** to a regular folder (e.g. `D:\Smetchik`) — do not launch `Smetchik.exe` from inside the ZIP.
2. Double-click **`Smetchik.exe`** — **no Python and no internet required** (all local models and dictionary assets are bundled, **`0 LLM/VLM`**, **`0 AGPL`**).
3. If Windows SmartScreen displays a warning (unsigned build), click **"More info" → "Run anyway"**.
4. **Key `v1.4.0` improvements:** **`1.5–8.8×`** faster on digital PDFs (**`1.63×`** average across the full corpus), **`8–33%`** faster on large A0/A1 drawings, **`365`** fixed OCR typos and `GOST`/`TU` prefixes while strictly preserving numbers and abbreviations, and **8 GB Low-Memory** profile (`−42.4%` PeakWS). *(Archive SHA-256: `a70eea83742e57fadce7f8d328ceb3109acbbb36363673cf2a38c48d32373871`.)*
5. **Source code access:** public `master` contains the open **`v1.3.0`** base codebase (MIT). `v1.4.0` ships as a compiled Portable Windows x64 package; full `v1.4.0` source code is hosted in private repository `AI-Nikitka93/smetchik-v140-private` (available to contest reviewers on request).

## Quick Start (Open `v1.3.0` Base From Source, Windows)

1. Install [Python 3.10+](https://www.python.org/downloads/) (check **"Add python.exe to PATH"** during setup).
2. Download and extract the source archive from [Release v1.3.0](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.3.0).
3. Double-click **`run_studio.bat`** — on first launch it automatically sets up the environment and downloads local OCR files (~31 MB), then opens **Smetchik Studio**: drop a PDF or photos → review extracted tables beside the scan → export Excel or `answer.json`. *(For JSON only without a window, double-click `run_smetchik.bat`.)*

## Prerequisites & Getting the Project

- **OS & CPU:** Windows 11 AMD64 (verified), Linux/macOS (same commands with `.venv/bin/python`; not verified in the Windows acceptance run). No GPU required.
- **Python 3.10+** (verified on Python `3.12.10`). On Windows, install from [python.org](https://www.python.org/downloads/) and check **"Add python.exe to PATH"**. Verify with `python --version` (or `python3 --version` on Linux/macOS).
- **Disk & RAM:** ~**321 MiB** on disk (runtime-only `.venv` ~`290 MiB` + models ~`31.13 MiB`; nearly **2× smaller** than v1.0.0 by dropping `pymupdf` and moving `scipy`/`pytest`/`pytesseract` into `requirements-dev.txt`). Pages are streamed one at a time.
- **Get the project (pick one):**
  - **GitHub Releases (`v1.3.0`):** download the portable EXE or source archive (synthetic `demo_sample.pdf` and `demo_sample_expected.json` are attached to [`v1.2.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.2.0)) from [Releases](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.3.0) and extract it.
  - **Git:** `git clone --branch v1.3.0 https://github.com/AI-Nikitka93/hackathon2-smetchik.git && cd hackathon2-smetchik`

## Installation

Create an isolated virtual environment `.venv` and install **runtime-only dependencies** (`pypdfium2`, `pypdf`, `opencv-python-headless`, `numpy`, `rapidocr`, `onnxruntime`, `Pillow` — **zero AGPL dependencies**):

```bash
# Linux/macOS:
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock

# Windows (PowerShell):
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
```

*(Install `requirements-dev.txt` for tests/`scorer.py`; install optional `requirements-openvino.txt` for `--backend openvino`, +~250 MiB.)*

Once while online, download the local ONNX models and dictionaries into `./models/` (**8 files**, ~**31.13 MiB**; all files are SHA-256 verified on download, and all 7 runtime files are re-verified on every `solve.py` run):

```bash
# Linux/macOS:
.venv/bin/python scripts/download_models.py

# Windows (PowerShell):
.venv\Scripts\python scripts/download_models.py
```

Saved files under `./models/`:
- `models/ch_PP-OCRv5_det_mobile.onnx` (~4.60 MiB, ModelScope `v3.9.2`) — PP-OCRv5 text line detector;
- `models/eslav_PP-OCRv5_rec_mobile.onnx` (~7.55 MiB, ModelScope `v3.9.2`) — primary East Slavic (Cyrillic/Latin) recognizer;
- `models/ppocrv5_eslav_dict.txt` (~1.62 KiB, ModelScope `v3.9.2`) — PP-OCRv5 character dictionary (SHA-256 verified);
- `models/ch_ppocr_mobile_v2.0_cls_mobile.onnx` (~0.56 MiB, `rapidocr` bundle or ModelScope `v3.9.2`) — line orientation classifier;
- `models/cyr_PP-OCRv6_small_rec.onnx` (~11.94 MiB, Apache-2.0, HuggingFace `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx` @ `38d4ce34`) — secondary single-line Cyrillic mark recognizer;
- `models/ppocrv6_cyr_dict.yml` (~6.72 KiB, HuggingFace @ `38d4ce34`) — source YAML dictionary for PP-OCRv6 (SHA-256 verified on download/extraction);
- `models/ppocrv6_cyr_dict.txt` (~2.72 KiB, LF) — extracted dictionary (850 chars, SHA-256 verified);
- `models/PP-LCNet_x1_0_doc_ori.onnx` (~6.47 MiB, Apache-2.0, HuggingFace `PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx` @ `7330ab70`) — fast page orientation classifier (`0/90/180/270°`, ~7 ms/page).

Optional:
- **Tesseract OCR** (`rus`, `eng`) is **disabled by default** for cross-machine determinism (opt in with `--use-tesseract`). Superscripts (`м²`/`м³`) are recovered purely via local RapidOCR.
- Once downloaded, `./models/` is completely self-contained — no internet access is required at runtime.

## Usage

### Desktop Workbench — Smetchik Studio (Offline)

For side-by-side verification of detected table overlays on PDF/image pages, inline cell editing, and Excel export, launch **`run_studio.bat`** (Windows; automatically bootstraps `.venv`, runtime dependencies, and SHA-256 verified models on first run) or run:

```bash
# Linux/macOS:
.venv/bin/python scripts/studio_app.py

# Windows (PowerShell):
.venv\Scripts\python scripts/studio_app.py
```

- **Zero extra dependencies** — both the local server (`scripts/studio_app.py`) and native `.xlsx`/CSV exporter (`scripts/xlsx_export.py`) use pure Python stdlib and bind strictly to `127.0.0.1`.
- **Studio v1.3.0 features:** everything in `v1.2.0` (PDF/photo/batch up to 200 sheets, side-by-side `1280×800` review, **"Требуют ввода"**, `Undo/Redo`, price CSV import, formula-ready Excel `.xlsx`, Belarus NRR-2022 road-construction support) **plus:** partial-price consistency across UI/XLSX/CSV (including compact `SUM` ranges for `>40` rows), unified `export_valid_units()`, cookie-only `/artifacts/` auth (no `?token=` in `img[src]`), dark-mode WCAG AA contrast fixes, streaming uploads & photo-batch pixel budget, concurrent export semaphore (`429`), pre-render PDFium cap for **8 GB RAM**, and live `lowMem` prefs refresh. *(Technical details: `150 MiB` batch cap with `--independent-pages`, cached `<v>` formula values, `beforeunload` + confirm, RFC-4180 CSV, light/dark theme, strict CSP nonce & port-bound `Host`, `Escape` menu close, and `prefers-reduced-motion`.)*
- **Reference output preserved:** Studio spawns `solve.py` in a separate process and leaves the contest PDF `answer.json` byte-for-byte identical.

### 1-Click Launch (Windows, no terminal required)

Double-click **`run_smetchik.bat`** in the project root to pick a PDF via the standard Windows file dialog (auto-creates `.venv`, installs dependencies, and downloads models on first run). The resulting `<name>_answer.json` is saved next to the PDF and highlighted in Explorer.

### Command Line

One command — PDF in, `answer.json` out (always invoke the Python binary inside `.venv`):

```bash
# Linux/macOS:
.venv/bin/python solve.py document.pdf answer.json

# Windows (PowerShell):
.venv\Scripts\python solve.py document.pdf answer.json
```

*(Quote paths containing spaces or Cyrillic characters.)*

> **Important:** `output_json` **must not** point to the same file as `input_pdf` (the CLI exits with code `2` before loading models). `answer.json` is written atomically via a temporary file (UTF-8, LF). Without `-v`, a successful run prints one confirmation line: `Saved <path> (X materials, Y works)`.

Flags:
- `--models-dir <path>` — path to local ONNX models directory (default: `./models`; SHA-256 checked automatically);
- `--threads <N>` — ONNX Runtime / OpenVINO and BLAS/OMP thread count (`>= 1`, default: `1` for strict determinism);
- `--backend {onnxruntime,openvino}` — OCR inference backend (default: `onnxruntime`; `openvino` requires `requirements-openvino.txt`);
- `--low-mem {auto,on,off}` — memory profile for 8 GB PCs (`auto` by default);
- `--dpi <N>` — fallback render DPI for vector/rotated PDF pages (`50..600`, default: `250`);
- `--use-tesseract` — enable optional Tesseract OCR fallback (off by default);
- `--independent-pages` — process each sheet independently (no cross-page state carry-over or document-wide mark consensus; useful for unrelated image batches);
- `--debug-dir <path>` — writes Unicode-safe PNG table-grid overlays, extracted cell JSONs, and page summary; cleans prior artifacts **only** if listed in the `.smetchik_debug` manifest (written in `finally` even if aborted);
- `-v` — verbose per-page progress log (also prints full traceback on error);
- `--version` — print version (`smetchik 1.3.0`).

**Exit codes:** `0` — success; `1` — PDF/model/runtime error; `2` — invalid CLI arguments (bad `--dpi`/`--threads`, directory instead of file, same input/output path).

### Sample Output (`answer.json`)

```json
{
  "materials": [
    {
      "page": 8,
      "pos": "1.1",
      "name": "Кабель оптический",
      "mark": "ОКЛ-8",
      "unit": "км",
      "qty": 0.5
    }
  ],
  "works": [
    {
      "page": 5,
      "name": "Прокладка кабеля в трубе",
      "unit": "км",
      "qty": 0.5
    }
  ]
}
```

## Running Tests

```bash
# Linux/macOS:
.venv/bin/python -m pytest tests/ -v

# Windows (PowerShell, avoids WinError 5 on %TEMP%\pytest-of-*):
.venv\Scripts\python -m pytest tests/ --basetemp .pytest_tmp -v
```

Expected: **`99 passed`** on the open `v1.3.0` base (**`147 passed`** on the `v1.4.0` build, exit code `0`).

## Performance & Resources

- **Benchmark host:** AMD Ryzen 9 9950X3D 16-Core Processor, 93.4 GB RAM (CPU only, no GPU).
- **Disk & memory:** **`321.0 MiB`** on disk (runtime-only `.venv` `289.89 MiB` + `./models/` `31.13 MiB`, **`-45.9%`** vs v1.0.0 `593.8 MiB`); peak RAM on the 9-page scan is **`1550.5 MiB`** (`-115.2 MiB` vs v1.0.0 `1665.7 MiB`). Safety caps: `500` pages, `120_000_000` pixels/page, `100 MiB` max native embedded image.
- **9-page contest PDF (every configuration produced byte-identical `answer.json`, `21 materials`, `51 works`, `SHA256: 281AA4D66C270480F7F147AF9E750576DE8390CA53A04AF8D344FBFC8A0E40C5`, LF):**
  - `onnxruntime --threads 1` (default): **`36.50 s`** (`1.40×` faster than v1.0.0 `51.25 s`), Peak RAM `1550.5 MiB`;
  - `onnxruntime --threads 4 --low-mem off` (`.venv`, fresh v1.3.0 run): **`24.99 s`**, PeakWS **`1558.8 MiB`** (exact `SHA256`);
  - `onnxruntime --threads 4 --low-mem on` (`.venv`, 8 GB Low-Memory): **`17.53 s`**, PeakWS **`897.1 MiB`** (**`−42.4%`**, `21M/51W`, identical quantities & units; minor OCR character diffs possible in text);
  - `Smetchik.exe --threads 4 --low-mem off` (portable): **`25.66 s`**, PeakWS **`1564.4 MiB`** (exact `SHA256`);
  - `Smetchik.exe --threads 4 --low-mem on` (portable, 8 GB Low-Memory): **`21.14 s`**, PeakWS **`901.7 MiB`** (**`−42.4%`**, `21M/51W`);
  - `onnxruntime --threads 8`: **`16.33 s`** (`3.14×`), Peak RAM `1560.4 MiB`;
  - `openvino --threads 1` (optional `requirements-openvino.txt`, `.venv` `531.4 MiB`): **`18.86 s`** (`2.72×`), Peak RAM `2702.6 MiB`;
  - `openvino --threads 4`: **`10.99 s`** (`4.66×`), Peak RAM `2804.2 MiB`.
- **Offline & zero-LLM:** verified by `test_offline_socket_guard`, `test_full_e2e_offline_socket_guard`, and `test_e2e_offline_sys_audithook` (`blocked == []`). Documents never leave your machine.

## Project History

From the initial prototype (`124–131 s` on 1 thread) to the compiled **`v1.4.0` Windows Portable EXE**, verified across **273 real documents** with **`147` automated tests** (full changelog in **[CHANGELOG.md](CHANGELOG.md)**):

| Version | Date | Disk / Archive | Speed / Time | Peak RAM | Tests | Headline milestone |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| **[`v1.4.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0)** *(Latest)* | 2026‑12‑23 | `129.92 MiB` *(ZIP)* | `1.5–8.8×` *(digital)* · `1.63×` *(corpus)* | **`−42.4%`** *(8 GB)* | **`147`** | Compiled Portable EXE, **273/273 docs**, `365` typo/`GOST` fixes |
| [`v1.3.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.3.0) *(open base)* | 2026‑12‑22 | `124.50 MiB` *(ZIP)* | `25.66 s` · `21.14 s` *(8 GB)* | **`901.7 MiB`** | `99` | First Portable EXE, 8 GB Low-RAM profile, Slice A/B |
| [`v1.2.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.2.0) | 2026‑12‑21 | `321.0 MiB` *(`.venv`)* | `25.64 s` | `1550.5 MiB` | `93` | 62 Belarus NRR-2022 PDFs, stamps/shadows, `1280×800` UI |
| [`v1.1.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.1.0) | 2026‑12‑21 | `321.0 MiB` *(−45.9%)* | `25.64 s` *(16.33 s @ 8t)* | `1550.5 MiB` | `83` | Removed `pymupdf` (`AGPL-3.0`), `PP-LCNet`, `OpenVINO` |
| [`v1.0.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.0.0) | 2026‑12‑21 | `593.8 MiB` *(`.venv`)* | `51.25 s` *(1 thread)* | `1665.7 MiB` | `77` | 100% offline PDF/image → `answer.json`, Smetchik Studio |

## Updating & Uninstalling

- **Update:** run `git pull` (or extract the latest release), then re-run `.venv/bin/python -m pip install -r requirements.lock` and `.venv/bin/python scripts/download_models.py` (`.venv\Scripts\python` on Windows).
- **Uninstall:** delete the project folder (including `.venv/`, `models/`, `.pytest_tmp/`). No registry keys, services, or hidden user data are created.

## Troubleshooting

- **`No module named 'cv2'`** — you invoked system `python` instead of `.venv`. Use `.venv\Scripts\python solve.py ...` (Windows) or `.venv/bin/python solve.py ...` (Linux/macOS).
- **`python` not found** — install Python 3.10+ with "Add python.exe to PATH" (on Windows `py -3 -m venv .venv` also works).
- **`PDF is encrypted / password-protected`** — remove the PDF password before running.
- **`exceeds 120000000 pixels`** — the page is too large for the chosen DPI; lower `--dpi` (e.g. `--dpi 150`).
- **`Missing local OCR model files` / `SHA-256 mismatch`** — re-run `scripts/download_models.py` while online.
- **Download failure from `modelscope.cn` / `huggingface.co`** — check network access, `HTTPS_PROXY`, or firewall rules and retry `scripts/download_models.py`.
- **`WinError 5` running `pytest` on Windows** — pass `--basetemp .pytest_tmp`.

## Licenses

- Project source code: **[MIT License](LICENSE)**.
- Third-party dependencies & OCR models: see **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**. In `v1.1.0`, **`pymupdf` (`AGPL-3.0`) has been completely removed** and replaced with permissive **`pypdfium2` (`BSD-3-Clause` / `Apache-2.0`) + `pypdf` (`BSD-3-Clause`)**. All OCR models are licensed under **Apache-2.0**.

## Development

- Built end-to-end with **Gemini Helium** *(development-time only; the shipped application runs **100% offline with zero LLM or network calls**)*.
