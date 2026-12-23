# Сметчик — разбор рабочей документации (PDF → `answer.json`)

[![Release](https://img.shields.io/badge/release-v1.4.0-blue)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0)
[![Portable EXE](https://img.shields.io/badge/windows-portable%20EXE-2ea44f)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT%20(v1.3.0%20base)-green)](LICENSE)
[![Offline](https://img.shields.io/badge/mode-offline%20%C2%B7%20zero--LLM-success)](#время-и-ресурсы)
[![Tests](https://img.shields.io/badge/tests-147%20passed-brightgreen)](#запуск-тестов)
[![Built with](https://img.shields.io/badge/built%20with-Gemini%20Helium-8E75B2)](#разработка)

**Русский** | [English](README.en.md)

Детерминированный офлайн-конвейер для извлечения:
1. **Материалов и оборудования** по спецификации (`materials`: `page`, `pos`, `name`, `mark`, `unit`, `qty`).
2. **Объёмов работ** по ведомости объёмов работ (`works`: `page`, `name`, `unit`, `qty`).

Без LLM/VLM, без облачных API и без обращений в сеть во время работы.

<p align="center">
  <img src="docs/demo_overlay.png" alt="Синтетический пример детекции сетки ГОСТ (ведомость объёмов работ и спецификация)" width="100%" />
</p>
<p align="center"><em>Визуальный оверлей <code>--debug-dir</code> на синтетическом примере <code>demo_sample.pdf</code> из релиза <a href="https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.2.0">v1.2.0</a> (конкурсный документ не публикуется).</em></p>

## Скачать `v1.4.0` Portable EXE (Windows 10/11 x64, без Python)

> **Статус:** актуальный стабильный релиз (`Latest`). Проверено на **273 реальных документах** (`228` PDF корпуса + `45` стресс-файлов): **`0` новых ошибок**, **`0` потерь строк**, **`0` PUA-символов**, **`147 passed`**.

**[⬇ Скачать `Smetchik-1.4.0-win64-Portable.zip` (129.92 MiB)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/download/v1.4.0/Smetchik-1.4.0-win64-Portable.zip)** · [Страница релиза `v1.4.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0) · [`.sha256`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/download/v1.4.0/Smetchik-1.4.0-win64-Portable.zip.sha256)

1. **Полностью распакуйте архив** в обычную папку (например, `D:\Smetchik`) — не запускайте `Smetchik.exe` прямо из ZIP.
2. Запустите **`Smetchik.exe`** двойным кликом — Python и интернет **не нужны** (все локальные модели и словарные данные уже встроены, **`0 LLM/VLM`**, **`0 AGPL`**).
3. Если Windows SmartScreen покажет предупреждение (сборка без платного EV/OV-сертификата), нажмите **«Подробнее» → «Выполнить в любом случае»**.
4. **Ключевые улучшения `v1.4.0`:** ускорение **`1.5–8.8×`** на цифровых PDF (**`1.63×`** в среднем по корпусу), на **`8–33%`** быстрее на крупных чертежах A0/A1, **`365`** исправленных опечаток и префиксов `ГОСТ` / `ТУ` без искажения цифр и сокращений, профиль **«Экономный (8 ГБ ОЗУ)»** (`−42.4%` пиковой памяти). *(SHA-256 архива: `a70eea83742e57fadce7f8d328ceb3109acbbb36363673cf2a38c48d32373871`.)*
5. **О доступе к исходному коду:** в публичной ветке `master` размещена открытая база **`v1.3.0`** (MIT). Актуальная **`v1.4.0`** поставляется как скомпилированный Portable-пакет для Windows x64; полный исходный код `v1.4.0` хранится в закрытом репозитории `AI-Nikitka93/smetchik-v140-private` и предоставляется членам жюри по запросу.

## Быстрый старт (открытая база `v1.3.0` из исходников, Windows)

1. Установите [Python 3.10+](https://www.python.org/downloads/) (при установке поставьте галочку **«Add python.exe to PATH»**).
2. Скачайте и распакуйте ZIP-архив исходников из [релиза v1.3.0](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.3.0).
3. Дважды кликните **`run_studio.bat`** — при первом запуске программа сама подготовит окружение и скачает локальные файлы распознавания (~31 МБ), после чего откроется окно **Сметчик Studio**: перетащите PDF или фото → сверьте таблицы рядом со сканом → скачайте готовый Excel или `answer.json`. *(Если нужен только JSON без окна — дважды кликните `run_smetchik.bat`.)*

## Предварительные требования и получение проекта

- **ОС и CPU:** Windows 11 AMD64 (проверено), Linux/macOS (поддерживаются по тем же командам, в приёмочном аудите на них не проверялись). GPU не требуется.
- **Python 3.10+** (проверено на Python `3.12.10`). На Windows скачайте официальный установщик с [python.org](https://www.python.org/downloads/) и при установке отметьте **«Add python.exe to PATH»**. Проверить установку: `python --version` (или `python3 --version` на Linux/macOS).
- **Диск и память:** ~**321 MiB** на диске (чистый runtime `.venv` ~`290 MiB` + модели ~`31.13 MiB`; почти в **2× меньше** v1.0.0 за счёт отказа от `pymupdf` и выноса `scipy`/`pytest`/`pytesseract` в `requirements-dev.txt`). Страницы читаются потоково по одной.
- **Получение проекта (выберите один способ):**
  - **GitHub Releases (`v1.3.0`):** скачайте портативный EXE или архив исходников (синтетический пример `demo_sample.pdf` и `demo_sample_expected.json` доступны в [`v1.2.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.2.0)) со страницы [Releases](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.3.0) и распакуйте.
  - **Git:** `git clone --branch v1.3.0 https://github.com/AI-Nikitka93/hackathon2-smetchik.git` и перейдите в папку проекта (`cd hackathon2-smetchik`).

## Установка

Создайте изолированное виртуальное окружение `.venv` и установите **только runtime-зависимости** (`pypdfium2`, `pypdf`, `opencv-python-headless`, `numpy`, `rapidocr`, `onnxruntime`, `Pillow` — **0 AGPL-зависимостей**):

```bash
# Linux/macOS:
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock

# Windows (PowerShell):
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
```

*(Для запуска тестов и `scorer.py` поставьте `requirements-dev.txt`; для опционального CPU-ускорителя `--backend openvino` — `requirements-openvino.txt`, +~250 MiB к `.venv`.)*

Один раз при наличии интернета скачайте локальные ONNX-модели и словари в папку `./models/` (**8 файлов**, ~**31.13 MiB**; все файлы проверяются по SHA-256 при загрузке, а 7 рабочих файлов — при каждом запуске `solve.py`):

```bash
# Linux/macOS:
.venv/bin/python scripts/download_models.py

# Windows (PowerShell):
.venv\Scripts\python scripts/download_models.py
```

В папке `./models/` будут сохранены 8 файлов:
- `models/ch_PP-OCRv5_det_mobile.onnx` (~4.60 MiB, ModelScope `v3.9.2`) — детектор строк PP-OCRv5;
- `models/eslav_PP-OCRv5_rec_mobile.onnx` (~7.55 MiB, ModelScope `v3.9.2`) — основной распознаватель кириллицы/латиницы (East Slavic PP-OCRv5);
- `models/ppocrv5_eslav_dict.txt` (~1.62 KiB, ModelScope `v3.9.2`) — словарь символов PP-OCRv5 (SHA-256 проверяется);
- `models/ch_ppocr_mobile_v2.0_cls_mobile.onnx` (~0.56 MiB, `rapidocr` bundle или ModelScope `v3.9.2`) — классификатор ориентации строки;
- `models/cyr_PP-OCRv6_small_rec.onnx` (~11.94 MiB, Apache 2.0, HuggingFace `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx` @ `38d4ce34`) — вторичный распознаватель однострочных кириллических инженерных марок;
- `models/ppocrv6_cyr_dict.yml` (~6.72 KiB, HuggingFace @ `38d4ce34`) — исходный файл словаря PP-OCRv6 (SHA-256 проверяется при загрузке/извлечении);
- `models/ppocrv6_cyr_dict.txt` (~2.72 KiB, LF) — извлечённый из `.yml` словарь (850 символов, SHA-256 проверяется);
- `models/PP-LCNet_x1_0_doc_ori.onnx` (~6.47 MiB, Apache 2.0, HuggingFace `PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx` @ `7330ab70`) — быстрый классификатор ориентации листа (`0/90/180/270°`, ~7 мс/лист вместо эвристики).

Опционально:
- **Tesseract OCR** (`rus`, `eng`) — **выключен по умолчанию** для 100% кросс-машинного детерминизма (включается явно флагом `--use-tesseract`). Все надстрочные степени (`м²`/`м³`) восстанавливаются встроенным локальным RapidOCR без Tesseract.
- После загрузки моделей папка `./models/` полностью автономна — интернет при запуске не нужен.

## Запуск

### Графический интерфейс — Сметчик Studio (офлайн)

Для визуальной сверки распознанных таблиц поверх страниц PDF/изображений, правки ячеек и выгрузки в Excel запустите локальное приложение **`run_studio.bat`** (Windows; при первом запуске автоматически подготовит `.venv`, runtime-зависимости и модели с проверкой SHA-256) или кросс-платформенно:

```bash
# Linux/macOS:
.venv/bin/python scripts/studio_app.py

# Windows (PowerShell):
.venv\Scripts\python scripts/studio_app.py
```

- **0 новых зависимостей** — сервер (`scripts/studio_app.py`) и экспорт в `.xlsx`/CSV (`scripts/xlsx_export.py`) написаны на чистом stdlib Python и работают строго локально на `127.0.0.1`.
- **Возможности Studio v1.3.0:** всё из `v1.2.0` (загрузка PDF/фото/пачек до 200 листов, сверка рядом со сканом под `1280×800`, «Требуют ввода», `Undo/Redo`, прайсы CSV, экспорт Excel `.xlsx` с формулами, поддержка дорожных смет РБ НРР-2022) **плюс:** согласованность частичных цен в UI/XLSX/CSV (включая компактные диапазоны `SUM` для `>40` строк), единый список `export_valid_units()`, cookie-авторизация для `/artifacts/` (без `?token=` в `img[src]`), улучшенный контраст тёмной темы (WCAG AA), потоковый приём файлов/пачек с бюджетом пикселей, семафор параллельного экспорта (`429`), пре-рендер ограничение PDFium в режиме **8 ГБ ОЗУ** и живое применение `lowMem` из настроек. *(Тех. детали: лимит пакета `150 MiB` с `--independent-pages`, кэшированные значения `<v>` у формул, `beforeunload` + confirm, RFC-4180, светлая/тёмная тема, строгий CSP nonce и `Host` с портом, `Escape` для меню и `prefers-reduced-motion`.)*
- **Эталонный `answer.json` неизменен:** Studio запускает `solve.py` отдельным процессом и не подменяет автоматический вывод на конкурсном PDF.

### В 1 клик (Windows, без командной строки)

Дважды кликните **`run_smetchik.bat`** в папке проекта — откроется обычное окно выбора PDF-файла (при первом запуске автоматически создастся `.venv`, установятся библиотеки и скачаются модели). Готовый `<имя>_answer.json` появится рядом с PDF и откроется в Проводнике.

### Через терминал

Одна команда — PDF на входе, `answer.json` на выходе (используйте Python из созданного `.venv`):

```bash
# Linux/macOS:
.venv/bin/python solve.py документ.pdf answer.json

# Windows (PowerShell):
.venv\Scripts\python solve.py документ.pdf answer.json
```

*(Пути с пробелами или кириллицей заключайте в кавычки `"..."`.)*

> **Важно:** путь `output_json` **не должен совпадать** с `input_pdf` (CLI откажется перезаписывать исходник с кодом `2`). Запись `answer.json` выполняется атомарно через временный файл (UTF-8, LF). По завершении без `-v` выводится одна строка `Saved <path> (X materials, Y works)`.

Дополнительные флаги:
- `--models-dir <path>` — путь к папке с локальными моделями (по умолчанию `./models`; контрольные суммы SHA-256 проверяются автоматически);
- `--threads <N>` — число потоков ONNX Runtime / OpenVINO и BLAS/OMP (`>= 1`, по умолчанию `1` для строгого детерминизма);
- `--backend {onnxruntime,openvino}` — бэкенд инференса OCR (по умолчанию `onnxruntime`; `openvino` требует `requirements-openvino.txt`);
- `--low-mem {auto,on,off}` — профиль памяти для ПК с 8 ГБ ОЗУ (`auto` по умолчанию);
- `--dpi <N>` — DPI рендера для векторных/повёрнутых страниц PDF (`50..600`, по умолчанию `250`);
- `--use-tesseract` — включить опциональный fallback на Tesseract (по умолчанию выключен);
- `--independent-pages` — обрабатывать каждый лист независимо (без межстраничного переноса состояния и общего консенсуса марок; удобно для пачки разрозненных фото);
- `--debug-dir <path>` — сохраняет оверлеи сеток таблиц (`PNG`, с поддержкой Unicode/кириллических путей), распознанные ячейки и сводку по страницам; очистка старых артефактов выполняется только в папке, отмеченной файлом `.smetchik_debug` (манифест записывается даже при прерывании);
- `-v` — подробный лог по каждой странице (при ошибке также выводит полный traceback);
- `--version` — вывести версию (`smetchik 1.3.0`).

**Коды возврата:** `0` — успех; `1` — ошибка обработки PDF/моделей/runtime; `2` — ошибка аргументов командной строки (недопустимый `--dpi`/`--threads`, директория вместо файла, совпадение входа и выхода).

### Пример результата (`answer.json`)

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

## Запуск тестов

```bash
# Linux/macOS:
.venv/bin/python -m pytest tests/ -v

# Windows (PowerShell, во избежание WinError 5 на %TEMP%\pytest-of-*):
.venv\Scripts\python -m pytest tests/ --basetemp .pytest_tmp -v
```

Ожидаемый результат: **`99 passed`** в открытой базе `v1.3.0` (**`147 passed`** в сборке `v1.4.0`, код возврата `0`).

## Время и ресурсы

- **Оборудование замера:** AMD Ryzen 9 9950X3D 16-Core Processor, 93.4 GB RAM (CPU only, без GPU).
- **Диск и память:** **`321.0 MiB`** на диске (чистый runtime `.venv` `289.89 MiB` + `./models/` `31.13 MiB`, **`-45.9%`** к v1.0.0 `593.8 MiB`); пик RAM на 9-стр. скане — **`1550.5 MiB`** (`-115.2 MiB` к v1.0.0 `1665.7 MiB`). Лимиты безопасности: до `500` страниц, `120 000 000` пикселей/лист, `100 MiB` на встроенное изображение.
- **Прогон на выданном 9-страничном PDF (все варианты дали побайтово идентичный `answer.json`, `21 materials`, `51 works`, `SHA256: 281AA4D66C270480F7F147AF9E750576DE8390CA53A04AF8D344FBFC8A0E40C5`, LF):**
  - `onnxruntime --threads 1` (default): **`36.50 s`** (`1.40×` быстрее v1.0.0 `51.25 s`), Peak RAM `1550.5 MiB`;
  - `onnxruntime --threads 4 --low-mem off` (`.venv`, свежий прогон v1.3.0): **`24.99 s`**, PeakWS **`1558.8 MiB`** (точный `SHA256`);
  - `onnxruntime --threads 4 --low-mem on` (`.venv`, экономный 8 ГБ): **`17.53 s`**, PeakWS **`897.1 MiB`** (**`−42.4%`**, `21M/51W`, все количества и ед. изм. совпадают; возможны единичные различия букв в тексте OCR);
  - `Smetchik.exe --threads 4 --low-mem off` (portable): **`25.66 s`**, PeakWS **`1564.4 MiB`** (точный `SHA256`);
  - `Smetchik.exe --threads 4 --low-mem on` (portable, экономный 8 ГБ): **`21.14 s`**, PeakWS **`901.7 MiB`** (**`−42.4%`**, `21M/51W`);
  - `onnxruntime --threads 8`: **`16.33 s`** (`3.14×`), Peak RAM `1560.4 MiB`;
  - `openvino --threads 1` (опциональный `requirements-openvino.txt`, `.venv` `531.4 MiB`): **`18.86 s`** (`2.72×`), Peak RAM `2702.6 MiB`;
  - `openvino --threads 4`: **`10.99 s`** (`4.66×`), Peak RAM `2804.2 MiB`.
- **Сеть и LLM:** не используются (подтверждено тестами `test_offline_socket_guard`, `test_full_e2e_offline_socket_guard` и `test_e2e_offline_sys_audithook`). Документ не покидает машину.

## История проекта

Путь от первого прототипа (`124–131 s` на 1 потоке) до скомпилированного портативного **Windows EXE `v1.4.0`**, проверенного на **273 реальных документах**, с **`147` автотестами** (полный журнал — в **[CHANGELOG.md](CHANGELOG.md)**):

| Версия | Дата | Диск / Архив | Скорость / Время | Пик ОЗУ | Тесты | Ключевой результат |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| **[`v1.4.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.4.0)** *(Latest)* | 2026‑12‑23 | `129.92 MiB` *(ZIP)* | `1.5–8.8×` *(цифр. PDF)* · `1.63×` *(корпус)* | **`−42.4%`** *(8 ГБ)* | **`147`** | Нативный Portable EXE, **273/273 док.**, `365` испр. опечаток/`ГОСТ` |
| [`v1.3.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.3.0) *(open base)* | 2026‑12‑22 | `124.50 MiB` *(ZIP)* | `25.66 s` · `21.14 s` *(8 ГБ)* | **`901.7 MiB`** | `99` | Первый Portable EXE, профиль 8 ГБ ОЗУ, Slice A/B |
| [`v1.2.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.2.0) | 2026‑12‑21 | `321.0 MiB` *(`.venv`)* | `25.64 s` | `1550.5 MiB` | `93` | 62 сборника НРР-2022 РБ, печати/тени, `1280×800` UI |
| [`v1.1.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.1.0) | 2026‑12‑21 | `321.0 MiB` *(−45.9%)* | `25.64 s` *(16.33 s @ 8t)* | `1550.5 MiB` | `83` | Удалён `pymupdf` (`AGPL-3.0`), `PP-LCNet`, `OpenVINO` |
| [`v1.0.0`](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.0.0) | 2026‑12‑21 | `593.8 MiB` *(`.venv`)* | `51.25 s` *(1 поток)* | `1665.7 MiB` | `77` | 100% офлайн PDF/фото → `answer.json`, Smetchik Studio |

## Обновление и удаление

- **Обновление:** выполните `git pull` (или распакуйте новый релиз поверх), затем повторите `.venv/bin/python -m pip install -r requirements.lock` и `.venv/bin/python scripts/download_models.py` (на Windows — `.venv\Scripts\python`).
- **Полное удаление:** удалите папку проекта (включая `.venv/`, `models/`, `.pytest_tmp/`). Программа не пишет в реестр ОС, не создаёт служб и не хранит скрытых пользовательских данных.

## Решение частых проблем (Troubleshooting)

- **`No module named 'cv2'`** — запущен системный `python` вместо виртуального окружения. Используйте `.venv\Scripts\python solve.py ...` (Windows) или `.venv/bin/python solve.py ...` (Linux/macOS).
- **`python` не найден** — установите Python 3.10+ с галочкой «Add python.exe to PATH» (на Windows также работает `py -3 -m venv .venv`).
- **`PDF is encrypted / password-protected`** — снимите пароль с PDF перед обработкой.
- **`exceeds 120000000 pixels`** — лист слишком велик для выбранного DPI; уменьшите `--dpi` (например, `--dpi 150`).
- **`Missing local OCR model files` / `SHA-256 mismatch`** — повторно выполните `scripts/download_models.py` при наличии интернета.
- **Ошибка скачивания с `modelscope.cn` / `huggingface.co`** — проверьте сеть, прокси (`HTTPS_PROXY`) или корпоративный файрвол и повторите `scripts/download_models.py`.
- **`WinError 5` при запуске `pytest` на Windows** — добавьте флаг `--basetemp .pytest_tmp`.

## Лицензии

- Исходный код данного проекта: **[MIT License](LICENSE)**.
- Сторонние зависимости и веса моделей: см. **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**. В `v1.1.0` зависимость **`pymupdf` (`AGPL-3.0`) полностью удалена** и заменена на пермиссивную связку **`pypdfium2` (`BSD-3-Clause` / `Apache-2.0`) + `pypdf` (`BSD-3-Clause`)**. Все OCR-модели распространяются под **Apache-2.0**.

## Разработка

- Проект полностью разработан с использованием модели **Gemini Helium** *(только на этапе разработки; сама программа работает **100% офлайн, без LLM и без обращений в сеть**)*.
