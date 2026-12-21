#!/usr/bin/env python3
"""One-time setup script to download local offline RapidOCR ONNX models."""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models"
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
EXTRACTED_SHA256 = {
    "ppocrv6_cyr_dict.txt": "db40aa52ceb112055be80c694afdf655d5d2c4f7873704524cc16a447ca913ba",
}

FILES = {
    "ch_PP-OCRv5_det_mobile.onnx": {
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx",
        "sha256": "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae",
    },
    "eslav_PP-OCRv5_rec_mobile.onnx": {
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile.onnx",
        "sha256": "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab",
    },
    "ppocrv5_eslav_dict.txt": {
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/paddle/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile/ppocrv5_eslav_dict.txt",
        "sha256": "3e95f1581557162870cacdba5af91a4c6be2890710d395b0c3c7578e7ee5e6eb",
    },
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": {
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "sha256": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    },
    "cyr_PP-OCRv6_small_rec.onnx": {
        "url": "https://huggingface.co/metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx/resolve/38d4ce346f2308f392bda631ace4046ad977fb67/inference.onnx",
        "sha256": "2a65cb1e61be839195045783d6d85413374232cbaa7c9713a0c163c0ebf76e53",
    },
    "ppocrv6_cyr_dict.yml": {
        "url": "https://huggingface.co/metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx/resolve/38d4ce346f2308f392bda631ace4046ad977fb67/inference.yml",
        "sha256": "37370895cba74f07da393c4f099a4f8967bb478b068cf541769ab083aae2b822",
        "extract_dict": "ppocrv6_cyr_dict.txt",
    },
    "PP-LCNet_x1_0_doc_ori.onnx": {
        "url": "https://huggingface.co/PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx/resolve/7330ab7039123e46af2dc03154b9969aa412c61d/inference.onnx",
        "sha256": "af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92",
    },
}


def _extract_dict_from_yml(yml_path: Path, out_dict: Path) -> None:
    """Parse PostProcess.character_dict list from PaddleOCR inference.yml using stdlib only."""
    lines = yml_path.read_text(encoding="utf-8").splitlines()
    chars: list[str] = []
    in_dict = False
    base_indent = 0
    for raw in lines:
        stripped = raw.lstrip()
        if not in_dict:
            if stripped == "character_dict:":
                in_dict = True
                base_indent = len(raw) - len(stripped)
            continue
        indent = len(raw) - len(stripped)
        if stripped.startswith("- ") and indent >= base_indent:
            val = stripped[2:]
            if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
                val = val[1:-1].replace("''", "'")
            elif len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                val = val[1:-1]
            chars.append(val)
        elif stripped and indent <= base_indent:
            break
    if not chars:
        raise ValueError(f"Failed to parse character_dict from {yml_path}")
    content = "\n".join(chars) + "\n"
    expected_sha = EXTRACTED_SHA256.get(out_dict.name)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=out_dict.parent,
            prefix=f".{out_dict.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        if expected_sha is not None:
            got = sha256_file(tmp_path)
            if got != expected_sha:
                raise ValueError(
                    f"SHA256 mismatch for extracted {out_dict.name}: expected {expected_sha}, got {got}"
                )
        os.replace(tmp_path, out_dict)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    print(f"[OK]   {out_dict.name} ({len(chars)} chars extracted from {yml_path.name}, SHA256 verified)")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_bundled_cls(dest: Path, expected_sha: str | None) -> bool:
    tmp_path: Path | None = None
    try:
        import rapidocr
        src = Path(rapidocr.__file__).resolve().parent / "models" / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"
        if not src.exists():
            return False
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
        shutil.copy2(src, tmp_path)
        if expected_sha is not None and sha256_file(tmp_path) != expected_sha:
            return False
        os.replace(tmp_path, dest)
        tmp_path = None
        return True
    except (ImportError, OSError):
        return False
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def main() -> int:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for name, info in FILES.items():
        dest = MODELS_DIR / name
        if dest.exists() and dest.stat().st_size > 0:
            if info["sha256"] is None or sha256_file(dest) == info["sha256"]:
                print(f"[SKIP] {name} already present and verified ({dest.stat().st_size} bytes)")
                if "extract_dict" in info:
                    out_dict = MODELS_DIR / info["extract_dict"]
                    expected_dict_sha = EXTRACTED_SHA256.get(out_dict.name)
                    if (
                        not out_dict.exists()
                        or out_dict.stat().st_size == 0
                        or (expected_dict_sha is not None and sha256_file(out_dict) != expected_dict_sha)
                    ):
                        _extract_dict_from_yml(dest, out_dict)
                continue
        if name == "ch_ppocr_mobile_v2.0_cls_mobile.onnx" and copy_bundled_cls(dest, info["sha256"]):
            print(f"[COPY] {name} copied from rapidocr bundle ({dest.stat().st_size} bytes, SHA256 verified)")
            continue
        print(f"[DOWN] {name} <- {info['url']}")
        # ModelScope CDN rejects empty/default Python-urllib user-agents
        req = urllib.request.Request(info["url"], headers={"User-Agent": "Mozilla/5.0"})
        tmp_path: Path | None = None
        last_exc: Exception | None = None
        try:
            for attempt in range(1, 4):
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        dir=dest.parent,
                        prefix=f".{dest.name}.",
                        suffix=".tmp",
                        delete=False,
                    ) as tmp:
                        tmp_path = Path(tmp.name)
                        total = 0
                        with urllib.request.urlopen(req, timeout=120) as resp:
                            while True:
                                chunk = resp.read(1 << 20)
                                if not chunk:
                                    break
                                total += len(chunk)
                                if total > MAX_DOWNLOAD_BYTES:
                                    raise ValueError(f"Download exceeded {MAX_DOWNLOAD_BYTES} bytes for {name}")
                                tmp.write(chunk)
                        tmp.flush()
                        os.fsync(tmp.fileno())
                    last_exc = None
                    break
                except (OSError, urllib.error.URLError) as exc:
                    last_exc = exc
                    if tmp_path is not None:
                        tmp_path.unlink(missing_ok=True)
                        tmp_path = None
                    if attempt < 3:
                        import time
                        print(f"[RETRY {attempt}/2] {name}: {exc}", file=sys.stderr)
                        time.sleep(1.5 * attempt)
            if last_exc is not None or tmp_path is None:
                raise last_exc if last_exc is not None else RuntimeError(f"Download failed for {name}")
            size = tmp_path.stat().st_size
            if info["sha256"] is not None:
                got = sha256_file(tmp_path)
                if got != info["sha256"]:
                    print(f"[FAIL] SHA256 mismatch for {name}: expected {info['sha256']}, got {got}", file=sys.stderr)
                    return 1
            os.replace(tmp_path, dest)
            tmp_path = None
            if info["sha256"] is not None:
                print(f"[OK]   {name} ({size} bytes, SHA256 verified)")
            else:
                print(f"[OK]   {name} ({size} bytes)")
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        if "extract_dict" in info:
            _extract_dict_from_yml(dest, MODELS_DIR / info["extract_dict"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
