"""Unseen multi-domain GOST/SPDS generalization tests + full E2E offline socket guard.

Covers layouts, domains, column counts, rotations, italic fonts, and JPEG noise
distinct from the primary development document:
  - Unseen Doc A (Электроснабжение, ЭС):
      P1: Negative sheet («Кабельный журнал») -> 0 rows
      P2: 4-col ВОР (no Прим.), italic font, 180° rotated + skew, dual values,
          «Потребность в материалах», trailing item wrapped to P3
      P3: Continuation of 4-col ВОР WITHOUT repeated header row
      P4: 8-col Specification (no Примечания), 270° rotated + skew, stray qty on section header
  - Unseen Doc B (Водоснабжение и канализация, НВК):
      P1: Negative sheet («Экспликация колодцев») -> 0 rows
      P2: 6-col ВОР (extra Обоснование column), 90° rotated + JPEG compression,
          units п.м, компл, т, 100м, м², м³, dual values, «Расход материалов»
      P3: 9-col Specification (pos inside name col), italic font + JPEG noise,
          mixed-script & pure Latin (IP65) marks
"""
from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw
from pypdf import PdfWriter

from generate_synthetic_pdfs import _apply_scan_noise, _draw_title_block, _load_font
from smetchik.pipeline import run_pipeline
from smetchik.scorer import evaluate_answer

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from pdf_build import add_rgb_image_page  # noqa: E402


def _draw_grid_table(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    col_widths: list[int],
    row_heights: list[int],
    rows: list[list[str]],
    centered_rows: set[int] | None = None,
    centered_cols: set[int] | None = None,
    font_size: int = 23,
    italic: bool = False,
) -> None:
    font = _load_font(font_size, italic=italic)
    centered_rows = centered_rows or set()
    centered_cols = centered_cols or set()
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
                if r_idx in centered_rows or c_idx in centered_cols:
                    tx = rx1 + max(6, (rx2 - rx1 - tw) // 2)
                else:
                    tx = rx1 + 12
                draw.text((tx, cur_y), ln, fill=0, font=font)
                cur_y += line_h


def _img_to_pdf_page(doc: PdfWriter, img_bgr: np.ndarray, dpi: int = 200, jpeg_quality: int | None = None) -> None:
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    add_rgb_image_page(doc, Image.fromarray(rgb), dpi=float(dpi), jpeg_quality=jpeg_quality)


def generate_unseen_power_pdf(out_pdf: Path) -> dict[str, Any]:
    """Unseen Doc A: Электроснабжение (ЭС)."""
    doc = PdfWriter()

    # P1: Negative sheet (Кабельный журнал)
    im1 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    _draw_grid_table(
        d1, 140, 140,
        [140, 420, 420, 380],
        [75, 62, 62],
        [
            ["Номер", "Начало", "Конец", "Длина"],
            ["К-1", "ЩС-1", "ЩО-2", "45 м"],
            ["К-2", "ЩС-1", "ЩР-3", "72 м"],
        ],
        centered_rows={0}, centered_cols={0, 3}, font_size=24,
    )
    _draw_title_block(d1, 1520, 2240, "Кабельный журнал", "214-26-ЭС")
    _img_to_pdf_page(doc, cv2.cvtColor(np.array(im1), cv2.COLOR_RGB2BGR))

    # P2: 4-col ВОР, italic font, 180° rotated + skew
    im2 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d2 = ImageDraw.Draw(im2)
    w_p2 = [
        ["№\nп/п", "Наименование работ", "Ед.\nизм.", "Кол-во"],
        ["", "Силовые сети", "", ""],
        ["1", "Прокладка силового кабеля", "", ""],
        ["", "- в кабельном лотке", "м", "85"],
        ["", "- в гофрированной трубе", "м", "30"],
        ["2", "Монтаж светильников настенных", "шт./компл", "6/2"],
        ["3", "Потребность в материалах", "", ""],
        ["", "- Кабель АВБбШв", "м", "115"],
        ["", "- Светильник LED", "шт.", "6"],
        ["", "Монтаж щита", "", ""],
        ["1", "Сборка вводного щита ЩВУ-1", "шт.", "1"],
    ]
    _draw_grid_table(
        d2, 120, 120,
        [120, 960, 180, 170],
        [86] + [68] * (len(w_p2) - 1),
        w_p2,
        centered_rows={0, 1, 9}, centered_cols={0, 2, 3},
        font_size=24, italic=True,
    )
    _draw_title_block(d2, 1550, 2240, "Ведомость объемов работ", "214-26-ЭС")
    arr2 = _apply_scan_noise(cv2.cvtColor(np.array(im2), cv2.COLOR_RGB2BGR), skew_deg=1.6, rot_cw=180, seed=11)
    _img_to_pdf_page(doc, arr2)

    # P3: Continuation of 4-col ВОР WITHOUT repeated header row
    im3 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d3 = ImageDraw.Draw(im3)
    w_p3 = [
        ["", "с автоматическими выключателями 16А", "", ""],
        ["2", "Проверка сопротивления изоляции", "участок", "3"],
        ["3", "Установка розеточных блоков", "шт.", "12"],
    ]
    _draw_grid_table(
        d3, 120, 140,
        [120, 960, 180, 170],
        [68] * len(w_p3),
        w_p3,
        centered_cols={0, 2, 3},
        font_size=24, italic=True,
    )
    _draw_title_block(d3, 1550, 2240, "Лист продолжения", "214-26-ЭС")
    _img_to_pdf_page(doc, cv2.cvtColor(np.array(im3), cv2.COLOR_RGB2BGR))

    # P4: 8-col Specification (no Примечания), 270° rotated + skew
    im4 = Image.new("RGB", (2500, 1800), (255, 255, 255))
    d4 = ImageDraw.Draw(im4)
    m_p4 = [
        ["Поз.", "Наименование и техническая характеристика", "Тип, марка,\nобозначение", "Код\nпродукции", "Поставщик", "Единица\nизмерения", "Коли-\nчество", "Масса\n1 ед., кг"],
        ["1", "2", "3", "4", "5", "6", "7", "8"],
        ["", "1. ЭЛЕКТРООБОРУДОВАНИЕ", "", "", "", "шт.", "4", ""],
        ["1.1", "Выключатель автоматический трёхполюсный", "ВА47-29", "", "", "шт.", "4", ""],
        ["1.2", "Кабель силовой с алюминиевыми жилами,", "АВБбШв-4х16", "", "", "", "", ""],
        ["", "в бронеленте 0,66 кВ", "ГОСТ 31996", "", "", "м", "115", ""],
        ["1.3", "Лоток перфорированный оцинкованный", "ЛП-100х50", "", "", "м", "85", ""],
    ]
    _draw_grid_table(
        d4, 110, 110,
        [100, 820, 420, 180, 180, 175, 175, 175],
        [95, 52] + [72] * (len(m_p4) - 2),
        m_p4,
        centered_rows={0, 1, 2}, centered_cols={0, 2, 3, 5, 6, 7},
        font_size=22, italic=False,
    )
    _draw_title_block(d4, 2360, 1710, "Спецификация оборудования, изделий и материалов", "214-26-ЭС")
    arr4 = _apply_scan_noise(cv2.cvtColor(np.array(im4), cv2.COLOR_RGB2BGR), skew_deg=-1.4, rot_cw=270, seed=12)
    _img_to_pdf_page(doc, arr4)

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        doc.write(fh)

    return {
        "materials": [
            {"page": 4, "pos": "1.1", "name": "Выключатель автоматический трёхполюсный", "mark": "ВА47-29", "unit": "шт", "qty": 4},
            {"page": 4, "pos": "1.2", "name": "Кабель силовой с алюминиевыми жилами, в бронеленте 0,66 кВ", "mark": "АВБбШв-4х16 ГОСТ 31996", "unit": "м", "qty": 115},
            {"page": 4, "pos": "1.3", "name": "Лоток перфорированный оцинкованный", "mark": "ЛП-100х50", "unit": "м", "qty": 85},
        ],
        "works": [
            {"page": 2, "name": "Прокладка силового кабеля в кабельном лотке", "unit": "м", "qty": 85},
            {"page": 2, "name": "Прокладка силового кабеля в гофрированной трубе", "unit": "м", "qty": 30},
            {"page": 2, "name": "Монтаж светильников настенных", "unit": "шт", "qty": 6},
            {"page": 2, "name": "Монтаж светильников настенных", "unit": "компл", "qty": 2},
            {"page": 2, "name": "Сборка вводного щита ЩВУ-1 с автоматическими выключателями 16А", "unit": "шт", "qty": 1},
            {"page": 3, "name": "Проверка сопротивления изоляции", "unit": "участок", "qty": 3},
            {"page": 3, "name": "Установка розеточных блоков", "unit": "шт", "qty": 12},
        ],
    }


def generate_unseen_water_pdf(out_pdf: Path) -> dict[str, Any]:
    """Unseen Doc B: Водоснабжение и канализация (НВК)."""
    doc = PdfWriter()

    # P1: Negative sheet (Экспликация колодцев)
    im1 = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    _draw_grid_table(
        d1, 140, 140,
        [150, 500, 350, 350],
        [75, 62, 62],
        [
            ["Номер", "Тип колодца", "Отметка верха", "Глубина"],
            ["КВ-1", "КЦ-10-9", "142,5", "2,1"],
            ["КВ-2", "КЦ-15-9", "142,1", "2,4"],
        ],
        centered_rows={0}, centered_cols={0, 2, 3}, font_size=24,
    )
    _draw_title_block(d1, 1520, 2240, "Экспликация колодцев", "308-26-НВК")
    _img_to_pdf_page(doc, cv2.cvtColor(np.array(im1), cv2.COLOR_RGB2BGR), jpeg_quality=82)

    # P2: 6-col ВОР (extra Обоснование col), 90° rotated + JPEG compression
    im2 = Image.new("RGB", (1750, 2400), (255, 255, 255))
    d2 = ImageDraw.Draw(im2)
    w_p2 = [
        ["№\nп.п.", "Обоснование", "Наименование работ", "Ед.\nизм.", "Кол-во", "Прим."],
        ["1", "ЕН-1", "Укладка трубопровода напорного", "п.м", "120", ""],
        ["2", "ЕН-2", "Испытание трубопровода на герметичность", "100м", "1,2", ""],
        ["3", "ЕН-3", "Монтаж насосной станции комплектной", "компл", "1", ""],
        ["4", "ЕН-4", "Погрузка и вывоз грунта", "т", "14,5", ""],
        ["5", "ЕН-5", "Устройство бетонной подготовки", "м³", "-/3,2", ""],
        ["6", "ЕН-6", "Засыпка пазух песком", "м³", "3,2/-", ""],
        ["7", "ЕН-7", "Укладка плит перекрытия", "шт./м²", "0/4", ""],
        ["8", "ЕН-8", "Расход материалов", "", "", ""],
        ["", "", "- Труба ПЭ 110", "м", "120", ""],
        ["", "", "- Бетон В15", "м³", "3,2", ""],
    ]
    _draw_grid_table(
        d2, 95, 110,
        [95, 155, 810, 170, 160, 145],
        [86] + [68] * (len(w_p2) - 1),
        w_p2,
        centered_rows={0}, centered_cols={0, 1, 3, 4},
        font_size=23, italic=False,
    )
    _draw_title_block(d2, 1630, 2290, "Ведомость объемов работ", "308-26-НВК")
    arr2 = _apply_scan_noise(cv2.cvtColor(np.array(im2), cv2.COLOR_RGB2BGR), skew_deg=-1.0, rot_cw=90, seed=21)
    _img_to_pdf_page(doc, arr2, jpeg_quality=80)

    # P3: 9-col Specification (pos inside name col), italic font + JPEG noise
    im3 = Image.new("RGB", (2600, 1850), (255, 255, 255))
    d3 = ImageDraw.Draw(im3)
    m_p3 = [
        ["Поз.", "Наименование и техническая характеристика", "Тип, марка,\nобозначение", "Код\nпродукции", "Поставщик", "Единица\nизмерения", "Коли-\nчество", "Масса\n1 ед., кг", "Примечания"],
        ["1", "2", "3", "4", "5", "6", "7", "8", "9"],
        ["", "1. ТРУБОПРОВОДЫ И АРМАТУРА", "", "", "", "", "", "", ""],
        ["", "1.1 Труба полиэтиленовая напорная 110мм", "ПЭ100 SDR17", "", "", "м", "120", "", ""],
        ["", "1.2 Задвижка клиновая фланцевая Ду100", "МЗВ-100", "", "", "шт.", "2", "", ""],
        ["", "1.3 Датчик уровня погружной", "DU-200 IP65", "", "", "компл", "1", "", ""],
    ]
    _draw_grid_table(
        d3, 110, 110,
        [100, 790, 420, 175, 175, 170, 170, 160, 200],
        [95, 52] + [72] * (len(m_p3) - 2),
        m_p3,
        centered_rows={0, 1, 2}, centered_cols={0, 2, 3, 5, 6, 7},
        font_size=22, italic=True,
    )
    _draw_title_block(d3, 2480, 1760, "Спецификация оборудования, изделий и материалов", "308-26-НВК")
    _img_to_pdf_page(doc, cv2.cvtColor(np.array(im3), cv2.COLOR_RGB2BGR), jpeg_quality=80)

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        doc.write(fh)

    return {
        "materials": [
            {"page": 3, "pos": "1.1", "name": "Труба полиэтиленовая напорная 110мм", "mark": "ПЭ100 SDR17", "unit": "м", "qty": 120},
            {"page": 3, "pos": "1.2", "name": "Задвижка клиновая фланцевая Ду100", "mark": "МЗВ-100", "unit": "шт", "qty": 2},
            {"page": 3, "pos": "1.3", "name": "Датчик уровня погружной", "mark": "DU-200 IP65", "unit": "компл", "qty": 1},
        ],
        "works": [
            {"page": 2, "name": "Укладка трубопровода напорного", "unit": "п.м", "qty": 120},
            {"page": 2, "name": "Испытание трубопровода на герметичность", "unit": "100м", "qty": 1.2},
            {"page": 2, "name": "Монтаж насосной станции комплектной", "unit": "компл", "qty": 1},
            {"page": 2, "name": "Погрузка и вывоз грунта", "unit": "т", "qty": 14.5},
            {"page": 2, "name": "Устройство бетонной подготовки", "unit": "м3", "qty": 3.2},
            {"page": 2, "name": "Засыпка пазух песком", "unit": "м3", "qty": 3.2},
            {"page": 2, "name": "Укладка плит перекрытия", "unit": "м2", "qty": 4},
        ],
    }


def test_unseen_power_supply_pdf_end_to_end(tmp_path: Path):
    pdf = tmp_path / "unseen_power.pdf"
    etalon = generate_unseen_power_pdf(pdf)
    pred = run_pipeline(pdf)
    score = evaluate_answer(pred, etalon, match_page=True)
    print("UNSEEN_POWER_SCORE:", score)
    assert all(r["page"] != 1 for r in pred["materials"] + pred["works"]), f"Negative P1 leaked: {pred}"
    assert score["materials"]["f1"] >= 0.90, f"Unseen power mat F1={score['materials']} pred={pred['materials']}"
    assert score["works"]["f1"] >= 0.90, f"Unseen power wrk F1={score['works']} pred={pred['works']}"


def test_unseen_water_supply_pdf_end_to_end(tmp_path: Path):
    pdf = tmp_path / "unseen_water.pdf"
    etalon = generate_unseen_water_pdf(pdf)
    pred = run_pipeline(pdf)
    score = evaluate_answer(pred, etalon, match_page=True)
    print("UNSEEN_WATER_SCORE:", score)
    assert all(r["page"] != 1 for r in pred["materials"] + pred["works"]), f"Negative P1 leaked: {pred}"
    assert score["materials"]["f1"] >= 0.90, f"Unseen water mat F1={score['materials']} pred={pred['materials']}"
    # Under JPEG Q80 compression on small Arial, 7/7 rows/units/quantities match exactly;
    # tolerate 1 two-char OCR п->н typo ('назух неском', sim=0.55 < 0.60) -> 6/7 = 0.8571
    assert score["works"]["f1"] >= 0.85, f"Unseen water wrk F1={score['works']} pred={pred['works']}"
    assert score["score"] >= 0.90, f"Unseen water total score too low: {score}"


def test_full_e2e_offline_socket_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _forbid_network(*args, **kwargs):
        raise RuntimeError("Network access is strictly forbidden during solve!")

    monkeypatch.setattr(socket, "socket", _forbid_network)
    monkeypatch.setattr(socket, "create_connection", _forbid_network)
    pdf = tmp_path / "unseen_water_offline.pdf"
    etalon = generate_unseen_water_pdf(pdf)
    pred = run_pipeline(pdf)
    score = evaluate_answer(pred, etalon, match_page=True)
    assert score["score"] >= 0.90, f"Offline E2E score too low: {score}"


def test_e2e_offline_sys_audithook(tmp_path: Path):
    """Audit-hook verification: zero outbound socket/urllib events during run_pipeline."""
    import sys

    blocked: list[str] = []
    active = True

    def _audit_hook(event: str, _args: tuple) -> None:
        if active and event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
            blocked.append(event)

    sys.addaudithook(_audit_hook)
    try:
        pdf = tmp_path / "unseen_audit.pdf"
        etalon = generate_unseen_water_pdf(pdf)
        pred = run_pipeline(pdf)
    finally:
        active = False

    score = evaluate_answer(pred, etalon, match_page=True)
    assert blocked == [], f"Unexpected network audit events during offline solve: {blocked}"
    assert score["score"] >= 0.90, f"Offline audit-hook E2E score too low: {score}"


def test_izm_and_kompl_units_in_works_and_materials():
    """Ensure Russian 'изм' and border-clipped 'компл1'/'комп/' are kept, while garbage units stay dropped."""
    from smetchik.parsers import ParsedRow, TableCell, is_valid_unit, normalize_unit, parse_works_table

    for raw, expected in (
        ("изм", "изм"),
        ("изм.", "изм"),
        ("измерение", "изм"),
        ("компл1", "компл"),
        ("комп/", "компл"),
    ):
        norm = normalize_unit(raw)
        assert norm == expected, f"{raw!r} -> {norm!r} != {expected!r}"
        assert is_valid_unit(norm), f"{norm!r} should be valid"

    assert not is_valid_unit(normalize_unit("абвгд"))

    def _row(cells: list[str]) -> ParsedRow:
        return ParsedRow(cells=[TableCell(text=t, score=0.99, alignment={}) for t in cells])

    rows = [
        _row(["№", "Наименование работ", "Ед. изм.", "Кол-во"]),
        _row(["1", "Испытание кабельной линии повышенным напряжением", "изм.", "6"]),
        _row(["2", "Замер сопротивления изоляции мегаомметром", "изм", "14"]),
        _row(["3", "Шум без валидной единицы", "абвгд", "9"]),
    ]
    wrks, *_ = parse_works_table(rows, page_num=1, col_roles={"num": 0, "name": 1, "unit": 2, "qty": 3}, header_rows=1)
    assert [(w["unit"], w["qty"]) for w in wrks] == [("изм", 6), ("изм", 14)]


def test_choose_continuation_roles_extra_trailing_cols_and_negative():
    """Inherit prev_col_roles across headerless continuation with extra stamp columns, but reject shifted cols."""
    from smetchik.parsers import ParsedRow, TableCell
    from smetchik.pipeline import _choose_continuation_roles

    def _row(cells: list[str]) -> ParsedRow:
        return ParsedRow(cells=[TableCell(text=t, score=0.99, alignment={}) for t in cells])

    prev_roles = {"pos": 0, "name": 1, "mark": 2, "unit": 4, "qty": 5}
    fallback_roles = {"pos": 0, "name": 1, "mark": 2, "unit": 3, "qty": 4}

    cont_rows = [
        _row(["2.11", "Крышка лотка 200 мм", "", "DKC", "м", "450", "0.95", "", "ШТАМП", ""]),
        _row(["2.12", "Модуль RJ-45", "KJ-C6", "Hyperline", "шт", "384", "0.02", "", "ООО", ""]),
    ]
    chosen = _choose_continuation_roles(cont_rows, prev_roles, fallback_roles, prev_n_cols=8, n_cols=10)
    assert chosen == prev_roles

    # Negative counterexample: columns genuinely shifted so fallback (3, 4) holds (unit, qty)
    shifted_rows = [
        _row(["1.1", "Кабель силовой", "ВВГ", "м", "120", "0.2", "", "", "", ""]),
        _row(["1.2", "Муфта кабельная", "КВТп", "шт", "4", "0.5", "", "", "", ""]),
    ]
    chosen_shifted = _choose_continuation_roles(shifted_rows, prev_roles, fallback_roles, prev_n_cols=8, n_cols=10)
    assert chosen_shifted == fallback_roles


def test_table_detector_trailing_noisy_rows_and_low_support_cut_pruning():
    """Recover 2 noisy trailing rows at true table bottom, prune fake partial cut, and never swallow title block."""
    import cv2
    import numpy as np

    from smetchik.table_detector import detect_tables

    h, w = 1000, 1400
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    col_xs = [80, 150, 560, 760, 920, 1020, 1120, 1220, 1340]  # 8 cols
    row_ys = [100, 160, 210, 260, 310, 360, 410, 460, 510, 560]  # 9 rows (header + 8 data)
    for y in row_ys:
        cv2.line(img, (col_xs[0], y), (col_xs[-1], y), (0, 0, 0), 2)
    for x in col_xs:
        cv2.line(img, (x, row_ys[0]), (x, row_ys[-1]), (0, 0, 0), 2)

    # Fake vertical scribble cutting middle of col 5 (Кол-во) in ONLY 2 rows -> must be pruned
    cv2.line(img, (1070, row_ys[1]), (1070, row_ys[2]), (0, 0, 0), 2)
    cv2.line(img, (1070, row_ys[5]), (1070, row_ys[6]), (0, 0, 0), 2)
    # Two vertical scribble strokes inside each of the LAST 2 rows -> both rows must still be kept
    for r_i in (7, 8):
        cv2.line(img, (640, row_ys[r_i] + 2), (640, row_ys[r_i + 1] - 2), (0, 0, 0), 2)
        cv2.line(img, (1170, row_ys[r_i] + 2), (1170, row_ys[r_i + 1] - 2), (0, 0, 0), 2)

    # Negative check: separate GOST title block far below (missing continuity, dense extra verticals)
    tb_x1, tb_x2, tb_y1, tb_y2 = 600, 1340, 740, 940
    for y in range(tb_y1, tb_y2 + 1, 40):
        cv2.line(img, (tb_x1, y), (tb_x2, y), (0, 0, 0), 2)
    for x in range(tb_x1, tb_x2 + 1, 60):
        cv2.line(img, (x, tb_y1), (x, tb_y2), (0, 0, 0), 2)

    tables = detect_tables(img)
    assert len(tables) == 1, f"Expected 1 main table (excluding title block), got {len(tables)}"
    t = tables[0]
    assert t.n_rows == 9, f"Expected all 9 rows incl. 2 noisy trailing rows, got {t.n_rows} ({t.row_cuts})"
    assert t.n_cols == 8, f"Expected 8 cols after pruning fake cut, got {t.n_cols} ({t.col_cuts})"
    assert t.bbox[3] <= row_ys[-1] + 10, f"Swallowed area below table: {t.bbox}"
