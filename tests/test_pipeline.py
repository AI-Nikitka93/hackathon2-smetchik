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

ROOT = Path(__file__).resolve().parent.parent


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
    assert _normalize_mark("φ40x3,5") == "ф40х3,5"
    assert _normalize_mark("TY BY 12345") == "ТУ BY 12345"
    assert _normalize_mark("TY 2254-001") == "ТУ 2254-001"
    # Mixed-script Cyrillic tokens unify homoglyphs while pure Latin stays untouched
    assert _normalize_mark("АBВГ-6,0 LC/UPC") == "АВВГ-6,0 LC/UPC"
    assert _normalize_mark("ТМП-P 4-6") == "ТМП-Р 4-6"
    assert _normalize_mark("ПHД Ф25") == "ПНД Ф25"
    assert _normalize_mark("ГП3С-100") == "ГПЗС-100"
    assert _normalize_mark("В3А") == "В3А"
    assert _normalize_mark("В3Г") == "В3Г"
    assert _normalize_mark("А3В-100") == "А3В-100"
    assert _normalize_mark("М3К-50") == "М3К-50"
    assert _normalize_mark("ЛП-100x50") == "ЛП-100х50"
    assert _normalize_mark("ПЭ63 SDR17 IP65") == "ПЭ63 SDR17 IP65"


def test_resolve_document_mark_consensus():
    from smetchik.parsers import resolve_document_mark_consensus
    mats = [
        {"page": 3, "pos": "1.1", "name": "Кабель", "mark": "AВBM-10", "unit": "км", "qty": 1},
        {"page": 3, "pos": "1.2", "name": "Муфта", "mark": "ABBM-10 LC/UPC", "unit": "шт", "qty": 1},
        {"page": 3, "pos": "1.3", "name": "Датчик", "mark": "DU-200 IP65 BY SDR", "unit": "шт", "qty": 1},
        {"page": 3, "pos": "1.4", "name": "Блок питания", "mark": "230V AC 10 CM U-PO-10", "unit": "шт", "qty": 1},
        {"page": 3, "pos": "1.5", "name": "Витая пара", "mark": "UTP CAT-5e MAX-100 COM-232", "unit": "м", "qty": 1},
    ]
    wrks = [
        {"page": 2, "name": "Прокладка кабеля АВВМ-10 по опоре на ас см от но САТ МАХ СОМ", "unit": "км", "qty": 1},
    ]
    resolve_document_mark_consensus(mats, wrks)
    assert mats[1]["mark"] == "АВВМ-10 LC/UPC"
    assert mats[2]["mark"] == "DU-200 IP65 BY SDR"
    assert mats[3]["mark"] == "230V AC 10 CM U-PO-10"
    assert mats[4]["mark"] == "UTP CAT-5e MAX-100 COM-232"


def test_refine_mark_secondary_digit_guards():
    """Verify secondary recognizer never alters numeric digits while allowing letter confusables."""
    from types import SimpleNamespace
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    # Create a real single-line synthetic cell image with dark ink on white background
    img = np.full((36, 160, 3), 255, dtype=np.uint8)
    img[10:26, 20:140] = 20

    def _run_case(init_txt: str, init_score: float, sec_txt: str, sec_score: float, cell_img=img) -> str:
        eng = LocalOCREngine.__new__(LocalOCREngine)
        eng._mark_rec = lambda _inp: SimpleNamespace(txts=[sec_txt], scores=[sec_score])
        out_txt, _ = eng.refine_mark_with_secondary(cell_img, init_txt, init_score)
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
    # 300-DPI single-line mark (h=60px inside 90px cell) must be accepted
    img_300 = np.full((90, 240, 3), 255, dtype=np.uint8)
    img_300[15:75, 20:220] = 20
    assert _run_case("M3B-100", 0.85, "МЗВ-100", 0.95, cell_img=img_300) == "МЗВ-100"
    # Two-line crop must be rejected so single-line rec_only never drops a line
    img_2line = np.full((90, 240, 3), 255, dtype=np.uint8)
    img_2line[14:32, 20:200] = 20
    img_2line[46:64, 20:200] = 20
    assert _run_case("M3B-100", 0.85, "МЗВ-100", 0.99, cell_img=img_2line) == "M3B-100"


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
    assert parse_qty("4.") == 4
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


def test_classifier_headerless_continuation_and_synonyms():
    # Probe 1: Headerless continuation with title in stamp must keep header_rows == 0
    cls_cont = classify_table(
        [["1.1", "Труба ПНД", "SDR17", "", "", "м", "10", "", ""]],
        "Спецификация оборудования",
        n_cols=9,
        col_widths_ratio=[0.05, 0.30, 0.17, 0.08, 0.08, 0.07, 0.07, 0.07, 0.11],
        prev_kind="materials",
        prev_n_cols=9,
        prev_widths_ratio=[0.05, 0.30, 0.17, 0.08, 0.08, 0.07, 0.07, 0.07, 0.11],
    )
    assert cls_cont.kind == "materials" and cls_cont.header_rows == 0

    # Probe 12: Headerless works continuation whose data cells mention марка/масса/поставщик
    cls_wrk_cont = classify_table(
        [["1", "Доставка изделия (марка А, масса 5 кг, поставщик завод)", "шт.", "2"]],
        "",
        n_cols=4,
        col_widths_ratio=[0.08, 0.64, 0.14, 0.14],
        prev_kind="works",
        prev_n_cols=4,
        prev_widths_ratio=[0.08, 0.64, 0.14, 0.14],
    )
    assert cls_wrk_cont.kind == "works" and cls_wrk_cont.header_rows == 0

    # Probe 2: Synonyms and caption text above table
    cls_smr = classify_table(
        [["№", "Наименование", "Ед. изм.", "Кол."]],
        "",
        n_cols=4,
        col_widths_ratio=[0.08, 0.64, 0.14, 0.14],
        caption_text="Ведомость объёмов СМР",
    )
    assert cls_smr.kind == "works" and cls_smr.header_rows == 1


def test_materials_dual_values_summary_units_alnum_pos():
    for u in ("м.п.", "пог.м", "комплект", "к-т", "упак.", "100шт", "маш.-ч", "чел.-ч"):
        assert is_valid_unit(normalize_unit(u)), f"Expected valid standard unit: {u!r}"
    rows = [
        ParsedRow([_cell("Поз."), _cell("Наименование"), _cell("Марка"), _cell(""), _cell(""), _cell("Ед."), _cell("Кол.")]),
        ParsedRow([_cell("1а"), _cell("Плита монтажная"), _cell("ПМ-1"), _cell(""), _cell(""), _cell("шт./м²"), _cell("4/1")]),
        ParsedRow([_cell("А1"), _cell("Крепёж"), _cell("КР-1"), _cell(""), _cell(""), _cell("к-т"), _cell("2")]),
        ParsedRow([_cell(""), _cell("Итого по разделу 1"), _cell(""), _cell(""), _cell(""), _cell("шт."), _cell("6")]),
        ParsedRow([_cell(""), _cell("Всего материалов"), _cell(""), _cell(""), _cell(""), _cell("шт."), _cell("6")]),
    ]
    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    mats, _ = parse_materials_table(rows, page_num=3, col_roles=roles, header_rows=1)
    assert len(mats) == 3
    assert (mats[0]["pos"], mats[0]["unit"], mats[0]["qty"]) == ("1а", "шт", 4)
    assert (mats[1]["pos"], mats[1]["unit"], mats[1]["qty"]) == ("1а", "м2", 1)
    assert (mats[2]["pos"], mats[2]["unit"], mats[2]["qty"]) == ("А1", "компл", 2)


def test_works_summary_bullets_paren_num_wrapped_dash():
    from smetchik.parsers import _is_dash_prefixed
    assert _is_dash_prefixed("-3асыпка грунта") == (True, "3асыпка грунта")
    assert _is_dash_prefixed("-1,5") == (False, "-1,5")
    assert _is_dash_prefixed("-5") == (False, "-5")
    rows = [
        ParsedRow([_cell("№"), _cell("Наименование работ"), _cell("Ед."), _cell("Кол.")]),
        ParsedRow([_cell("1"), _cell("Прокладка линии:"), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("• в лотке металлическом"), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("на высоте 3 м"), _cell("м.п."), _cell("15")]),
        ParsedRow([_cell("2)"), _cell("Монтаж коробки"), _cell("шт."), _cell("3")]),
        ParsedRow([_cell(""), _cell("Итого по разделу 1"), _cell("шт."), _cell("3")]),
        ParsedRow([_cell(""), _cell("Всего"), _cell("м.п."), _cell("15")]),
    ]
    roles = {"num": 0, "name": 1, "unit": 2, "qty": 3}
    wrks, _, _, _, _ = parse_works_table(rows, page_num=2, col_roles=roles, header_rows=1)
    assert len(wrks) == 2
    assert wrks[0] == {"page": 2, "name": "Прокладка линии в лотке металлическом на высоте 3 м", "unit": "м.п", "qty": 15}
    assert wrks[1] == {"page": 2, "name": "Монтаж коробки", "unit": "шт", "qty": 3}


def test_column_mapping_kolodtsa_and_no_collisions():
    from smetchik.parsers import map_materials_columns, map_works_columns
    wr = map_works_columns([["№", "Ремонт колодца связи", "Ед.", "Кол."]], n_cols=4)
    assert wr["num"] == 0 and wr["unit"] == 2 and wr["qty"] == 3
    assert len(set(wr.values())) == len(wr)

    mr = map_materials_columns([["Поз.", "Наименование", "Марка", "Ед.", "Кол."]], n_cols=5)
    assert len(set(mr.values())) == len(mr)
    assert mr["unit"] == 3 and mr["qty"] == 4


def test_erase_grid_lines_short_table_and_clean_text_delta():
    import numpy as np
    from smetchik.ocr_engine import _erase_grid_lines
    from smetchik.parsers import _clean_text

    assert _clean_text("kM.kaδ") == "kM.kaб"

    img = np.full((360, 800, 3), 255, dtype=np.uint8)
    for y in (40, 120, 200, 280, 330):
        img[y:y + 2, 20:780] = 0
    for x in (20, 220, 480, 780):
        img[40:332, x:x + 2] = 0
    text_mask = np.zeros((360, 800), dtype=bool)
    for bx in range(60, 200, 18):
        img[145:175, bx:bx + 3] = 0
        text_mask[145:175, bx:bx + 3] = True
    cleaned = _erase_grid_lines(img)
    kept_ratio = float(np.mean(cleaned[text_mask] < 128))
    assert kept_ratio > 0.85, f"Too many text pixels erased on 360px table: {kept_ratio:.3f}"


def test_pdf_loader_respects_vector_redaction(tmp_path: Path):
    import sys
    import numpy as np
    from PIL import Image
    from pypdf import PdfWriter
    from smetchik.pdf_loader import load_pdf_pages

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from pdf_build import add_rgb_image_page, add_vector_rect_overlay

    pdf = tmp_path / "redacted.pdf"
    writer = PdfWriter()
    page = add_rgb_image_page(writer, Image.fromarray(np.full((400, 400, 3), 255, dtype=np.uint8)), dpi=72.0)
    add_vector_rect_overlay(writer, page, 100, 100, 120, 120, fill_rgb=(0.0, 0.0, 0.0))
    with pdf.open("wb") as fh:
        writer.write(fh)

    loaded = load_pdf_pages(pdf, render_dpi=72)
    assert len(loaded) == 1 and loaded[0].source == "rendered"
    assert int(loaded[0].image[250, 150].max()) < 10


def test_detect_tables_multi_table_and_tall_merged_row():
    import numpy as np
    img = np.full((1800, 1200, 3), 255, dtype=np.uint8)
    xs = [100, 220, 620, 820, 960, 1100]
    # Table 1 (top, includes a tall merged row of 420px < 0.45*1800)
    ys1 = [80, 150, 220, 640, 710]
    for y in ys1:
        img[y:y + 3, xs[0]:xs[-1] + 3] = 0
    for x in xs:
        img[ys1[0]:ys1[-1] + 3, x:x + 3] = 0
    # Table 2 (bottom, clearly separated)
    ys2 = [980, 1050, 1120, 1190, 1260]
    for y in ys2:
        img[y:y + 3, xs[0]:xs[-1] + 3] = 0
    for x in xs:
        img[ys2[0]:ys2[-1] + 3, x:x + 3] = 0

    tables = detect_tables(img)
    assert len(tables) == 2, f"Expected 2 tables, got {len(tables)}"
    assert tables[0].bbox[1] < tables[1].bbox[1]
    assert tables[0].n_rows == 4 and tables[1].n_rows == 4


def test_auditor_p1_regressions():
    """Regression tests for Round 10 P1 findings (header FP, dual carry-over, cross-page dash)."""
    from smetchik.classifier import count_header_rows

    # P1 #1: numbered data row containing two header keywords must NEVER count as a header row
    assert count_header_rows([["1.2", "Щиток, марка ЩРН", "", "", "", "шт", "1", "", "поз. по схеме"]]) == 0

    # P1 #3: dual-value material row extended across a page break must keep BOTH items updated
    m_roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    p1_rows = [
        ParsedRow([_cell("1.1"), _cell("Плита опорная"), _cell("ПО-1"), _cell(""), _cell(""), _cell("шт./м²"), _cell("4/1")]),
    ]
    mats1, grp1 = parse_materials_table(p1_rows, page_num=1, col_roles=m_roles, header_rows=0, return_group=True)
    assert len(mats1) == 2 and len(grp1) == 2
    p2_rows = [
        ParsedRow([_cell(""), _cell("армированная"), _cell("ТУ 99"), _cell(""), _cell(""), _cell(""), _cell("")]),
    ]
    mats2, _ = parse_materials_table(p2_rows, page_num=2, col_roles=m_roles, header_rows=0, carry_over_items=grp1, return_group=True)
    assert len(mats2) == 2
    assert mats2[0]["name"] == "Плита опорная армированная" and mats2[0]["mark"] == "ПО-1 ТУ 99"
    assert mats2[1]["name"] == "Плита опорная армированная" and mats2[1]["mark"] == "ПО-1 ТУ 99"

    # P1 #4: wrapped dash-prefixed sub-item crossing a page break must NOT lose its first line
    w_roles = {"num": 0, "name": 1, "unit": 2, "qty": 3}
    wp1 = [
        ParsedRow([_cell("1"), _cell("Прокладка линии:"), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell("- в траншее глубиной"), _cell(""), _cell("")]),
    ]
    wr1, par1, req1, refs1, pend1, dash1 = parse_works_table(wp1, page_num=1, col_roles=w_roles, header_rows=0, return_dash=True)
    assert wr1 == [] and dash1 == "Прокладка линии в траншее глубиной"
    wp2 = [
        ParsedRow([_cell(""), _cell("не менее 0,8 м"), _cell("м"), _cell("25")]),
    ]
    wr2, _, _, _, _, dash2 = parse_works_table(
        wp2, page_num=2, col_roles=w_roles, header_rows=0,
        parent_work=par1, in_required_materials=req1, carry_over_works=refs1,
        pending_parent_no_qty=pend1, pending_dash_subitem=dash1, return_dash=True,
    )
    assert dash2 is None
    assert wr2 == [{"page": 2, "name": "Прокладка линии в траншее глубиной не менее 0,8 м", "unit": "м", "qty": 25}]


def test_cli_same_path_refuses_overwrite(tmp_path):
    """Same input_pdf and output_json must exit 2 without touching the source PDF."""
    import hashlib
    import solve

    pdf = tmp_path / "source.pdf"
    generate_blank_pdf(pdf)
    before = hashlib.sha256(pdf.read_bytes()).hexdigest()

    with pytest.raises(SystemExit) as exc_info:
        solve.main([str(pdf), str(pdf)])
    assert exc_info.value.code == 2
    assert hashlib.sha256(pdf.read_bytes()).hexdigest() == before


def test_cli_invalid_args_and_output_dir(tmp_path, capsys):
    """Invalid --dpi/--threads and directory output must fail early with exit code 2."""
    import solve

    pdf = tmp_path / "blank.pdf"
    out = tmp_path / "out.json"
    generate_blank_pdf(pdf)

    for bad_args in (
        ["--dpi", "0"],
        ["--dpi", "999"],
        ["--threads", "0"],
        ["--threads", "-1"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            solve.main([str(pdf), str(out), *bad_args])
        assert exc_info.value.code == 2

    rc_dir = solve.main([str(pdf), str(tmp_path)])
    assert rc_dir == 2
    assert "directory" in capsys.readouterr().err.lower()


def test_cli_bad_pdfs_concise_errors(tmp_path, capsys):
    """Missing, empty, corrupt, and encrypted PDFs exit 1 with concise error (no traceback)."""
    import sys
    import solve

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from pdf_build import write_encrypted_pdf

    out = tmp_path / "out.json"
    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.touch()
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"Not a PDF.\n")
    base_pdf = tmp_path / "base.pdf"
    generate_blank_pdf(base_pdf)
    locked_pdf = tmp_path / "locked.pdf"
    write_encrypted_pdf(base_pdf, locked_pdf, user_pw="reader-secret", owner_pw="owner-secret")

    for bad in (tmp_path / "missing.pdf", empty_pdf, corrupt_pdf, locked_pdf):
        rc = solve.main([str(bad), str(out)])
        captured = capsys.readouterr()
        assert rc == 1
        assert not out.exists()
        assert captured.err.startswith("Error:")
        assert "Traceback" not in captured.err


def test_debug_dir_unicode_png_and_stale_cleanup(tmp_path):
    """Unicode --debug-dir writes valid PNGs and cleans stale files on reuse."""
    dbg = tmp_path / "Диагностика"
    demo = tmp_path / "demo.pdf"
    blank = tmp_path / "blank.pdf"
    generate_synthetic_project(demo)
    generate_blank_pdf(blank)

    run_pipeline(demo, debug_dir=dbg)
    png_works = dbg / "page_2_works.png"
    png_mats = dbg / "page_3_materials.png"
    assert png_works.is_file() and png_works.read_bytes().startswith(b"\x89PNG")
    assert png_mats.is_file() and png_mats.read_bytes().startswith(b"\x89PNG")
    assert (dbg / "page_2_works_cells.json").is_file()

    run_pipeline(blank, debug_dir=dbg)
    assert not png_works.exists()
    assert not png_mats.exists()
    assert not (dbg / "page_2_works_cells.json").exists()
    assert not (dbg / "page_3_materials_cells.json").exists()
    assert (dbg / "pipeline_summary.json").is_file()


def test_ocr_engine_rejects_corrupted_model_sha256(tmp_path):
    """LocalOCREngine must reject tampered/corrupted model files via SHA-256."""
    from smetchik.ocr_engine import LocalOCREngine

    for fname in (
        "ch_PP-OCRv5_det_mobile.onnx",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "eslav_PP-OCRv5_rec_mobile.onnx",
        "ppocrv5_eslav_dict.txt",
    ):
        (tmp_path / fname).write_bytes(b"corrupted-bytes")

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        LocalOCREngine(models_dir=tmp_path)


def test_pdf_loader_rejects_oversized_render_before_allocation(tmp_path):
    """Oversized PDF page within allowed DPI must fail before render allocates RAM."""
    from pypdf import PdfWriter
    from smetchik.pdf_loader import load_pdf_pages

    pdf = tmp_path / "huge_page.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=2384, height=3370)  # A0 at 600 DPI -> ~558 MP
    with pdf.open("wb") as fh:
        writer.write(fh)

    with pytest.raises(ValueError, match="exceeds 120000000 pixels"):
        load_pdf_pages(pdf, render_dpi=600)


def test_pdf_loader_streaming_and_max_pages(tmp_path):
    """iter_pdf_pages yields lazily and enforces max_pages."""
    from pypdf import PdfWriter
    from smetchik.pdf_loader import iter_pdf_pages

    pdf = tmp_path / "three_pages.pdf"
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=200, height=200)
    with pdf.open("wb") as fh:
        writer.write(fh)

    gen = iter_pdf_pages(pdf, render_dpi=72, max_pages=5)
    first = next(gen)
    assert first.page_num == 1
    rest = list(gen)
    assert [p.page_num for p in rest] == [2, 3]

    with pytest.raises(ValueError, match="maximum page limit"):
        next(iter_pdf_pages(pdf, render_dpi=72, max_pages=2))


def test_expand_dual_values_mismatched_slashes():
    """Mismatched slash counts in unit/qty must not silently drop trailing pairs."""
    assert expand_dual_values("шт./мусор/м²", "4/1") == [("шт", 4), ("м2", 1)]
    assert expand_dual_values("шт./м²/км", "4/1") == [("шт", 4), ("м2", 1)]
    assert expand_dual_values("шт./м²", "4/-/1") == [("шт", 4), ("м2", 1)]


def test_scorer_rejects_bool_and_nan_qty():
    """Scorer must never treat bool, NaN, or inf as matching numeric quantities."""
    from smetchik.scorer import _norm_qty_for_score, evaluate_section

    assert _norm_qty_for_score(True) is None
    assert _norm_qty_for_score(False) is None
    assert _norm_qty_for_score(float("nan")) is None
    assert _norm_qty_for_score(float("inf")) is None
    assert _norm_qty_for_score("nan") is None
    assert _norm_qty_for_score("inf") is None

    pred = [{"page": 1, "name": "Труба", "unit": "м", "qty": float("nan")}]
    etalon = [{"page": 1, "name": "Труба", "unit": "м", "qty": float("nan")}]
    res = evaluate_section(pred, etalon, match_page=True)
    assert res["matched"] == 0 and res["f1"] == 0.0

    pred_bool = [{"page": 1, "name": "Труба", "unit": "м", "qty": True}]
    etalon_one = [{"page": 1, "name": "Труба", "unit": "м", "qty": 1}]
    res_bool = evaluate_section(pred_bool, etalon_one, match_page=True)
    assert res_bool["matched"] == 0 and res_bool["f1"] == 0.0


def test_debug_dir_preserves_unrelated_files_without_sentinel(tmp_path):
    """--debug-dir must NOT delete pre-existing user files across repeated runs."""
    dbg = tmp_path / "shared_dir"
    dbg.mkdir()
    user_file = dbg / "page_1_user.png"
    user_file.write_bytes(b"user-owned-content")

    demo = tmp_path / "demo.pdf"
    blank = tmp_path / "blank.pdf"
    generate_synthetic_project(demo)
    generate_blank_pdf(blank)

    # Run 1 writes smetchik artifacts + .smetchik_debug manifest
    run_pipeline(demo, debug_dir=dbg)
    assert user_file.is_file() and user_file.read_bytes() == b"user-owned-content"
    assert (dbg / ".smetchik_debug").is_file()
    assert (dbg / "page_2_works.png").is_file()

    # Run 2 cleans prior smetchik artifacts while STILL preserving user_file
    run_pipeline(blank, debug_dir=dbg)
    assert user_file.is_file() and user_file.read_bytes() == b"user-owned-content"
    assert not (dbg / "page_2_works.png").exists()
    assert (dbg / "pipeline_summary.json").is_file()

    # Missing PDF must not create a new debug directory
    dbg_missing = tmp_path / "should_not_exist"
    with pytest.raises(FileNotFoundError):
        run_pipeline(tmp_path / "no_such.pdf", debug_dir=dbg_missing)
    assert not dbg_missing.exists()


def test_cli_version_and_runtime_error_handling(tmp_path, monkeypatch, capsys):
    """--version exits 0 with smetchik 1.3.0; RuntimeError exits 1 cleanly without traceback."""
    import solve
    import smetchik.pipeline as pl

    with pytest.raises(SystemExit) as exc_info:
        solve.main(["--version"])
    assert exc_info.value.code == 0
    assert "smetchik 1.3.0" in capsys.readouterr().out

    pdf = tmp_path / "blank.pdf"
    out = tmp_path / "out.json"
    generate_blank_pdf(pdf)

    rc_ok = solve.main([str(pdf), str(out)])
    assert rc_ok == 0
    assert "Saved " in capsys.readouterr().out

    def _boom(**_kwargs):
        raise RuntimeError("simulated runtime failure")

    monkeypatch.setattr(pl, "run_pipeline", _boom)
    rc_err = solve.main([str(pdf), str(out)])
    err = capsys.readouterr().err
    assert rc_err == 1
    assert err.startswith("Error: simulated runtime failure")
    assert "Traceback" not in err


def test_ocr_engine_rejects_unknown_model_hash(tmp_path):
    """_verify_model_sha256 must fail closed for unlisted filenames."""
    from smetchik.ocr_engine import _verify_model_sha256

    unknown = tmp_path / "unexpected_model.onnx"
    unknown.write_bytes(b"abc")
    with pytest.raises(ValueError, match="no pinned SHA-256"):
        _verify_model_sha256(unknown)


def test_materials_all_caps_integer_and_alnum_pos():
    """GAP-001: ALL-CAPS items with integer/alnum pos must survive while empty-pos headings are skipped."""
    rows = [
        ParsedRow([_cell("Поз."), _cell("Наименование"), _cell("Марка"), _cell(""), _cell(""), _cell("Ед."), _cell("Кол.")]),
        ParsedRow([_cell(""), _cell("1. ЭЛЕКТРООБОРУДОВАНИЕ", True), _cell(""), _cell(""), _cell(""), _cell("км"), _cell("1")]),
        ParsedRow([_cell("1"), _cell("ОБОРУДОВАНИЕ", True), _cell(""), _cell(""), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("1"), _cell("КАБЕЛЬ СИЛОВОЙ ВВГНГ-LS 3Х2,5"), _cell("ВВГнг"), _cell(""), _cell(""), _cell("м"), _cell("100")]),
        ParsedRow([_cell("2"), _cell("ТРУБА ПНД ГОФРИРОВАННАЯ Ф25"), _cell("ПНД"), _cell(""), _cell(""), _cell("м"), _cell("50")]),
        ParsedRow([_cell("1а"), _cell("АВТОМАТИЧЕСКИЙ ВЫКЛЮЧАТЕЛЬ 16А"), _cell("ВА47"), _cell(""), _cell(""), _cell("шт"), _cell("4")]),
        ParsedRow([_cell("А1"), _cell("КОРОБКА РАСПРЕДЕЛИТЕЛЬНАЯ IP65"), _cell("КР-1"), _cell(""), _cell(""), _cell("шт"), _cell("2")]),
    ]
    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    mats, _ = parse_materials_table(rows, page_num=1, col_roles=roles, header_rows=1)
    assert [m["pos"] for m in mats] == ["1", "2", "1а", "А1"]
    assert [m["qty"] for m in mats] == [100, 50, 4, 2]


def test_detect_tables_bridges_merged_section_headings():
    """GAP-002: single merged section-heading rows (outer borders intact) stay in 1 table; blank gaps still split."""
    import numpy as np

    img = np.full((1400, 1200, 3), 255, dtype=np.uint8)
    xs = [100, 200, 700, 880, 1000, 1100]
    n_rows = 14
    ys = [100 + r * 65 for r in range(n_rows + 1)]
    merged_rows = {1, 5, 10}  # 3 full-width section-heading rows (no internal verticals)

    # All horizontal lines
    for y in ys:
        img[y:y + 3, xs[0]:xs[-1] + 3] = 0
    # Outer vertical borders span entire table
    for x in (xs[0], xs[-1]):
        img[ys[0]:ys[-1] + 3, x:x + 3] = 0
    # Inner vertical borders drawn on non-merged rows only
    for r in range(n_rows):
        if r in merged_rows:
            continue
        for x in xs[1:-1]:
            img[ys[r]:ys[r + 1] + 3, x:x + 3] = 0

    tables = detect_tables(img)
    assert len(tables) == 1, f"Expected 1 intact table bridging merged headings, got {len(tables)}"
    assert tables[0].n_rows == n_rows

    # Two separate tables separated by a blank gap (NO outer borders in gap) must remain split
    img2 = np.full((1200, 1200, 3), 255, dtype=np.uint8)
    for y_start in (100, 420):
        ty = [y_start + k * 60 for k in range(5)]
        for y in ty:
            img2[y:y + 3, xs[0]:xs[-1] + 3] = 0
        for x in xs:
            img2[ty[0]:ty[-1] + 3, x:x + 3] = 0
    split_tables = detect_tables(img2)
    assert len(split_tables) == 2, f"Expected 2 separate tables across blank gap, got {len(split_tables)}"


def test_extended_gost_units_and_footnote_qty():
    """GAP-003a: extended GOST/SNiP units and trailing '*' footnote quantities."""
    units = (
        "га", "бухта", "рулон", "упаковка", "пачка", "коробка",
        "мешок", "банка", "100п.м", "м.пог.", "п/м", "тыс.м3", "к-кт", "комп",
    )
    for u in units:
        nu = normalize_unit(u)
        assert is_valid_unit(nu), f"Expected valid unit for {u!r} -> {nu!r}"
    assert expand_dual_values("п/м", "10") == [("п.м", 10)]
    assert expand_dual_values("п/м/шт", "10/2") == [("п.м", 10), ("шт", 2)]
    assert parse_qty("10*") == 10
    assert parse_qty("2,5*") == 2.5
    assert parse_qty("4.*") == 4


def test_classifier_latin_o_homoglyph_in_poz():
    """GAP-003a: 6-col spec with Latin 'o' in 'Пoз.' and empty title block classifies as materials."""
    from smetchik.parsers import map_materials_columns

    hdr = [["Пoз.", "Наименование", "Марка", "Ед. изм.", "Кол.", "Прим."]]
    cls = classify_table(
        hdr,
        "",
        n_cols=6,
        col_widths_ratio=[0.08, 0.38, 0.20, 0.10, 0.10, 0.14],
    )
    assert cls.kind == "materials"
    assert map_materials_columns(hdr, n_cols=6)["pos"] == 0


def test_map_columns_homoglyphs_and_mass_exclusion():
    """Mass/weight columns must never steal 'unit'; Latin homoglyphs in headers map cleanly."""
    from smetchik.parsers import map_materials_columns, map_works_columns

    mat_hdr = [
        [
            "Поз.",
            "Наименование и техническая характеристика",
            "Тип, марка, обозначение документа",
            "Код продукции",
            "Поставщик",
            "Ед. ИЗM.",
            "Кол.",
            "Macca 1 ед., кг",
            "Примечание",
        ]
    ]
    m_roles = map_materials_columns(mat_hdr, n_cols=9)
    assert m_roles["unit"] == 5
    assert m_roles["qty"] == 6

    wrk_hdr = [["№o n/n", "Наименование работ", "Ед. ИЗM.", "Kол-во", "Примечание"]]
    w_roles = map_works_columns(wrk_hdr, n_cols=5)
    assert w_roles["unit"] == 2
    assert w_roles["qty"] == 3


def test_colored_handwritten_correction_ignores_bw_and_reads_blue_pen():
    """B&W cell returns None; blue-pen strikethrough + adjacent blue correction is extracted."""
    import cv2
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    ocr = LocalOCREngine()
    # 1. Pure B&W printed cell must return None (zero impact on standard B&W scans)
    bw = np.full((60, 220, 3), 255, dtype=np.uint8)
    cv2.putText(bw, "OKB-T-16P", (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2)
    assert ocr.extract_colored_handwritten_correction(bw) is None

    # 2. Struck-through black text with blue pen line + blue correction in adjacent empty cell
    struck = bw.copy()
    cv2.line(struck, (6, 32), (185, 32), (180, 70, 20), 2)  # blue strike line (BGR)
    adj = np.full((60, 220, 3), 255, dtype=np.uint8)
    cv2.putText(adj, "OKL-0,22-8P", (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (180, 70, 20), 2)
    corr = ocr.extract_colored_handwritten_correction(struck, adjacent_img=adj)
    assert corr is not None
    txt, score = corr
    assert score >= 0.70
    assert "0,22" in txt or "0.22" in txt
    assert "16P" not in txt and "16П" not in txt


def test_normalize_unit_ocr_variants_and_ed_u3m_header():
    """OCR variants (100n.M, ra, rа, n.M, δyxmа) and 'Ed. U3M.' header map cleanly."""
    from smetchik.parsers import map_materials_columns

    assert normalize_unit("100n.M") == "100п.м"
    assert normalize_unit("ra") == "га"
    assert normalize_unit("rа") == "га"
    assert normalize_unit("n.M") == "п.м"
    assert normalize_unit("δyxmа") == "бухта"
    assert expand_dual_values("KM / δyxmа", "1,45/2") == [("км", 1.45), ("бухта", 2)]
    hdr = [["Поз.", "Наименование", "Марка", "Код", "Ed. U3M.", "Кол."]]
    assert map_materials_columns(hdr, n_cols=6)["unit"] == 4


def test_detect_tables_narrow_multi_tables_on_wide_sheet():
    """Pass-2 fallback detects narrow (~35% width) stacked tables on wide A3-aspect sheets."""
    import numpy as np

    img = np.full((1200, 1800, 3), 255, dtype=np.uint8)
    # Outer drawing border
    img[40:43, 40:1760] = 0
    img[1157:1160, 40:1760] = 0
    img[40:1160, 40:43] = 0
    img[40:1160, 1757:1760] = 0

    xs = [120, 210, 480, 620, 690, 750]  # width 630px = 35% of 1800px
    for y_start in (150, 560):
        ys = [y_start + k * 55 for k in range(5)]
        for y in ys:
            img[y:y + 3, xs[0]:xs[-1] + 3] = 0
        for x in xs:
            img[ys[0]:ys[-1] + 3, x:x + 3] = 0

    tables = detect_tables(img)
    assert len(tables) == 2, f"Expected 2 narrow side tables, got {len(tables)}"


def test_parse_qty_foreman_annotations_and_struck_row():
    """Foreman approval marks around a single quantity parse cleanly; struck rows do not merge."""
    assert parse_qty("16,5 OK") == 16.5
    assert parse_qty("124 проверено") == 124
    assert parse_qty("√ 2,18 OK") == 2.18
    assert parse_qty("1,35 проверено") == 1.35
    for bad in ("-Z72", "HTA 390", "10 OK 20", "250 мм", "OK", "-16,5 OK"):
        assert parse_qty(bad) is None, f"Expected None for {bad!r}"

    assert normalize_unit("WT") == "шт"
    assert normalize_unit("P.M") == "п.м"
    assert normalize_unit("р.м") == "п.м"
    assert normalize_unit("рм") == "рм"

    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    rows = [
        ParsedRow([_cell("Поз."), _cell("Наименование"), _cell("Марка"), _cell(""), _cell(""), _cell("Ед."), _cell("Кол.")]),
        ParsedRow([_cell("2"), _cell("Пигтейл оптический"), _cell("SC/UPC OS2"), _cell(""), _cell(""), _cell("шт"), _cell("72")]),
        ParsedRow([_cell("A"), _cell("Адаптер зачеркнутый"), _cell("SC/UPC"), _cell(""), _cell(""), _cell("WT"), _cell("-Z72")]),
        ParsedRow([_cell("4"), _cell("Патч-корд"), _cell("LC-SC OS2"), _cell(""), _cell(""), _cell("шт"), _cell("24")]),
    ]
    mats, _ = parse_materials_table(rows, page_num=4, col_roles=roles, header_rows=1)
    assert len(mats) == 2
    assert mats[0]["name"] == "Пигтейл оптический"
    assert mats[0]["mark"] == "SC/UPC OS2"
    assert mats[1]["pos"] == "4"


def test_estimate_hough_skew_angle_tilted_grid():
    """Hough fallback recovers a ~6 deg skewed table on a noisy background."""
    import cv2
    import numpy as np
    from smetchik.preprocess import deskew_image, estimate_hough_skew_angle

    rng = np.random.default_rng(42)
    base = np.full((1100, 1500, 3), 235, dtype=np.uint8)
    for y in range(250, 810, 80):
        cv2.line(base, (220, y), (1280, y), (20, 20, 20), 3)
    for x in (220, 320, 820, 1020, 1150, 1280):
        cv2.line(base, (x, 250), (x, 810), (20, 20, 20), 3)
    rot_mat = cv2.getRotationMatrix2D((750.0, 550.0), 6.0, 1.0)
    tilted = cv2.warpAffine(base, rot_mat, (1500, 1100), borderValue=(195, 195, 195))
    noise = rng.integers(-8, 9, size=tilted.shape, dtype=np.int16)
    noisy = np.clip(tilted.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    est = estimate_hough_skew_angle(noisy, max_abs_deg=12.0)
    assert abs(est - (-6.0)) <= 1.0, f"Expected ~ -6.0 deg, got {est}"
    tabs = detect_tables(deskew_image(noisy, est))
    assert len(tabs) == 1


def test_detect_tables_side_by_side_spread():
    """Pass-3 gutter split finds two side-by-side 9-col tables in left-to-right order."""
    import numpy as np

    w, h = 2200, 1400
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    rel_xs = [80, 140, 420, 620, 720, 820, 880, 940, 990]
    ys = [260 + k * 55 for k in range(6)]
    for offset in (0, 1140):
        for y in ys:
            img[y:y + 3, offset + rel_xs[0]:offset + rel_xs[-1] + 3] = 0
        for rx in rel_xs:
            img[ys[0]:ys[-1] + 3, offset + rx:offset + rx + 3] = 0

    tables = detect_tables(img)
    assert len(tables) == 2, f"Expected 2 side-by-side tables, got {len(tables)}"
    assert tables[0].bbox[2] < tables[1].bbox[0]
    assert tables[0].page_width == w and tables[1].page_width == w
    assert tables[1].col_cuts[0] >= 1100


def test_diagonal_cross_strike_and_blue_stamp_suppression():
    """Diagonal blue cross activates adjacent correction; blue stamp is suppressed for numeric OCR."""
    import cv2
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    ocr = LocalOCREngine()
    # 1. Diagonal blue X over black mark + blue adjacent correction
    struck = np.full((80, 240, 3), 255, dtype=np.uint8)
    cv2.putText(struck, "ABBSHV-4x50", (12, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 2)
    cv2.line(struck, (18, 18), (195, 62), (185, 70, 20), 2)
    cv2.line(struck, (18, 62), (195, 18), (185, 70, 20), 2)
    adj = np.full((80, 240, 3), 255, dtype=np.uint8)
    cv2.putText(adj, "VBSHV-4x35", (12, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (185, 70, 20), 2)
    corr = ocr.extract_colored_handwritten_correction(struck, adjacent_img=adj)
    assert corr is not None
    assert "35" in corr[0] and "50" not in corr[0]

    # 2. Pure B&W numeric cell returns None from stamp suppressor
    bw_num = np.full((60, 120, 3), 255, dtype=np.uint8)
    cv2.putText(bw_num, "410", (22, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    assert ocr.refine_stamped_cell(bw_num, mode="numeric") is None

    # 3. Black '410' overlaid by a translucent blue rubber-stamp ring (multiplicative ink blend) recovers 410
    stamp_layer = np.full_like(bw_num, 255, dtype=np.uint8)
    cv2.circle(stamp_layer, (60, 30), 26, (220, 120, 60), 2)
    cv2.circle(stamp_layer, (60, 30), 20, (220, 120, 60), 2)
    stamped = ((bw_num.astype(np.float32) * stamp_layer.astype(np.float32)) / 255.0).astype(np.uint8)
    res = ocr.refine_stamped_cell(stamped, mode="numeric")
    assert res is not None
    assert parse_qty(res[0]) == 410


def test_nightmare_summary_homoglyphs_centered_headings_and_pipe_qty():
    """Homoglyph summary rows, centered mark headings, K-KM unit, and pipe-bordered qty parse cleanly."""
    from smetchik.parsers import _is_summary_row

    assert _is_summary_row("B TOM числе B стеснённых условиях") is True
    assert _is_summary_row("Bcero позиций по разделу") is True
    assert _is_summary_row("Монтаж кабеля в траншее") is False

    assert normalize_unit("K-KM") == "компл"
    assert normalize_unit("\\ шт") == "шт"
    assert parse_qty("|4|") == 4
    assert parse_qty("5|") == 5
    assert parse_qty("/") is None

    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    rows = [
        ParsedRow([_cell("Поз."), _cell("Наименование"), _cell("Марка"), _cell(""), _cell(""), _cell("Ед."), _cell("Кол.")]),
        ParsedRow([_cell("1.1"), _cell("Шина медная"), _cell("ШМТ 30x4"), _cell(""), _cell(""), _cell("м.пог."), _cell("25**")]),
        ParsedRow([_cell(""), _cell(""), _cell("ГОСТ Р 51321"), _cell(""), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell(""), _cell("2. КАБЕЛЬНЫЕ ЛИНИИ"), _cell(""), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("2.1"), _cell("Кабель контрольный"), _cell("КВВГЭнг-LS"), _cell(""), _cell(""), _cell("100п.м"), _cell("3,5")]),
        ParsedRow([_cell(""), _cell(""), _cell("4. БЛАГОУСТРОЙСТВО"), _cell("ТРАССЫ"), _cell(""), _cell(""), _cell("")]),
        ParsedRow([_cell("4.1"), _cell("Рекультивация"), _cell("ГОСТ 17.5.3"), _cell(""), _cell(""), _cell("га"), _cell("0,18")]),
    ]
    mats, _ = parse_materials_table(rows, page_num=5, col_roles=roles, header_rows=1)
    assert len(mats) == 3
    assert mats[0]["mark"] == "ШМТ 30x4 ГОСТ Р 51321"
    assert mats[0]["qty"] == 25
    assert "КАБЕЛЬНЫЕ" not in mats[0]["mark"]
    assert "БЛАГОУСТРОЙСТВО" not in mats[1]["mark"]


def test_detect_tables_bridges_stamped_rows_with_extra_verticals():
    """Table detector bridges 2 stamped rows (mr=0.60 and mr=0.80 with 3 extra verticals)."""
    import numpy as np

    h, w = 1000, 1400
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    xs = [120, 220, 620, 880, 1080, 1280]
    ys = [180, 260, 340, 420, 500, 580, 660]  # 6 data/header bands
    for y in ys:
        img[y:y + 3, xs[0]:xs[-1] + 3] = 0
    # Outer borders full height
    for x in (xs[0], xs[-1]):
        img[ys[0]:ys[-1] + 3, x:x + 3] = 0
    # Internal verticals: full everywhere except missing col in row 3 (420..500)
    for x in xs[1:-1]:
        img[ys[0]:ys[3], x:x + 3] = 0
        img[ys[4]:ys[-1] + 3, x:x + 3] = 0
        if x != xs[3]:
            img[ys[3]:ys[4], x:x + 3] = 0
    # Stamp-like 3 short extra verticals inside row 4 (500..580)
    for ex in (960, 1010, 1140):
        img[ys[4] + 4:ys[5] - 4, ex:ex + 3] = 0

    tables = detect_tables(img)
    assert len(tables) == 1
    assert tables[0].n_rows == 6, f"Expected 6 rows bridged past stamp, got {tables[0].n_rows}"


def test_ocr_colored_strip_rejects_underscore_noise_and_uses_adjacent():
    """Pure underscore/dash OCR noise from red strikethrough does not block adjacent cell correction."""
    import cv2
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    ocr = LocalOCREngine()
    struck = np.full((90, 260, 3), 255, dtype=np.uint8)
    cv2.putText(struck, "Hyperline SH-8", (10, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (25, 25, 25), 2)
    # Red strikethrough leaving an underscore-like strip directly above text
    cv2.line(struck, (10, 46), (225, 46), (30, 30, 200), 3)
    cv2.line(struck, (35, 26), (170, 26), (30, 30, 200), 2)
    adj = np.full((90, 260, 3), 255, dtype=np.uint8)
    cv2.putText(adj, "REM-8-16A", (14, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (30, 30, 200), 2)

    corr = ocr.extract_colored_handwritten_correction(struck, adjacent_img=adj)
    assert corr is not None
    assert "REM" in corr[0] and "16A" in corr[0]


def test_parse_qty_thousands_vs_glued_numbers_and_classifier_odyomov():
    """Russian thousands grouping parses cleanly while multi-row glued spaces return None; 'одъёмов' classifies works."""
    assert parse_qty("1 250") == 1250
    assert parse_qty("1 250,75") == 1250.75
    assert parse_qty("0, 5") == 0.5
    for bad in ("64 8", "8 16", "32 12", "10 20", "llo", "Oll", "lo", "III"):
        assert parse_qty(bad) is None, f"Expected None for invalid qty {bad!r}"
    assert parse_qty("1O") == 10
    assert parse_qty("I6,5") == 16.5
    assert parse_qty("I") == 1

    cls = classify_table(
        [["", "управления вентиляцией", "компл", "2"]],
        "Ведомость одъёмов работ. Лист 2 из 2",
        n_cols=4,
        col_widths_ratio=[0.08, 0.64, 0.14, 0.14],
    )
    assert cls.kind == "works" and cls.header_rows == 0


def test_estimate_hough_skew_angle_paper_on_grid_mat():
    """Pass-B white-paper mask recovers ~6 deg paper tilt over a strict 0 deg gridded cutting mat."""
    import cv2
    import numpy as np
    from smetchik.preprocess import deskew_image, estimate_hough_skew_angle

    h, w = 1000, 1400
    # Dark green cutting mat with strict 0 deg light grid lines
    mat = np.full((h, w, 3), (62, 102, 34), dtype=np.uint8)
    for y in range(0, h, 40):
        cv2.line(mat, (0, y), (w, y), (110, 155, 85), 1)
    for x in range(0, w, 40):
        cv2.line(mat, (x, 0), (x, h), (110, 155, 85), 1)

    paper = np.full((620, 820, 3), 248, dtype=np.uint8)
    for y in range(90, 540, 75):
        cv2.line(paper, (60, y), (760, y), (20, 20, 20), 3)
    for x in (60, 150, 510, 640, 760):
        cv2.line(paper, (x, 90), (x, 540), (20, 20, 20), 3)

    # Paste paper rotated +6 deg onto center of cutting mat
    big = np.zeros((h, w, 3), dtype=np.uint8)
    mask = np.zeros((h, w), dtype=np.uint8)
    ox, oy = (w - paper.shape[1]) // 2, (h - paper.shape[0]) // 2
    big[oy:oy + paper.shape[0], ox:ox + paper.shape[1]] = paper
    mask[oy:oy + paper.shape[0], ox:ox + paper.shape[1]] = 255
    rm = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), 6.0, 1.0)
    big_r = cv2.warpAffine(big, rm, (w, h))
    mask_r = cv2.warpAffine(mask, rm, (w, h)) > 127
    scene = mat.copy()
    scene[mask_r] = big_r[mask_r]

    est = estimate_hough_skew_angle(scene, max_abs_deg=12.0)
    assert abs(est - (-6.0)) <= 1.5, f"Expected ~ -6.0 deg, got {est}"
    tabs = detect_tables(deskew_image(scene, est))
    assert len(tabs) == 1


def test_colored_numeric_correction_replaces_struck_number():
    """Red strikethrough over black '450' + red '520' recovers 520; clean B&W '450' returns None."""
    import cv2
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    ocr = LocalOCREngine()
    bw = np.full((70, 220, 3), 255, dtype=np.uint8)
    cv2.putText(bw, "450", (14, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (25, 25, 25), 2)
    assert ocr.extract_colored_numeric_correction(bw) is None

    edited = bw.copy()
    cv2.rectangle(edited, (0, 0), (219, 69), (15, 15, 15), 2)
    cv2.line(edited, (8, 38), (85, 34), (30, 30, 210), 2)
    cv2.putText(edited, "520", (112, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (30, 30, 210), 2)
    corr = ocr.extract_colored_numeric_correction(edited)
    assert corr is not None
    assert parse_qty(corr[0]) == 520

    # Negative: unstruck black '410' beside a blue stamp year '2025' must return None
    stamped_year = np.full((70, 220, 3), 255, dtype=np.uint8)
    cv2.putText(stamped_year, "410", (14, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (25, 25, 25), 2)
    cv2.putText(stamped_year, "2025", (105, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (190, 95, 45), 2)
    assert ocr.extract_colored_numeric_correction(stamped_year) is None

    # Regression: valid decimal/round handwritten quantities ('12.50', '2000') must NOT be dropped as dates,
    # while dotted calendar dates ('12.05.2026') must still be rejected.
    dec_edit = np.full((70, 240, 3), 255, dtype=np.uint8)
    cv2.rectangle(dec_edit, (0, 0), (239, 69), (15, 15, 15), 2)
    cv2.putText(dec_edit, "10.00", (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (25, 25, 25), 2)
    cv2.line(dec_edit, (8, 38), (92, 34), (30, 30, 210), 2)
    cv2.putText(dec_edit, "12.50", (118, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (30, 30, 210), 2)
    dec_corr = ocr.extract_colored_numeric_correction(dec_edit)
    assert dec_corr is not None and parse_qty(dec_corr[0]) == 12.5

    year_qty_edit = np.full((70, 240, 3), 255, dtype=np.uint8)
    cv2.rectangle(year_qty_edit, (0, 0), (239, 69), (15, 15, 15), 2)
    cv2.putText(year_qty_edit, "1500", (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (25, 25, 25), 2)
    cv2.line(year_qty_edit, (8, 38), (90, 34), (30, 30, 210), 2)
    cv2.putText(year_qty_edit, "2000", (116, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (30, 30, 210), 2)
    yr_corr = ocr.extract_colored_numeric_correction(year_qty_edit)
    assert yr_corr is not None and parse_qty(yr_corr[0]) == 2000

    date_edit = np.full((70, 280, 3), 255, dtype=np.uint8)
    cv2.rectangle(date_edit, (0, 0), (279, 69), (15, 15, 15), 2)
    cv2.putText(date_edit, "450", (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (25, 25, 25), 2)
    cv2.line(date_edit, (8, 38), (74, 34), (30, 30, 210), 2)
    cv2.putText(date_edit, "12.05.2026", (92, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (30, 30, 210), 2)
    assert ocr.extract_colored_numeric_correction(date_edit) is None


def test_iter_pdf_pages_supports_png_jpg_exif_and_multipage_tiff(tmp_path: Path):
    """Direct image inputs (RGBA PNG, EXIF-rotated JPEG, 2-frame TIFF) load cleanly; corrupt image exits 1."""
    from PIL import Image
    from smetchik.pdf_loader import iter_pdf_pages
    import solve

    # 1. RGBA PNG composited over white background
    png_path = tmp_path / "alpha.png"
    rgba = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
    rgba.save(png_path)
    png_pages = list(iter_pdf_pages(png_path))
    assert len(png_pages) == 1 and png_pages[0].source == "image"
    assert png_pages[0].image.shape == (80, 120, 3)
    assert int(png_pages[0].image.mean()) == 255

    # 2. JPEG with EXIF Orientation=6 (rotate 270 CW on display -> 80x120 becomes 120x80)
    jpg_path = tmp_path / "exif_rot.jpg"
    im_raw = Image.new("RGB", (120, 80), (240, 240, 240))
    exif = im_raw.getexif()
    exif[274] = 6
    im_raw.save(jpg_path, format="JPEG", exif=exif)
    jpg_pages = list(iter_pdf_pages(jpg_path))
    assert len(jpg_pages) == 1 and jpg_pages[0].image.shape == (120, 80, 3)

    # 3. 2-frame TIFF yields 2 pages
    tif_path = tmp_path / "multi.tif"
    f1 = Image.new("RGB", (100, 90), (255, 255, 255))
    f2 = Image.new("RGB", (110, 90), (230, 230, 230))
    f1.save(tif_path, save_all=True, append_images=[f2])
    tif_pages = list(iter_pdf_pages(tif_path))
    assert [p.page_num for p in tif_pages] == [1, 2]

    # 4. Corrupted image file exits cleanly with code 1
    bad_png = tmp_path / "corrupt.png"
    bad_png.write_bytes(b"not-a-valid-png")
    out_json = tmp_path / "out.json"
    assert solve.main([str(bad_png), str(out_json)]) == 1


def test_colored_numeric_correction_rejects_dense_scribble():
    """Dense blue scribbles over tiny dark specks return None; compact struck '5' -> '8' recovers 8."""
    import cv2
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine

    ocr = LocalOCREngine()
    scribble = np.full((62, 72, 3), 255, dtype=np.uint8)
    for (x1, y1), (x2, y2) in (
        ((8, 12), (62, 48)),
        ((10, 48), (60, 10)),
        ((16, 8), (54, 52)),
        ((6, 30), (66, 26)),
        ((24, 52), (44, 8)),
        ((14, 18), (58, 38)),
    ):
        cv2.line(scribble, (x1, y1), (x2, y2), (170, 50, 40), 3)
    cv2.ellipse(scribble, (36, 31), (20, 15), 25, 0, 360, (165, 45, 35), 2)
    cv2.circle(scribble, (36, 31), 3, (30, 30, 30), -1)
    assert ocr.extract_colored_numeric_correction(scribble) is None

    compact = np.full((48, 72, 3), 255, dtype=np.uint8)
    cv2.putText(compact, "5", (10, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (25, 25, 25), 2)
    cv2.line(compact, (6, 26), (30, 22), (30, 30, 210), 2)
    cv2.putText(compact, "8", (40, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (30, 30, 210), 2)
    corr = ocr.extract_colored_numeric_correction(compact)
    assert corr is not None
    assert parse_qty(corr[0]) == 8


def test_materials_case3_does_not_merge_distinct_unit_rows():
    """Unnumbered row with its own name and unit must never merge into an earlier row that already has a unit."""
    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 4, "qty": 6}
    rows = [
        ParsedRow([_cell("8"), _cell("Оптический кросс LC"), _cell("LC-8"), _cell(""), _cell("шт."), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell('Шкаф телекоммуникационный 19"'), _cell("ШК-19"), _cell(""), _cell("шт."), _cell(""), _cell("11")]),
    ]
    mats, _ = parse_materials_table(rows, page_num=1, col_roles=roles, header_rows=0)
    assert len(mats) == 1
    assert mats[0]["pos"] == ""
    assert mats[0]["name"] == 'Шкаф телекоммуникационный 19"'
    assert mats[0]["unit"] == "шт"
    assert mats[0]["qty"] == 11

    rows_qty_only = [
        ParsedRow([_cell("8"), _cell("Оптический кросс LC"), _cell("LC-8"), _cell(""), _cell("шт."), _cell(""), _cell("")]),
        ParsedRow([_cell(""), _cell(""), _cell(""), _cell(""), _cell("шт."), _cell(""), _cell("5")]),
    ]
    mats2, _ = parse_materials_table(rows_qty_only, page_num=1, col_roles=roles, header_rows=0)
    assert len(mats2) == 1
    assert mats2[0]["pos"] == "8"
    assert mats2[0]["name"] == "Оптический кросс LC"
    assert mats2[0]["unit"] == "шт"
    assert mats2[0]["qty"] == 5


def test_pdf_loader_rejects_svg_gif_truncated_and_flattens_alpha(tmp_path: Path):
    """Non-PDF formats (.svg, .gif) and truncated PDFs raise ValueError (CLI exit 1); embedded RGBA composites over white."""
    import sys
    import pytest
    from PIL import Image
    from pypdf import PdfWriter
    from smetchik.pdf_loader import iter_pdf_pages
    import solve

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from pdf_build import add_rgb_image_page, add_vector_rect_overlay

    svg = tmp_path / "vector.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', encoding="utf-8")
    with pytest.raises(ValueError):
        list(iter_pdf_pages(svg))
    assert solve.main([str(svg), str(tmp_path / "svg.json")]) == 1

    gif = tmp_path / "anim.gif"
    Image.new("RGB", (20, 20), (255, 255, 255)).save(gif, format="GIF")
    with pytest.raises(ValueError):
        list(iter_pdf_pages(gif))
    assert solve.main([str(gif), str(tmp_path / "gif.json")]) == 1

    # Valid 3-page PDF truncated to 33% (no %%EOF, broken xref)
    full_pdf = tmp_path / "full.pdf"
    writer = PdfWriter()
    for _ in range(3):
        p = writer.add_blank_page(width=200, height=200)
        add_vector_rect_overlay(writer, p, 10, 10, 180, 180, fill_rgb=(0.9, 0.9, 0.9))
    with full_pdf.open("wb") as fh:
        writer.write(fh)
    raw = full_pdf.read_bytes()
    trunc = tmp_path / "trunc.pdf"
    trunc.write_bytes(raw[: len(raw) // 3])
    with pytest.raises(ValueError):
        list(iter_pdf_pages(trunc))
    assert solve.main([str(trunc), str(tmp_path / "trunc.json")]) == 1

    # Single transparent RGBA PNG embedded with /SMask in PDF must flatten to white, not black
    alpha_pdf = tmp_path / "alpha_native.pdf"
    rgba = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
    aw = PdfWriter()
    add_rgb_image_page(aw, rgba, dpi=72.0, preserve_alpha=True)
    with alpha_pdf.open("wb") as fh:
        aw.write(fh)
    loaded = list(iter_pdf_pages(alpha_pdf))
    assert len(loaded) == 1 and loaded[0].source == "rendered"
    assert int(loaded[0].image.mean()) == 255


def test_normalize_unit_100rm_and_glued_summary_row():
    from smetchik.parsers import _is_summary_row
    assert normalize_unit("100р.м") == "100п.м"
    assert normalize_unit("100p.m") == "100п.м"
    assert _is_summary_row("Втом числе запас 5%: 75 м") is True
    assert _is_summary_row("В том числе кабель") is True


def test_run_pipeline_independent_pages_isolates_carry_over(tmp_path: Path):
    """With independent_pages=True, page 1 incomplete row / header state does not bleed onto page 2."""
    from pypdf import PdfReader, PdfWriter
    from generate_synthetic_pdfs import generate_synthetic_project

    sample = tmp_path / "two_sheets.pdf"
    generate_synthetic_project(sample, noisy=False)
    src = PdfReader(str(sample))
    dup = tmp_path / "dup.pdf"
    dw = PdfWriter()
    dw.add_page(src.pages[0])
    dw.add_page(src.pages[0])
    with dup.open("wb") as fh:
        dw.write(fh)
    one_sheet = tmp_path / "one.pdf"
    ow = PdfWriter()
    ow.add_page(src.pages[0])
    with one_sheet.open("wb") as fh:
        ow.write(fh)

    single = run_pipeline(one_sheet, independent_pages=True)
    both = run_pipeline(dup, independent_pages=True)
    assert len(both["materials"]) == len(single["materials"]) * 2
    assert len(both["works"]) == len(single["works"]) * 2


def test_normalize_unit_greek_kappa_ynak_glued_qty_and_border_clean():
    from smetchik.parsers import _clean_text, expand_dual_values

    assert normalize_unit("κM") == "км"
    assert expand_dual_values("κM/δyxm", "2,4/2") == [("км", 2.4), ("бухта", 2)]
    assert normalize_unit("ynak.") == "упак"
    assert normalize_unit("м.пог. 25**") == "м.п"
    # Negative safety checks: compound/exponent units must stay intact
    assert normalize_unit("м 2") == "м2"
    assert normalize_unit("100 п.м") == "100п.м"
    assert _clean_text("| Шина медная 30х4 мм") == "Шина медная 30х4 мм"
    assert _clean_text("] Комплект крепежа") == "Комплект крепежа"
    assert _clean_text("[ГОСТ] Кабель") == "[ГОСТ] Кабель"

    # Round 2 NEW-01: OCR lookalikes inside spaced digit checks
    assert parse_qty("64 l2") is None
    assert parse_qty("64 O8") is None
    assert parse_qty("32 I2") is None
    assert parse_qty("1 25O") == 1250

    # Round 2 NEW-04: valid unit prefix followed by glued qty without corrupting exponents
    assert normalize_unit("м2 25") == "м2"
    assert normalize_unit("шт 5") == "шт"
    assert normalize_unit("м 22") == "м2"
    assert normalize_unit("ГОСТ 3282") == "гост3282"

    # Round 2 #42 row 1.1: unit + qty + mass merged with '|' inside qty cell
    roles = {"pos": 0, "name": 1, "mark": 2, "unit": 4, "qty": 5}
    pipe_rows = [
        ParsedRow([_cell("1.1"), _cell("Автоматический выключатель 3Р 100А"), _cell("ВА47-100"), _cell(""), _cell("-"), _cell("шm | 4| 0,6|")]),
    ]
    mats, _ = parse_materials_table(pipe_rows, page_num=1, col_roles=roles, header_rows=0)
    assert len(mats) == 1
    assert mats[0]["pos"] == "1.1" and mats[0]["unit"] == "шт" and mats[0]["qty"] == 4


def test_pdf_loader_uint16_png_validate_trunc_and_debug_manifest_on_error(tmp_path: Path, monkeypatch):
    """16-bit image decodes as uint8, validate_pdf_file rejects truncated PDF, .smetchik_debug writes on abort."""
    import sys
    import numpy as np
    from PIL import Image
    from pypdf import PdfWriter
    import pytest
    import smetchik.pipeline as pl
    from smetchik.pdf_loader import iter_pdf_pages, validate_pdf_file

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from pdf_build import add_rgb_image_page

    # 1. 16-bit grayscale image embedded natively in PDF
    arr16 = np.full((80, 120), 65535, dtype=np.uint16)
    pdf16 = tmp_path / "u16.pdf"
    w16 = PdfWriter()
    add_rgb_image_page(w16, Image.fromarray(arr16), dpi=72.0)
    with pdf16.open("wb") as fh:
        w16.write(fh)
    loaded = list(iter_pdf_pages(pdf16))
    assert len(loaded) == 1 and loaded[0].image.dtype == np.uint8 and int(loaded[0].image.mean()) == 255

    # 2. Truncated PDF rejected by shared validate_pdf_file
    raw = pdf16.read_bytes()
    trunc = tmp_path / "trunc.pdf"
    trunc.write_bytes(raw[: len(raw) // 3])
    with pytest.raises(ValueError):
        validate_pdf_file(trunc)

    # 3. Debug manifest .smetchik_debug written in finally even when pipeline aborts mid-run
    dbg = tmp_path / "dbg_abort"
    dbg.mkdir()
    orig_write = pl._record_debug_text if hasattr(pl, "_record_debug_text") else None
    assert orig_write is None

    from generate_synthetic_pdfs import generate_synthetic_project

    sample = tmp_path / "sample.pdf"
    generate_synthetic_project(sample, noisy=False)
    calls = {"n": 0}
    real_prep = pl.preprocess_page

    def _boom_on_page3(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 3:
            raise RuntimeError("simulated abort")
        return real_prep(*args, **kwargs)

    monkeypatch.setattr(pl, "preprocess_page", _boom_on_page3)
    with pytest.raises(RuntimeError, match="simulated abort"):
        pl.run_pipeline(sample, debug_dir=dbg)
    assert (dbg / ".smetchik_debug").is_file()


def test_v110_allcaps_unnumbered_works_valid_unit_and_doc_ori_fallback(tmp_path: Path):
    import sys
    import cv2
    import numpy as np
    from smetchik.ocr_engine import LocalOCREngine
    from smetchik.preprocess import detect_orientation
    import solve

    # 1. Unnumbered ALL-CAPS material WITH mark + valid unit/qty -> kept
    #    Section heading with prefix '2. ' or without mark -> skipped
    m_roles = {"pos": 0, "name": 1, "mark": 2, "unit": 5, "qty": 6}
    m_rows = [
        ParsedRow([_cell(""), _cell("КАБЕЛЬ СИЛОВОЙ ВВГНГ-LS"), _cell("ВВГнг"), _cell(""), _cell(""), _cell("м"), _cell("100")]),
        ParsedRow([_cell(""), _cell("2. ТРУБЫ И ИЗДЕЛИЯ"), _cell(""), _cell(""), _cell(""), _cell("м"), _cell("50")]),
        ParsedRow([_cell(""), _cell("ОБЩАЯ ЧАСТЬ"), _cell(""), _cell(""), _cell(""), _cell("м"), _cell("50")]),
    ]
    mats, _ = parse_materials_table(m_rows, page_num=1, col_roles=m_roles, header_rows=0)
    assert len(mats) == 1 and mats[0]["name"] == "КАБЕЛЬ СИЛОВОЙ ВВГНГ-LS" and mats[0]["qty"] == 100

    # 2. parse_works_table rejects garbage unit via is_valid_unit
    w_roles = {"num": 0, "name": 1, "unit": 2, "qty": 3}
    w_rows = [
        ParsedRow([_cell("1"), _cell("Монтаж опоры"), _cell("абракадабра"), _cell("5")]),
        ParsedRow([_cell("2"), _cell("Прокладка кабеля"), _cell("км"), _cell("1,2")]),
    ]
    wrks, *_ = parse_works_table(w_rows, page_num=1, col_roles=w_roles, header_rows=0)
    assert len(wrks) == 1 and wrks[0]["unit"] == "км" and wrks[0]["qty"] == 1.2

    # 3. detect_orientation uses fast doc_ori_predict when conf >= 0.70 and falls back otherwise
    dummy = np.full((120, 120, 3), 255, dtype=np.uint8)
    called = {"det": 0}

    def _det(_img):
        called["det"] += 1
        return []

    assert detect_orientation(dummy, _det, lambda _c: ("", 0.0), doc_ori_predict=lambda _i: (270, 0.95)) == 270
    assert called["det"] == 0
    assert detect_orientation(dummy, _det, lambda _c: ("", 0.0), doc_ori_predict=lambda _i: (90, 0.40)) == 0
    assert called["det"] == 1

    # 4. PP-LCNet_x1_0_doc_ori classifies 0/90/180/270 rotations accurately
    ori_model = Path("models") / "PP-LCNet_x1_0_doc_ori.onnx"
    if ori_model.is_file():
        eng = LocalOCREngine(num_threads=1)
        from generate_synthetic_pdfs import generate_synthetic_project
        from smetchik.pdf_loader import load_pdf_pages

        demo = tmp_path / "ori_demo.pdf"
        generate_synthetic_project(demo, noisy=False)
        p2 = load_pdf_pages(demo)[1].image
        for cw in (0, 90, 180, 270):
            if cw == 0:
                rot_img = p2
            elif cw == 90:
                rot_img = cv2.rotate(p2, cv2.ROTATE_90_CLOCKWISE)
            elif cw == 180:
                rot_img = cv2.rotate(p2, cv2.ROTATE_180)
            else:
                rot_img = cv2.rotate(p2, cv2.ROTATE_90_COUNTERCLOCKWISE)
            pred = eng.classify_page_orientation(rot_img)
            assert pred is not None
            fix_cw, prob = pred
            assert fix_cw == (360 - cw) % 360 and prob >= 0.70

    # 5. OpenVINO backend without optional package fails loudly with exit code 1
    if "openvino" not in sys.modules:
        try:
            import openvino  # noqa: F401
            has_ov = True
        except ImportError:
            has_ov = False
        if not has_ov:
            blank = tmp_path / "blank_ov.pdf"
            from generate_synthetic_pdfs import generate_blank_pdf
            generate_blank_pdf(blank)
            assert solve.main([str(blank), str(tmp_path / "ov.json"), "--backend", "openvino"]) == 1

    # 6. Zero pymupdf imports anywhere in smetchik/
    for py_f in Path("smetchik").glob("*.py"):
        txt = py_f.read_text(encoding="utf-8")
        assert "import pymupdf" not in txt and "import fitz" not in txt
