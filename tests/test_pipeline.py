"""Unit, synthetic end-to-end, and adversarial/negative tests for smetchik."""
from __future__ import annotations

from pathlib import Path

import pytest

from smetchik.classifier import classify_table, is_column_number_row, is_title_block_row
from smetchik.parsers import (
    ParsedRow,
    TableCell,
    expand_dual_values,
    is_valid_unit,
    normalize_unit,
    parse_materials_table,
    parse_qty,
    parse_works_table,
)
from smetchik.pipeline import run_pipeline
from smetchik.preprocess import estimate_skew_angle
from smetchik.scorer import evaluate_answer
from smetchik.table_detector import _strip_outer_margin_cols, detect_tables
from generate_synthetic_pdfs import generate_blank_pdf, generate_synthetic_project


def _cell(text: str, centered: bool = False) -> TableCell:
    if centered:
        al = {"has_ink": 1.0 if text else 0.0, "left_gap": 0.25, "right_gap": 0.25, "center_offset": 0.02}
    else:
        al = {"has_ink": 1.0 if text else 0.0, "left_gap": 0.02, "right_gap": 0.20, "center_offset": 0.15}
    return TableCell(text=text, score=0.99, alignment=al)


def test_normalize_unit_variants():
    assert normalize_unit("шт.") == "шт"
    assert normalize_unit("wm.") == "шт"
    assert normalize_unit("м²") == "м2"
    assert normalize_unit("M²") == "м2"
    assert normalize_unit("м³") == "м3"
    assert normalize_unit("KM") == "км"
    assert normalize_unit("kM.каδ") == "км.каб"
    assert normalize_unit("км.тр.") == "км.тр"
    assert normalize_unit("км.ленты") == "км.ленты"
    assert normalize_unit("кг") == "кг"
    assert normalize_unit("k2") == "кг"
    assert normalize_unit("мз") == "м3"
    assert normalize_unit("M$") == "м"
    assert normalize_unit("kM.mp") == "км.тр"
    assert normalize_unit("kM.kкaδ") == "км.каб"
    assert normalize_unit("м22") == "м2"
    assert normalize_unit("м33") == "м3"


def test_normalize_mark_general_cleanups():
    from smetchik.parsers import _normalize_mark
    assert _normalize_mark("___") == ""
    assert _normalize_mark("  --  ") == ""
    assert _normalize_mark("$40x3,5") == "ф40х3,5"
    assert _normalize_mark("TY BY 12345") == "ТУ BY 12345"
    assert _normalize_mark("TY 2254-001") == "ТУ 2254-001"
    # Mixed-script Cyrillic tokens unify homoglyphs while pure Latin stays untouched
    assert _normalize_mark("АBВГ-6,0 LC/UPC") == "АВВГ-6,0 LC/UPC"
    assert _normalize_mark("ТМП-P 4-6") == "ТМП-Р 4-6"
    assert _normalize_mark("ПHД Ф25") == "ПНД Ф25"
    assert _normalize_mark("М3B-100") == "МЗВ-100"
    assert _normalize_mark("ЛП-100x50") == "ЛП-100х50"
    assert _normalize_mark("ПЭ63 SDR17 IP65") == "ПЭ63 SDR17 IP65"


def test_resolve_document_mark_consensus():
    from smetchik.parsers import resolve_document_mark_consensus
    mats = [
        {"page": 3, "pos": "1.1", "name": "Кабель", "mark": "AВBM-10", "unit": "км", "qty": 1},
        {"page": 3, "pos": "1.2", "name": "Муфта", "mark": "ABBM-10 LC/UPC", "unit": "шт", "qty": 1},
        {"page": 3, "pos": "1.3", "name": "Датчик", "mark": "DU-200 IP65 BY SDR", "unit": "шт", "qty": 1},
        {"page": 3, "pos": "1.4", "name": "Блок питания", "mark": "230V AC 10 CM U-PO-10", "unit": "шт", "qty": 1},
    ]
    wrks = [
        {"page": 2, "name": "Прокладка кабеля АВВМ-10 по опоре на ас см от но", "unit": "км", "qty": 1},
    ]
    resolve_document_mark_consensus(mats, wrks)
    assert mats[1]["mark"] == "АВВМ-10 LC/UPC"
    assert mats[2]["mark"] == "DU-200 IP65 BY SDR"
    assert mats[3]["mark"] == "230V AC 10 CM U-PO-10"


def test_refine_mark_secondary_digit_guards():
    """Verify secondary recognizer never alters numeric digits while allowing letter confusables."""
    from types import SimpleNamespace
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    # Create a real single-line synthetic cell image with dark ink on white background
    img = np.full((36, 160, 3), 255, dtype=np.uint8)
    img[10:26, 20:140] = 20

    def _run_case(init_txt: str, init_score: float, sec_txt: str, sec_score: float) -> str:
        eng = LocalOCREngine.__new__(LocalOCREngine)
        eng._mark_rec = lambda _img, **_kw: SimpleNamespace(txts=[sec_txt], scores=[sec_score])
        out_txt, _ = eng.refine_mark_with_secondary(img, init_txt, init_score)
        return out_txt

    # Reject numeric decimal overwrite even at high secondary confidence
    assert _run_case("AB-10 (1,5)", 0.90, "АВ-10 (1,3)", 0.96) == "AB-10 (1,5)"
    # Reject digit-to-different-digit change even when adjacent to a letter
    assert _run_case("A50", 0.85, "А60", 0.96) == "A50"
    # Accept alpha-adjacent digit->letter Cyrillic confusable upgrade
    assert _run_case("M3B-100", 0.85, "МЗВ-100", 0.95) == "МЗВ-100"
    assert _run_case("P310", 0.85, "ПЭ10", 0.95) == "ПЭ10"
    # Reject uniquely Latin token corruption
    assert _run_case("DU-200 IP65", 0.85, "ДУ-200 ИП65", 0.99) == "DU-200 IP65"
    # Respect standard exclusions (BY/EN/ISO/IEC/DIN)
    assert _run_case("TY BY 12345.001", 0.85, "ТУ ВУ 12345.001", 0.99) == "TY BY 12345.001"


def test_is_valid_unit_rejects_ordinary_words():
    for bad in ("монтаж", "труба", "грунт", "лента", "прокладка", ""):
        assert not is_valid_unit(bad), f"Expected invalid unit: {bad!r}"
    for good in ("м", "м2", "м3", "шт", "км.каб", "стр.дл", "100м"):
        assert is_valid_unit(good), f"Expected valid unit: {good!r}"


def test_parse_qty_variants():
    assert parse_qty("0,375") == 0.375
    assert parse_qty("29") == 29
    assert parse_qty("2,4") == 2.4
    assert parse_qty("1 250,5") == 1250.5
    assert parse_qty("-") is None
    assert parse_qty("–") is None
    assert parse_qty("—") is None
    assert parse_qty("0") is None
    assert parse_qty("0,0") is None
    assert parse_qty("") is None


def test_expand_dual_values():
    assert expand_dual_values("шт./м²", "6/3") == [("шт", 6), ("м2", 3)]
    assert expand_dual_values("шт./м²", "4/1") == [("шт", 4), ("м2", 1)]
    assert expand_dual_values("м³", "-/1,8") == [("м3", 1.8)]
    assert expand_dual_values("м³", "1,8/-") == [("м3", 1.8)]
    assert expand_dual_values("шт./м²", "0/2") == [("м2", 2)]
    assert expand_dual_values("км", "0,029") == [("км", 0.029)]


def test_column_number_and_title_block_detectors():
    assert is_column_number_row(["1", "2", "3", "4", "5", "6", "7", "8", "9"])
    assert not is_column_number_row(["1.1", "Кабель", "ОКЛ", "", "", "км", "0,1", "", ""])
    assert is_title_block_row(["Изм.", "Кол.уч.", "Лист", "Подп.", "Дата"])
    assert not is_title_block_row(["1", "Прокладка кабеля", "км", "0,1", ""])


def test_materials_section_stray_qty_and_continuation_merge():
    rows = [
        ParsedRow([_cell("Поз."), _cell("Наименование"), _cell("Марка"), _cell(""), _cell(""), _cell("Ед."), _cell("Кол.")]),
        ParsedRow([_cell("1"), _cell("2"), _cell("3"), _cell("4"), _cell("5"), _cell("6"), _cell("7")]),
        ParsedRow([_cell(""), _cell("1. КАБЕЛЬНЫЕ ИЗДЕЛИЯ", True), _cell(""), _cell(""), _cell(""), _cell("км"), _cell("1")]),
        ParsedRow([_cell(""), _cell("1.1 Кабель оптический"), _cell("ОКЛ-8"), _cell(""), _cell(""), _cell("км"), _cell("0,5")]),
        ParsedRow([_cell(""), _cell(""), _cell("ТУ 123"), _cell(""), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("1.2"), _cell("Провод медный,"), _cell("ВВГнг-6,0"), _cell(""), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("сечением 6мм2"), _cell("ТУ 456"), _cell(""), _cell(""), _cell("м"), _cell("2")]),
        ParsedRow([_cell("1.3"), _cell("Люк тяжелый"), _cell(""), _cell(""), _cell(""), _cell("шт."), _cell("2")]),
        ParsedRow([_cell(""), _cell("полимерно-песчаный"), _cell(""), _cell(""), _cell(""), _cell(""), _cell("2")]),
    ]
    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    mats, _ = parse_materials_table(rows, page_num=8, col_roles=roles, header_rows=2)
    assert len(mats) == 3
    assert mats[0] == {"page": 8, "pos": "1.1", "name": "Кабель оптический", "mark": "ОКЛ-8 ТУ 123", "unit": "км", "qty": 0.5}
    assert mats[1]["pos"] == "1.2" and mats[1]["qty"] == 2 and mats[1]["unit"] == "м"
    assert mats[2]["pos"] == "1.3" and "полимерно-песчаный" in mats[2]["name"] and mats[2]["qty"] == 2


def test_works_subitems_required_materials_and_dual_values():
    rows = [
        ParsedRow([_cell("№ п/п"), _cell("Наименование работ"), _cell("Ед. изм."), _cell("Кол-во"), _cell("Прим.")]),
        ParsedRow([_cell(""), _cell("Раздел А", True), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("1"), _cell("Прокладка кабеля"), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("- в лотке"), _cell("км"), _cell("0,02"), _cell("")]),
        ParsedRow([_cell(""), _cell("-в трубе"), _cell("км"), _cell("0,03"), _cell("")]),
        ParsedRow([_cell("2"), _cell("Установка плит"), _cell("шт./м²"), _cell("6/3"), _cell("")]),
        ParsedRow([_cell("3"), _cell("Потребное кол-во"), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("- Кабель"), _cell("км"), _cell("0,05"), _cell("")]),
        ParsedRow([_cell(""), _cell("0"), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("Раздел Б", True), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("1"), _cell("Котлованы:"), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("-Рытье мех./руч."), _cell("м³"), _cell("-/1,8"), _cell("")]),
        ParsedRow([_cell(""), _cell("-Засыпка мех./руч."), _cell("м³"), _cell("1,8/-"), _cell("")]),
    ]
    roles = {"num": 0, "name": 1, "unit": 2, "qty": 3}
    wrks, _, _, _, _ = parse_works_table(rows, page_num=5, col_roles=roles, header_rows=1)
    assert len(wrks) == 6
    assert wrks[0]["name"] == "Прокладка кабеля в лотке"
    assert wrks[1]["name"] == "Прокладка кабеля в трубе"
    assert (wrks[2]["unit"], wrks[2]["qty"]) == ("шт", 6)
    assert (wrks[3]["unit"], wrks[3]["qty"]) == ("м2", 3)
    assert (wrks[4]["name"], wrks[4]["qty"]) == ("Котлованы Рытье мех./руч.", 1.8)
    assert (wrks[5]["name"], wrks[5]["qty"]) == ("Котлованы Засыпка мех./руч.", 1.8)


def test_classify_negative_table():
    cls = classify_table(
        [["Лист", "Наименование", "Примечание"]],
        "Ведомость рабочих чертежей",
        n_cols=3,
        col_widths_ratio=[0.1, 0.7, 0.2],
    )
    assert cls.kind == "ignore"


def test_synthetic_clean_pdf_end_to_end(tmp_path: Path):
    pdf = tmp_path / "synth_clean.pdf"
    etalon = generate_synthetic_project(pdf, noisy=False)
    pred = run_pipeline(pdf)
    score = evaluate_answer(pred, etalon, match_page=True)
    assert score["materials"]["f1"] >= 0.90, f"Low mat F1: {score} pred={pred['materials']}"
    assert score["works"]["f1"] >= 0.90, f"Low wrk F1: {score} pred={pred['works']}"


def test_synthetic_noisy_rotated_pdf_end_to_end(tmp_path: Path):
    pdf = tmp_path / "synth_noisy.pdf"
    etalon = generate_synthetic_project(pdf, noisy=True)
    pred = run_pipeline(pdf)
    score = evaluate_answer(pred, etalon, match_page=True)
    assert score["materials"]["f1"] >= 0.90, f"Low mat F1 noisy: {score} pred={pred['materials']}"
    assert score["works"]["f1"] >= 0.90, f"Low wrk F1 noisy: {score} pred={pred['works']}"


def test_adversarial_blank_pdf(tmp_path: Path):
    """Popperian negative test: blank PDF must return empty lists without crashing."""
    pdf = tmp_path / "blank.pdf"
    generate_blank_pdf(pdf)
    pred = run_pipeline(pdf)
    assert pred == {"materials": [], "works": []}


def test_cross_page_materials_carry_over():
    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    # Case A: Complete item on page 2 extended with mark/name continuation on page 3
    p2 = [
        ParsedRow([_cell("1.1"), _cell("Кабель силовой"), _cell("АВБбШв-4"), _cell(""), _cell(""), _cell("км"), _cell("0,5")]),
        ParsedRow([_cell("1.2"), _cell("Муфта соединительная"), _cell("МС-1"), _cell(""), _cell(""), _cell("шт."), _cell("1")]),
    ]
    mats2, carry2 = parse_materials_table(p2, page_num=2, col_roles=roles, header_rows=0)
    assert len(mats2) == 2 and carry2 is not None
    p3 = [
        ParsedRow([_cell(""), _cell("термоусаживаемая"), _cell("ТУ 123"), _cell(""), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("2.1"), _cell("Труба ПНД-63"), _cell("SDR 17"), _cell(""), _cell(""), _cell("м"), _cell("10")]),
    ]
    mats3, _ = parse_materials_table(p3, page_num=3, col_roles=roles, header_rows=0, carry_over_item=carry2)
    # Emulating pipeline tail replacement (prev_carry_emitted=True)
    combined = mats2[:-1] + mats3
    assert len(combined) == 3
    assert combined[0]["pos"] == "1.1"
    assert combined[1] == {"page": 2, "pos": "1.2", "name": "Муфта соединительная термоусаживаемая", "mark": "МС-1 ТУ 123", "unit": "шт", "qty": 1}
    assert combined[2]["pos"] == "2.1" and combined[2]["page"] == 3

    # Case B: Incomplete item (qty=None) on page 2 finalized on page 3 WITHOUT dropping earlier emitted item
    p2_inc = [
        ParsedRow([_cell("1.1"), _cell("Кабель силовой"), _cell("АВБбШв-4"), _cell(""), _cell(""), _cell("км"), _cell("0,5")]),
        ParsedRow([_cell("1.2"), _cell("Провод медный,"), _cell("ВВГнг-6"), _cell(""), _cell(""), _cell(""), _cell("")]),
    ]
    mats2_inc, carry2_inc = parse_materials_table(p2_inc, page_num=2, col_roles=roles, header_rows=0)
    assert len(mats2_inc) == 1 and carry2_inc is not None and carry2_inc["qty"] is None
    p3_inc = [
        ParsedRow([_cell(""), _cell("сечением 6мм2"), _cell("ТУ 456"), _cell(""), _cell(""), _cell("м"), _cell("2")]),
    ]
    mats3_inc, _ = parse_materials_table(p3_inc, page_num=3, col_roles=roles, header_rows=0, carry_over_item=carry2_inc)
    # prev_carry_emitted=False -> do NOT pop!
    combined_inc = mats2_inc + mats3_inc
    assert len(combined_inc) == 2
    assert combined_inc[0]["pos"] == "1.1"
    assert combined_inc[1] == {"page": 2, "pos": "1.2", "name": "Провод медный, сечением 6мм2", "mark": "ВВГнг-6 ТУ 456", "unit": "м", "qty": 2}


def test_cross_page_works_carry_over():
    roles = {"num": 0, "name": 1, "unit": 2, "qty": 3}
    p5 = [
        ParsedRow([_cell("1"), _cell("Устройство колодца"), _cell("шт."), _cell("2")]),
    ]
    wrks5, parent5, in_req5, carry5, pend5 = parse_works_table(p5, page_num=5, col_roles=roles, header_rows=0)
    assert len(wrks5) == 1 and not pend5
    p6_wrap = [
        ParsedRow([_cell(""), _cell("полимерно-песчаного"), _cell(""), _cell("")]),
        ParsedRow([_cell("2"), _cell("Прокладка кабеля:"), _cell(""), _cell("")]),
    ]
    wrks6, parent6, in_req6, carry6, pend6 = parse_works_table(
        p6_wrap, page_num=6, col_roles=roles, header_rows=0,
        parent_work=parent5, in_required_materials=in_req5, carry_over_works=carry5, pending_parent_no_qty=pend5,
    )
    assert wrks5[0]["name"] == "Устройство колодца полимерно-песчаного"
    assert wrks6 == [] and parent6 == "Прокладка кабеля" and pend6 is True
    p7 = [
        ParsedRow([_cell(""), _cell("- в трубе"), _cell("км"), _cell("0,1")]),
    ]
    wrks7, _, _, _, _ = parse_works_table(
        p7, page_num=7, col_roles=roles, header_rows=0,
        parent_work=parent6, in_required_materials=in_req6, carry_over_works=carry6, pending_parent_no_qty=pend6,
    )
    assert wrks7 == [{"page": 7, "name": "Прокладка кабеля в трубе", "unit": "км", "qty": 0.1}]


def test_detect_tables_empty_image():
    import numpy as np
    blank = np.full((1200, 900, 3), 255, dtype=np.uint8)
    assert detect_tables(blank) == []


def test_estimate_skew_angle_blank_image():
    import numpy as np
    blank = np.full((1200, 900, 3), 255, dtype=np.uint8)
    assert estimate_skew_angle(blank) == 0.0


def test_strip_outer_margin_cols_preserves_bowed_table_col():
    import numpy as np
    # Outer margin column [10, 80] has NO horizontal lines; legitimate col 0 [80, 180] has bowed lines (+16px drift)
    h_mask = np.zeros((400, 700), dtype=np.uint8)
    for ry in (100, 180, 260):
        # Line bowed down by 16px inside col 0 [80..180] (exceeds old +-10px window, within +-22px)
        h_mask[ry + 16:ry + 19, 80:180] = 255
        h_mask[ry:ry + 3, 180:650] = 255
    cols = _strip_outer_margin_cols(h_mask, [10, 80, 180, 350, 500, 650], [100, 180, 260])
    assert cols == [80, 180, 350, 500, 650]


def test_offline_socket_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import socket

    def _forbid_network(*args, **kwargs):
        raise RuntimeError("Network access is strictly forbidden during solve!")

    monkeypatch.setattr(socket, "socket", _forbid_network)
    pdf = tmp_path / "blank_offline.pdf"
    generate_blank_pdf(pdf)
    assert run_pipeline(pdf) == {"materials": [], "works": []}
