# Third-Party Notices

Исходный код данного репозитория («Сметчик») распространяется под лицензией **MIT** (см. [LICENSE](LICENSE)).  
Ниже перечислены сторонние зависимости и локальные OCR-модели, которые устанавливаются отдельно из PyPI, ModelScope и HuggingFace. **Их условия лицензирования действуют независимо от MIT-лицензии данного проекта.**

## Важное раскрытие по PyMuPDF (`AGPL-3.0` / Commercial)

- **`pymupdf==2.3`** (включая транзитивные `pymupdf-layout==2.3`, `pymupdf4llm==2.3`) — **GNU AGPL-3.0** или коммерческая лицензия Artifex Software, Inc.
- При локальном запуске в собственных целях используйте согласно условиям AGPL-3.0. При распространении производных или сетевых продуктов на базе `pymupdf` требуется либо соблюдение условий AGPL-3.0 (открытие исходного кода соответствующего сервиса/сборки), либо отдельная коммерческая лицензия Artifex.
- Сайт проекта: https://pymupdf.readthedocs.io/

## Основные Python-зависимости (`requirements.txt` / `requirements.lock`)

| Пакет | Версия | Лицензия | Примечание |
|---|---|---|---|
| `pymupdf` | `2.3` | **GNU AGPL-3.0** / Commercial | Чтение и рендеринг PDF |
| `opencv-python-headless` | `5.1.0.95` | Apache-2.0 | Обработка изображений и поиск табличной сетки |
| `numpy` | `2.5.5` | BSD-3-Clause | Массивы и матричные операции |
| `scipy` | `1.18.1` | BSD-3-Clause | Венгерский алгоритм (`linear_sum_assignment`) в `scorer.py` |
| `rapidocr` | `3.10.1` | Apache-2.0 | Локальный офлайн-конвейер OCR поверх ONNX Runtime |
| `onnxruntime` | `1.32.0` | MIT | Выполнение ONNX-моделей на CPU |
| `pytesseract` | `0.3.13` | Apache-2.0 | Опциональный fallback на локальный Tesseract (выключен по умолчанию) |
| `Pillow` | `13.0.0` | MIT-CMU | Прямая загрузка изображений (`.png`/`.jpg`/`.webp`/`.bmp`/`.tif`), EXIF-нормализация, пакетная загрузка в Studio и генератор синтетических тестов |
| `pytest` | `9.2.0` | MIT | Запуск автотестов (только для разработки/проверки) |

Полный зафиксированный перечень прямых и транзитивных зависимостей см. в [`requirements.lock`](requirements.lock).

## Локальные OCR-модели (`./models/`, загружаются скриптом `scripts/download_models.py`)

| Файл | Источник | Лицензия |
|---|---|---|
| `ch_PP-OCRv5_det_mobile.onnx` | ModelScope `RapidAI/RapidOCR` (`v3.9.2`, PaddleOCR PP-OCRv5) | Apache-2.0 |
| `eslav_PP-OCRv5_rec_mobile.onnx` | ModelScope `RapidAI/RapidOCR` (`v3.9.2`, PaddleOCR PP-OCRv5) | Apache-2.0 |
| `ppocrv5_eslav_dict.txt` | ModelScope `RapidAI/RapidOCR` (`v3.9.2`, PaddleOCR PP-OCRv5) | Apache-2.0 |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | `rapidocr` bundle / ModelScope `RapidAI/RapidOCR` (`v3.9.2`, PP-OCRv4) | Apache-2.0 |
| `cyr_PP-OCRv6_small_rec.onnx` | HuggingFace `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx` @ `38d4ce34` | Apache-2.0 |
| `ppocrv6_cyr_dict.yml` | HuggingFace `metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx` @ `38d4ce34` | Apache-2.0 (исходник для генерации `ppocrv6_cyr_dict.txt`, в runtime не читается) |
| `ppocrv6_cyr_dict.txt` | Извлечён локально из `ppocrv6_cyr_dict.yml` | Apache-2.0 |

> Сами веса моделей **не включены** в Git-репозиторий и скачиваются пользователем напрямую из официальных источников с проверкой контрольных сумм SHA-256.
