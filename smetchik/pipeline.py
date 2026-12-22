"""End-to-end deterministic offline PDF -> answer.json pipeline (fast full-table OCR)."""
from __future__ import annotations

import gc
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .classifier import classify_table, is_title_block_row
from .memory import resolve_memory_profile
from .ocr_engine import DEFAULT_MODELS_DIR, LocalOCREngine, OCRBox, _pad_white, _trim_cell_borders, ink_alignment
from .parsers import (
    ParsedRow,
    TableCell,
    _pack_source_spans,
    expand_dual_values,
    is_valid_unit,
    map_materials_columns,
    map_works_columns,
    normalize_unit,
    parse_materials_table,
    parse_qty,
    parse_works_table,
    resolve_document_mark_consensus,
)
from .pdf_loader import iter_pdf_pages
from .preprocess import PreprocessResult, deskew_image, estimate_hough_skew_angle, preprocess_page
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
        for attempt in range(3):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05)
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


def _page_has_chroma(bgr: np.ndarray) -> bool:
    """Fast check whether a page has noticeable blue/red color ink (stamps or pen corrections)."""
    if bgr.ndim < 3 or bgr.shape[2] < 3:
        return False
    step = max(1, max(bgr.shape[:2]) // 1400)
    sub = bgr[::step, ::step, :3]
    diff = np.maximum(
        np.maximum(sub[:, :, 0], sub[:, :, 1]), sub[:, :, 2]
    ) - np.minimum(np.minimum(sub[:, :, 0], sub[:, :, 1]), sub[:, :, 2])
    return int(np.count_nonzero(diff >= 45)) >= 10


def _extract_table_rows_fast(
    page_img: np.ndarray,
    table: TableRegion,
    ocr: LocalOCREngine,
) -> list[ParsedRow]:
    """Run ONE fast full-table OCR pass (with grid lines erased); callers refine suspect cells."""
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


def _score_col_roles(raw_rows: list[ParsedRow], roles: dict[str, int]) -> tuple[int, int]:
    u_idx = roles.get("unit")
    q_idx = roles.get("qty")
    if u_idx is None or q_idx is None:
        return (0, 0)
    pair_hits = 0
    unit_hits = 0
    for row in raw_rows:
        if u_idx >= len(row.cells) or q_idx >= len(row.cells):
            continue
        ru = row.cells[u_idx].text
        rq = row.cells[q_idx].text
        nu = normalize_unit(ru)
        u_ok = is_valid_unit(nu)
        if u_ok:
            unit_hits += 1
        q_ok = parse_qty(rq) is not None or bool(expand_dual_values(ru, rq))
        if u_ok and q_ok:
            pair_hits += 1
    return (pair_hits, unit_hits)


def _choose_continuation_roles(
    raw_rows: list[ParsedRow],
    prev_col_roles: dict[str, int],
    fallback_roles: dict[str, int],
    prev_n_cols: int | None,
    n_cols: int,
) -> dict[str, int]:
    if not prev_col_roles or not all(0 <= idx < n_cols for idx in prev_col_roles.values()):
        return fallback_roles
    if prev_n_cols == n_cols:
        return prev_col_roles
    prev_score = _score_col_roles(raw_rows, prev_col_roles)
    fb_score = _score_col_roles(raw_rows, fallback_roles)
    if prev_score[0] > 0 and prev_score >= fb_score:
        return prev_col_roles
    return fallback_roles


def run_pipeline(
    pdf_path: str | Path,
    models_dir: str | Path = DEFAULT_MODELS_DIR,
    debug_dir: str | Path | None = None,
    num_threads: int = 1,
    render_dpi: int = 250,
    verbose: bool = False,
    use_tesseract: bool = False,
    independent_pages: bool = False,
    backend: str = "onnxruntime",
    low_mem: bool | str = "off",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    mem_profile = resolve_memory_profile(low_mem)
    ocr = LocalOCREngine(
        models_dir=models_dir,
        num_threads=num_threads,
        use_tesseract=use_tesseract,
        backend=backend,
        low_mem=mem_profile.low_mem,
    )

    dbg = Path(debug_dir) if debug_dir else None
    sentinel = (dbg / ".smetchik_debug") if dbg is not None else None
    debug_initialized = False
    debug_written: list[str] = []

    def _ensure_debug_ready() -> None:
        nonlocal debug_initialized
        if debug_initialized or dbg is None or sentinel is None:
            return
        dbg.mkdir(parents=True, exist_ok=True)
        # Clean stale artifacts ONLY if explicitly recorded by a prior smetchik run
        if sentinel.is_file():
            try:
                prev_files = json.loads(sentinel.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                prev_files = []
            if isinstance(prev_files, list):
                for fname in prev_files:
                    if isinstance(fname, str) and Path(fname).name == fname and fname not in (".", "..", sentinel.name):
                        old_file = dbg / fname
                        if old_file.is_file():
                            old_file.unlink(missing_ok=True)
        debug_initialized = True

    def _record_debug_bytes(name: str, data: bytes) -> None:
        if dbg is None:
            return
        _ensure_debug_ready()
        _atomic_write_bytes(dbg / name, data)
        if name not in debug_written:
            debug_written.append(name)

    def _record_debug_text(name: str, text: str) -> None:
        if dbg is None:
            return
        _ensure_debug_ready()
        _atomic_write_text(dbg / name, text)
        if name not in debug_written:
            debug_written.append(name)

    all_materials: list[dict[str, Any]] = []
    all_works: list[dict[str, Any]] = []
    all_materials_spans: list[dict[str, Any]] = []
    work_span_state: dict[str, Any] = {"by_id": {}, "parent": [], "dash": []}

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
        work_span_state["parent"] = []
        work_span_state["dash"] = []

    def _is_emittable_material(item: dict[str, Any] | None) -> bool:
        if not item or not item.get("name") or not item.get("unit"):
            return False
        qty = item.get("qty")
        return not isinstance(qty, bool) and isinstance(qty, (int, float)) and math.isfinite(qty) and qty > 0

    debug_log: list[dict[str, Any]] = []
    aborted = False

    try:
        for lp in iter_pdf_pages(pdf_path, render_dpi=render_dpi, max_page_pixels=mem_profile.max_page_pixels):
            if independent_pages:
                _reset_state()
            page_img = lp.image
            if mem_profile.low_mem and page_img is not None and page_img.size > 0:
                ph, pw = page_img.shape[:2]
                if ph * pw > mem_profile.max_page_pixels:
                    sc = math.sqrt(mem_profile.max_page_pixels / float(ph * pw))
                    page_img = cv2.resize(
                        page_img,
                        (max(1, int(round(pw * sc))), max(1, int(round(ph * sc)))),
                        interpolation=cv2.INTER_AREA,
                    )
            page_mat_start = len(all_materials)
            page_wrk_start = len(all_works)
            pt0 = time.perf_counter()
            prep = preprocess_page(
                page_img,
                detect_boxes=ocr.detect_boxes,
                recognize_crop=ocr.recognize_line,
                cls_predict=ocr.classify_orientation,
                doc_ori_predict=ocr.classify_page_orientation,
            )
            page_img = None
            lp_num = lp.page_num
            lp_source = lp.source
            del lp
            img = prep.image
            page_has_color = _page_has_chroma(img)
            tables = detect_tables(img)
            if not tables:
                h_ang = estimate_hough_skew_angle(img, max_abs_deg=12.0)
                if abs(h_ang) >= 1.2:
                    cand_img = deskew_image(img, h_ang)
                    cand_tables = detect_tables(cand_img)
                    if cand_tables:
                        img = cand_img
                        tables = cand_tables
                        prep = PreprocessResult(
                            image=img,
                            rotation_cw=prep.rotation_cw,
                            skew_deg=prep.skew_deg + h_ang,
                        )

            page_info: dict[str, Any] = {
                "page": lp_num,
                "source": lp_source,
                "rotation_cw": prep.rotation_cw,
                "skew_deg": round(prep.skew_deg, 3),
                "tables_found": len(tables),
            }

            if not tables:
                _reset_state()
                if verbose:
                    print(f"[P{lp_num}] rot={prep.rotation_cw} skew={prep.skew_deg:.2f} no table ({time.perf_counter()-pt0:.2f}s)")
                debug_log.append(page_info)
                del img, prep, tables
                if mem_profile.gc_per_page:
                    gc.collect()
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
                if t_idx == 0 or (page_info.get("class") == "ignore" and cls.kind in ("materials", "works")):
                    page_info.update(t_info)
                if len(tables) > 1:
                    page_info.setdefault("tables", []).append(t_info)

                table_png_name = f"page_{lp_num}{suffix}_{cls.kind}.png"
                if dbg is not None:
                    vis = _draw_debug_overlay(img, table, cls.kind, lp_num)
                    scale = min(1.0, 1800.0 / float(max(vis.shape[:2])))
                    if scale < 1.0:
                        vis = cv2.resize(vis, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                    ok, encoded = cv2.imencode(".png", vis)
                    if not ok:
                        raise RuntimeError(f"Failed to encode debug PNG for page {lp_num}")
                    _record_debug_bytes(table_png_name, encoded.tobytes())
                    clean_img = img
                    if scale < 1.0:
                        clean_img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                    ok_clean, enc_clean = cv2.imencode(".png", clean_img)
                    if ok_clean:
                        _record_debug_bytes(f"page_{lp_num}{suffix}_{cls.kind}_clean.png", enc_clean.tobytes())

                if cls.kind not in ("materials", "works"):
                    _reset_state()
                    if verbose:
                        print(
                            f"[P{lp_num}{suffix}] rot={prep.rotation_cw} skew={prep.skew_deg:.2f} "
                            f"{table.n_rows}x{table.n_cols} -> IGNORE ({cls.reason}) ({time.perf_counter()-pt0:.2f}s)"
                        )
                    continue

                # Accepted table: run full-table OCR pass once (preserves DBNet scale/context parity)
                raw_rows = _extract_table_rows_fast(img, table, ocr)

                # Map column roles using accurate per-cell OCR header rows (fallback to probe crop)
                # Assign explicit detected roles first so fallback indices never overwrite mapped columns.
                if cls.header_rows > 0:
                    hdr_slice: list[list[str]] = []
                    for r_i in range(cls.header_rows):
                        row_merged: list[str] = []
                        for c_i in range(table.n_cols):
                            t_cell = (
                                raw_rows[r_i].cells[c_i].text.strip()
                                if (r_i < len(raw_rows) and c_i < len(raw_rows[r_i].cells))
                                else ""
                            )
                            t_probe = (
                                hdr_texts[r_i][c_i].strip()
                                if (r_i < len(hdr_texts) and c_i < len(hdr_texts[r_i]))
                                else ""
                            )
                            row_merged.append(t_cell or t_probe)
                        hdr_slice.append(row_merged)
                else:
                    hdr_slice = []
                mode_by_col: dict[int, str] = {}
                if cls.kind == "materials":
                    fallback_roles = map_materials_columns(hdr_slice, table.n_cols)
                    if (
                        cls.header_rows == 0
                        and prev_kind == "materials"
                        and prev_col_roles
                    ):
                        col_roles = _choose_continuation_roles(
                            raw_rows, prev_col_roles, fallback_roles, prev_n_cols, table.n_cols
                        )
                    else:
                        col_roles = fallback_roles
                    role_specs = (
                        ("pos", 0, "pos"),
                        ("name", 1, "text"),
                        ("mark", 2, "mark"),
                        ("unit", 5, "unit"),
                        ("qty", 6, "numeric"),
                    )
                else:
                    fallback_roles = map_works_columns(hdr_slice, table.n_cols)
                    if (
                        cls.header_rows == 0
                        and prev_kind == "works"
                        and prev_col_roles
                    ):
                        col_roles = _choose_continuation_roles(
                            raw_rows, prev_col_roles, fallback_roles, prev_n_cols, table.n_cols
                        )
                    else:
                        col_roles = fallback_roles
                    role_specs = (
                        ("num", 0, "pos"),
                        ("name", 1, "text"),
                        ("unit", 2, "unit"),
                        ("qty", 3, "numeric"),
                    )
                for role_key, _default_idx, mode in role_specs:
                    if role_key in col_roles:
                        mode_by_col.setdefault(col_roles[role_key], mode)
                for role_key, default_idx, mode in role_specs:
                    if role_key not in col_roles and default_idx < table.n_cols:
                        mode_by_col.setdefault(default_idx, mode)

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
                            if mode == "unit" and not is_valid_unit(normalize_unit(cell.text)):
                                if page_has_color:
                                    crop = table.cell_crop(img, r_idx, c_idx, inset=0)
                                    st = ocr.refine_stamped_cell(crop, mode="unit")
                                    if st is not None and is_valid_unit(normalize_unit(st[0])):
                                        cell.text, cell.score = st
                            elif mode == "numeric":
                                row_unit_idx = col_roles.get("unit")
                                row_unit_txt = row.cells[row_unit_idx].text if (row_unit_idx is not None and row_unit_idx < len(row.cells)) else ""
                                has_dual = bool(expand_dual_values(row_unit_txt, cell.text))
                                if parse_qty(cell.text) is None and not has_dual:
                                    if page_has_color:
                                        crop = table.cell_crop(img, r_idx, c_idx, inset=0)
                                        st = ocr.refine_stamped_cell(crop, mode="numeric")
                                        if st is not None and parse_qty(st[0]) is not None:
                                            cell.text, cell.score = st
                                if page_has_color:
                                    crop = table.cell_crop(img, r_idx, c_idx, inset=0)
                                    num_corr = ocr.extract_colored_numeric_correction(crop)
                                    if num_corr is not None and parse_qty(num_corr[0]) is not None:
                                        cell.text, cell.score = num_corr
                            if mode == "mark" and cls.kind == "materials":
                                corr = None
                                if page_has_color:
                                    y1_raw, y2_raw = table.row_cuts[r_idx], table.row_cuts[r_idx + 1]
                                    x1_raw, x2_raw = table.col_cuts[c_idx], table.col_cuts[c_idx + 1]
                                    top_extra = min(10, y1_raw)
                                    mark_ext = img[
                                        y1_raw - top_extra : max(y1_raw + 1, y2_raw - 2),
                                        x1_raw + 2 : max(x1_raw + 3, x2_raw - 2),
                                    ]
                                    adj_end = c_idx + 1
                                    while adj_end < min(table.n_cols, c_idx + 3) and adj_end not in mode_by_col:
                                        adj_end += 1
                                    adj_crop = None
                                    if adj_end > c_idx + 1:
                                        adj_crop = img[
                                            y1_raw + 2 : max(y1_raw + 3, y2_raw - 2),
                                            table.col_cuts[c_idx + 1] + 2 : max(
                                                table.col_cuts[c_idx + 1] + 3, table.col_cuts[adj_end] - 2
                                            ),
                                        ]
                                    corr = ocr.extract_colored_handwritten_correction(
                                        mark_ext, adjacent_img=adj_crop, top_extra=top_extra
                                    )
                                if corr is not None:
                                    cell.text, cell.score = corr
                                elif cell.text:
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
                    ih, iw = img.shape[:2]
                    fw = float(max(1, iw))
                    fh = float(max(1, ih))
                    tx1, ty1, tx2, ty2 = table.bbox
                    geom = {
                        "bbox": [round(tx1 / fw, 6), round(ty1 / fh, 6), round(tx2 / fw, 6), round(ty2 / fh, 6)],
                        "col_cuts": [round(cx / fw, 6) for cx in table.col_cuts],
                        "row_cuts": [round(ry / fh, 6) for ry in table.row_cuts],
                    }
                    _record_debug_text(
                        f"page_{lp_num}{suffix}_{cls.kind}_cells.json",
                        json.dumps(
                            {
                                "page": lp_num,
                                "table_index": t_idx,
                                "table_file": table_png_name,
                                "kind": cls.kind,
                                "reason": cls.reason,
                                "header_rows": cls.header_rows,
                                "col_roles": col_roles,
                                "geometry": geom,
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
                    mats_spans: list[dict[str, Any]] = []
                    mats, carry_materials_group = parse_materials_table(
                        raw_rows,
                        lp_num,
                        col_roles,
                        cls.header_rows,
                        carry_over_items=carry_materials_group if had_carry else None,
                        return_group=True,
                        table_file=table_png_name,
                        span_out=mats_spans if dbg is not None else None,
                    )
                    if had_carry and prev_emitted_before > 0 and len(all_materials) >= prev_emitted_before:
                        del all_materials[-prev_emitted_before:]
                        if dbg is not None and len(all_materials_spans) >= prev_emitted_before:
                            del all_materials_spans[-prev_emitted_before:]
                    all_materials.extend(mats)
                    if dbg is not None:
                        all_materials_spans.extend(mats_spans)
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
                        work_span_state["parent"] = []
                        work_span_state["dash"] = []
                    (
                        wrks,
                        active_work_parent,
                        in_required_materials,
                        carry_works_refs,
                        pending_parent_no_qty,
                        pending_dash_subitem,
                    ) = parse_works_table(
                        raw_rows,
                        lp_num,
                        col_roles,
                        cls.header_rows,
                        parent_work=active_work_parent,
                        in_required_materials=in_required_materials,
                        carry_over_works=carry_works_refs,
                        pending_parent_no_qty=pending_parent_no_qty,
                        pending_dash_subitem=pending_dash_subitem,
                        return_dash=True,
                        table_file=table_png_name,
                        span_state=work_span_state if dbg is not None else None,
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
                        f"[P{lp_num}{suffix}] rot={prep.rotation_cw} skew={prep.skew_deg:.2f} "
                        f"{table.n_rows}x{table.n_cols} -> {cls.kind.upper()} ({extracted_count} rows) "
                        f"({time.perf_counter()-pt0:.2f}s)"
                    )

            if independent_pages:
                resolve_document_mark_consensus(
                    all_materials[page_mat_start:],
                    all_works[page_wrk_start:],
                )
            debug_log.append(page_info)
            del img, prep, tables
            if mem_profile.gc_per_page:
                gc.collect()

    except Exception:
        aborted = True
        raise
    finally:
        if aborted and dbg is not None and sentinel is not None and debug_written:
            _atomic_write_text(sentinel, json.dumps(debug_written, ensure_ascii=False, indent=2) + "\n")

    if not independent_pages:
        resolve_document_mark_consensus(all_materials, all_works)
    elapsed = time.perf_counter() - t0
    if dbg is not None and sentinel is not None:
        source_map = {
            "materials": all_materials_spans,
            "works": [
                {"spans": _pack_source_spans(work_span_state["by_id"].get(id(w), []))}
                for w in all_works
            ],
        }
        _record_debug_text(
            "studio_source_map.json",
            json.dumps(source_map, ensure_ascii=False) + "\n",
        )
        _record_debug_text(
            "pipeline_summary.json",
            json.dumps({"elapsed_s": round(elapsed, 2), "pages": debug_log}, ensure_ascii=False, indent=2) + "\n",
        )
        _atomic_write_text(sentinel, json.dumps(debug_written, ensure_ascii=False, indent=2) + "\n")
    if verbose:
        print(f"Done in {elapsed:.2f}s: {len(all_materials)} materials, {len(all_works)} works")

    return {"materials": all_materials, "works": all_works}
