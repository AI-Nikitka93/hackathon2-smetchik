# Сметчик — разбор рабочей документации (PDF → `answer.json`)

[![Release](https://img.shields.io/badge/release-v1.0.0-blue)](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.0.0)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Offline](https://img.shields.io/badge/mode-offline%20%C2%B7%20zero--LLM-success)](#время-и-ресурсы)
[![Tests](https://img.shields.io/badge/tests-77%20passed-brightgreen)](#запуск-тестов)
[![Built with](https://img.shields.io/badge/built%20with-Gemini%20Helium-8E75B2)](#разработка)

**Русский** | [English](README.en.md)

Детерминированный офлайн-конвейер для извлечения:
1. **Материалов и оборудования** по спецификации (`materials`: `page`, `pos`, `name`, `mark`, `unit`, `qty`).
2. **Объёмов работ** по ведомости объёмов работ (`works`: `page`, `name`, `unit`, `qty`).

Без LLM/VLM, без облачных API и без обращений в сеть во время работы.

<p align="center">
  <img src="docs/demo_overlay.png" alt="Синтетический пример детекции сетки ГОСТ (ведомость объёмов работ и спецификация)" width="100%" />
</p>
<p align="center"><em>Визуальный оверлей <code>--debug-dir</code> на синтетическом примере <code>demo_sample.pdf</code> из релиза <a href="https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.0.0">v1.0.0</a> (конкурсный документ не публикуется).</em></p>

## Предварительные требования и получение проекта

- **ОС и CPU:** Windows 11 AMD64 (проверено), Linux/macOS (поддерживаются по тем же командам, в приёмочном аудите на них не проверялись). GPU не требуется.
- **Python 3.10+** (проверено на Python `3.12.10`). На Windows скачайте официальный установщик с [python.org](https://www.python.org/downloads/) и при установке отметьте **«Add python.exe to PATH»**. Проверить установку: `python --version` (или `python3 --version` на Linux/macOS).
- **Диск и память:** ~**594 MiB** на диске (`.venv` ~569 MiB + модели ~24.65 MiB); пик RAM — ~**0.8–1.0 GiB** на 4-стр. синтетическом PDF и ~**1.6–1.7 GiB** на 9-стр. скане (страницы читаются потоково по одной).
- **Получение проекта (выберите один способ):**
  - **GitHub Releases (`v1.0.0`):** скачайте архив исходников (а также синтетический пример `demo_sample.pdf` и `demo_sample_expected.json` для проверки) со страницы [Releases](https://github.com/AI-Nikitka93/hackathon2-smetchik/releases/tag/v1.0.0) и распакуйте.
  - **Git:** `git clone --branch v1.0.0 https://github.com/AI-Nikitka93/hackathon2-smetchik.git` и перейдите в папку проекта (`cd hackathon2-smetchik`).

## Установка

Создайте изолированное виртуальное окружение `.venv` и установите зависимости. В `requirements.txt` зафиксированы все 9 прямых пакетов (`==`); для полной фиксации транзитивных версий также предоставлен `requirements.lock`.

```bash
# Linux/macOS:
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock

# Windows (PowerShell):
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
```

*(При необходимости установки только прямых зависимостей замените `requirements.lock` на `requirements.txt`.)*

Один раз при наличии интернета скачайте локальные ONNX-модели и словари в папку `./models/` (**7 файлов**, ~**24.65 MiB**: 5 скачиваются из `modelscope.cn` тег `v3.9.2` и `huggingface.co` коммит `38d4ce34`, `ch_ppocr_mobile_v2.0_cls_mobile.onnx` копируется из пакета `rapidocr` с резервной загрузкой из `modelscope.cn`, 7-й словарь извлекается локально; **все 7 файлов проверяются по SHA-256 при загрузке, а 6 рабочих файлов — при каждом запуске `solve.py`**):

```bash
# Linux/macOS:
.venv/bin/python scripts/download_models.py

# Windows (PowerShell):
.venv\Scripts\python scripts/download_models.py
```

В папке `./models/` будут сохранены 7 файлов:
- `models/ch_PP-OCRv5_det_mobile.onnx` (~4.60 MiB, ModelScope `v3.9.2`) — детектор строк PP-OCRv5;
- `models/eslav_PP-OCRv5_rec_mobile.onnx` (~7.55 MiB, ModelScope `v3.9.2`) — основной распознаватель кириллицы/латиницы (East Slavic PP-OCRv5);
- `models/ppocrv5_eslav_dict.txt` (~1.62 KiB, ModelScope `v3.9.2`) — словарь символов PP-OCRv5 (SHA-256 проверяется);
- `models/ch_ppocr_mobile_v2.0_cls_mobile.onnx` (~0.56 MiB, `rapidocr` bundle или ModelScope `v3.9.2`) — классификатор ориентации строки;
- `models/cyr_PP-OCRv6_small_rec.onnx` (~11.94 MiB, Apache 2.0, HuggingFace `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx` @ `38d4ce34`) — вторичный распознаватель однострочных кириллических инженерных марок;
- `models/ppocrv6_cyr_dict.yml` (~6.72 KiB, HuggingFace @ `38d4ce34`) — исходный файл словаря PP-OCRv6 (SHA-256 проверяется при загрузке/извлечении);
- `models/ppocrv6_cyr_dict.txt` (~2.72 KiB, LF) — извлечённый из `.yml` словарь (850 символов, SHA-256 проверяется).

Опционально:
- **Tesseract OCR** (`rus`, `eng`) — **выключен по умолчанию** для 100% кросс-машинного детерминизма (включается явно флагом `--use-tesseract`). Все надстрочные степени (`м²`/`м³`) восстанавливаются встроенным локальным RapidOCR без Tesseract.
- После загрузки моделей папка `./models/` полностью автономна — интернет при запуске не нужен.

## Запуск

### Графический интерфейс — Сметчик Studio (офлайн)

Для визуальной сверки распознанных таблиц поверх страниц PDF/изображений, правки ячеек и выгрузки в Excel запустите локальное приложение **`run_studio.bat`** (Windows; требует созданное `.venv` — при первом запуске сначала выполните `run_smetchik.bat`) или кросс-платформенно:

```bash
# Linux/macOS:
.venv/bin/python scripts/studio_app.py

# Windows (PowerShell):
.venv\Scripts\python scripts/studio_app.py
```

- **0 новых зависимостей** — сервер (`scripts/studio_app.py`) и экспорт в `.xlsx`/CSV (`scripts/xlsx_export.py`) написаны на чистом stdlib Python и работают строго локально на `127.0.0.1`.
- **Возможности:** загрузка одиночных PDF или изображений (`.png/.jpg/.jpeg/.webp/.bmp/.tif/.tiff`), пакетная загрузка пачки фото (до `200` листов / `150 MiB` с автоматической изоляцией листов `--independent-pages`), вкладка **«Требуют ввода»** для строк с нечитаемым количеством (в автоматический `answer.json` без ручного ввода они не попадают), синхронный просмотр оверлеев, индикация подозрительных ячеек, встроенное редактирование с `Undo/Redo`, калькулятор цен, журнал ручных правок, светлая/тёмная тема и экспорт в нативный Excel (`.xlsx`) и CSV.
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
- `--threads <N>` — число потоков ONNX Runtime и BLAS/OMP (`>= 1`, по умолчанию `1` для строгого детерминизма);
- `--dpi <N>` — DPI рендера для векторных/повёрнутых страниц PDF (`50..600`, по умолчанию `250`);
- `--use-tesseract` — включить опциональный fallback на Tesseract (по умолчанию выключен);
- `--independent-pages` — обрабатывать каждый лист независимо (без межстраничного переноса состояния и общего консенсуса марок; удобно для пачки разрозненных фото);
- `--debug-dir <path>` — сохраняет оверлеи сеток таблиц (`PNG`, с поддержкой Unicode/кириллических путей), распознанные ячейки и сводку по страницам; очистка старых артефактов выполняется только в папке, отмеченной файлом `.smetchik_debug` (манифест записывается даже при прерывании);
- `-v` — подробный лог по каждой странице (при ошибке также выводит полный traceback);
- `--version` — вывести версию (`smetchik 1.0.0`).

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

Ожидаемый результат: **`77 passed`** (код возврата `0`).

## Время и ресурсы

- **Оборудование замера:** AMD Ryzen 9 9950X3D 16-Core Processor, 93.4 GB RAM (используется **1 поток CPU**, без GPU).
- **Диск и память:** ~**594 MiB** на диске (`.venv` ~569 MiB + `./models/` ~24.65 MiB); пик RAM — ~**0.8–1.0 GiB** на 4-стр. синтетическом PDF и ~**1.6–1.7 GiB** на 9-стр. скане (ограничение безопасности: до `500` страниц, до `120 000 000` пикселей на лист, до `100 MiB` на встроенное изображение).
- **Прогон на выданном 9-страничном PDF (нативный скан 200 DPI; fallback `--dpi 250`):** **~40–49 с** (в чистом `.venv` с зафиксированным `requirements.lock` оба последовательных прогона дали побайтово идентичный `answer.json`: `21 materials`, `51 works`, **`SHA256: 281AA4D66C270480F7F147AF9E750576DE8390CA53A04AF8D344FBFC8A0E40C5`**, LF).
- **Сеть и LLM:** не используются (подтверждено тестами `test_offline_socket_guard`, `test_full_e2e_offline_socket_guard` и `test_e2e_offline_sys_audithook`). Документ не покидает машину.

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
- Сторонние зависимости и веса моделей: см. **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**. Обратите внимание: **`pymupdf==2.3` распространяется под двойной лицензией GNU AGPL-3.0 / коммерческой лицензией Artifex**, а OCR-модели RapidOCR / PP-OCRv5 / PP-OCRv4 / PP-OCRv6 — под **Apache-2.0**.

## Разработка

- Проект полностью разработан с использованием модели **Gemini Helium** *(только на этапе разработки; сама программа работает **100% офлайн, без LLM и без обращений в сеть**)*.
