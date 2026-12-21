"""Belarusian road-construction (NRR-2022) & heavy-scan tests for Smetchik v1.2.0."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw
from pypdf import PdfWriter

from generate_synthetic_pdfs import _draw_title_block
from smetchik.classifier import classify_table, count_header_rows
from smetchik.parsers import (
    ParsedRow,
    TableCell,
    expand_dual_values,
    is_valid_unit,
    map_works_columns,
    normalize_unit,
    parse_works_table,
)
from smetchik.pipeline import run_pipeline
from smetchik.scorer import evaluate_answer
from smetchik.table_detector import detect_tables
from test_unseen_generalization import _draw_grid_table, _img_to_pdf_page


def test_belarus_nrr_2022_units_valid_and_negative_guards():
    """Verify major Belarus NRR-2022 road/earthwork/bridge/landscaping units pass, while ordinary words fail."""
    should_pass = [
        ("100 т", "100т"),
        ("1000 т", "1000т"),
        ("10 т", "10т"),
        ("1 т", "т"),
        ("1 км", "км"),
        ("1000 м2 покрытия", "1000м2"),
        ("1000 м2 основания", "1000м2"),
        ("1000 м3 грунта", "1000м3"),
        ("1000 м3 уплотненного грунта", "1000м3"),
        ("100 т смеси", "100т"),
        ("км дороги", "км"),
        ("км линии (3 провода", "км"),
        ("100 м шва", "100м"),
        ("100 м трещин", "100м"),
        ("100 м.п", "100м.п"),
        ("100 м.п. покрытия", "100м.п"),
        ("100 п.м. кабеля", "100п.м"),
        ("1000 м.п", "1000м.п"),
        ("100 пог.м", "100пог.м"),
        ("100 чел.-ч", "100чел.-ч"),
        ("100 маш.-ч", "100маш.-ч"),
        ("1000 л", "1000л"),
        ("100 л", "100л"),
        ("м3 плотн.", "м3плотн"),
        ("м3 насып.", "м3насып"),
        ("скл.м3", "скл.м3"),
        ("складочный м3 кряжей", "скл.м3"),
        ("10 складочных м3 кряжей", "10скл.м3"),
        ("т/км", "т/км"),
        ("ткм", "т/км"),
        ("тонно-км", "т/км"),
        ("кг/м2", "кг/м2"),
        ("л/м2", "л/м2"),
        ("авто-маш.-ч", "авто-маш.-ч"),
        ("смена", "смена"),
        ("маш.-см", "маш.-см"),
        ("сут", "сут"),
        ("100 деревьев", "100деревьев"),
        ("100 пней", "100пней"),
        ("10 деревьев", "10деревьев"),
        ("100 опор", "100опор"),
        ("100 знаков", "100знаков"),
        ("100 ям", "100ям"),
        ("100 шпал", "100шпал"),
        ("100 резов", "100резов"),
        ("100 стыков", "100стыков"),
        ("опора", "опора"),
        ("дерево", "дерево"),
        ("пень", "пень"),
        ("знак", "знак"),
        ("колодец", "колодец"),
        ("светильник", "светильник"),
        ("фундамент (для одной опоры", "фундамент"),
        ("м3 железобетона звеньев", "м3"),
        ("т стальных конструкций", "т"),
        ("изделие", "изделие"),
        ("100 отверстий", "100отверстий"),
        ("час", "ч"),
        ("100 м3 по наружному очертанию конструкции крепей (в проходке", "100м3"),
        ("100 м бурения", "100м"),
        ("100 м2 проемов", "100м2"),
        ("100 м2 оштукатуриваемой поверхности", "100м2"),
        ("100 м3 в деле", "100м3"),
        ("100 м3 раствора", "100м3"),
        ("100 шт. штанг", "100шт"),
        ("м3 конструктивного объема свай", "м3"),
        ("сутки откачки", "сут"),
        ("компл1", "компл"),
        ("комп/", "компл"),
    ]
    for raw, expected in should_pass:
        norm = normalize_unit(raw)
        assert norm == expected, f"{raw!r} -> {norm!r} != {expected!r}"
        assert is_valid_unit(norm), f"{raw!r} (norm={norm!r}) should be valid"

    # Negative guards: ordinary words, bare numbers, and action phrases must stay rejected
    for bad in (
        "",
        "100",
        "1000",
        "монтаж",
        "труба",
        "грунт",
        "лента",
        "прокладка",
        "монтаж покрытия",
        "монтаж установки",
        "демонтаж установки",
        "20 шт фигня",
        "3 м ширина",
        "1 т ерунда",
        "0 шт",
        "2026 т",
        "м2/м3",
        "абвгд",
    ):
        assert not is_valid_unit(normalize_unit(bad)), f"Expected invalid unit: {bad!r}"


def test_expand_dual_values_protects_rate_units():
    """Rate units with slash (т/км, кг/м², л/м²) must NOT split into bogus dual pairs."""
    assert expand_dual_values("т/км", "14,2") == [("т/км", 14.2)]
    assert expand_dual_values("кг/м²", "2,5") == [("кг/м2", 2.5)]
    assert expand_dual_values("л/м2", "0,8") == [("л/м2", 0.8)]
    # Existing slash-paired dual values (including geometry м2/м3) must still expand cleanly
    assert expand_dual_values("шт./м²", "6/3") == [("шт", 6), ("м2", 3)]
    assert expand_dual_values("м2/м3", "12/4") == [("м2", 12), ("м3", 4)]
    assert expand_dual_values("м/м2", "5/2") == [("м", 5), ("м2", 2)]
    assert expand_dual_values("п/м", "12,5") == [("п.м", 12.5)]


def test_belarus_road_headers_classification_and_negative_row():
    """Classify typical Belarusian road BOQ / Defect Act / Road Signs headers accurately."""
    ratios5 = [0.06, 0.44, 0.14, 0.14, 0.22]

    # Previously had header_rows = 0 despite being classified as 'works'!
    hdr_pk = [["№", "Вид работы", "ПК+", "Ед. изм.", "Объем"]]
    res_pk = classify_table(
        hdr_pk, "", 5, ratios5, caption_text="Ведомость объемов работ по ремонту покрытия"
    )
    assert res_pk.kind == "works"
    assert res_pk.header_rows == 1
    roles = map_works_columns(hdr_pk, 5)
    assert roles["name"] == 1 and roles["unit"] == 3 and roles["qty"] == 4

    # Previously classified as 'ignore'
    hdr_signs = [["№ п/п", "Тип знака", "Наименование", "Ед. изм.", "Кол-во"]]
    res_signs = classify_table(
        hdr_signs, "", 5, ratios5, caption_text="Ведомость дорожных знаков"
    )
    assert res_signs.kind == "works"
    assert res_signs.header_rows == 1

    # Local estimate (7 cols) with Обоснование / Шифр
    hdr_ls = [["№ п/п", "Шифр расценки", "Наименование работ", "Ед. изм.", "Кол-во", "Стоимость ед.", "Стоимость"]]
    res_ls = classify_table(
        hdr_ls, "Локальная смета", 7, [0.05, 0.13, 0.36, 0.08, 0.10, 0.14, 0.14]
    )
    assert res_ls.kind == "works"
    assert res_ls.header_rows == 1
    roles_ls = map_works_columns(hdr_ls, 7)
    assert roles_ls["name"] == 2

    # Defect act С-1
    hdr_da = [["№ п/п", "Наименование работ", "Ед. изм.", "Объем", "Примечание"]]
    res_da = classify_table(hdr_da, "Дефектный акт. Форма С-1", 5, ratios5)
    assert res_da.kind == "works"
    assert res_da.header_rows == 1

    # Negative check: numbered data row containing road keywords or dual qty must NOT be flagged as header
    data_row = ["1", "Устройство покрытия (вид работы, объем уточнить), ПК+10", "1000 м2", "2,4", "1000"]
    assert count_header_rows([data_row]) == 0
    slab_row = ["1", "Плита ПК 60-12", "площадка №2", "шт", "4/2"]
    assert count_header_rows([slab_row]) == 0
    dual_pk_row = ["1", "Устройство покрытия, объем уточнить", "м2", "12/4", "ПК+10"]
    assert count_header_rows([dual_pk_row]) == 0


def test_parse_works_table_nrr_units():
    def _row(cells: list[str]) -> ParsedRow:
        return ParsedRow(cells=[TableCell(text=t, score=0.99, alignment={}) for t in cells])

    rows = [
        _row(["№", "Обоснование", "Вид работы", "Ед. изм.", "Объем"]),
        _row(["1", "Е27-10-1", "Устройство асфальтобетонного покрытия", "1000 м2 покрытия", "3,5"]),
        _row(["2", "Е27-12-2", "Укладка асфальтобетонной смеси", "100 т смеси", "4,2"]),
        _row(["3", "Е27-55-1", "Заливка трещин битумной мастикой", "100 м трещин", "6,8"]),
        _row(["4", "Е1-15-1", "Разработка грунта экскаватором", "м3 плотн.", "250"]),
        _row(["5", "Е68-3-1", "Валка деревьев мягких пород", "100 деревьев", "0,5"]),
        _row(["6", "Е27-99-9", "Шумовая строка без единицы", "монтаж покрытия", "9"]),
    ]
    wrks, *_ = parse_works_table(
        rows,
        page_num=1,
        col_roles={"num": 0, "name": 2, "unit": 3, "qty": 4},
        header_rows=1,
    )
    assert [(w["unit"], w["qty"]) for w in wrks] == [
        ("1000м2", 3.5),
        ("100т", 4.2),
        ("100м", 6.8),
        ("м3плотн", 250),
        ("100деревьев", 0.5),
    ]


def test_table_detector_illumination_fallback_on_heavy_shadow():
    """Verify dark shadowed scan triggers illumination normalization fallback while blank page stays empty."""
    h, w = 1000, 1400
    img = np.full((h, w, 3), 245, dtype=np.uint8)
    col_xs = [100, 180, 680, 880, 1080, 1300]
    row_ys = [120, 190, 260, 330, 400, 470]
    for y in row_ys:
        cv2.line(img, (col_xs[0], y), (col_xs[-1], y), (95, 95, 95), 2)
    for x in col_xs:
        cv2.line(img, (x, row_ys[0]), (x, row_ys[-1]), (95, 95, 95), 2)

    # Apply harsh uneven dark shadow gradient across the page (heavy smartphone/scanner vignette)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    shade = 0.22 + 0.78 * np.clip((xx / w) * 0.65 + (yy / h) * 0.35, 0.0, 1.0)
    shadowed = np.clip(img.astype(np.float32) * shade[..., None], 0, 255).astype(np.uint8)

    tables = detect_tables(shadowed)
    assert len(tables) == 1
    assert tables[0].n_cols == 5
    assert tables[0].n_rows == 5

    # Blank uniform page must remain empty (and skip unnecessary fallback)
    blank = np.full((h, w, 3), 255, dtype=np.uint8)
    assert detect_tables(blank) == []


def _generate_belarus_road_pdf(out_pdf: Path) -> dict[str, Any]:
    """Synthetic Belarusian road-repair PDF: Defect Act (С-1) + shadowed Road BOQ with NRR-2022 units."""
    doc = PdfWriter()

    # P1: Defect Act Form С-1 (clean)
    im1 = Image.new("RGB", (1800, 2400), (255, 255, 255))
    d1 = ImageDraw.Draw(im1)
    p1_rows = [
        ["№ п/п", "Наименование работ", "Ед. изм.", "Объем", "Примечание"],
        ["1", "Фрезерование асфальтобетонного покрытия", "1000 м2", "2,4", "ПК0+00"],
        ["2", "Розлив битумной эмульсии", "100 т", "0,18", ""],
        ["3", "Устройство шва сопряжения покрытий", "100 м шва", "4,5", ""],
    ]
    _draw_grid_table(
        d1, 100, 160,
        [100, 820, 240, 190, 230],
        [90, 76, 76, 76],
        p1_rows,
        centered_rows={0}, centered_cols={0, 2, 3}, font_size=24,
    )
    _draw_title_block(d1, 1680, 2300, "Дефектный акт. Форма С-1", "М10-2026-АД")
    _img_to_pdf_page(doc, cv2.cvtColor(np.array(im1), cv2.COLOR_RGB2BGR), dpi=200)

    # P2: Road BOQ with Обоснование (Е27-...), ПК+, NRR-2022 units + uneven shadow gradient
    im2 = Image.new("RGB", (1950, 2400), (255, 255, 255))
    d2 = ImageDraw.Draw(im2)
    p2_rows = [
        ["№", "Обоснование", "Вид работы", "Ед. изм.", "Объем", "ПК+"],
        ["1", "Е27-15-1", "Устройство основания из щебня", "1000 м2", "3,2", "ПК1+00"],
        ["2", "Е27-24-3", "Укладка асфальтобетонной смеси", "100 т", "6,5", "ПК1+00"],
        ["3", "Е1-18-1", "Уплотнение грунта земляного полотна", "м3 плотн.", "480", "ПК2+00"],
        ["4", "Е68-2-1", "Валка деревьев вдоль откоса", "100 деревьев", "0,4", "ПК3+00"],
        ["5", "Е27-41-2", "Установка дорожных знаков", "шт", "12", "ПК4+00"],
        ["6", "Е27-38-1", "Установка бортового камня", "100 м.п", "8,2", "ПК5+00"],
    ]
    _draw_grid_table(
        d2, 90, 150,
        [80, 175, 760, 250, 165, 190],
        [92, 76, 76, 76, 76, 76, 76],
        p2_rows,
        centered_rows={0}, centered_cols={0, 1, 3, 4, 5}, font_size=24,
    )
    _draw_title_block(d2, 1810, 2300, "Ведомость объемов дорожных работ", "М10-2026-АД")
    arr2 = cv2.cvtColor(np.array(im2), cv2.COLOR_RGB2BGR)
    h, w = arr2.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    shade = 0.62 + 0.38 * np.clip((xx / w) * 0.7 + (yy / h) * 0.3, 0.0, 1.0)
    arr2_shadow = np.clip(arr2.astype(np.float32) * shade[..., None], 0, 255).astype(np.uint8)
    _img_to_pdf_page(doc, arr2_shadow, dpi=200, jpeg_quality=85)

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with out_pdf.open("wb") as fh:
        doc.write(fh)

    return {
        "materials": [],
        "works": [
            {"page": 1, "name": "Фрезерование асфальтобетонного покрытия", "unit": "1000м2", "qty": 2.4},
            {"page": 1, "name": "Розлив битумной эмульсии", "unit": "100т", "qty": 0.18},
            {"page": 1, "name": "Устройство шва сопряжения покрытий", "unit": "100м", "qty": 4.5},
            {"page": 2, "name": "Устройство основания из щебня", "unit": "1000м2", "qty": 3.2},
            {"page": 2, "name": "Укладка асфальтобетонной смеси", "unit": "100т", "qty": 6.5},
            {"page": 2, "name": "Уплотнение грунта земляного полотна", "unit": "м3плотн", "qty": 480},
            {"page": 2, "name": "Валка деревьев вдоль откоса", "unit": "100деревьев", "qty": 0.4},
            {"page": 2, "name": "Установка дорожных знаков", "unit": "шт", "qty": 12},
            {"page": 2, "name": "Установка бортового камня", "unit": "100м.п", "qty": 8.2},
        ],
    }


def test_belarus_road_pdf_end_to_end_offline(tmp_path: Path):
    """End-to-end offline synthetic Belarusian road-construction PDF must score >= 0.90."""
    pdf = tmp_path / "belarus_roads.pdf"
    etalon = _generate_belarus_road_pdf(pdf)

    blocked: list[str] = []
    active = True

    def _audit_hook(event: str, _args: tuple) -> None:
        if active and event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
            blocked.append(event)

    sys.addaudithook(_audit_hook)
    try:
        pred = run_pipeline(pdf)
    finally:
        active = False

    assert blocked == [], f"Unexpected network events: {blocked}"
    score = evaluate_answer(pred, etalon, match_page=True)
    print("BELARUS_ROADS_SCORE:", score)
    assert score["works"]["f1"] >= 0.88, f"Road works F1={score['works']} pred={pred['works']}"
    assert score["score"] >= 0.90, f"Road total score too low: {score}"


def test_table_detector_bridges_multi_row_merged_sections_and_stops_at_stamp():
    """Recover full table when 2-4 consecutive merged section rows sit below the header (e.g. NRR sq64 p10)."""
    h, w = 1000, 1100
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    xs = [80, 260, 800, 910, 1020]
    ys = [100, 160, 200, 240, 280, 320, 360, 400, 440, 480, 520, 560, 600]
    for y in ys:
        cv2.line(img, (xs[0], y), (xs[-1], y), (0, 0, 0), 2)
    # Outer borders span full table height
    cv2.line(img, (xs[0], ys[0]), (xs[0], ys[-1]), (0, 0, 0), 2)
    cv2.line(img, (xs[-1], ys[0]), (xs[-1], ys[-1]), (0, 0, 0), 2)
    # Header row + data rows (indices 0, 3, 4, 5, 9, 10, 11) have all inner verticals;
    # rows 1..2 (2 merged) and 6..8 (3 merged) omit inner verticals (extra_count=0).
    for r in (0, 3, 4, 5, 9, 10, 11):
        for x in xs[1:-1]:
            cv2.line(img, (x, ys[r]), (x, ys[r + 1]), (0, 0, 0), 2)

    # Separate dense GOST title block far below must NOT be swallowed
    for y in range(740, 921, 36):
        cv2.line(img, (480, y), (1020, y), (0, 0, 0), 2)
    for x in range(480, 1021, 54):
        cv2.line(img, (x, 740), (x, 920), (0, 0, 0), 2)

    tables = detect_tables(img)
    assert len(tables) == 1
    assert tables[0].n_cols == 4
    assert tables[0].n_rows == len(ys) - 1
    assert tables[0].bbox[3] < 650


def test_parse_materials_table_countable_noun_shift_does_not_split_continuation():
    """Column-shifted NRR noun ('плита') with no qty must merge into the previous material item."""
    from smetchik.parsers import parse_materials_table

    def _row(cells: list[str]) -> ParsedRow:
        return ParsedRow(cells=[TableCell(text=t, score=0.99, alignment={}) for t in cells])

    rows = [
        _row(["Поз.", "Наименование", "Марка", "Ед. изм.", "Кол-во"]),
        _row(["1.1", "Шкаф распределительный напольный", "ЩРН-36", "шт", "2"]),
        _row(["", "в сборе с монтажной панелью", "", "плита", ""]),
    ]
    mats, _ = parse_materials_table(
        rows,
        page_num=1,
        col_roles={"pos": 0, "name": 1, "mark": 2, "unit": 3, "qty": 4},
        header_rows=1,
    )
    assert len(mats) == 1
    assert "в сборе с монтажной панелью" in mats[0]["name"]


def test_table_detector_red_stamp_max_rgb_fallback():
    """Verify bright red/blue rubber stamp suppression via max(R, G, B) recovers grid lines."""
    h, w = 900, 1200
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    xs = [100, 180, 620, 820, 980, 1120]
    ys = [120, 180, 240, 300, 360, 420, 480]
    for y in ys:
        cv2.line(img, (xs[0], y), (xs[-1], y), (110, 110, 110), 2)
    for x in xs:
        cv2.line(img, (x, ys[0]), (x, ys[-1]), (110, 110, 110), 2)
    # Paint dense bright-red rubber stamp strokes across the interior/right border
    for cy in range(160, 460, 95):
        cv2.circle(img, (980, cy), 55, (10, 10, 235), 8)
        cv2.line(img, (750, cy), (1135, cy + 12), (10, 10, 235), 6)

    tables = detect_tables(img)
    assert len(tables) == 1
    assert tables[0].n_cols == 5
    assert tables[0].n_rows == 6


def test_refine_cell_numeric_recovers_truncated_decimal_and_preserves_valid():
    """Padded PP-OCR retry recovers '8,'->'8,7' and ','->'1,3' while never overwriting valid '0,68'."""
    from smetchik.ocr_engine import LocalOCREngine

    img = np.full((50, 140, 3), 255, dtype=np.uint8)
    img[15:35, 30:110] = 20

    # Incomplete trailing comma MUST trigger padded retry and accept complete decimal
    eng_rec = LocalOCREngine.__new__(LocalOCREngine)
    eng_rec._tess_ok = False
    eng_rec.recognize_line = lambda _crop: ("8,7", 0.79)
    assert eng_rec.refine_cell(img, "8,", 0.82, mode="numeric") == ("8,7", 0.79)

    # Reject incomplete padded retry (still ends with comma)
    eng_bad = LocalOCREngine.__new__(LocalOCREngine)
    eng_bad._tess_ok = False
    eng_bad.recognize_line = lambda _crop: ("1,", 0.70)
    assert eng_bad.refine_cell(img, ",", 0.41, mode="numeric") == (",", 0.41)

    # Valid complete decimal MUST NOT be overwritten even at score < 0.80
    eng_valid = LocalOCREngine.__new__(LocalOCREngine)
    eng_valid._tess_ok = False
    called = False

    def _should_not_overwrite(_crop):
        nonlocal called
        called = True
        return ("0,6", 0.90)

    eng_valid.recognize_line = _should_not_overwrite
    assert eng_valid.refine_cell(img, "0,68", 0.76, mode="numeric") == ("0,68", 0.76)
    assert not called


