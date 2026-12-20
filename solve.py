#!/usr/bin/env python3
"""CLI entry point: PDF working documentation -> answer.json (100% offline, deterministic, no LLM)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Lock deterministic thread environment before importing numerical libs
os.environ.setdefault("PYTHONHASHSEED", "0")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from smetchik.ocr_engine import DEFAULT_MODELS_DIR
from smetchik.pipeline import run_pipeline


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
    parser.add_argument("--dpi", type=int, default=250, help="Fallback render DPI for vector/rotated PDF pages")
    parser.add_argument(
        "--use-tesseract",
        action="store_true",
        help="Enable optional Tesseract OCR fallback (off by default for cross-machine determinism)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Print per-page progress")
    args = parser.parse_args(argv)

    result = run_pipeline(
        pdf_path=args.input_pdf,
        models_dir=args.models_dir,
        debug_dir=args.debug_dir,
        num_threads=max(1, args.threads),
        render_dpi=args.dpi,
        verbose=args.verbose,
        use_tesseract=args.use_tesseract,
    )

    out_path = Path(args.output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())