#!/usr/bin/env python3
"""CLI entry point: PDF working documentation -> answer.json (100% offline, deterministic, no LLM)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from smetchik import __version__

MIN_DPI = 50
MAX_DPI = 600


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_streams()
    parser = argparse.ArgumentParser(
        description="Extract materials (Specification) and works (Bill of Quantities) from a scanned PDF or image."
    )
    parser.add_argument(
        "input_pdf",
        help="Path to input PDF or image file (.pdf, .png, .jpg, .webp, .bmp, .tif)",
    )
    parser.add_argument("output_json", help="Path to output JSON file (answer.json)")
    parser.add_argument(
        "--models-dir",
        default=None,
        help="Directory with local ONNX OCR models (default: ./models)",
    )
    parser.add_argument("--debug-dir", default=None, help="Optional directory for visual/cell debug artifacts")
    parser.add_argument("--threads", type=int, default=1, help="ONNX Runtime intra-op thread count (default: 1)")
    parser.add_argument(
        "--dpi",
        type=int,
        default=250,
        help=f"Fallback render DPI for vector/rotated PDF pages ({MIN_DPI}..{MAX_DPI}, default: 250)",
    )
    parser.add_argument(
        "--use-tesseract",
        action="store_true",
        help="Enable optional Tesseract OCR fallback (off by default for cross-machine determinism)",
    )
    parser.add_argument(
        "--independent-pages",
        action="store_true",
        help="Treat each page as an independent sheet (no cross-page state carry-over or cross-page mark consensus)",
    )
    parser.add_argument(
        "--backend",
        choices=("onnxruntime", "openvino"),
        default="onnxruntime",
        help="OCR inference backend (default: onnxruntime; openvino requires requirements-openvino.txt)",
    )
    parser.add_argument(
        "--low-mem",
        choices=("auto", "on", "off"),
        default="auto",
        help="Memory profile for 8 GB PCs: auto (default), on (force low-RAM caps), off (full)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Print per-page progress")
    parser.add_argument("--version", action="version", version=f"smetchik {__version__}")
    args = parser.parse_args(argv)

    if args.threads < 1:
        parser.error("--threads must be >= 1")
    if not (MIN_DPI <= args.dpi <= MAX_DPI):
        parser.error(f"--dpi must be between {MIN_DPI} and {MAX_DPI}")

    in_path = Path(args.input_pdf)
    out_path = Path(args.output_json)

    if in_path.exists() and in_path.is_dir():
        print(f"Error: input_pdf is a directory, expected a PDF file: {in_path}", file=sys.stderr)
        return 2
    if out_path.exists() and out_path.is_dir():
        print(f"Error: output_json is a directory, expected a JSON file path: {out_path}", file=sys.stderr)
        return 2
    try:
        same_target = in_path.resolve() == out_path.resolve() or (
            in_path.exists() and out_path.exists() and os.path.samefile(in_path, out_path)
        )
    except OSError:
        same_target = in_path.resolve() == out_path.resolve()
    if same_target:
        parser.error("output_json must not point to the same file as input_pdf")

    # Configure thread limits BEFORE importing pypdfium2 / numpy / opencv / onnxruntime
    thread_str = str(args.threads)
    os.environ["OMP_NUM_THREADS"] = thread_str
    os.environ["OPENBLAS_NUM_THREADS"] = thread_str
    os.environ["MKL_NUM_THREADS"] = thread_str

    import cv2
    from PIL import UnidentifiedImageError
    from pypdf.errors import EmptyFileError, PdfReadError, PdfStreamError
    from pypdfium2 import PdfiumError

    from smetchik.ocr_engine import DEFAULT_MODELS_DIR
    from smetchik.pipeline import _atomic_write_text, run_pipeline

    models_dir = args.models_dir if args.models_dir is not None else str(DEFAULT_MODELS_DIR)

    try:
        result = run_pipeline(
            pdf_path=in_path,
            models_dir=models_dir,
            debug_dir=args.debug_dir,
            num_threads=args.threads,
            render_dpi=args.dpi,
            verbose=args.verbose,
            use_tesseract=args.use_tesseract,
            independent_pages=args.independent_pages,
            backend=args.backend,
            low_mem=args.low_mem,
        )
        _atomic_write_text(out_path, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    except (
        FileNotFoundError,
        ValueError,
        PermissionError,
        OSError,
        RuntimeError,
        cv2.error,
        UnidentifiedImageError,
        EmptyFileError,
        PdfReadError,
        PdfStreamError,
        PdfiumError,
    ) as exc:
        if args.verbose:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not args.verbose:
        print(f"Saved {out_path} ({len(result['materials'])} materials, {len(result['works'])} works)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
