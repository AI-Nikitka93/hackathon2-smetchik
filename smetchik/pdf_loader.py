"""PDF page rasterization / lossless native image extraction."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import math
from pathlib import Path

import cv2
import pymupdf as fitz
import numpy as np


MAX_PAGE_PIXELS = 120_000_000
MAX_PAGES = 500
MAX_NATIVE_IMAGE_BYTES = 100 * 1024 * 1024


@dataclass
class LoadedPage:
    page_num: int  # 1-based
    image: np.ndarray  # BGR uint8
    source: str  # "native" or "rendered"


def iter_pdf_pages(
    pdf_path: str | Path,
    render_dpi: int = 250,
    max_pages: int = MAX_PAGES,
) -> Iterator[LoadedPage]:
    """Yield each PDF page lazily as a BGR numpy array (keeps 1 page in RAM).

    If a page consists of a single full-page embedded raster image with zero
    PDF rotation and no vector drawings or annotations, extract the native image
    bytes losslessly to avoid resampling artifacts. Otherwise render the page
    via PyMuPDF at ``render_dpi``.
    """
    if not (50 <= render_dpi <= 600):
        raise ValueError(f"render_dpi must be in [50, 600], got {render_dpi}")
    if max_pages < 1:
        raise ValueError(f"max_pages must be >= 1, got {max_pages}")
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF file not found: {path}")
    if path.is_dir():
        raise ValueError(f"Expected a PDF file, got directory: {path}")

    doc = fitz.open(str(path))
    try:
        if doc.is_encrypted:
            raise ValueError(f"PDF is encrypted / password-protected: {path}")
        if len(doc) > max_pages:
            raise ValueError(f"PDF exceeds maximum page limit ({max_pages}): {len(doc)} pages")
        for idx, page in enumerate(doc):
            pnum = idx + 1
            extracted = None
            if page.rotation == 0 and not page.get_drawings() and not list(page.annots() or []):
                imgs = page.get_images(full=True)
                if len(imgs) == 1:
                    xref = imgs[0][0]
                    rects = page.get_image_rects(xref)
                    page_area = max(1.0, float(page.rect.width * page.rect.height))
                    if rects:
                        r = rects[0] & page.rect
                        cov = float(r.width * r.height) / page_area
                    else:
                        cov = 1.0
                    if cov >= 0.85:
                        base = doc.extract_image(xref)
                        raw_bytes = base.get("image") if base else None
                        if raw_bytes:
                            if len(raw_bytes) > MAX_NATIVE_IMAGE_BYTES:
                                raise ValueError(
                                    f"Page {pnum} native image exceeds {MAX_NATIVE_IMAGE_BYTES} bytes: {len(raw_bytes)}"
                                )
                            nat_w = int(base.get("width", 0))
                            nat_h = int(base.get("height", 0))
                            if nat_w > 0 and nat_h > 0 and nat_w * nat_h > MAX_PAGE_PIXELS:
                                raise ValueError(
                                    f"Page {pnum} native image exceeds {MAX_PAGE_PIXELS} pixels: {nat_w}x{nat_h}"
                                )
                            raw = np.frombuffer(raw_bytes, dtype=np.uint8)
                            bgr = cv2.imdecode(raw, cv2.IMREAD_COLOR)
                            if bgr is not None and bgr.size > 0:
                                if bgr.shape[0] * bgr.shape[1] > MAX_PAGE_PIXELS:
                                    raise ValueError(
                                        f"Page {pnum} native image exceeds {MAX_PAGE_PIXELS} pixels: "
                                        f"{bgr.shape[1]}x{bgr.shape[0]}"
                                    )
                                extracted = bgr
            if extracted is not None:
                yield LoadedPage(page_num=pnum, image=extracted, source="native")
            else:
                zoom = render_dpi / 72.0
                est_w = math.ceil(float(page.rect.width) * zoom)
                est_h = math.ceil(float(page.rect.height) * zoom)
                if est_w * est_h > MAX_PAGE_PIXELS:
                    raise ValueError(
                        f"Page {pnum} estimated render exceeds {MAX_PAGE_PIXELS} pixels: "
                        f"{est_w}x{est_h} at {render_dpi} DPI"
                    )
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
                if pix.width <= 0 or pix.height <= 0:
                    raise ValueError(f"Page {pnum} rendered to an empty image at {render_dpi} DPI")
                if pix.width * pix.height > MAX_PAGE_PIXELS:
                    raise ValueError(
                        f"Page {pnum} rendered image exceeds {MAX_PAGE_PIXELS} pixels: "
                        f"{pix.width}x{pix.height}"
                    )
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                yield LoadedPage(page_num=pnum, image=bgr, source="rendered")
    finally:
        doc.close()


def load_pdf_pages(
    pdf_path: str | Path,
    render_dpi: int = 250,
    max_pages: int = MAX_PAGES,
) -> list[LoadedPage]:
    """Load all PDF pages into memory as BGR numpy arrays."""
    return list(iter_pdf_pages(pdf_path, render_dpi=render_dpi, max_pages=max_pages))
