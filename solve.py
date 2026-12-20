#!/usr/bin/env python3
"""CLI entry point: PDF working documentation -> answer.json (100% offline, deterministic, no LLM)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

# Lock deterministic thread environment before importing numerical libs
os.environ.setdefault("PYTHONHASHSEED", "0")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

import pymupdf

from smetchik.ocr_engine import DEFAULT_MODELS_DIR
from smetchik.pipeline import run_pipeline

MIN_DPI = 50
MAX_DPI = 600


def _atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text (LF) via a temp file in the target directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract materials (Specification) and works (Bill of Quantities) from a scanned PDF."
    )
    parser.add_argument("input_pdf", help="Path to input PDF document")
    parser.add_argument("output_json", help="Path to output JSON file (answer.json)")
    parser.add_argument(
        "--models-dir",
        default=str(DEFAULT_MODELS_DIR),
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
    parser.add_argument("-v", "--verbose", action="store_true", help="Print per-page progress")
    args = parser.parse_args(argv)

    if args.threads < 1:
        parser.error("--threads must be >= 1")
    if not (MIN_DPI <= args.dpi <= MAX_DPI):
        parser.error(f"--dpi must be between {MIN_DPI} and {MAX_DPI}")

    if args.threads != 1:
        os.environ["OMP_NUM_THREADS"] = str(args.threads)
        os.environ["OPENBLAS_NUM_THREADS"] = str(args.threads)
        os.environ["MKL_NUM_THREADS"] = str(args.threads)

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

    try:
        result = run_pipeline(
            pdf_path=in_path,
            models_dir=args.models_dir,
            debug_dir=args.debug_dir,
            num_threads=args.threads,
            render_dpi=args.dpi,
            verbose=args.verbose,
            use_tesseract=args.use_tesseract,
        )
        _atomic_write_text(out_path, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    except (FileNotFoundError, ValueError, PermissionError, OSError, pymupdf.FileDataError, pymupdf.EmptyFileError) as exc:
        if args.verbose:
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
