"""End-to-end deterministic offline PDF -> answer.json pipeline (fast full-table OCR)."""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .classifier import classify_table, is_title_block_row
from .ocr_engine import DEFAULT_MODELS_DIR, LocalOCREngine, OCRBox, _pad_white, _trim_cell_borders, ink_alignment
from .parsers import (
    ParsedRow,
    TableCell,
    map_materials_columns,
    map_works_columns,
    parse_materials_table,
    parse_works_table,
    resolve_document_mark_consensus,
)
from .pdf_loader import load_pdf_pages
from .preprocess import preprocess_page
from .table_detector import TableRegion, detect_tables, extract_table_caption_text, extract_title_block_text


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.replace("\r\n", "\n").encode("utf-8"))


def _draw_debug_overlay(img: np.ndarray, table: TableRegion, kind: str, page_num: int) -> np.ndarray:
    vis = img.copy()
    x1, y1, x2, y2 = table.bbox
    color = (0, 160, 0) if kind == "materials" else (200, 90, 0) if kind == "works" else (0, 0, 200)
    cv2.rectangle(vis, (x1, y1), (x2, y2), color, 4)
    for cx in table.col_cuts:
        cv2.line(vis, (cx, y1), (cx, y2), (255, 0, 255), 2)
    for ry in table.row_cuts:
        cv2.line(vis, (x1, ry), (x2, ry), (0, 140, 255), 2)
    cv2.putText(vis, f"P{page_num} {kind} ({table.n_rows}x{table.n_cols})", (x1, max(35, y1 - 15)),
                cv2.FONT_HERSHEY_SIMPLEX, 1.1, color, 3)
    return vis


def _assign_boxes_to_grid(
    boxes: list[OCRBox],
    table: TableRegion,
    offset_x: int,
    offset_y: int,
) -> list[list[list[OCRBox]]]:
    """Map OCR boxes from full-table pass into [row][col] buckets by box center."""
    grid: list[list[list[OCRBox]]] = [
        [[] for _ in range(table.n_cols)] for _ in range(table.n_rows)
    ]
    col_cuts = table.col_cuts
    row_cuts = table.row_cuts

    for b in boxes:
        bx1, by1, bx2, by2 = b.xyxy
        cx = offset_x + 0.5 * (bx1 + bx2)
        cy = offset_y + 0.5 * (by1 + by2)
        # Find row
        r_idx = -1
        for r in range(table.n_rows):
            if row_cuts[r] <= cy <= row_cuts[r + 1]:
                r_idx = r
                break
        if r_idx < 0:
            continue
        # Find col
        c_idx = -1
        for c in range(table.n_cols):
            if col_cuts[c] <= cx <= col_cuts[c + 1]:
                c_idx = c
                break
        if c_idx < 0:
            continue
        grid[r_idx][c_idx].append(b)
    return grid


def _bucket_to_text_score(bucket: list[OCRBox]) -> tuple[str, float]:
    if not bucket:
        return ("", 0.0)
    # Sort top-to-bottom, then left-to-right within each line
    heights = [max(1, b.xyxy[3] - b.xyxy[1]) for b in bucket]
    med_h = float(np.median(heights))
    items = [(0.5 * (b.xyxy[1] + b.xyxy[3]), b.xyxy[0], b) for b in bucket]
    items.sort(key=lambda t: (t[0], t[1]))
    lines: list[list[tuple[float, int, OCRBox]]] = []
    for it in items:
        if not lines or abs(it[0] - lines[-1][0][0]) > med_h * 0.55:
            lines.append([it])
        else:
            lines[-1].append(it)
    ordered: list[OCRBox] = []
    for line in lines:
        line.sort(key=lambda t: (t[1], t[0]))
        ordered.extend(t[2] for t in line)
    txt = " ".join(b.text for b in ordered).strip()
    score = float(np.mean([b.score for b in ordered]))
    return (txt, score)


def _extract_table_rows_fast(
    page_img: np.ndarray,
    table: TableRegion,
    ocr: LocalOCREngine,
    mode_by_col: dict[int, str] | None = None,
) -> list[ParsedRow]:
    """Run ONE fast full-table OCR pass (with grid lines erased), then refine suspect cells."""
    x1, y1, x2, y2 = table.bbox
    table_crop = page_img[y1:y2, x1:x2]
    boxes = ocr.detect_and_recognize(table_crop, pad=16, erase_lines=True)
    grid = _assign_boxes_to_grid(boxes, table, offset_x=x1, offset_y=y1)

    rows: list[ParsedRow] = []
    for r in range(table.n_rows):
        cells: list[TableCell] = []
        for c in range(table.n_cols):
            crop = table.cell_crop(page_img, r, c, inset=0)
            align = ink_alignment(crop)
            txt, score = _bucket_to_text_score(grid[r][c])
            mode = (mode_by_col or {}).get(c, "text")
            if align["has_ink"] >= 0.5 and mode_by_col is not None:
                # Only run targeted fallback for missed ink or ambiguous numeric/unit/mark cells
                if not txt or mode in ("numeric", "unit") or (mode == "mark" and score < 0.78):
                    txt, score = ocr.refine_cell(crop, txt, score, mode=mode)
            cells.append(TableCell(text=txt, score=score, alignment=align))
        rows.append(ParsedRow(cells=cells))
        if r >= 2 and is_title_block_row([c.text for c in cells]):
            break
    return rows


def _extract_header_texts(
    hdr_boxes: list[OCRBox],
    table: TableRegion,
    n_hdr_probe: int,
) -> list[list[str]]:
    """Bucket header-probe OCR boxes into [row][col] text lists for rows < n_hdr_probe."""
    hdr_table = TableRegion(
        bbox=(table.col_cuts[0], table.row_cuts[0], table.col_cuts[-1], table.row_cuts[n_hdr_probe]),
        col_cuts=table.col_cuts,
        row_cuts=table.row_cuts[: n_hdr_probe + 1],
        page_width=table.page_width,
        page_height=table.page_height,
    )
    grid = _assign_boxes_to_grid(hdr_boxes, hdr_table, offset_x=table.col_cuts[0], offset_y=table.row_cuts[0])
    return [[_bucket_to_text_score(cell_boxes)[0] for cell_boxes in row_cells] for row_cells in grid]


def run_pipeline(
    pdf_path: str | Path,
    models_dir: str | Path = DEFAULT_MODELS_DIR,
    debug_dir: str | Path | None = None,
    num_threads: int = 1,
    render_dpi: int = 250,
    verbose: bool = False,
    use_tesseract: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ocr = LocalOCREngine(models_dir=models_dir, num_threads=num_threads, use_tesseract=use_tesseract)
    pages = load_pdf_pages(pdf_path, render_dpi=render_dpi)

    dbg = Path(debug_dir) if debug_dir else None
    if dbg is not None:
        dbg.mkdir(parents=True, exist_ok=True)
        for pattern in ("page_*.png", "page_*_cells.json", "pipeline_summary.json"):
            for old_file in dbg.glob(pattern):
                if old_file.is_file():
                    old_file.unlink(missing_ok=True)

    all_materials: list[dict[str, Any]] = []
    all_works: list[dict[str, Any]] = []

    prev_kind: str | None = None
    prev_n_cols: int | None = None
    prev_widths_ratio: list[float] | None = None
    prev_col_roles: dict[int, int] | None = None

    active_work_parent: str | None = None
    in_required_materials = False
    carry_works_refs: list[dict[str, Any]] = []
    pending_parent_no_qty = False
    pending_dash_subitem: str | None = None

    carry_materials_group: list[dict[str, Any]] = []
    prev_carry_emitted_count = 0

    def _reset_state() -> None:
        nonlocal prev_kind, prev_n_cols, prev_widths_ratio, prev_col_roles
        nonlocal active_work_parent, in_required_materials, carry_works_refs
        nonlocal pending_parent_no_qty, pending_dash_subitem, carry_materials_group, prev_carry_emitted_count
        prev_kind = None
        prev_n_cols = None
        prev_widths_ratio = None
        prev_col_roles = None
        active_work_parent = None
        in_required_materials = False
        carry_works_refs = []
        pending_parent_no_qty = False
        pending_dash_subitem = None
        carry_materials_group = []
        prev_carry_emitted_count = 0

    def _is_emittable_material(item: dict[str, Any] | None) -> bool:
        return bool(
            item
            and item.get("name")
            and item.get("unit")
            and isinstance(item.get("qty"), (int, float))
            and item["qty"] > 0
        )

    debug_log: list[dict[str, Any]] = []

    for lp in pages:
        pt0 = time.perf_counter()
        prep = preprocess_page(
            lp.image,
            detect_boxes=ocr.detect_boxes,
            recognize_crop=ocr.recognize_line,
            cls_predict=ocr.classify_orientation,
        )
        img = prep.image
        tables = detect_tables(img)

        page_info: dict[str, Any] = {
            "page": lp.page_num,
            "source": lp.source,
            "rotation_cw": prep.rotation_cw,
            "skew_deg": round(prep.skew_deg, 3),
            "tables_found": len(tables),
        }

        if not tables:
            _reset_state()
            if verbose:
                print(f"[P{lp.page_num}] rot={prep.rotation_cw} skew={prep.skew_deg:.2f} no table ({time.perf_counter()-pt0:.2f}s)")
            debug_log.append(page_info)
            continue

        tb_text = extract_title_block_text(img, ocr.detect_and_recognize)
        has_tb_kind_hint = bool(re.search(r"специфик|ведомост", tb_text, re.IGNORECASE))
        page_extracted_total = 0

        for t_idx, table in enumerate(tables):
            suffix = f"_t{t_idx}" if len(tables) > 1 else ""
            total_w = float(max(1, table.col_cuts[-1] - table.col_cuts[0]))
            widths_ratio = [(b - a) / total_w for a, b in zip(table.col_cuts[:-1], table.col_cuts[1:])]

            # P1-C: probe only top rows before running full-table OCR
            n_hdr_probe = min(3, table.n_rows)
            hdr_crop = img[table.row_cuts[0]:table.row_cuts[n_hdr_probe], table.col_cuts[0]:table.col_cuts[-1]]
            hdr_boxes = ocr.detect_and_recognize(hdr_crop, pad=16, erase_lines=True)
            hdr_texts = _extract_header_texts(hdr_boxes, table, n_hdr_probe)
            caption_text = (
                ""
                if (has_tb_kind_hint and len(tables) == 1)
                else extract_table_caption_text(img, table, ocr.detect_and_recognize)
            )

            cls = classify_table(
                header_texts=hdr_texts,
                title_block_text=tb_text,
                n_cols=table.n_cols,
                col_widths_ratio=widths_ratio,
                prev_kind=prev_kind,
                prev_n_cols=prev_n_cols,
                prev_widths_ratio=prev_widths_ratio,
                caption_text=caption_text,
            )

            t_info: dict[str, Any] = {
                "class": cls.kind,
                "reason": cls.reason,
                "shape": [table.n_rows, table.n_cols],
                "header_rows": cls.header_rows,
                "title_block": tb_text[:200],
            }
            if t_idx == 0:
                page_info.update(t_info)
            if len(tables) > 1:
                page_info.setdefault("tables", []).append(t_info)

            if dbg is not None:
                vis = _draw_debug_overlay(img, table, cls.kind, lp.page_num)
                scale = min(1.0, 1800.0 / float(max(vis.shape[:2])))
                if scale < 1.0:
                    vis = cv2.resize(vis, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                ok, encoded = cv2.imencode(".png", vis)
                if not ok:
                    raise RuntimeError(f"Failed to encode debug PNG for page {lp.page_num}")
                _atomic_write_bytes(dbg / f"page_{lp.page_num}{suffix}_{cls.kind}.png", encoded.tobytes())

            if cls.kind not in ("materials", "works"):
                _reset_state()
                if verbose:
                    print(
                        f"[P{lp.page_num}{suffix}] rot={prep.rotation_cw} skew={prep.skew_deg:.2f} "
                        f"{table.n_rows}x{table.n_cols} -> IGNORE ({cls.reason}) ({time.perf_counter()-pt0:.2f}s)"
                    )
                continue

            # Accepted table: run full-table OCR pass once
            raw_rows = _extract_table_rows_fast(img, table, ocr, mode_by_col=None)

            # Map column roles dynamically (do not let data rows pollute headerless continuations)
            hdr_slice = hdr_texts[: cls.header_rows] if cls.header_rows > 0 else []
            if cls.kind == "materials":
                if cls.header_rows == 0 and prev_kind == "materials" and prev_col_roles:
                    col_roles = prev_col_roles
                else:
                    col_roles = map_materials_columns(hdr_slice, table.n_cols)
                mode_by_col = {
                    col_roles.get("pos", 0): "pos",
                    col_roles.get("name", 1): "text",
                    col_roles.get("mark", 2): "mark",
                    col_roles.get("unit", 5): "unit",
                    col_roles.get("qty", 6): "numeric",
                }
            else:
                if cls.header_rows == 0 and prev_kind == "works" and prev_col_roles:
                    col_roles = prev_col_roles
                else:
                    col_roles = map_works_columns(hdr_slice, table.n_cols)
                mode_by_col = {
                    col_roles.get("num", 0): "pos",
                    col_roles.get("name", 1): "text",
                    col_roles.get("unit", 2): "unit",
                    col_roles.get("qty", 3): "numeric",
                }

            # Refine only suspect/missing cells in place (no duplicate full-table OCR!)
            for r_idx, row in enumerate(raw_rows):
                if r_idx < cls.header_rows:
                    continue
                for c_idx, cell in enumerate(row.cells):
                    if c_idx not in mode_by_col:
                        continue
                    mode = mode_by_col[c_idx]
                    if cell.alignment["has_ink"] >= 0.5:
                        if not cell.text or mode in ("numeric", "unit") or (mode == "mark" and cell.score < 0.78):
                            crop = table.cell_crop(img, r_idx, c_idx, inset=0)
                            cell.text, cell.score = ocr.refine_cell(crop, cell.text, cell.score, mode=mode)
                        if mode == "mark" and cell.text:
                            crop = table.cell_crop(img, r_idx, c_idx, inset=0)
                            cell.text, cell.score = ocr.refine_mark_with_secondary(crop, cell.text, cell.score)
                        elif (
                            cls.kind == "works"
                            and mode == "text"
                            and cell.alignment.get("left_gap", 0.0) > 0.18
                            and not cell.text.lstrip().startswith(("-", "–", "—", "−"))
                        ):
                            # Recover faint leading dash on indented sub-items clipped by full-table DBNet
                            crop = table.cell_crop(img, r_idx, c_idx, inset=0)
                            inner = _pad_white(_trim_cell_borders(crop, margin=3), 6)
                            rt, rs = ocr.recognize_line(inner)
                            if rt and rs >= 0.60 and rt.lstrip().startswith(("-", "–", "—", "−")):
                                cell.text = "- " + cell.text.lstrip()

            if dbg is not None:
                raw_dump = [[c.text for c in r.cells] for r in raw_rows]
                _atomic_write_text(
                    dbg / f"page_{lp.page_num}{suffix}_{cls.kind}_cells.json",
                    json.dumps(
                        {
                            "page": lp.page_num,
                            "table_index": t_idx,
                            "kind": cls.kind,
                            "reason": cls.reason,
                            "header_rows": cls.header_rows,
                            "col_roles": col_roles,
                            "rows": raw_dump,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                )

            if cls.kind == "materials":
                had_carry = prev_kind == "materials" and bool(carry_materials_group)
                prev_emitted_before = prev_carry_emitted_count
                mats, carry_materials_group = parse_materials_table(
                    raw_rows,
                    lp.page_num,
                    col_roles,
                    cls.header_rows,
                    carry_over_items=carry_materials_group if had_carry else None,
                    return_group=True,
                )
                if had_carry and prev_emitted_before > 0 and len(all_materials) >= prev_emitted_before:
                    del all_materials[-prev_emitted_before:]
                all_materials.extend(mats)
                prev_carry_emitted_count = sum(1 for it in carry_materials_group if _is_emittable_material(it))
                extracted_count = len(mats) - (prev_emitted_before if had_carry else 0)
            else:
                carry_materials_group = []
                prev_carry_emitted_count = 0
                if prev_kind != "works":
                    active_work_parent = None
                    in_required_materials = False
                    carry_works_refs = []
                    pending_parent_no_qty = False
                    pending_dash_subitem = None
                (
                    wrks,
                    active_work_parent,
                    in_required_materials,
                    carry_works_refs,
                    pending_parent_no_qty,
                    pending_dash_subitem,
                ) = parse_works_table(
                    raw_rows,
                    lp.page_num,
                    col_roles,
                    cls.header_rows,
                    parent_work=active_work_parent,
                    in_required_materials=in_required_materials,
                    carry_over_works=carry_works_refs,
                    pending_parent_no_qty=pending_parent_no_qty,
                    pending_dash_subitem=pending_dash_subitem,
                    return_dash=True,
                )
                all_works.extend(wrks)
                extracted_count = len(wrks)

            t_info["extracted"] = extracted_count
            page_extracted_total += extracted_count
            page_info["extracted"] = page_extracted_total

            prev_kind = cls.kind
            prev_n_cols = table.n_cols
            prev_widths_ratio = widths_ratio
            prev_col_roles = col_roles

            if verbose:
                print(
                    f"[P{lp.page_num}{suffix}] rot={prep.rotation_cw} skew={prep.skew_deg:.2f} "
                    f"{table.n_rows}x{table.n_cols} -> {cls.kind.upper()} ({extracted_count} rows) "
                    f"({time.perf_counter()-pt0:.2f}s)"
                )

        debug_log.append(page_info)

    resolve_document_mark_consensus(all_materials, all_works)
    elapsed = time.perf_counter() - t0
    if dbg is not None:
        _atomic_write_text(
            dbg / "pipeline_summary.json",
            json.dumps({"elapsed_s": round(elapsed, 2), "pages": debug_log}, ensure_ascii=False, indent=2) + "\n",
        )
    if verbose:
        print(f"Done in {elapsed:.2f}s: {len(all_materials)} materials, {len(all_works)} works")

    return {"materials": all_materials, "works": all_works}
