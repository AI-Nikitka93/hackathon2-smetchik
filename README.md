# Сметчик — разбор рабочей документации (PDF → `answer.json`)

Детерминированный офлайн-конвейер для извлечения:
1. **Материалов и оборудования** по спецификации (`materials`: `page`, `pos`, `name`, `mark`, `unit`, `qty`).
2. **Объёмов работ** по ведомости объёмов работ (`works`: `page`, `name`, `unit`, `qty`).

Без LLM/VLM, без облачных API и без обращений в сеть во время работы.

## Установка

Требуется Python 3.10+ (проверено на Python 3.12.10, Windows 11 AMD64). Linux/macOS поддерживаются по тем же командам с заменой `.venv\Scripts\python` на `.venv/bin/python` (на Linux/macOS в данном аудите не проверялось).

```bash
# Linux/macOS:
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# Windows (PowerShell):
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

> **Важно:** зависимости в `requirements.txt` зафиксированы точными версиями (`==`) для кросс-машинной воспроизводимости. На диске требуется ~**595 MiB** (`.venv` ~569 MiB + модели ~25 MiB).

Один раз при наличии интернета скачайте локальные ONNX-модели и словари в папку `./models/` (**7 файлов**, ~24.65 MiB: 6 скачиваются из `modelscope.cn` тег `v3.9.2` и `huggingface.co` коммит `38d4ce34`, 7-й словарь извлекается локально; **все 7 файлов проверяются по SHA-256** при загрузке и при каждом запуске `solve.py`):

```bash
# Linux/macOS:
.venv/bin/python scripts/download_models.py

# Windows (PowerShell):
.venv\Scripts\python scripts/download_models.py
```

В папке `./models/` будут сохранены 7 файлов:
- `models/ch_PP-OCRv5_det_mobile.onnx` (~4.8 MB, ModelScope `v3.9.2`) — детектор строк PP-OCRv5;
- `models/eslav_PP-OCRv5_rec_mobile.onnx` (~7.9 MB, ModelScope `v3.9.2`) — основной распознаватель кириллицы/латиницы (East Slavic PP-OCRv5);
- `models/ppocrv5_eslav_dict.txt` (~1.6 KB, ModelScope `v3.9.2`) — словарь символов PP-OCRv5 (SHA-256 проверяется);
- `models/ch_ppocr_mobile_v2.0_cls_mobile.onnx` (~0.6 MB, `rapidocr` bundle или ModelScope `v3.9.2`) — классификатор ориентации строки;
- `models/cyr_PP-OCRv6_small_rec.onnx` (~12.5 MB, Apache 2.0, HuggingFace `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx` @ `38d4ce34`) — вторичный распознаватель однострочных кириллических инженерных марок;
- `models/ppocrv6_cyr_dict.yml` (~6.9 KB, HuggingFace @ `38d4ce34`) — исходный файл словаря PP-OCRv6;
- `models/ppocrv6_cyr_dict.txt` (~2.8 KB, LF) — извлечённый из `.yml` словарь (850 символов, SHA-256 проверяется).

Опционально:
- **Tesseract OCR** (`rus`, `eng`) — **выключен по умолчанию** для 100% кросс-машинного детерминизма (включается явно флагом `--use-tesseract`). Все надстрочные степени (`м²`/`м³`) восстанавливаются встроенным локальным RapidOCR без Tesseract.
- После загрузки моделей папка `./models/` полностью автономна — интернет при запуске не нужен.

## Запуск

Одна команда — PDF на входе, `answer.json` на выходе (используйте Python из созданного `.venv`):

```bash
# Linux/macOS:
.venv/bin/python solve.py документ.pdf answer.json

# Windows (PowerShell):
.venv\Scripts\python solve.py документ.pdf answer.json
```

> **Важно:** путь `output_json` **не должен совпадать** с `input_pdf` (CLI откажется перезаписывать исходник с кодом `2`). Запись `answer.json` выполняется атомарно через временный файл (UTF-8, LF).

Дополнительные флаги:
- `--models-dir <path>` — путь к папке с локальными моделями (по умолчанию `./models`; контрольные суммы SHA-256 проверяются автоматически);
- `--threads <N>` — число потоков ONNX Runtime (`>= 1`, по умолчанию `1` для строгого детерминизма);
- `--dpi <N>` — DPI рендера для векторных/повёрнутых страниц PDF (`50..600`, по умолчанию `250`);
- `--use-tesseract` — включить опциональный fallback на Tesseract (по умолчанию выключен);
- `--debug-dir <path>` — сохраняет оверлеи сеток таблиц (`PNG`, с поддержкой Unicode/кириллических путей), распознанные ячейки и сводку по страницам (старые артефакты предыдущего запуска очищаются автоматически);
- `-v` — подробный лог по каждой странице (при ошибке также выводит полный traceback).

## Запуск тестов

```bash
# Linux/macOS:
.venv/bin/python -m pytest tests/ -v

# Windows (PowerShell, во избежание WinError 5 на %TEMP%\pytest-of-*):
.venv\Scripts\python -m pytest tests/ --basetemp .pytest_tmp -v
```

## Время и ресурсы

- **Оборудование замера:** AMD Ryzen 9 9950X3D 16-Core Processor, 93.4 GB RAM (используется **1 поток CPU**, без GPU).
- **Диск и память:** ~**595 MiB** на диске (`.venv` ~569 MiB + `./models/` ~25 MiB); пик RAM — ~**802–958 MiB** на 4-стр. синтетическом PDF и ~**1.6–1.7 GiB** на 9-стр. скане.
- **Прогон на выданном 9-страничном PDF (нативный скан 200 DPI; fallback `--dpi 250`):** **~45.8–48.7 с** (`RUN1: 45.77s`, `RUN2: 48.74s` в чистом `.venv` с зафиксированным `requirements.txt`), оба прогона дали побайтово идентичный `answer.json` (`21 materials`, `51 works`, **`SHA256: 281AA4D66C270480F7F147AF9E750576DE8390CA53A04AF8D344FBFC8A0E40C5`**, LF).
- **Сеть и LLM:** не используются (подтверждено тестами `test_offline_socket_guard` и `test_full_e2e_offline_socket_guard`, блокирующими `socket.socket` и `socket.create_connection`, а также audit-hook проверкой исходящих сетевых вызовов `blocked=[]`). Документ не покидает машину.
