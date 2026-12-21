"""PDF page rasterization / lossless native image extraction."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import io
import math
from pathlib import Path

import cv2
import pymupdf as fitz
import numpy as np


MAX_PAGE_PIXELS = 120_000_000
MAX_PAGES = 500
MAX_NATIVE_IMAGE_BYTES = 100 * 1024 * 1024
SUPPORTED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})


def _load_image_pages(path: Path, max_pages: int = MAX_PAGES) -> Iterator[LoadedPage]:
    """Load a standalone image (including EXIF rotation & multi-page TIFF) as BGR numpy frames."""
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_PAGE_PIXELS

    file_size = path.stat().st_size
    if file_size > MAX_NATIVE_IMAGE_BYTES:
        raise ValueError(
            f"Image file exceeds {MAX_NATIVE_IMAGE_BYTES} bytes: {file_size}"
        )
    if file_size <= 0:
        raise ValueError(f"Image file is empty: {path}")

    try:
        cm = Image.open(path)
    except Image.DecompressionBombError as exc:
        raise ValueError(f"Image exceeds {MAX_PAGE_PIXELS} pixels: {path}") from exc

    with cm as img:
        n_frames = int(getattr(img, "n_frames", 1))
        if n_frames > max_pages:
            raise ValueError(f"Image exceeds maximum page limit ({max_pages}): {n_frames} frames")
        for idx in range(n_frames):
            if n_frames > 1:
                img.seek(idx)
            w0, h0 = img.size
            if w0 <= 0 or h0 <= 0:
                raise ValueError(f"Image frame {idx + 1} is empty: {path}")
            if w0 * h0 > MAX_PAGE_PIXELS:
                raise ValueError(
                    f"Image frame {idx + 1} exceeds {MAX_PAGE_PIXELS} pixels: {w0}x{h0}"
                )
            frame = ImageOps.exif_transpose(img)
            w1, h1 = frame.size
            if w1 * h1 > MAX_PAGE_PIXELS:
                raise ValueError(
                    f"Image frame {idx + 1} exceeds {MAX_PAGE_PIXELS} pixels: {w1}x{h1}"
                )
            if frame.mode in ("RGBA", "LA", "PA") or (frame.mode == "P" and "transparency" in frame.info):
                rgba = frame.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                rgb = bg
            else:
                rgb = frame.convert("RGB")
            arr = np.asarray(rgb, dtype=np.uint8)
            bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
            yield LoadedPage(page_num=idx + 1, image=bgr, source="image")


@dataclass
class LoadedPage:
    page_num: int  # 1-based
    image: np.ndarray  # BGR uint8
    source: str  # "native" or "rendered"


def _open_validated_pdf(path: Path, max_pages: int = MAX_PAGES) -> fitz.Document:
    """Validate %PDF- header, truncation warnings, encryption, and page bounds before returning open Document."""
    with path.open("rb") as fh:
        head = fh.read(1024)
        fh.seek(0, 2)
        fsize = fh.tell()
        if fsize > 2048:
            fh.seek(fsize - 2048)
        else:
            fh.seek(0)
        tail = fh.read(2048)
    if b"%PDF-" not in head:
        raise ValueError(f"Unsupported or invalid PDF file (missing %PDF- header): {path}")
    has_eof = b"%%EOF" in tail

    fitz.TOOLS.mupdf_warnings(reset=True)
    doc = fitz.open(str(path), filetype="pdf")
    try:
        if doc.is_encrypted:
            raise ValueError(f"PDF is encrypted / password-protected: {path}")
        open_warn = fitz.TOOLS.mupdf_warnings(reset=True).lower()
        if not has_eof and (
            "cannot find startxref" in open_warn
            or "missing 'endobj'" in open_warn
            or "syntax error" in open_warn
        ):
            raise ValueError(f"PDF file appears truncated or corrupted: {path}")
        if len(doc) < 1:
            raise ValueError(f"PDF contains no pages: {path}")
        if len(doc) > max_pages:
            raise ValueError(f"PDF exceeds maximum page limit ({max_pages}): {len(doc)} pages")
        return doc
    except Exception:
        doc.close()
        raise


def validate_pdf_file(pdf_path: str | Path, max_pages: int = MAX_PAGES) -> int:
    """Validate a PDF file using the shared loader rules and return its page count."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF file not found: {path}")
    if path.is_dir():
        raise ValueError(f"Expected a PDF file, got directory: {path}")
    doc = _open_validated_pdf(path, max_pages=max_pages)
    try:
        return int(len(doc))
    finally:
        doc.close()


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

    if path.suffix.lower() in SUPPORTED_IMAGE_EXTS:
        yield from _load_image_pages(path, max_pages=max_pages)
        return

    doc = _open_validated_pdf(path, max_pages=max_pages)
    try:
        for idx, page in enumerate(doc):
            pnum = idx + 1
            extracted = None
            if page.rotation == 0 and not page.get_drawings() and not list(page.annots() or []):
                imgs = page.get_images(full=True)
                if len(imgs) == 1 and int(imgs[0][1] or 0) == 0:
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
                            cs_name = str(base.get("cs-name") or "").lower()
                            from PIL import Image as _PILImage

                            _PILImage.MAX_IMAGE_PIXELS = MAX_PAGE_PIXELS
                            try:
                                with _PILImage.open(io.BytesIO(raw_bytes)) as _pim:
                                    pw, ph = _pim.size
                                if pw <= 0 or ph <= 0 or pw * ph > MAX_PAGE_PIXELS:
                                    raise ValueError(
                                        f"Page {pnum} native image exceeds {MAX_PAGE_PIXELS} pixels: {pw}x{ph}"
                                    )
                            except _PILImage.DecompressionBombError as exc:
                                raise ValueError(
                                    f"Page {pnum} native image exceeds {MAX_PAGE_PIXELS} pixels"
                                ) from exc
                            except ValueError:
                                raise
                            except Exception:
                                decoded = None
                            else:
                                decoded = cv2.imdecode(raw, cv2.IMREAD_UNCHANGED)
                            if decoded is not None and decoded.dtype == np.uint16:
                                decoded = (decoded >> 8).astype(np.uint8)
                            bgr: np.ndarray | None = None
                            if decoded is not None and decoded.size > 0:
                                if decoded.ndim == 2:
                                    bgr = cv2.cvtColor(decoded, cv2.COLOR_GRAY2BGR)
                                elif decoded.shape[2] == 4:
                                    if "cmyk" not in cs_name:
                                        alpha = decoded[:, :, 3:4].astype(np.float32) / 255.0
                                        bgr = np.clip(
                                            decoded[:, :, :3].astype(np.float32) * alpha + 255.0 * (1.0 - alpha),
                                            0,
                                            255,
                                        ).astype(np.uint8)
                                elif decoded.shape[2] == 2:
                                    alpha = decoded[:, :, 1:2].astype(np.float32) / 255.0
                                    gray = np.clip(
                                        decoded[:, :, 0:1].astype(np.float32) * alpha + 255.0 * (1.0 - alpha),
                                        0,
                                        255,
                                    ).astype(np.uint8)
                                    bgr = cv2.cvtColor(gray[:, :, 0], cv2.COLOR_GRAY2BGR)
                                else:
                                    bgr = decoded[:, :, :3]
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
