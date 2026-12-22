"""PDF page rasterization / lossless native image extraction (pypdf + pypdfium2, Apache-2.0/BSD-3)."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import io
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from pypdf import PdfReader
from pypdf.errors import EmptyFileError, PdfReadError, PdfStreamError
from pypdf.generic import ContentStream, NameObject
import pypdfium2 as pdfium


MAX_PAGE_PIXELS = 120_000_000
MAX_PAGES = 500
MAX_NATIVE_IMAGE_BYTES = 100 * 1024 * 1024
SUPPORTED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})

_ALLOWED_IMAGE_ONLY_OPS = frozenset({b"q", b"Q", b"cm", b"Do"})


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
    source: str  # "native", "rendered", or "image"


def _open_validated_reader(path: Path, max_pages: int = MAX_PAGES) -> PdfReader:
    """Validate %PDF- header, %%EOF, encryption, structure, and page bounds."""
    with path.open("rb") as fh:
        head = fh.read(1024)
        fh.seek(0, 2)
        fsize = fh.tell()
        if fsize == 0:
            raise ValueError(f"PDF file is empty: {path}")
        if fsize > 2048:
            fh.seek(fsize - 2048)
        else:
            fh.seek(0)
        tail = fh.read(2048)
    if b"%PDF-" not in head:
        raise ValueError(f"Unsupported or invalid PDF file (missing %PDF- header): {path}")
    has_eof = b"%%EOF" in tail

    try:
        reader = PdfReader(str(path), strict=False)
    except (EmptyFileError, PdfReadError, PdfStreamError) as exc:
        raise ValueError(f"PDF file appears truncated or corrupted: {path}") from exc

    if reader.is_encrypted:
        raise ValueError(f"PDF is encrypted / password-protected: {path}")

    if not has_eof:
        # Cross-check trailer / root readability; truncated PDFs without %%EOF are rejected
        try:
            _ = reader.trailer.get("/Root")
            n_pages_check = len(reader.pages)
        except Exception as exc:
            raise ValueError(f"PDF file appears truncated or corrupted: {path}") from exc
        if n_pages_check < 1:
            raise ValueError(f"PDF file appears truncated or corrupted: {path}")
        if b"startxref" not in tail:
            raise ValueError(f"PDF file appears truncated or corrupted: {path}")

    try:
        n_pages = len(reader.pages)
    except (PdfReadError, PdfStreamError, ValueError, KeyError) as exc:
        raise ValueError(f"PDF file appears truncated or corrupted: {path}") from exc

    if n_pages < 1:
        raise ValueError(f"PDF contains no pages: {path}")
    if n_pages > max_pages:
        raise ValueError(f"PDF exceeds maximum page limit ({max_pages}): {n_pages} pages")
    return reader


def validate_pdf_file(pdf_path: str | Path, max_pages: int = MAX_PAGES) -> int:
    """Validate a PDF file using the shared loader rules and return its page count."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF file not found: {path}")
    if path.is_dir():
        raise ValueError(f"Expected a PDF file, got directory: {path}")
    reader = _open_validated_reader(path, max_pages=max_pages)
    return int(len(reader.pages))


def _matmul_ctm(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _page_box_tuple(page: Any) -> tuple[float, float, float, float]:
    mb = page.mediabox
    x0, y0, x1, y1 = float(mb.left), float(mb.bottom), float(mb.right), float(mb.top)
    cb = getattr(page, "cropbox", None)
    if cb is not None:
        cx0, cy0, cx1, cy1 = float(cb.left), float(cb.bottom), float(cb.right), float(cb.top)
        ix0, iy0 = max(x0, cx0), max(y0, cy0)
        ix1, iy1 = min(x1, cx1), min(y1, cy1)
        if ix1 > ix0 and iy1 > iy0:
            return ix0, iy0, ix1, iy1
    return x0, y0, x1, y1


def _filter_names(img_obj: Any) -> list[str]:
    flt = img_obj.get("/Filter")
    if flt is None:
        return []
    if isinstance(flt, list):
        return [str(x) for x in flt]
    return [str(flt)]


def _extract_single_native_bgr(reader: PdfReader, page: Any, page_num: int) -> np.ndarray | None:
    """Losslessly extract a single full-page raster image when no rotation, annots, or vector ops exist."""
    rot = int(page.get("/Rotate", 0) or 0) % 360
    if rot != 0:
        return None
    annots = page.get("/Annots")
    if annots is not None:
        try:
            a_obj = annots.get_object()
            if len(a_obj) > 0:
                return None
        except Exception:
            return None

    resources = page.get("/Resources")
    if resources is None:
        return None
    res_obj = resources.get_object()
    xobj_ref = res_obj.get("/XObject") if hasattr(res_obj, "get") else None
    if xobj_ref is None:
        return None
    xobjs = xobj_ref.get_object()

    contents = page.get_contents()
    if contents is None:
        return None
    try:
        cs = ContentStream(contents, reader)
    except Exception:
        return None

    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack: list[tuple[float, ...]] = []
    drawn_images: list[tuple[str, tuple[float, ...]]] = []

    for operands, operator in cs.operations:
        if operator not in _ALLOWED_IMAGE_ONLY_OPS:
            return None
        if operator == b"q":
            stack.append(ctm)
        elif operator == b"Q":
            if stack:
                ctm = stack.pop()
        elif operator == b"cm":
            if len(operands) != 6:
                return None
            vals = tuple(float(v) for v in operands)
            ctm = _matmul_ctm(ctm, vals)
        elif operator == b"Do":
            if len(operands) != 1 or not isinstance(operands[0], NameObject):
                return None
            drawn_images.append((str(operands[0]), ctm))

    if len(drawn_images) != 1:
        return None

    name, draw_ctm = drawn_images[0]
    if name not in xobjs:
        return None
    img_obj = xobjs[name].get_object()
    if img_obj.get("/Subtype") != "/Image":
        return None
    if img_obj.get("/SMask") is not None or img_obj.get("/Mask") is not None:
        return None
    if bool(img_obj.get("/ImageMask", False)):
        return None

    # Require upright axis-aligned placement without rotation/skew/mirroring
    a, b, c, d, e, f = draw_ctm
    if abs(b) > 1e-3 or abs(c) > 1e-3 or a <= 0 or d <= 0:
        return None

    px0, py0, px1, py1 = _page_box_tuple(page)
    page_area = max(1.0, (px1 - px0) * (py1 - py0))
    ix0, iy0 = max(px0, e), max(py0, f)
    ix1, iy1 = min(px1, e + a), min(py1, f + d)
    if ix1 <= ix0 or iy1 <= iy0:
        return None
    cov = ((ix1 - ix0) * (iy1 - iy0)) / page_area
    if cov < 0.85:
        return None

    if img_obj.get("/Decode") is not None:
        return None

    nat_w = int(img_obj.get("/Width", 0) or 0)
    nat_h = int(img_obj.get("/Height", 0) or 0)
    if nat_w <= 0 or nat_h <= 0:
        return None
    if nat_w * nat_h > MAX_PAGE_PIXELS:
        raise ValueError(
            f"Page {page_num} native image exceeds {MAX_PAGE_PIXELS} pixels: {nat_w}x{nat_h}"
        )

    filters = _filter_names(img_obj)
    bpc = int(img_obj.get("/BitsPerComponent", 8) or 8)
    cs_val = img_obj.get("/ColorSpace")
    try:
        cs_resolved = cs_val.get_object() if hasattr(cs_val, "get_object") else cs_val
    except Exception:
        return None
    cs_name = str(cs_resolved).lower() if cs_resolved is not None else ""
    if "cmyk" in cs_name:
        return None

    # Encoded image streams (single-stage JPEG / JPEG2000): forbid chained pre-filters before size guard
    if filters in (["/DCTDecode"], ["/JPXDecode"]):
        raw_stream = getattr(img_obj, "_data", None)
        if isinstance(raw_stream, (bytes, bytearray)) and len(raw_stream) > MAX_NATIVE_IMAGE_BYTES:
            raise ValueError(
                f"Page {page_num} native image exceeds {MAX_NATIVE_IMAGE_BYTES} bytes: {len(raw_stream)}"
            )
        try:
            raw_bytes = img_obj.get_data()
        except Exception:
            return None
        if not raw_bytes:
            return None
        if len(raw_bytes) > MAX_NATIVE_IMAGE_BYTES:
            raise ValueError(
                f"Page {page_num} native image exceeds {MAX_NATIVE_IMAGE_BYTES} bytes: {len(raw_bytes)}"
            )
        from PIL import Image as _PILImage

        _PILImage.MAX_IMAGE_PIXELS = MAX_PAGE_PIXELS
        try:
            with _PILImage.open(io.BytesIO(raw_bytes)) as _pim:
                pw, ph = _pim.size
            if pw <= 0 or ph <= 0 or pw * ph > MAX_PAGE_PIXELS:
                raise ValueError(
                    f"Page {page_num} native image exceeds {MAX_PAGE_PIXELS} pixels: {pw}x{ph}"
                )
        except _PILImage.DecompressionBombError as exc:
            raise ValueError(f"Page {page_num} native image exceeds {MAX_PAGE_PIXELS} pixels") from exc
        except ValueError:
            raise
        except Exception:
            return None

        decoded = cv2.imdecode(np.frombuffer(raw_bytes, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if decoded is None or decoded.size == 0:
            return None
        if decoded.dtype == np.uint16:
            decoded = (decoded >> 8).astype(np.uint8)
        if decoded.ndim == 2:
            bgr = cv2.cvtColor(decoded, cv2.COLOR_GRAY2BGR)
        elif decoded.shape[2] == 4:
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
        if bgr.shape[0] * bgr.shape[1] > MAX_PAGE_PIXELS:
            raise ValueError(
                f"Page {page_num} native image exceeds {MAX_PAGE_PIXELS} pixels: {bgr.shape[1]}x{bgr.shape[0]}"
            )
        return bgr

    # Uncompressed or FlateDecode raw pixel buffers (DeviceRGB / DeviceGray, 8 or 16 bpc)
    if (not filters or filters == ["/FlateDecode"]) and bpc in (8, 16):
        is_rgb = cs_name == "/devicergb"
        is_gray = cs_name == "/devicegray"
        if not (is_rgb or is_gray):
            return None
        bytes_per_sample = bpc // 8
        channels = 3 if is_rgb else 1
        expected_len = nat_w * nat_h * channels * bytes_per_sample
        if expected_len > MAX_NATIVE_IMAGE_BYTES:
            return None
        try:
            raw_bytes = img_obj.get_data()
        except Exception:
            return None
        if len(raw_bytes) != expected_len:
            return None
        if bpc == 16:
            arr16 = np.frombuffer(raw_bytes, dtype=">u2")
            arr8 = (arr16 >> 8).astype(np.uint8)
        else:
            arr8 = np.frombuffer(raw_bytes, dtype=np.uint8)
        if is_rgb:
            rgb = arr8.reshape(nat_h, nat_w, 3)
            return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        gray = arr8.reshape(nat_h, nat_w)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    return None


def _render_pdfium_page(
    pd_doc: pdfium.PdfDocument,
    idx: int,
    render_dpi: int,
    page_num: int,
    max_page_pixels: int = MAX_PAGE_PIXELS,
) -> np.ndarray:
    page = pd_doc[idx]
    bitmap = None
    try:
        pw_pt, ph_pt = page.get_size()
        zoom = render_dpi / 72.0
        est_w = math.ceil(float(pw_pt) * zoom)
        est_h = math.ceil(float(ph_pt) * zoom)
        if est_w <= 0 or est_h <= 0:
            raise ValueError(f"Page {page_num} rendered to an empty image at {render_dpi} DPI")
        if est_w * est_h > max_page_pixels:
            if max_page_pixels < MAX_PAGE_PIXELS and est_w * est_h <= MAX_PAGE_PIXELS:
                zoom *= math.sqrt(max_page_pixels / float(est_w * est_h))
                est_w = max(1, math.ceil(float(pw_pt) * zoom))
                est_h = max(1, math.ceil(float(ph_pt) * zoom))
                for _ in range(8):
                    if est_w * est_h <= max_page_pixels:
                        break
                    ratio = math.sqrt(max_page_pixels / float(est_w * est_h))
                    zoom *= min(0.99, ratio * 0.995)
                    est_w = max(1, math.ceil(float(pw_pt) * zoom))
                    est_h = max(1, math.ceil(float(ph_pt) * zoom))
                if est_w * est_h > max_page_pixels:
                    # Extreme aspect ratio where ceil clamps one dimension to 1 px.
                    zoom = min(
                        zoom,
                        (max_page_pixels / max(1, est_h)) / max(float(pw_pt), 1e-6),
                        (max_page_pixels / max(1, est_w)) / max(float(ph_pt), 1e-6),
                    )
                    est_w = max(1, math.ceil(float(pw_pt) * zoom))
                    est_h = max(1, math.ceil(float(ph_pt) * zoom))
            elif max_page_pixels < MAX_PAGE_PIXELS and est_w * est_h > MAX_PAGE_PIXELS:
                raise ValueError(
                    f"Page {page_num} estimated render exceeds {MAX_PAGE_PIXELS} pixels: "
                    f"{est_w}x{est_h} at {render_dpi} DPI"
                )
            else:
                raise ValueError(
                    f"Page {page_num} estimated render exceeds {MAX_PAGE_PIXELS} pixels: "
                    f"{est_w}x{est_h} at {render_dpi} DPI"
                )
        bitmap = page.render(scale=zoom, fill_color=(255, 255, 255, 255), rev_byteorder=False)
        arr = bitmap.to_numpy()
        mode = str(getattr(bitmap, "mode", "BGR")).upper()
        if arr.ndim == 2 or mode == "L":
            bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
        elif mode.startswith("RGB"):
            bgr = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2BGR)
        else:
            bgr = arr[:, :, :3].copy()
        if bgr.shape[0] <= 0 or bgr.shape[1] <= 0:
            raise ValueError(f"Page {page_num} rendered to an empty image at {render_dpi} DPI")
        if bgr.shape[0] * bgr.shape[1] > MAX_PAGE_PIXELS:
            raise ValueError(
                f"Page {page_num} rendered image exceeds {MAX_PAGE_PIXELS} pixels: "
                f"{bgr.shape[1]}x{bgr.shape[0]}"
            )
        return bgr
    finally:
        if bitmap is not None:
            bitmap.close()
        page.close()


def iter_pdf_pages(
    pdf_path: str | Path,
    render_dpi: int = 250,
    max_pages: int = MAX_PAGES,
    max_page_pixels: int = MAX_PAGE_PIXELS,
) -> Iterator[LoadedPage]:
    """Yield each PDF page lazily as a BGR numpy array (keeps 1 page in RAM).

    If a page consists of a single full-page embedded raster image with zero
    PDF rotation and no vector drawings or annotations, extract the native image
    bytes losslessly to avoid resampling artifacts. Otherwise render the page
    via PDFium (pypdfium2) at ``render_dpi``.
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

    reader = _open_validated_reader(path, max_pages=max_pages)
    pd_doc: pdfium.PdfDocument | None = None
    try:
        for idx, page in enumerate(reader.pages):
            pnum = idx + 1
            extracted = _extract_single_native_bgr(reader, page, pnum)
            if extracted is not None:
                yield LoadedPage(page_num=pnum, image=extracted, source="native")
            else:
                if pd_doc is None:
                    pd_doc = pdfium.PdfDocument(str(path))
                bgr = _render_pdfium_page(pd_doc, idx, render_dpi, pnum, max_page_pixels=max_page_pixels)
                yield LoadedPage(page_num=pnum, image=bgr, source="rendered")
    finally:
        if pd_doc is not None:
            pd_doc.close()


def load_pdf_pages(
    pdf_path: str | Path,
    render_dpi: int = 250,
    max_pages: int = MAX_PAGES,
) -> list[LoadedPage]:
    """Load all PDF pages into memory as BGR numpy arrays."""
    return list(iter_pdf_pages(pdf_path, render_dpi=render_dpi, max_pages=max_pages))
