# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 6.22.3 --onedir spec for Smetchik Beta Portable (`Smetchik.exe`).

Builds a single self-contained executable folder (no Python required on target PC):
- Bundles the 7 SHA-256 verified runtime models from ./models/ (excludes .yml source dict).
- Strips 30.28 MiB of unused default ONNX models shipped inside the `rapidocr` wheel.
- Excludes dev/optional packages (`scipy`, `pytest`, `pytesseract`, `openvino`, `pymupdf`).
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821

# 1. Exact 7 runtime OCR model files (SHA-256 verified in smetchik/ocr_engine.py)
REQUIRED_MODELS = [
    "ch_PP-OCRv5_det_mobile.onnx",
    "eslav_PP-OCRv5_rec_mobile.onnx",
    "ppocrv5_eslav_dict.txt",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "cyr_PP-OCRv6_small_rec.onnx",
    "ppocrv6_cyr_dict.txt",
    "PP-LCNet_x1_0_doc_ori.onnx",
]

datas = []
for name in REQUIRED_MODELS:
    mp = ROOT / "models" / name
    if not mp.is_file():
        raise FileNotFoundError(f"Missing required runtime model: {mp}")
    datas.append((str(mp), "models"))

# 2. UI HTML + license notices
datas += [
    (str(ROOT / "scripts" / "studio_ui.html"), "scripts"),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "THIRD_PARTY_NOTICES.md"), "."),
]

# 3. rapidocr YAML configs ONLY (skip the 30.28 MiB unused bundled ONNX models)
import rapidocr  # noqa: E402

_rapid_dir = Path(rapidocr.__file__).resolve().parent
for yml in _rapid_dir.rglob("*.yaml"):
    rel_parent = yml.parent.relative_to(_rapid_dir.parent)
    datas.append((str(yml), str(rel_parent)))
for yml in _rapid_dir.rglob("*.yml"):
    rel_parent = yml.parent.relative_to(_rapid_dir.parent)
    datas.append((str(yml), str(rel_parent)))

# 4. Native DLLs required by ONNX Runtime & PDFium
binaries = []
binaries += collect_dynamic_libs("onnxruntime")
binaries += collect_dynamic_libs("pypdfium2_raw")

# 5. Hidden imports (including lazy imports inside studio_app / pdf_build / ocr_engine)
hiddenimports = [
    "solve",
    "scripts",
    "scripts.studio_app",
    "scripts.xlsx_export",
    "scripts.pdf_build",
    "smetchik",
    "smetchik.paths",
    "smetchik.memory",
    "smetchik.win_job",
    "smetchik.classifier",
    "smetchik.ocr_engine",
    "smetchik.parsers",
    "smetchik.pdf_loader",
    "smetchik.pipeline",
    "smetchik.preprocess",
    "smetchik.table_detector",
    "cv2",
    "numpy",
    "PIL.Image",
    "PIL.ImageOps",
    "pypdf",
    "pypdf.errors",
    "pypdfium2",
    "onnxruntime",
    "onnxruntime.capi._pybind_state",
    "onnxruntime.capi.onnxruntime_pybind11_state",
    "omegaconf",
    "yaml",
    "pyclipper",
    "shapely",
    "shapely.geometry",
    "colorlog",
]
hiddenimports += collect_submodules("rapidocr.ch_ppocr_det")
hiddenimports += collect_submodules("rapidocr.ch_ppocr_rec")
hiddenimports += collect_submodules("rapidocr.ch_ppocr_cls")
hiddenimports += collect_submodules("rapidocr.inference_engine.onnxruntime")
hiddenimports += collect_submodules("rapidocr.utils")

# Strictly exclude unused heavy/dev/AGPL packages
excludes = [
    "scipy",
    "pytest",
    "pytesseract",
    "openvino",
    "pymupdf",
    "pymupdf4llm",
    "fitz",
    "tkinter",
    "matplotlib",
    "torch",
    "tensorflow",
    "paddle",
    "smetchik.scorer",
    "networkx",
    "pygments",
    "IPython",
    "unittest",
]

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT), str(ROOT / "scripts")],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# Extra safety net: strip any accidental rapidocr/models/*.onnx from datas
a.datas = [
    d for d in a.datas
    if not ("rapidocr" in d[0].replace("\\", "/").lower() and d[0].lower().endswith(".onnx"))
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Smetchik",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX triggers extra Windows Defender false positives
    console=False,  # Windowed GUI; --worker-solve uses explicit pipes
    disable_windowed_traceback=False,
    icon=str(ROOT / "assets" / "smetchik.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Smetchik",
)
