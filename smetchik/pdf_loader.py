"""PDF page rasterization / lossless native image extraction."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import pymupdf as fitz
import numpy as np


@dataclass
class LoadedPage:
    page_num: int  # 1-based
    image: np.ndarray  # BGR uint8
    source: str  # "native" or "rendered"


def load_pdf_pages(pdf_path: str | Path, render_dpi: int = 250) -> list[LoadedPage]:
    """Load each PDF page as a BGR numpy array.

    If a page consists of a single full-page embedded raster image with zero
    PDF rotation and no vector drawings or annotations, extract the native image
    bytes losslessly to avoid resampling artifacts. Otherwise render the page
    via PyMuPDF at ``render_dpi``.
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF file not found: {path}")

    doc = fitz.open(str(path))
    pages: list[LoadedPage] = []
    try:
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
                        raw = np.frombuffer(base["image"], dtype=np.uint8)
                        bgr = cv2.imdecode(raw, cv2.IMREAD_COLOR)
                        if bgr is not None and bgr.size > 0:
                            extracted = bgr
            if extracted is not None:
                pages.append(LoadedPage(page_num=pnum, image=extracted, source="native"))
            else:
                zoom = render_dpi / 72.0
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                pages.append(LoadedPage(page_num=pnum, image=bgr, source="rendered"))
    finally:
        doc.close()
    return pages
