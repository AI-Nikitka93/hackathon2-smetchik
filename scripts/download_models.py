#!/usr/bin/env python3
"""One-time setup script to download local offline RapidOCR ONNX models."""
from __future__ import annotations

import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models"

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
        "sha256": None,
    },
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": {
        "url": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "sha256": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_bundled_cls(dest: Path) -> bool:
    try:
        import rapidocr
        src = Path(rapidocr.__file__).resolve().parent / "models" / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"
        if src.exists():
            shutil.copy2(src, dest)
            return True
    except Exception:
        pass
    return False


def main() -> int:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for name, info in FILES.items():
        dest = MODELS_DIR / name
        if dest.exists() and dest.stat().st_size > 0:
            if info["sha256"] is None or sha256_file(dest) == info["sha256"]:
                print(f"[SKIP] {name} already present and verified ({dest.stat().st_size} bytes)")
                continue
        if name == "ch_ppocr_mobile_v2.0_cls_mobile.onnx" and copy_bundled_cls(dest):
            if info["sha256"] is None or sha256_file(dest) == info["sha256"]:
                print(f"[COPY] {name} copied from rapidocr bundle ({dest.stat().st_size} bytes)")
                continue
        print(f"[DOWN] {name} <- {info['url']}")
        req = urllib.request.Request(info["url"], headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
            shutil.copyfileobj(resp, out)
        size = dest.stat().st_size
        if info["sha256"] is not None:
            got = sha256_file(dest)
            if got != info["sha256"]:
                dest.unlink(missing_ok=True)
                print(f"[FAIL] SHA256 mismatch for {name}: expected {info['sha256']}, got {got}", file=sys.stderr)
                return 1
            print(f"[OK]   {name} ({size} bytes, SHA256 verified)")
        else:
            print(f"[OK]   {name} ({size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
