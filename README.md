# Сметчик — разбор рабочей документации (PDF → `answer.json`)

Детерминированный офлайн-конвейер для извлечения:
1. **Материалов и оборудования** по спецификации (`materials`: `page`, `pos`, `name`, `mark`, `unit`, `qty`).
2. **Объёмов работ** по ведомости объёмов работ (`works`: `page`, `name`, `unit`, `qty`).

Без LLM/VLM, без облачных API и без обращений в сеть во время работы.

## Установка

Требуется Python 3.10+ (проверено на Python 3.12.10, Windows 11).

```bash
# Linux/macOS:
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# Windows (PowerShell):
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Один раз при наличии интернета скачайте локальные ONNX-модели RapidOCR в папку `./models/` (все 6 файлов проверяются по SHA-256; URL HuggingFace зафиксирован на конкретном коммите `38d4ce34`):

```bash
# Linux/macOS:
python3 scripts/download_models.py
# Windows:
python scripts/download_models.py
```

Будут сохранены 6 файлов моделей/словарей:
- `models/ch_PP-OCRv5_det_mobile.onnx` (~4.8 MB) — детектор строк PP-OCRv5;
- `models/eslav_PP-OCRv5_rec_mobile.onnx` (~7.9 MB) — основной распознаватель кириллицы/латиницы (East Slavic PP-OCRv5);
- `models/ppocrv5_eslav_dict.txt` (~1.6 KB) — словарь символов PP-OCRv5 (SHA-256 проверяется);
- `models/ch_ppocr_mobile_v2.0_cls_mobile.onnx` (~0.6 MB) — классификатор ориентации строки;
- `models/cyr_PP-OCRv6_small_rec.onnx` (~12.5 MB, Apache 2.0, `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx`) — вторичный распознаватель однострочных кириллических инженерных марок;
- `models/ppocrv6_cyr_dict.yml` (~6.9 KB) и извлечённый из него `models/ppocrv6_cyr_dict.txt` (850 символов).

Опционально:
- **Tesseract OCR** (`rus`, `eng`) — **выключен по умолчанию** для 100% кросс-машинного детерминизма (включается явно флагом `--use-tesseract`). Все надстрочные степени (`м²`/`м³`) восстанавливаются встроенным локальным RapidOCR без Tesseract.
- После загрузки моделей папка `./models/` полностью автономна — интернет при запуске не нужен.

## Запуск

Одна команда — PDF на входе, `answer.json` на выходе:

```bash
# Linux/macOS:
python3 solve.py документ.pdf answer.json
# Windows:
python solve.py документ.pdf answer.json
```

Дополнительные флаги:
- `--models-dir <path>` — путь к папке с локальными моделями (по умолчанию `./models`);
- `--threads <N>` — число потоков ONNX Runtime (по умолчанию `1` для строгого детерминизма);
- `--dpi <N>` — DPI рендера для векторных/повёрнутых страниц PDF (по умолчанию `250`);
- `--use-tesseract` — включить опциональный fallback на Tesseract (по умолчанию выключен);
- `--debug-dir <path>` — сохраняет оверлеи сеток таблиц, распознанные ячейки и сводку по страницам;
- `-v` — подробный лог по каждой странице.

## Запуск тестов

```bash
# Linux/macOS:
python3 -m pytest tests/ -v
# Windows (во избежание WinError 5 на %TEMP%\pytest-of-*):
python -m pytest tests/ --basetemp .agent-work/pytest_tmp -v
```

## Время и ресурсы

- **Оборудование замера:** AMD Ryzen 9 9950X3D 16-Core Processor, 93.4 GB RAM (используется **1 поток CPU**, без GPU).
- **Прогон на выданном 9-страничном PDF (200 DPI):** **~37–39 с** (`RUN1: 37.45s`, `RUN2: 39.30s` / `38.59s` внутри конвейера — ускорение в **~3.3×** относительно исходных `124–131 с`), оба прогона дали побайтово идентичный `answer.json` (`SHA256: 4957C1FCF2B376D4D84887935A639BC844EEDC3E0FF2C52529274773A11A52BB`).
- **Сеть и LLM:** не используются (подтверждено тестами `test_offline_socket_guard` и `test_full_e2e_offline_socket_guard`, блокирующими `socket.socket` и `socket.create_connection`). Документ не покидает машину.