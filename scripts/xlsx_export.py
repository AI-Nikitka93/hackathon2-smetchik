"""Pure-stdlib native OpenXML (.xlsx) and UTF-8 BOM CSV exporter for Smetchik Studio.

Zero third-party dependencies (uses only zipfile, io, re, csv, datetime, xml.sax.saxutils).
"""
from __future__ import annotations

import csv
import io
import math
import re
import zipfile
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape

_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_FORMULA_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _strip_xml_illegal(value: str) -> str:
    return _XML_ILLEGAL_RE.sub("", value)


def _safe_text(value: Any) -> str:
    if value is None:
        return ""
    s = _strip_xml_illegal(str(value))
    stripped = s.lstrip(" \t\r\n")
    if (s and s[0] in _FORMULA_INJECTION_PREFIXES) or (stripped and stripped[0] in _FORMULA_INJECTION_PREFIXES):
        return "'" + s
    return s


def _safe_num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    s = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not s:
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _col_letter(idx_1based: int) -> str:
    letters = []
    n = idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def _cell_str(ref: str, text: Any, style: int = 0) -> str:
    val = escape(_safe_text(text))
    s_attr = f' s="{style}"' if style else ""
    return f'<c r="{ref}" t="inlineStr"{s_attr}><is><t xml:space="preserve">{val}</t></is></c>'


def _cell_num(ref: str, num: int | float | None, style: int = 0) -> str:
    s_attr = f' s="{style}"' if style else ""
    if num is None or isinstance(num, bool) or not math.isfinite(float(num)):
        return f'<c r="{ref}"{s_attr}/>'
    if isinstance(num, int) or (abs(float(num) - round(float(num))) < 1e-9 and style != 2):
        txt = str(int(round(float(num))))
    else:
        txt = f"{float(num):.6f}".rstrip("0").rstrip(".")
    return f'<c r="{ref}"{s_attr}><v>{txt}</v></c>'


def _cell_formula(
    ref: str,
    formula: str,
    style: int = 0,
    cached_value: int | float | None = None,
) -> str:
    s_attr = f' s="{style}"' if style else ""
    if cached_value is not None and not isinstance(cached_value, bool) and math.isfinite(float(cached_value)):
        v = float(cached_value)
        if abs(v - round(v)) < 1e-9 and style not in (2, 4):
            txt = str(int(round(v)))
        else:
            txt = f"{v:.6f}".rstrip("0").rstrip(".") or "0"
        return f'<c r="{ref}"{s_attr}><f>{escape(formula)}</f><v>{txt}</v></c>'
    return f'<c r="{ref}"{s_attr}><f>{escape(formula)}</f></c>'


MAX_EXPORT_ROWS = 50_000


def validate_export_payload(payload: Any) -> dict[str, Any]:
    """Strictly validate JSON payload structure and row limits for /api/export/*."""
    if not isinstance(payload, dict):
        raise ValueError("Export payload must be a JSON object")
    for key in ("materials", "works", "audit_log"):
        val = payload.get(key)
        if val is not None:
            if not isinstance(val, list):
                raise ValueError(f"Field '{key}' must be a list")
            if any(not isinstance(item, dict) for item in val):
                raise ValueError(f"All items in '{key}' must be objects")
    n_mat = len(payload.get("materials") or [])
    n_wrk = len(payload.get("works") or [])
    n_aud = len(payload.get("audit_log") or [])
    if n_mat + n_wrk + n_aud > MAX_EXPORT_ROWS:
        raise ValueError(f"Export exceeds {MAX_EXPORT_ROWS} total row limit ({n_mat + n_wrk + n_aud})")
    if payload.get("summary") is not None and not isinstance(payload.get("summary"), dict):
        raise ValueError("Field 'summary' must be an object")
    return payload


def _sheet_xml(
    rows_xml: list[str],
    col_widths: list[float],
    autofilter_ref: str | None = None,
    freeze_top: bool = True,
) -> bytes:
    cols_part = "".join(
        f'<col min="{i}" max="{i}" width="{w:.1f}" customWidth="1"/>'
        for i, w in enumerate(col_widths, 1)
    )
    views_part = (
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        "</sheetView></sheetViews>"
        if freeze_top
        else '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'
    )
    af_part = f'<autoFilter ref="{autofilter_ref}"/>' if autofilter_ref else ""
    body = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{views_part}"
        f"<cols>{cols_part}</cols>"
        f"<sheetData>{''.join(rows_xml)}</sheetData>"
        f"{af_part}"
        '<pageSetup orientation="landscape" paperSize="9" fitToWidth="1" fitToHeight="0"/>'
        "</worksheet>"
    )
    return body.encode("utf-8")


def _styles_xml() -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="2">'
        '<numFmt numFmtId="164" formatCode="#,##0.00"/>'
        '<numFmt numFmtId="165" formatCode="0.###"/>'
        "</numFmts>"
        '<fonts count="3">'
        '<font><sz val="10"/><name val="Segoe UI"/><color rgb="FF192029"/></font>'
        '<font><b/><sz val="10"/><name val="Segoe UI"/><color rgb="FF192029"/></font>'
        '<font><b/><sz val="11"/><name val="Segoe UI"/><color rgb="FF115A8C"/></font>'
        "</fonts>"
        '<fills count="4">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE2F0FA"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFECEFF3"/></patternFill></fill>'
        "</fills>"
        '<borders count="3">'
        "<border><left/><right/><top/><bottom/><diagonal/></border>"
        '<border><left style="thin"><color rgb="FFCFD6DF"/></left>'
        '<right style="thin"><color rgb="FFCFD6DF"/></right>'
        '<top style="thin"><color rgb="FFCFD6DF"/></top>'
        '<bottom style="thin"><color rgb="FFCFD6DF"/></bottom><diagonal/></border>'
        '<border><left/><right/><top style="medium"><color rgb="FF495566"/></top>'
        '<bottom style="thin"><color rgb="FF495566"/></bottom><diagonal/></border>'
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="7">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" horizontal="center" wrapText="1"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="1" applyNumberFormat="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" horizontal="right"/></xf>'
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="1" applyNumberFormat="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" horizontal="right"/></xf>'
        '<xf numFmtId="164" fontId="1" fillId="3" borderId="2" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" horizontal="right"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="3" borderId="2" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" applyFont="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        "</cellXfs>"
        "</styleSheet>"
    ).encode("utf-8")


def _norm_agg_text(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip()).lower().replace("ё", "е")


def _norm_agg_unit(val: Any) -> str:
    return _norm_agg_text(val).replace("²", "2").replace("³", "3").rstrip(".")


def _aggregate_materials(materials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row_idx, row in enumerate(materials, 2):
        name = re.sub(r"\s+", " ", str(row.get("name", "")).strip())
        mark = re.sub(r"\s+", " ", str(row.get("mark", "")).strip())
        unit = re.sub(r"\s+", " ", str(row.get("unit", "")).strip()).rstrip(".")
        qty = _safe_num(row.get("qty")) or 0.0
        price = _safe_num(row.get("price"))
        key = (_norm_agg_text(name), _norm_agg_text(mark), _norm_agg_unit(unit))
        if key not in groups:
            groups[key] = {
                "name": name,
                "mark": mark,
                "unit": unit,
                "qty": 0.0,
                "pages": set(),
                "price_weighted": 0.0,
                "price_qty": 0.0,
                "has_unpriced": False,
                "s2_rows": [],
                "count": 0,
            }
        g = groups[key]
        g["qty"] += qty
        g["count"] += 1
        g["s2_rows"].append(row_idx)
        if row.get("page") is not None:
            g["pages"].add(row.get("page"))
        if price is not None:
            g["price_weighted"] += price * qty
            g["price_qty"] += qty
        else:
            g["has_unpriced"] = True

    out: list[dict[str, Any]] = []
    for g in groups.values():
        has_priced = g["price_qty"] > 0
        is_partial = has_priced and g["has_unpriced"]
        avg_price = (g["price_weighted"] / g["price_qty"]) if has_priced else None
        out.append(
            {
                "name": g["name"],
                "mark": g["mark"],
                "unit": g["unit"],
                "qty": round(g["qty"], 6),
                "price": None if is_partial else (round(avg_price, 2) if avg_price is not None else None),
                "priced_sum": round(g["price_weighted"], 2) if has_priced else 0.0,
                "is_partial": is_partial,
                "s2_rows": list(g["s2_rows"]),
                "pages": ", ".join(
                    str(p)
                    for p in sorted(
                        g["pages"],
                        key=lambda p: (
                            (0, int(p), "")
                            if (isinstance(p, int) and not isinstance(p, bool))
                            or (isinstance(p, str) and p.isascii() and p.isdigit())
                            else (1, 0, str(p))
                        ),
                    )
                ),
                "count": g["count"],
            }
        )
    return out


def _status_label(row: dict[str, Any]) -> str:
    st = str(row.get("status", "auto")).lower()
    if st in ("verified", "проверено"):
        return "Проверено"
    if st in ("flagged", "спорно"):
        return "Спорно"
    return "Авто"


def _edit_flag(row: dict[str, Any]) -> str:
    return "Изм." if row.get("edited") else ""


def _make_row(row_idx: int, cells: list[str], height: float | None = None) -> str:
    ht = f' ht="{height:.1f}" customHeight="1"' if height else ""
    return f'<row r="{row_idx}"{ht}>{"".join(cells)}</row>'


def _compact_sum_formula(sheet_name: str, col: str, rows: list[int], max_len: int = 7500) -> str | None:
    """Build a compact live Excel SUM formula over possibly non-contiguous row indices."""
    uniq = sorted(set(int(r) for r in rows if int(r) >= 1))
    if not uniq:
        return None
    ranges: list[str] = []
    start = end = uniq[0]
    for r in uniq[1:]:
        if r == end + 1:
            end = r
        else:
            ranges.append(f"'{sheet_name}'!{col}{start}:{col}{end}" if end > start else f"'{sheet_name}'!{col}{start}")
            start = end = r
    ranges.append(f"'{sheet_name}'!{col}{start}:{col}{end}" if end > start else f"'{sheet_name}'!{col}{start}")
    formula = f"SUM({','.join(ranges)})"
    return formula if len(formula) <= max_len else None


def build_xlsx_bytes(payload: dict[str, Any]) -> bytes:
    """Build a native 4-sheet .xlsx workbook with live Excel formulas and cached <v> values."""
    payload = validate_export_payload(payload)
    doc_name = str(payload.get("doc_name") or "document.pdf")
    currency = str(payload.get("currency") or "BYN").upper()
    if currency not in ("BYN", "RUB", "USD", "EUR"):
        currency = "BYN"
    materials = list(payload.get("materials") or [])
    works = list(payload.get("works") or [])
    summary = payload.get("summary") or {}
    audit_log = list(payload.get("audit_log") or [])
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Sheet 1: Сводная_СО (procurement aggregation)
    agg = _aggregate_materials(materials)
    s1_headers = [
        "№",
        "Наименование",
        "Марка / ГОСТ",
        "Ед.",
        "Кол-во (итого)",
        f"Цена ({currency})",
        f"Сумма ({currency})",
        "Листы",
        "Строк",
    ]
    s1_rows = [_make_row(1, [_cell_str(f"{_col_letter(i)}1", h, 1) for i, h in enumerate(s1_headers, 1)], 28)]
    s1_total_val = 0.0
    for idx, item in enumerate(agg, 1):
        r = idx + 1
        if item.get("is_partial"):
            row_sum = float(item.get("priced_sum") or 0.0)
            s2_refs = item.get("s2_rows") or []
            if 1 <= len(s2_refs) <= 40:
                sum_formula = "+".join(f"'СО_по_листам'!H{sr}" for sr in s2_refs)
                g_cell = _cell_formula(f"G{r}", sum_formula, 2, cached_value=round(row_sum, 2))
            else:
                compact_f = _compact_sum_formula("СО_по_листам", "H", s2_refs)
                if compact_f is not None:
                    g_cell = _cell_formula(f"G{r}", compact_f, 2, cached_value=round(row_sum, 2))
                else:
                    g_cell = _cell_num(f"G{r}", round(row_sum, 2), 2)
        else:
            row_sum = (float(item["qty"]) * float(item["price"])) if item["price"] is not None else 0.0
            g_cell = _cell_formula(f"G{r}", f"IF(ISNUMBER(F{r}),E{r}*F{r},0)", 2, cached_value=round(row_sum, 2))
        s1_total_val += row_sum
        s1_rows.append(
            _make_row(
                r,
                [
                    _cell_num(f"A{r}", idx, 3),
                    _cell_str(f"B{r}", item["name"], 0),
                    _cell_str(f"C{r}", item["mark"], 0),
                    _cell_str(f"D{r}", item["unit"], 0),
                    _cell_num(f"E{r}", item["qty"], 3),
                    _cell_num(f"F{r}", item["price"], 2),
                    g_cell,
                    _cell_str(f"H{r}", item["pages"], 0),
                    _cell_num(f"I{r}", item["count"], 3),
                ],
            )
        )
    s1_last = len(agg) + 1
    s1_total_r = s1_last + 1
    s1_sum_formula = f"SUM(G2:G{s1_last})" if agg else "0"
    s1_rows.append(
        _make_row(
            s1_total_r,
            [
                _cell_str(f"A{s1_total_r}", "", 5),
                _cell_str(f"B{s1_total_r}", f"Итого материалов (сводная, {currency})", 5),
                _cell_str(f"C{s1_total_r}", "", 5),
                _cell_str(f"D{s1_total_r}", "", 5),
                _cell_str(f"E{s1_total_r}", "", 5),
                _cell_str(f"F{s1_total_r}", "", 5),
                _cell_formula(f"G{s1_total_r}", s1_sum_formula, 4, cached_value=round(s1_total_val, 2)),
                _cell_str(f"H{s1_total_r}", "", 5),
                _cell_str(f"I{s1_total_r}", "", 5),
            ],
            22,
        )
    )
    sheet1_bytes = _sheet_xml(
        s1_rows,
        [6, 46, 24, 10, 14, 14, 16, 12, 8],
        autofilter_ref=f"A1:I{max(1, s1_last)}",
    )

    # Sheet 2: СО_по_листам
    s2_headers = [
        "Лист",
        "Поз.",
        "Наименование",
        "Марка / ГОСТ",
        "Ед.",
        "Кол-во",
        f"Цена ({currency})",
        f"Сумма ({currency})",
        "Статус",
        "Правка",
    ]
    s2_rows = [_make_row(1, [_cell_str(f"{_col_letter(i)}1", h, 1) for i, h in enumerate(s2_headers, 1)], 28)]
    s2_total_val = 0.0
    for idx, row in enumerate(materials, 1):
        r = idx + 1
        q_val = _safe_num(row.get("qty"))
        p_val = _safe_num(row.get("price"))
        row_sum = (q_val * p_val) if (q_val is not None and p_val is not None) else 0.0
        s2_total_val += row_sum
        s2_rows.append(
            _make_row(
                r,
                [
                    _cell_num(f"A{r}", _safe_num(row.get("page")), 3),
                    _cell_str(f"B{r}", row.get("pos", ""), 0),
                    _cell_str(f"C{r}", row.get("name", ""), 0),
                    _cell_str(f"D{r}", row.get("mark", ""), 0),
                    _cell_str(f"E{r}", row.get("unit", ""), 0),
                    _cell_num(f"F{r}", q_val, 3),
                    _cell_num(f"G{r}", p_val, 2),
                    _cell_formula(f"H{r}", f"IF(ISNUMBER(G{r}),F{r}*G{r},0)", 2, cached_value=round(row_sum, 2)),
                    _cell_str(f"I{r}", _status_label(row), 0),
                    _cell_str(f"J{r}", _edit_flag(row), 0),
                ],
            )
        )
    s2_last = len(materials) + 1
    s2_total_r = s2_last + 1
    s2_sum_formula = f"SUM(H2:H{s2_last})" if materials else "0"
    s2_rows.append(
        _make_row(
            s2_total_r,
            [
                _cell_str(f"A{s2_total_r}", "", 5),
                _cell_str(f"B{s2_total_r}", "", 5),
                _cell_str(f"C{s2_total_r}", f"Итого по спецификации ({currency})", 5),
                _cell_str(f"D{s2_total_r}", "", 5),
                _cell_str(f"E{s2_total_r}", "", 5),
                _cell_str(f"F{s2_total_r}", "", 5),
                _cell_str(f"G{s2_total_r}", "", 5),
                _cell_formula(f"H{s2_total_r}", s2_sum_formula, 4, cached_value=round(s2_total_val, 2)),
                _cell_str(f"I{s2_total_r}", "", 5),
                _cell_str(f"J{s2_total_r}", "", 5),
            ],
            22,
        )
    )
    sheet2_bytes = _sheet_xml(
        s2_rows,
        [7, 9, 46, 24, 10, 12, 14, 16, 13, 10],
        autofilter_ref=f"A1:J{max(1, s2_last)}",
    )

    # Sheet 3: ВОР
    s3_headers = [
        "Лист",
        "Наименование работ",
        "Ед.",
        "Кол-во",
        f"Цена ({currency})",
        f"Сумма ({currency})",
        "Статус",
        "Правка",
    ]
    s3_rows = [_make_row(1, [_cell_str(f"{_col_letter(i)}1", h, 1) for i, h in enumerate(s3_headers, 1)], 28)]
    s3_total_val = 0.0
    for idx, row in enumerate(works, 1):
        r = idx + 1
        q_val = _safe_num(row.get("qty"))
        p_val = _safe_num(row.get("price"))
        row_sum = (q_val * p_val) if (q_val is not None and p_val is not None) else 0.0
        s3_total_val += row_sum
        s3_rows.append(
            _make_row(
                r,
                [
                    _cell_num(f"A{r}", _safe_num(row.get("page")), 3),
                    _cell_str(f"B{r}", row.get("name", ""), 0),
                    _cell_str(f"C{r}", row.get("unit", ""), 0),
                    _cell_num(f"D{r}", q_val, 3),
                    _cell_num(f"E{r}", p_val, 2),
                    _cell_formula(f"F{r}", f"IF(ISNUMBER(E{r}),D{r}*E{r},0)", 2, cached_value=round(row_sum, 2)),
                    _cell_str(f"G{r}", _status_label(row), 0),
                    _cell_str(f"H{r}", _edit_flag(row), 0),
                ],
            )
        )
    s3_last = len(works) + 1
    s3_total_r = s3_last + 1
    s3_sum_formula = f"SUM(F2:F{s3_last})" if works else "0"
    s3_rows.append(
        _make_row(
            s3_total_r,
            [
                _cell_str(f"A{s3_total_r}", "", 5),
                _cell_str(f"B{s3_total_r}", f"Итого по ведомости объёмов работ ({currency})", 5),
                _cell_str(f"C{s3_total_r}", "", 5),
                _cell_str(f"D{s3_total_r}", "", 5),
                _cell_str(f"E{s3_total_r}", "", 5),
                _cell_formula(f"F{s3_total_r}", s3_sum_formula, 4, cached_value=round(s3_total_val, 2)),
                _cell_str(f"G{s3_total_r}", "", 5),
                _cell_str(f"H{s3_total_r}", "", 5),
            ],
            22,
        )
    )
    sheet3_bytes = _sheet_xml(
        s3_rows,
        [7, 56, 11, 12, 14, 16, 13, 10],
        autofilter_ref=f"A1:H{max(1, s3_last)}",
    )

    # Sheet 4: Аудит
    elapsed_val = summary.get("elapsed_s")
    s4_rows = [
        _make_row(1, [_cell_str("A1", "Сметчик Studio — Паспорт документа и журнал правок", 6)], 24),
        _make_row(2, [_cell_str("A2", "Параметр", 1), _cell_str("B2", "Значение", 1)], 22),
        _make_row(3, [_cell_str("A3", "Файл PDF", 0), _cell_str("B3", doc_name, 0)]),
        _make_row(4, [_cell_str("A4", "Дата выгрузки", 0), _cell_str("B4", now_str, 0)]),
        _make_row(5, [_cell_str("A5", "Время OCR (сек)", 0), _cell_num("B5", _safe_num(elapsed_val), 3)]),
        _make_row(6, [_cell_str("A6", "Позиций материалов", 0), _cell_num("B6", len(materials), 3)]),
        _make_row(7, [_cell_str("A7", "Позиций работ", 0), _cell_num("B7", len(works), 3)]),
        _make_row(8, [_cell_str("A8", f"Итого материалы ({currency})", 0), _cell_formula("B8", f"'СО_по_листам'!H{s2_total_r}", 2, cached_value=round(s2_total_val, 2))]),
        _make_row(9, [_cell_str("A9", f"Итого работы ({currency})", 0), _cell_formula("B9", f"'ВОР'!F{s3_total_r}", 2, cached_value=round(s3_total_val, 2))]),
        _make_row(10, [_cell_str("A10", f"ВСЕГО ПО ОБЪЕКТУ ({currency})", 5), _cell_formula("B10", "SUM(B8:B9)", 4, cached_value=round(s2_total_val + s3_total_val, 2))], 22),
        _make_row(12, [_cell_str("A12", "Журнал ручных правок (было → стало)", 6)], 22),
        _make_row(
            13,
            [
                _cell_str("A13", "Раздел", 1),
                _cell_str("B13", "Позиция", 1),
                _cell_str("C13", "Поле", 1),
                _cell_str("D13", "Было (OCR)", 1),
                _cell_str("E13", "Стало (Правка)", 1),
                _cell_str("F13", "Время", 1),
            ],
            22,
        ),
    ]
    for idx, entry in enumerate(audit_log, 1):
        r = 13 + idx
        s4_rows.append(
            _make_row(
                r,
                [
                    _cell_str(f"A{r}", entry.get("section", ""), 0),
                    _cell_str(f"B{r}", entry.get("row_label", ""), 0),
                    _cell_str(f"C{r}", entry.get("field", ""), 0),
                    _cell_str(f"D{r}", entry.get("before", ""), 0),
                    _cell_str(f"E{r}", entry.get("after", ""), 0),
                    _cell_str(f"F{r}", entry.get("ts", ""), 0),
                ],
            )
        )
    sheet4_bytes = _sheet_xml(s4_rows, [28, 36, 16, 26, 26, 20], autofilter_ref=None, freeze_top=False)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet3.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet4.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    ).encode("utf-8")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        '<sheet name="Сводная_СО" sheetId="1" r:id="rId1"/>'
        '<sheet name="СО_по_листам" sheetId="2" r:id="rId2"/>'
        '<sheet name="ВОР" sheetId="3" r:id="rId3"/>'
        '<sheet name="Аудит" sheetId="4" r:id="rId4"/>'
        "</sheets>"
        '<calcPr calcMode="auto" fullCalcOnLoad="1"/>'
        "</workbook>"
    ).encode("utf-8")

    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet3.xml"/>'
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet4.xml"/>'
        '<Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/styles.xml", _styles_xml())
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_bytes)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2_bytes)
        zf.writestr("xl/worksheets/sheet3.xml", sheet3_bytes)
        zf.writestr("xl/worksheets/sheet4.xml", sheet4_bytes)
    return buf.getvalue()


def _fmt_csv_num(value: Any, decimals: int = 3) -> str:
    v = _safe_num(value)
    if v is None:
        return ""
    if decimals == 2:
        return f"{v:.2f}".replace(".", ",")
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.{decimals}f}".rstrip("0").rstrip(".").replace(".", ",")


def build_csv_bytes(payload: dict[str, Any], preset: str = "1c_materials") -> bytes:
    """Build UTF-8 BOM semicolon-delimited CSV for 1C / Grand-Smeta / Russian Excel."""
    payload = validate_export_payload(payload)
    currency = str(payload.get("currency") or "BYN").upper()
    if currency not in ("BYN", "RUB", "USD", "EUR"):
        currency = "BYN"
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)

    if preset == "grand_works":
        writer.writerow(["Лист", "Наименование работ", "Ед. изм.", "Кол-во", f"Цена ({currency})", f"Сумма ({currency})", "Статус"])
        for row in payload.get("works") or []:
            qty = _safe_num(row.get("qty")) or 0.0
            price = _safe_num(row.get("price"))
            total = (qty * price) if price is not None else None
            writer.writerow(
                [
                    _safe_text(row.get("page", "")),
                    _safe_text(row.get("name", "")),
                    _safe_text(row.get("unit", "")),
                    _fmt_csv_num(qty, 3),
                    _fmt_csv_num(price, 2),
                    _fmt_csv_num(total, 2),
                    _safe_text(_status_label(row)),
                ]
            )
    else:
        writer.writerow(["Наименование", "Марка / ГОСТ", "Ед. изм.", "Кол-во", f"Цена ({currency})", f"Сумма ({currency})", "Листы", "Строк"])
        for item in _aggregate_materials(list(payload.get("materials") or [])):
            qty = item["qty"]
            price = item["price"]
            if item.get("is_partial"):
                total: float | None = float(item.get("priced_sum") or 0.0)
            else:
                total = (qty * price) if price is not None else None
            writer.writerow(
                [
                    _safe_text(item["name"]),
                    _safe_text(item["mark"]),
                    _safe_text(item["unit"]),
                    _fmt_csv_num(qty, 3),
                    _fmt_csv_num(price, 2),
                    _fmt_csv_num(total, 2),
                    _safe_text(item["pages"]),
                    str(item["count"]),
                ]
            )
    return ("\ufeff" + out.getvalue()).encode("utf-8")
