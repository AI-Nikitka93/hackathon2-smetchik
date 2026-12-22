# Third-Party Notices

Исходный код данного репозитория («Сметчик» v1.3.0) распространяется под лицензией **MIT** (см. [LICENSE](LICENSE)).  
Ниже перечислены сторонние зависимости и локальные OCR-модели, которые устанавливаются отдельно из PyPI, ModelScope и HuggingFace. **В v1.1.0 полностью исключён `pymupdf` (`AGPL-3.0`): все runtime- и dev-зависимости имеют пермиссивные лицензии (`MIT`, `Apache-2.0`, `BSD-3-Clause`).**

## Runtime-зависимости (`requirements.txt` / `requirements.lock`)

| Пакет | Версия | Лицензия | Примечание |
|---|---|---|---|
| `pypdfium2` | `5.15.2` | **BSD-3-Clause / Apache-2.0** | Рендеринг PDF-страниц через PDFium (замена PyMuPDF) |
| `pypdf` | `7.4.2` | **BSD-3-Clause** | Проверка структуры PDF, без потерь извлечение растров и сборка временных PDF в Studio |
| `opencv-python-headless` | `5.1.0.95` | Apache-2.0 | Обработка изображений и поиск табличной сетки |
| `numpy` | `2.5.5` | BSD-3-Clause | Массивы и матричные операции |
| `rapidocr` | `3.10.1` | Apache-2.0 | Локальный офлайн-конвейер OCR поверх ONNX Runtime |
| `onnxruntime` | `1.32.0` | MIT | Выполнение ONNX-моделей на CPU |
| `Pillow` | `13.0.0` | MIT-CMU | Загрузка изображений (`.png`/`.jpg`/`.webp`/`.bmp`/`.tif`), EXIF-нормализация, пакетная загрузка в Studio |

## Dev / опциональные зависимости (`requirements-dev.txt`, `requirements-openvino.txt`)

| Пакет | Версия | Лицензия | Примечание |
|---|---|---|---|
| `scipy` | `1.18.1` | BSD-3-Clause | Венгерский алгоритм (`linear_sum_assignment`) только для `smetchik/scorer.py` и тестов |
| `pytest` | `9.2.0` | MIT | Запуск автотестов |
| `pytesseract` | `0.3.13` | Apache-2.0 | Опциональный fallback на локальный Tesseract (выключен по умолчанию) |
| `openvino` | `2026.5.1` | Apache-2.0 | Опциональный CPU-бэкенд (`--backend openvino`, `requirements-openvino.txt`, +~250 MiB к `.venv`) |
| `pyinstaller` | `6.22.3` | GPL-2.0-or-later with bootloader exception | Только сборка портативного EXE (`requirements-build.txt`; исключение bootloader разрешает распространять собранный продукт под MIT) |

Полный зафиксированный перечень прямых и транзитивных runtime-зависимостей см. в [`requirements.lock`](requirements.lock).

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
| `PP-LCNet_x1_0_doc_ori.onnx` | HuggingFace `PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx` @ `7330ab70` | Apache-2.0 |

> Сами веса моделей **не включены** в Git-репозиторий и скачиваются пользователем напрямую из официальных источников с проверкой контрольных сумм SHA-256.
