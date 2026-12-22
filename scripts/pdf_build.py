"""Pure-pypdf PDF builder helpers (replaces PyMuPDF in Studio batch packing and tests)."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    EncodedStreamObject,
    NameObject,
    NumberObject,
)


def _attach_image_xobject(
    writer: PdfWriter,
    page,
    *,
    width_px: int,
    height_px: int,
    page_w_pt: float,
    page_h_pt: float,
    raw_jpeg_bytes: bytes | None = None,
    raw_rgb_bytes: bytes | None = None,
    raw_gray_bytes: bytes | None = None,
    raw_gray16_bytes: bytes | None = None,
    smask_bytes: bytes | None = None,
) -> None:
    if raw_jpeg_bytes is not None:
        xo = EncodedStreamObject()
        xo[NameObject("/Filter")] = NameObject("/DCTDecode")
        xo._data = raw_jpeg_bytes  # noqa: SLF001
        cs_name = "/DeviceRGB"
        bpc = 8
    elif raw_gray16_bytes is not None:
        ds = DecodedStreamObject()
        ds.set_data(raw_gray16_bytes)
        xo = ds.flate_encode()
        cs_name = "/DeviceGray"
        bpc = 16
    elif raw_gray_bytes is not None:
        ds = DecodedStreamObject()
        ds.set_data(raw_gray_bytes)
        xo = ds.flate_encode()
        cs_name = "/DeviceGray"
        bpc = 8
    elif raw_rgb_bytes is not None:
        ds = DecodedStreamObject()
        ds.set_data(raw_rgb_bytes)
        xo = ds.flate_encode()
        cs_name = "/DeviceRGB"
        bpc = 8
    else:
        raise ValueError("No image stream supplied")

    xo[NameObject("/Type")] = NameObject("/XObject")
    xo[NameObject("/Subtype")] = NameObject("/Image")
    xo[NameObject("/Width")] = NumberObject(width_px)
    xo[NameObject("/Height")] = NumberObject(height_px)
    xo[NameObject("/ColorSpace")] = NameObject(cs_name)
    xo[NameObject("/BitsPerComponent")] = NumberObject(bpc)

    if smask_bytes is not None:
        sm = DecodedStreamObject()
        sm.set_data(smask_bytes)
        sm_enc = sm.flate_encode()
        sm_enc[NameObject("/Type")] = NameObject("/XObject")
        sm_enc[NameObject("/Subtype")] = NameObject("/Image")
        sm_enc[NameObject("/Width")] = NumberObject(width_px)
        sm_enc[NameObject("/Height")] = NumberObject(height_px)
        sm_enc[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
        sm_enc[NameObject("/BitsPerComponent")] = NumberObject(8)
        xo[NameObject("/SMask")] = writer._add_object(sm_enc)  # noqa: SLF001

    xo_ref = writer._add_object(xo)  # noqa: SLF001
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): xo_ref})}
    )
    cs = DecodedStreamObject()
    cs.set_data(f"q {page_w_pt:.4f} 0 0 {page_h_pt:.4f} 0 0 cm /Im0 Do Q\n".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(cs)  # noqa: SLF001


def add_rgb_image_page(
    writer: PdfWriter,
    rgb_or_gray_img: Image.Image,
    *,
    dpi: float = 200.0,
    jpeg_quality: int | None = None,
    preserve_alpha: bool = False,
):
    w, h = rgb_or_gray_img.size
    pw = w * 72.0 / dpi
    ph = h * 72.0 / dpi
    page = writer.add_blank_page(width=pw, height=ph)
    if preserve_alpha and rgb_or_gray_img.mode == "RGBA":
        rgb = rgb_or_gray_img.convert("RGB")
        alpha = rgb_or_gray_img.split()[3]
        _attach_image_xobject(
            writer,
            page,
            width_px=w,
            height_px=h,
            page_w_pt=pw,
            page_h_pt=ph,
            raw_rgb_bytes=rgb.tobytes(),
            smask_bytes=alpha.tobytes(),
        )
    elif jpeg_quality is not None:
        buf = io.BytesIO()
        rgb_or_gray_img.convert("RGB").save(buf, format="JPEG", quality=jpeg_quality)
        _attach_image_xobject(
            writer,
            page,
            width_px=w,
            height_px=h,
            page_w_pt=pw,
            page_h_pt=ph,
            raw_jpeg_bytes=buf.getvalue(),
        )
    elif rgb_or_gray_img.mode == "I;16":
        import numpy as np

        arr = np.asarray(rgb_or_gray_img, dtype=">u2")
        _attach_image_xobject(
            writer,
            page,
            width_px=w,
            height_px=h,
            page_w_pt=pw,
            page_h_pt=ph,
            raw_gray16_bytes=arr.tobytes(),
        )
    elif rgb_or_gray_img.mode == "L":
        _attach_image_xobject(
            writer,
            page,
            width_px=w,
            height_px=h,
            page_w_pt=pw,
            page_h_pt=ph,
            raw_gray_bytes=rgb_or_gray_img.tobytes(),
        )
    else:
        _attach_image_xobject(
            writer,
            page,
            width_px=w,
            height_px=h,
            page_w_pt=pw,
            page_h_pt=ph,
            raw_rgb_bytes=rgb_or_gray_img.convert("RGB").tobytes(),
        )
    return page


def add_vector_rect_overlay(
    writer: PdfWriter,
    page,
    x: float,
    y: float,
    w: float,
    h: float,
    fill_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> None:
    """Append a filled vector rectangle on top of existing page contents."""
    r, g, b = fill_rgb
    op = f"q {r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f Q\n".encode("ascii")
    existing = page.get_contents()
    prev = existing.get_data() if existing is not None else b""
    cs = DecodedStreamObject()
    cs.set_data(prev + b"\n" + op)
    page[NameObject("/Contents")] = writer._add_object(cs)  # noqa: SLF001


def _append_single_image_to_writer(
    writer: PdfWriter,
    name: str,
    raw_bytes: bytes,
    *,
    max_images: int,
    max_pixels: int,
    max_total_pixels: int,
    total_pages: int,
    total_pixels: int,
) -> tuple[int, int]:
    """Validate and append one image (or multi-frame TIFF) to an open PdfWriter."""
    if not raw_bytes:
        raise ValueError(f"Пустой файл: {name}")
    with Image.open(io.BytesIO(raw_bytes)) as img:
        src_fmt = (img.format or "").upper()
        n_frames = int(getattr(img, "n_frames", 1))
        if n_frames <= 0:
            raise ValueError(f"Изображение не содержит кадров: {name}")
        for f_idx in range(n_frames):
            if total_pages >= max_images:
                raise ValueError(f"Суммарно больше {max_images} страниц в пачке фото")
            if n_frames > 1:
                img.seek(f_idx)
            w0, h0 = img.size
            if w0 <= 0 or h0 <= 0:
                raise ValueError(f"Некорректный размер изображения: {name}")
            if w0 * h0 > max_pixels:
                raise ValueError(f"Изображение слишком велико ({w0}x{h0}): {name}")
            exif_orient = img.getexif().get(274, 1) if hasattr(img, "getexif") else 1
            frame = ImageOps.exif_transpose(img)
            w, h = frame.size
            if w * h > max_pixels:
                raise ValueError(f"Изображение слишком велико ({w}x{h}): {name}")
            if total_pixels + (w * h) > max_total_pixels:
                raise ValueError(
                    f"Суммарный размер пачки фото превышает лимит {max_total_pixels // 1_000_000} Мпкс"
                )
            has_alpha = frame.mode in ("RGBA", "LA", "PA") or (
                frame.mode == "P" and "transparency" in frame.info
            )
            page = writer.add_blank_page(width=float(w), height=float(h))
            if (
                src_fmt == "JPEG"
                and n_frames == 1
                and exif_orient in (None, 1)
                and frame.mode == "RGB"
                and not has_alpha
            ):
                _attach_image_xobject(
                    writer,
                    page,
                    width_px=w,
                    height_px=h,
                    page_w_pt=float(w),
                    page_h_pt=float(h),
                    raw_jpeg_bytes=raw_bytes,
                )
            else:
                if has_alpha:
                    rgba = frame.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    rgb = bg
                else:
                    rgb = frame.convert("RGB")
                _attach_image_xobject(
                    writer,
                    page,
                    width_px=w,
                    height_px=h,
                    page_w_pt=float(w),
                    page_h_pt=float(h),
                    raw_rgb_bytes=rgb.tobytes(),
                )
            total_pages += 1
            total_pixels += w * h
    return total_pages, total_pixels


def pack_images_to_pdf(
    items: list[tuple[str, bytes]],
    out_pdf: Path,
    *,
    max_images: int = 200,
    max_pixels: int = 120_000_000,
    max_total_pixels: int = 400_000_000,
) -> int:
    """Pack uploaded images (EXIF-oriented, alpha flattened over white) into a lossless PDF."""
    Image.MAX_IMAGE_PIXELS = max_pixels
    if not items:
        raise ValueError("Список изображений пуст")
    if len(items) > max_images:
        raise ValueError(f"Слишком много изображений (максимум {max_images})")

    writer = PdfWriter()
    total_pages = 0
    total_pixels = 0
    for name, raw_bytes in items:
        total_pages, total_pixels = _append_single_image_to_writer(
            writer,
            name,
            raw_bytes,
            max_images=max_images,
            max_pixels=max_pixels,
            max_total_pixels=max_total_pixels,
            total_pages=total_pages,
            total_pixels=total_pixels,
        )

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        writer.write(fh)
    return total_pages


def pack_image_stream_to_pdf(
    item_iter,
    out_pdf: Path,
    *,
    max_images: int = 200,
    max_pixels: int = 120_000_000,
    max_total_pixels: int = 400_000_000,
) -> int:
    """Stream uploaded images one at a time into a PDF without buffering the whole batch in RAM."""
    Image.MAX_IMAGE_PIXELS = max_pixels
    writer = PdfWriter()
    total_pages = 0
    total_pixels = 0
    count = 0
    for name, raw_bytes in item_iter:
        count += 1
        if count > max_images:
            raise ValueError(f"Слишком много изображений (максимум {max_images})")
        total_pages, total_pixels = _append_single_image_to_writer(
            writer,
            name,
            raw_bytes,
            max_images=max_images,
            max_pixels=max_pixels,
            max_total_pixels=max_total_pixels,
            total_pages=total_pages,
            total_pixels=total_pixels,
        )
    if count == 0 or total_pages == 0:
        raise ValueError("Список изображений пуст")
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        writer.write(fh)
    return total_pages


def write_encrypted_pdf(src_pdf: Path, dst_pdf: Path, user_pw: str, owner_pw: str) -> None:
    reader = PdfReader(str(src_pdf))
    writer = PdfWriter()
    for p in reader.pages:
        writer.add_page(p)
    writer.encrypt(user_password=user_pw, owner_password=owner_pw)
    with dst_pdf.open("wb") as fh:
        writer.write(fh)
