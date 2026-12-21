"""Synthetic GOST/SPDS scanned PDF generator for offline validation (zero overfitting)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter

from pathlib import Path as _Path
import sys as _sys

_SCRIPTS_DIR = str(_Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_DIR)
from pdf_build import add_rgb_image_page  # noqa: E402


def _load_font(size: int, italic: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        r"C:\Windows\Fonts\ariali.ttf" if italic else r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\cour.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf" if italic else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf" if italic else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, size=size)
    return ImageFont.load_default()


def _draw_table(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    col_widths: list[int],
    row_heights: list[int],
    rows: list[list[str]],
    centered_rows: set[int] | None = None,
    font_size: int = 24,
) -> tuple[int, int]:
    font = _load_font(font_size, italic=False)
    centered_rows = centered_rows or set()
    xs = [x0]
    for cw in col_widths:
        xs.append(xs[-1] + cw)
    ys = [y0]
    for rh in row_heights:
        ys.append(ys[-1] + rh)

    for y in ys:
        draw.line([(xs[0], y), (xs[-1], y)], fill=0, width=3)
    for x in xs:
        draw.line([(x, ys[0]), (x, ys[-1])], fill=0, width=3)

    for r_idx, row in enumerate(rows):
        if r_idx >= len(row_heights):
            break
        ry1, ry2 = ys[r_idx], ys[r_idx + 1]
        for c_idx, cell_text in enumerate(row):
            if c_idx >= len(col_widths) or not cell_text:
                continue
            rx1, rx2 = xs[c_idx], xs[c_idx + 1]
            lines = cell_text.split("\n")
            line_h = font_size + 6
            total_h = len(lines) * line_h
            cur_y = ry1 + max(4, (ry2 - ry1 - total_h) // 2)
            for ln in lines:
                bbox = draw.textbbox((0, 0), ln, font=font)
                tw = bbox[2] - bbox[0]
                if r_idx in centered_rows or c_idx in (0, 2, 3, 5, 6) and len(col_widths) >= 8:
                    tx = rx1 + max(6, (rx2 - rx1 - tw) // 2)
                elif len(col_widths) == 5 and (r_idx in centered_rows or c_idx in (0, 2, 3)):
                    tx = rx1 + max(6, (rx2 - rx1 - tw) // 2)
                else:
                    tx = rx1 + 10
                draw.text((tx, cur_y), ln, fill=0, font=font)
                cur_y += line_h
    return xs[-1], ys[-1]


def _draw_title_block(draw: ImageDraw.ImageDraw, x_right: int, y_bot: int, sheet_title: str, doc_code: str = "100-26-ТС") -> None:
    font = _load_font(24)
    small = _load_font(18)
    w_box = 1100
    h_box = 240
    x1 = x_right - w_box
    y1 = y_bot - h_box
    draw.rectangle([x1, y1, x_right, y_bot], outline=0, width=3)
    draw.line([(x1 + 360, y1), (x1 + 360, y_bot)], fill=0, width=3)
    draw.line([(x1, y1 + 80), (x_right, y1 + 80)], fill=0, width=2)
    draw.line([(x1, y1 + 160), (x_right, y1 + 160)], fill=0, width=2)
    draw.text((x1 + 15, y1 + 25), "Изм.  Кол.  Лист", fill=0, font=small)
    draw.text((x1 + 15, y1 + 105), "Разработ.  Подп.  Дата", fill=0, font=small)
    draw.text((x1 + 15, y1 + 185), "Проверил   Стадия Листов", fill=0, font=small)
    draw.text((x1 + 420, y1 + 25), doc_code, fill=0, font=font)
    draw.text((x1 + 420, y1 + 105), "Тестовый объект автодороги", fill=0, font=font)
    draw.text((x1 + 420, y1 + 180), sheet_title, fill=0, font=font)


def _apply_scan_noise(img: np.ndarray, skew_deg: float = 0.0, rot_cw: int = 0, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = img.copy()
    if abs(skew_deg) > 0.05:
        h, w = out.shape[:2]
        mat = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), skew_deg, 1.0)
        out = cv2.warpAffine(out, mat, (w, h), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
    # Subtle Gaussian scan grain
    noise = rng.normal(0, 3.0, out.shape).astype(np.float32)
    out = np.clip(out.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    if rot_cw == 90:
        out = cv2.rotate(out, cv2.ROTATE_90_CLOCKWISE)
    elif rot_cw == 180:
        out = cv2.rotate(out, cv2.ROTATE_180)
    elif rot_cw == 270:
        out = cv2.rotate(out, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return out


def _img_to_pdf_page(doc: PdfWriter, img_bgr: np.ndarray, dpi: int = 200) -> None:
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    add_rgb_image_page(doc, Image.fromarray(rgb), dpi=float(dpi))


def generate_synthetic_project(out_pdf: Path, noisy: bool = False) -> dict[str, Any]:
    """Generate a synthetic 4-page GOST PDF with known exact ground truth:
      - P1: Non-target (Ведомость рабочих чертежей)
      - P2: Works (ВОР with sub-items, dual values, Потребное кол-во, continuation line)
      - P3: Materials (Спецификация, rotated 270 CW when noisy)
      - P4: Blank / non-table sheet
    """
    # P1: Non-target sheet (Ведомость рабочих чертежей)
    doc = PdfWriter()
    im1 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    _draw_table(
        d1, 140, 140,
        [120, 900, 360],
        [70, 60, 60],
        [
            ["Лист", "Наименование", "Примечание"],
            ["1", "Общие данные", ""],
            ["2", "Схема сети", ""],
        ],
    )
    _draw_title_block(d1, 1520, 2240, "Ведомость рабочих чертежей")
    arr1 = cv2.cvtColor(np.array(im1), cv2.COLOR_RGB2BGR)
    if noisy:
        arr1 = _apply_scan_noise(arr1, skew_deg=-1.1, seed=1)
    _img_to_pdf_page(doc, arr1)

    # P2: Works (ВОР)
    im2 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d2 = ImageDraw.Draw(im2)
    w_rows = [
        ["№№\nп.п.", "Наименование работ", "Ед.\nизм.", "Кол-во", "Прим."],
        ["", "Монтаж линии связи", "", "", ""],
        ["1", "Прокладка кабеля", "", "", ""],
        ["", "- в лотке", "км", "0,025", ""],
        ["", "- в защитной трубе", "км", "0,14", ""],
        ["2", "Установка опорных плит", "шт./м²", "4/1", ""],
        ["3", "Рытье траншеи мех./руч.", "м³", "-/1,5", ""],
        ["4", "Засыпка траншеи мех./руч.", "м³", "1,5/-", ""],
        ["5", "Устройство муфты оптической", "шт.", "2", ""],
        ["", "на опоре линии освещения", "", "", ""],
        ["6", "Потребное кол-во", "", "", ""],
        ["", "- Кабель оптический", "км", "0,165", ""],
        ["", "- Муфта оптическая", "шт.", "2", ""],
        ["", "Земляные работы", "", "", ""],
        ["1", "Уплотнение грунта", "м³", "0,8", ""],
    ]
    _draw_table(
        d2, 120, 120,
        [110, 860, 160, 160, 150],
        [85] + [64] * (len(w_rows) - 1),
        w_rows,
        centered_rows={0, 1, 13},
        font_size=24,
    )
    _draw_title_block(d2, 1560, 2240, "Ведомость объемов работ")
    arr2 = cv2.cvtColor(np.array(im2), cv2.COLOR_RGB2BGR)
    if noisy:
        arr2 = _apply_scan_noise(arr2, skew_deg=1.4, rot_cw=0, seed=2)
    _img_to_pdf_page(doc, arr2)

    # P3: Materials (Спецификация) - A3 landscape
    im3 = Image.new("RGB", (2600, 1850), (255, 255, 255))
    d3 = ImageDraw.Draw(im3)
    m_rows = [
        ["Поз.", "Наименование и техническая характеристика", "Тип, марка,\nобозначение", "Код\nпродукции", "Поставщик", "Единица\nизмерения", "Коли-\nчество", "Масса\n1 ед., кг", "Примечания"],
        ["1", "2", "3", "4", "5", "6", "7", "8", "9"],
        ["", "1. КАБЕЛЬНЫЕ ИЗДЕЛИЯ", "", "", "", "", "", "", ""],
        ["1.1", "Кабель оптический магистральный", "ОКЛ-0,22-8", "", "", "км", "0,165", "", ""],
        ["", "", "ТУ 16-2024", "", "", "", "", "", ""],
        ["", "2. ТРУБЫ И ИЗДЕЛИЯ", "", "", "", "м", "50", "", ""],
        ["", "2.1 Труба защитная полиэтиленовая", "ПНД-63", "", "", "м", "50", "", ""],
        ["2.2", "Кольцо колодца железобетонное", "КЦ-10", "", "", "шт.", "2", "", ""],
        ["", "полимерно-песчаный", "", "", "", "", "2", "", ""],
        ["2.3", "Плита дорожная", "ПД-50", "", "", "м²", "3", "", ""],
    ]
    _draw_table(
        d3, 120, 120,
        [100, 760, 420, 180, 180, 170, 170, 160, 220],
        [95, 50] + [68] * (len(m_rows) - 2),
        m_rows,
        centered_rows={0, 1, 2, 5},
        font_size=22,
    )
    _draw_title_block(d3, 2480, 1760, "Спецификация оборудования, изделий и материалов")
    arr3 = cv2.cvtColor(np.array(im3), cv2.COLOR_RGB2BGR)
    if noisy:
        arr3 = _apply_scan_noise(arr3, skew_deg=-1.2, rot_cw=90, seed=3)
    _img_to_pdf_page(doc, arr3)

    # P4: Non-table empty page
    im4 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d4 = ImageDraw.Draw(im4)
    d4.text((300, 400), "Пояснительная записка без таблиц.", fill=0, font=_load_font(36))
    arr4 = cv2.cvtColor(np.array(im4), cv2.COLOR_RGB2BGR)
    _img_to_pdf_page(doc, arr4)

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        doc.write(fh)

    etalon = {
        "materials": [
            {"page": 3, "pos": "1.1", "name": "Кабель оптический магистральный", "mark": "ОКЛ-0,22-8 ТУ 16-2024", "unit": "км", "qty": 0.165},
            {"page": 3, "pos": "2.1", "name": "Труба защитная полиэтиленовая", "mark": "ПНД-63", "unit": "м", "qty": 50},
            {"page": 3, "pos": "2.2", "name": "Кольцо колодца железобетонное полимерно-песчаный", "mark": "КЦ-10", "unit": "шт", "qty": 2},
            {"page": 3, "pos": "2.3", "name": "Плита дорожная", "mark": "ПД-50", "unit": "м2", "qty": 3},
        ],
        "works": [
            {"page": 2, "name": "Прокладка кабеля в лотке", "unit": "км", "qty": 0.025},
            {"page": 2, "name": "Прокладка кабеля в защитной трубе", "unit": "км", "qty": 0.14},
            {"page": 2, "name": "Установка опорных плит", "unit": "шт", "qty": 4},
            {"page": 2, "name": "Установка опорных плит", "unit": "м2", "qty": 1},
            {"page": 2, "name": "Рытье траншеи мех./руч.", "unit": "м3", "qty": 1.5},
            {"page": 2, "name": "Засыпка траншеи мех./руч.", "unit": "м3", "qty": 1.5},
            {"page": 2, "name": "Устройство муфты оптической на опоре линии освещения", "unit": "шт", "qty": 2},
            {"page": 2, "name": "Уплотнение грунта", "unit": "м3", "qty": 0.8},
        ],
    }
    return etalon


def generate_blank_pdf(out_pdf: Path) -> None:
    doc = PdfWriter()
    doc.add_blank_page(width=595, height=842)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        doc.write(fh)
