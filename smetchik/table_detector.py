"""Morphological grid table detector with GOST title-block separation."""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class TableRegion:
    bbox: tuple[int, int, int, int]  # (x1, y1, x2, y2) in page coords
    col_cuts: list[int]  # sorted X boundaries (len = n_cols + 1)
    row_cuts: list[int]  # sorted Y boundaries (len = n_rows + 1)
    page_width: int
    page_height: int
    extra_meta: dict = field(default_factory=dict)

    @property
    def n_cols(self) -> int:
        return max(0, len(self.col_cuts) - 1)

    @property
    def n_rows(self) -> int:
        return max(0, len(self.row_cuts) - 1)

    def cell_crop(self, page_img: np.ndarray, r: int, c: int, inset: int = 0) -> np.ndarray:
        x1 = max(0, self.col_cuts[c] + inset)
        x2 = min(page_img.shape[1], self.col_cuts[c + 1] - inset)
        y1 = max(0, self.row_cuts[r] + inset)
        y2 = min(page_img.shape[0], self.row_cuts[r + 1] - inset)
        if x2 <= x1 or y2 <= y1:
            return np.full((1, 1, 3), 255, dtype=np.uint8)
        return page_img[y1:y2, x1:x2]


def _cluster_positions(indices: np.ndarray, min_gap: int = 8) -> list[int]:
    """Merge adjacent 1D line-pixel indices into crisp line center positions."""
    if len(indices) == 0:
        return []
    groups: list[list[int]] = [[int(indices[0])]]
    for v in indices[1:]:
        iv = int(v)
        if iv - groups[-1][-1] <= min_gap:
            groups[-1].append(iv)
        else:
            groups.append([iv])
    return [int(round(np.mean(g))) for g in groups]


def _normalize_illumination(gray: np.ndarray) -> np.ndarray:
    """Flatten uneven shadows/vignetting on heavy scans while leaving bright pages unchanged.

    Estimates the low-frequency background on a <=512px copy (~138x faster and zero
    full-frame float32 allocations on large A2/A1 scans; max diff <= 1/255).
    """
    h, w = gray.shape
    sigma = max(25.0, min(h, w) / 28.0)
    max_side = max(h, w)
    if max_side > 512:
        sc = 512.0 / float(max_side)
        small = cv2.resize(
            gray,
            (max(1, int(round(w * sc))), max(1, int(round(h * sc)))),
            interpolation=cv2.INTER_AREA,
        )
        bg_s = cv2.GaussianBlur(
            small, (0, 0), sigmaX=max(2.0, sigma * sc), sigmaY=max(2.0, sigma * sc)
        )
        bg = cv2.resize(bg_s, (w, h), interpolation=cv2.INTER_LINEAR)
    else:
        bg = cv2.GaussianBlur(gray, (0, 0), sigmaX=sigma, sigmaY=sigma)
    np.maximum(bg, 16, out=bg)
    return cv2.divide(gray, bg, scale=240.0)


def _extract_line_masks(gray: np.ndarray, normalize_illum: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """Extract horizontal and vertical ruling line masks robustly for scanned/curved CAD pages."""
    h, w = gray.shape
    if normalize_illum:
        gray = _normalize_illumination(gray)
    bw = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 10
    )
    bw_h = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3)), iterations=1)
    bw_v = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)), iterations=1)
    h_len = max(30, w // 45)
    v_len = max(30, h // 45)
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len))

    h_mask = cv2.morphologyEx(bw_h, cv2.MORPH_OPEN, h_kernel)
    v_mask = cv2.morphologyEx(bw_v, cv2.MORPH_OPEN, v_kernel)

    # Close tiny scan gaps and slight vertical/horizontal bow along each axis
    h_mask = cv2.morphologyEx(h_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (35, 3)))
    v_mask = cv2.morphologyEx(v_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 25)))
    return h_mask, v_mask


def _find_row_cuts_cc(
    h_mask: np.ndarray, x1: int, x2: int, y1: int, y2: int, min_cov: float = 0.45
) -> list[int]:
    """Find horizontal table ruling lines via connected-component clustering (tolerates scan bow)."""
    band = h_mask[y1:y2, x1:x2]
    bw = max(1, x2 - x1)
    if band.size == 0 or bw < 20:
        return []
    num, _, stats, cents = cv2.connectedComponentsWithStats(band, connectivity=8)
    min_seg_w = max(40, bw // 20)
    segs: list[tuple[float, int, int]] = []
    for i in range(1, num):
        x, y, cw, ch, _ = stats[i]
        if cw >= min_seg_w and ch <= 55:
            segs.append((y1 + float(cents[i][1]), x1 + int(x), x1 + int(x + cw)))
    if not segs:
        return []
    segs.sort(key=lambda s: s[0])
    lines: list[dict] = []
    for cy, sx1, sx2 in segs:
        if not lines or cy - lines[-1]["anchor"] > 22.0:
            lines.append({"anchor": cy, "ys": [cy], "cy": cy, "intervals": [(sx1, sx2)]})
        else:
            lines[-1]["ys"].append(cy)
            lines[-1]["cy"] = float(np.mean(lines[-1]["ys"]))
            lines[-1]["intervals"].append((sx1, sx2))

    raw: list[int] = []
    for ln in lines:
        ivs = sorted(ln["intervals"])
        merged = [ivs[0]]
        for a, b in ivs[1:]:
            if a <= merged[-1][1] + 20:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        span = sum(b - a for a, b in merged)
        if span >= bw * min_cov:
            raw.append(int(round(ln["cy"])))
    raw.sort()
    cleaned: list[int] = []
    for ry in raw:
        if not cleaned or (ry - cleaned[-1]) >= 14:
            cleaned.append(ry)
    return cleaned


def _strip_outer_margin_cols(
    h_mask: np.ndarray, col_cuts: list[int], row_ys: list[int]
) -> list[int]:
    """Strip empty outer page-frame margin columns (e.g. рамка листа) where inner table rows do not extend."""
    h, w = h_mask.shape
    check_ys = row_ys[1:-1] if len(row_ys) >= 3 else row_ys
    if not check_ys:
        return col_cuts

    def _col_h_cov(xa: int, xb: int) -> float:
        ia = max(0, xa + 6)
        ib = min(w, xb - 6)
        if ib <= ia + 2:
            return 0.0
        covs = []
        # Use +-22px window matching _find_row_cuts_cc bow tolerance
        for ry in check_ys:
            ya = max(0, ry - 22)
            yb = min(h, ry + 23)
            if yb <= ya:
                continue
            covs.append(float(np.mean(np.max(h_mask[ya:yb, ia:ib] > 0, axis=0))))
        return float(np.median(covs)) if covs else 0.0

    cuts = list(col_cuts)
    while len(cuts) >= 5:
        if (cuts[1] - cuts[0]) < 24 or _col_h_cov(cuts[0], cuts[1]) < 0.30:
            cuts = cuts[1:]
        else:
            break
    while len(cuts) >= 5:
        if (cuts[-1] - cuts[-2]) < 24 or _col_h_cov(cuts[-2], cuts[-1]) < 0.30:
            cuts = cuts[:-1]
        else:
            break
    return cuts


def _find_table_col_cuts_in_band(
    v_mask: np.ndarray, y1: int, y2: int, x1: int, x2: int, min_cov: float = 0.55
) -> list[int]:
    band = v_mask[y1:y2, x1:x2]
    bh = max(1, y2 - y1)
    prof = np.sum(band > 0, axis=0) / float(bh)
    raw = np.where(prof >= min_cov)[0] + x1
    cuts = _cluster_positions(raw, min_gap=10)
    # Remove tiny spurious edge slivers (< 18px wide)
    cleaned: list[int] = []
    for c in cuts:
        if not cleaned or (c - cleaned[-1]) >= 18:
            cleaned.append(c)
    return cleaned


def _band_metrics(
    v_mask: np.ndarray, y1: int, y2: int, col_cuts: list[int], tol: int = 12
) -> tuple[bool, float, int]:
    """Check whether vertical ruling lines in [y1, y2] match canonical ``col_cuts``."""
    bh = y2 - y1
    if bh < 10:
        return True, 1.0, 0
    x_min = col_cuts[0]
    x_max = col_cuts[-1]
    band_w = max(1, x_max - x_min)
    # Fraction of canonical inner cuts present in this band
    inner_cuts = col_cuts[1:-1]
    present = 0
    for cx in inner_cuts:
        xa = max(0, cx - tol)
        xb = min(v_mask.shape[1], cx + tol + 1)
        cov = float(np.sum(np.max(v_mask[y1:y2, xa:xb] > 0, axis=1))) / float(bh)
        if cov >= 0.45:
            present += 1
    match_ratio = present / float(max(1, len(inner_cuts)))

    # Check for EXTRA strong vertical lines (characteristic of GOST title block grid!)
    sub = v_mask[y1:y2, x_min:x_max]
    prof = np.sum(sub > 0, axis=0) / float(bh)
    extra_positions = _cluster_positions(np.where(prof >= 0.55)[0] + x_min, min_gap=10)
    extra_count = 0
    for ex in extra_positions:
        if all(abs(ex - cx) > tol + 6 for cx in col_cuts):
            extra_count += 1

    # Reject if we enter a dense different grid (e.g. GOST title block / штамп)
    if extra_count >= 2:
        return False, match_ratio, extra_count
    if match_ratio < 0.65 and band_w > 200:
        return False, match_ratio, extra_count
    return True, match_ratio, extra_count


def _band_matches_cols(
    v_mask: np.ndarray, y1: int, y2: int, col_cuts: list[int], tol: int = 12
) -> tuple[bool, float]:
    """Backwards-compatible wrapper returning ``(ok, match_ratio)``."""
    ok, match_ratio, _ = _band_metrics(v_mask, y1, y2, col_cuts, tol=tol)
    return ok, match_ratio


def _has_outer_borders(
    v_mask: np.ndarray, y1: int, y2: int, x_left: int, x_right: int, tol: int = 16
) -> bool:
    """Return True when both outer vertical table borders span [y1, y2]."""
    bh = y2 - y1
    if bh < 10:
        return False
    for cx in (x_left, x_right):
        xa = max(0, cx - tol)
        xb = min(v_mask.shape[1], cx + tol + 1)
        cov = float(np.sum(np.max(v_mask[y1:y2, xa:xb] > 0, axis=1))) / float(bh)
        if cov < 0.45:
            return False
    return True


def _is_colored_stamp_cut(bgr: np.ndarray, x: int, y1: int, y2: int, tol: int = 8) -> bool:
    """Return True if a detected vertical cut is predominantly bright colored ink (stamp/pen), not black print."""
    h, w = bgr.shape[:2]
    xa, xb = max(0, x - tol), min(w, x + tol + 1)
    ya, yb = max(0, y1), min(h, y2)
    if xb <= xa or yb <= ya:
        return False
    patch = bgr[ya:yb, xa:xb, :3]
    chroma = np.max(patch, axis=2) - np.min(patch, axis=2)
    dark = np.min(patch, axis=2) < 190
    ink = int(np.sum(dark))
    if ink < 20:
        return False
    colored_rows = np.any((chroma >= 45) & dark, axis=1)
    black_rows = np.any((chroma < 25) & (np.max(patch, axis=2) < 150), axis=1)
    col_ratio = float(np.mean(colored_rows))
    blk_ratio = float(np.mean(black_rows))
    return col_ratio >= 0.30 and col_ratio > blk_ratio


def _maybe_remove_stamp_fake_cols(bgr: np.ndarray, tables: list[TableRegion]) -> list[TableRegion]:
    """On chromatic scans, drop fake vertical column cuts caused strictly by colored rubber stamps."""
    if not tables or bgr.ndim < 3 or bgr.shape[2] < 3:
        return tables
    rgb_view = bgr[:, :, :3]
    chroma = np.max(rgb_view, axis=2) - np.min(rgb_view, axis=2)
    if float(np.mean(chroma >= 45)) < 0.002:
        return tables
    gmax = np.max(rgb_view, axis=2)
    stamp_free = cv2.cvtColor(gmax, cv2.COLOR_GRAY2BGR)
    stamp_tables = detect_tables(stamp_free, _allow_split=False, _use_illum_norm=False)
    if len(stamp_tables) != len(tables):
        return tables
    out: list[TableRegion] = []
    changed = False
    for orig, st in zip(tables, stamp_tables):
        if (
            4 <= st.n_cols < orig.n_cols
            and st.n_rows >= orig.n_rows
            and abs(st.bbox[0] - orig.bbox[0]) <= 20
            and abs(st.bbox[2] - orig.bbox[2]) <= 20
        ):
            # Confirm every dropped inner cut was genuinely colored stamp ink (never a black border)
            dropped = [cx for cx in orig.col_cuts[1:-1] if all(abs(cx - sx) > 16 for sx in st.col_cuts)]
            if dropped and all(_is_colored_stamp_cut(bgr, cx, orig.bbox[1], orig.bbox[3]) for cx in dropped):
                out.append(st)
                changed = True
                continue
        out.append(orig)
    return out if changed else tables


def detect_tables(
    bgr: np.ndarray, *, _allow_split: bool = True, _use_illum_norm: bool = False
) -> list[TableRegion]:
    """Detect main grid tables on a GOST/SPDS engineering drawing or specification page.

    Automatically excludes:
      - outer drawing frame (рамка листа)
      - left vertical margin stamp (Инв. № подл.)
      - bottom GOST title block (основная надпись / штамп)
    """
    if bgr is None or np.asarray(bgr).size == 0:
        return []
    if bgr.ndim == 3 and bgr.shape[2] == 4:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGRA2GRAY)
    elif bgr.ndim == 3:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    else:
        gray = bgr
    h, w = gray.shape
    h_mask, v_mask = _extract_line_masks(gray, normalize_illum=_use_illum_norm)

    def _overlaps_excluded(ya: int, yb: int, excluded: list[tuple[int, int]]) -> bool:
        return any(ya < ey2 and yb > ey1 for ey1, ey2 in excluded)

    def _detect_single_table(
        h_all: list[int],
        h_mask: np.ndarray,
        v_mask: np.ndarray,
        w: int,
        h: int,
        exclude_y_ranges: list[tuple[int, int]],
        min_span_ratio: float,
    ) -> TableRegion | None:
        # Candidate table top/bottom bounds: exclude outer page frame top/bottom if blank gap follows
        cand_col_cuts: list[int] = []
        best_band_score = -1.0
        best_y_top = h_all[0]

        for i in range(len(h_all) - 1):
            y1, y2 = h_all[i], h_all[i + 1]
            if y1 > h * 0.72:
                break
            if y2 - y1 < 22:
                continue
            if _overlaps_excluded(y1, y2, exclude_y_ranges):
                continue
            v_band = v_mask[y1:y2, 0:w]
            v_prof = np.sum(v_band > 0, axis=0) / float(max(1, y2 - y1))
            xs = _cluster_positions(np.where(v_prof >= 0.55)[0], min_gap=10)
            xs = [xs[0]] + [x for j, x in enumerate(xs[1:], 1) if x - xs[j - 1] >= 18] if xs else []
            xs = _strip_outer_margin_cols(h_mask, xs, [y1, y2])
            if len(xs) < 5 or len(xs) > 15:
                continue
            if min_span_ratio < 0.45 and y1 > h * 0.65 and xs[0] > w * 0.45:
                continue
            span_ratio = (xs[-1] - xs[0]) / float(w)
            if span_ratio < min_span_ratio:
                continue
            check_end_idx = min(len(h_all) - 1, i + 6)
            consistent_rows = 0
            for j in range(i, check_end_idx):
                if _overlaps_excluded(h_all[j], h_all[j + 1], exclude_y_ranges):
                    break
                ok, mr = _band_matches_cols(v_mask, h_all[j], h_all[j + 1], xs, tol=16)
                if ok and mr >= 0.70:
                    consistent_rows += 1
            score = consistent_rows * 2.0 + span_ratio * 3.0 + (1.0 - y1 / float(h)) * 1.5
            if score > best_band_score and consistent_rows >= 2:
                best_band_score = score
                cand_col_cuts = xs
                best_y_top = y1

        if not cand_col_cuts:
            return None

        # Refine canonical column cuts using the full consistent body region
        x_left, x_right = cand_col_cuts[0], cand_col_cuts[-1]
        row_lines = _find_row_cuts_cc(h_mask, x_left, x_right, 0, h, min_cov=0.50)
        if len(row_lines) < 2:
            row_lines = _find_row_cuts_cc(h_mask, x_left, x_right, 0, h, min_cov=0.38)
        if len(row_lines) < 2:
            return None
        start_idx = min(range(len(row_lines)), key=lambda idx: abs(row_lines[idx] - best_y_top))

        # Walk UP in case the header top line had slightly lower coverage or tall A3 header
        while start_idx > 0:
            prev_y1, prev_y2 = row_lines[start_idx - 1], row_lines[start_idx]
            if prev_y2 - prev_y1 > h * 0.16 or prev_y2 - prev_y1 < 18:
                break
            if _overlaps_excluded(prev_y1, prev_y2, exclude_y_ranges):
                break
            ok, mr, extra_count = _band_metrics(v_mask, prev_y1, prev_y2, cand_col_cuts, tol=16)
            if ok and mr >= 0.65:
                start_idx -= 1
            elif (
                extra_count == 0
                and (prev_y2 - prev_y1) <= h * 0.12
                and _has_outer_borders(v_mask, prev_y1, prev_y2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                and start_idx >= 2
            ):
                # Symmetric lookahead: bridge a merged section-heading row sitting directly below the table header
                py1, py2 = row_lines[start_idx - 2], row_lines[start_idx - 1]
                p_ok, p_mr = _band_matches_cols(v_mask, py1, py2, cand_col_cuts, tol=16)
                if 18 <= (py2 - py1) <= h * 0.16 and not _overlaps_excluded(py1, py2, exclude_y_ranges) and p_ok and p_mr >= 0.65:
                    start_idx -= 1
                else:
                    break
            else:
                break

        # Walk DOWN as long as rows match canonical column cuts (stopping right before GOST штамп!)
        end_idx = start_idx + 1
        while end_idx < len(row_lines):
            ry1, ry2 = row_lines[end_idx - 1], row_lines[end_idx]
            if ry2 - ry1 > h * 0.45:
                break
            if _overlaps_excluded(ry1, ry2, exclude_y_ranges):
                break
            ok, mr, extra_count = _band_metrics(v_mask, ry1, ry2, cand_col_cuts, tol=16)
            if not ok:
                # Bridge 1-5 consecutive full-width merged section/subtitle rows (outer borders intact,
                # no extra grid verticals, compact height, canonical columns resume below).
                bridged = False
                if (
                    extra_count == 0
                    and (ry2 - ry1) <= h * 0.12
                    and _has_outer_borders(v_mask, ry1, ry2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                    and end_idx + 1 < len(row_lines)
                ):
                    for k in (1, 2, 3, 4, 5):
                        if end_idx + k >= len(row_lines):
                            break
                        chain_ok = True
                        for step_idx in range(end_idx, end_idx + k - 1):
                            sy1, sy2 = row_lines[step_idx], row_lines[step_idx + 1]
                            if (
                                (sy2 - sy1) > h * 0.12
                                or _overlaps_excluded(sy1, sy2, exclude_y_ranges)
                                or not _has_outer_borders(v_mask, sy1, sy2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                            ):
                                chain_ok = False
                                break
                            _sok, _smr, sextra = _band_metrics(v_mask, sy1, sy2, cand_col_cuts, tol=16)
                            if sextra != 0:
                                chain_ok = False
                                break
                        if not chain_ok:
                            break
                        ny1, ny2 = row_lines[end_idx + k - 1], row_lines[end_idx + k]
                        if (
                            (ny2 - ny1) <= h * 0.45
                            and not _overlaps_excluded(ny1, ny2, exclude_y_ranges)
                            and _band_matches_cols(v_mask, ny1, ny2, cand_col_cuts, tol=16)[0]
                        ):
                            bridged = True
                            break
                # Bridge 1-2 compact rows crossed by a circular rubber stamp or faint Excel grid
                # (outer borders intact, mr >= 0.55, extra_count <= 4, canonical row resumes below).
                if (
                    not bridged
                    and (ry2 - ry1) <= h * 0.14
                    and mr >= 0.55
                    and extra_count <= 4
                    and _has_outer_borders(v_mask, ry1, ry2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                ):
                    for k in (1, 2):
                        if end_idx + k >= len(row_lines):
                            break
                        chain_ok = True
                        for step_idx in range(end_idx, end_idx + k - 1):
                            sy1, sy2 = row_lines[step_idx], row_lines[step_idx + 1]
                            if (
                                (sy2 - sy1) > h * 0.14
                                or _overlaps_excluded(sy1, sy2, exclude_y_ranges)
                                or not _has_outer_borders(v_mask, sy1, sy2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                            ):
                                chain_ok = False
                                break
                            _sok, smr, sextra = _band_metrics(v_mask, sy1, sy2, cand_col_cuts, tol=16)
                            if smr < 0.55 or sextra > 4:
                                chain_ok = False
                                break
                        if not chain_ok:
                            break
                        ty1, ty2 = row_lines[end_idx + k - 1], row_lines[end_idx + k]
                        if (
                            (ty2 - ty1) <= h * 0.45
                            and not _overlaps_excluded(ty1, ty2, exclude_y_ranges)
                            and _band_matches_cols(v_mask, ty1, ty2, cand_col_cuts, tol=16)[0]
                        ):
                            bridged = True
                            break
                if not bridged:
                    break
            end_idx += 1

        # Recover 1-2 noisy trailing rows ONLY at the true table bottom
        # (e.g. heavy scribbles inside Кол-во/Масса with intact outer borders and matching row height).
        if end_idx - start_idx >= 3 and end_idx < len(row_lines):
            body_hs = [row_lines[j + 1] - row_lines[j] for j in range(start_idx + 1, end_idx - 1)]
            if not body_hs:
                body_hs = [row_lines[j + 1] - row_lines[j] for j in range(start_idx, end_idx - 1)]
            med_h = float(np.median(body_hs)) if body_hs else 0.0
            cur = end_idx
            for _ in range(2):
                if cur >= len(row_lines):
                    break
                ry1, ry2 = row_lines[cur - 1], row_lines[cur]
                rh = ry2 - ry1
                if (
                    rh < 18
                    or rh > h * 0.14
                    or (med_h > 0 and not (0.65 * med_h <= rh <= 1.45 * med_h))
                    or _overlaps_excluded(ry1, ry2, exclude_y_ranges)
                    or not _has_outer_borders(v_mask, ry1, ry2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                ):
                    break
                t_ok, t_mr, t_extra = _band_metrics(v_mask, ry1, ry2, cand_col_cuts, tol=16)
                if (not t_ok) and t_mr >= 0.70 and t_extra <= 4:
                    cur += 1
                else:
                    break
            if cur > end_idx:
                if cur >= len(row_lines):
                    is_table_end = True
                else:
                    ny1, ny2 = row_lines[cur - 1], row_lines[cur]
                    nh = ny2 - ny1
                    is_table_end = (
                        nh > h * 0.14
                        or nh < 18
                        or _overlaps_excluded(ny1, ny2, exclude_y_ranges)
                        or not _has_outer_borders(v_mask, ny1, ny2, cand_col_cuts[0], cand_col_cuts[-1], tol=16)
                        or _band_metrics(v_mask, ny1, ny2, cand_col_cuts, tol=16)[1] < 0.50
                    )
                if is_table_end:
                    end_idx = cur

        final_rows = row_lines[start_idx:end_idx]
        if len(final_rows) < 3:
            return None

        y_top, y_bot = final_rows[0], final_rows[-1]
        refined_cols = _find_table_col_cuts_in_band(
            v_mask, y_top, y_bot, max(0, x_left - 15), min(w, x_right + 15), min_cov=0.55
        )
        if len(refined_cols) >= len(cand_col_cuts) - 1 and len(refined_cols) <= len(cand_col_cuts) + 1:
            col_cuts = refined_cols if len(refined_cols) == len(cand_col_cuts) else cand_col_cuts
        else:
            col_cuts = cand_col_cuts

        col_cuts = _strip_outer_margin_cols(h_mask, col_cuts, final_rows)

        # Prune spurious inner cuts supported by fewer than 35% of rows (e.g. vertical scribble strokes).
        if len(final_rows) >= 5 and len(col_cuts) >= 5:
            n_bands = len(final_rows) - 1
            kept_inner: list[int] = []
            for cx in col_cuts[1:-1]:
                xa = max(0, cx - 16)
                xb = min(w, cx + 17)
                hits = 0
                for ri in range(n_bands):
                    ry1, ry2 = final_rows[ri], final_rows[ri + 1]
                    bh = max(1, ry2 - ry1)
                    cov = float(np.sum(np.max(v_mask[ry1:ry2, xa:xb] > 0, axis=1))) / float(bh)
                    if cov >= 0.45:
                        hits += 1
                if hits / float(n_bands) >= 0.35:
                    kept_inner.append(cx)
            pruned = [col_cuts[0]] + kept_inner + [col_cuts[-1]]
            if 4 <= len(pruned) < len(col_cuts):
                col_cuts = pruned

        return TableRegion(
            bbox=(col_cuts[0], y_top, col_cuts[-1], y_bot),
            col_cuts=col_cuts,
            row_cuts=final_rows,
            page_width=w,
            page_height=h,
        )

    def _run_pass(min_h_covs: tuple[float, ...], min_span_ratio: float, max_tables: int = 3) -> list[TableRegion]:
        h_all: list[int] = []
        for cov in min_h_covs:
            h_all = _find_row_cuts_cc(h_mask, 0, w, 0, h, min_cov=cov)
            if len(h_all) >= 3:
                break
        if len(h_all) < 3:
            return []
        found_tables: list[TableRegion] = []
        exclude_y_ranges: list[tuple[int, int]] = []
        for _ in range(max_tables):
            found = _detect_single_table(h_all, h_mask, v_mask, w, h, exclude_y_ranges, min_span_ratio)
            if found is None:
                break
            found_tables.append(found)
            exclude_y_ranges.append((found.bbox[1], found.bbox[3]))
        found_tables.sort(key=lambda t: t.bbox[1])
        return found_tables

    # Pass 1: standard-width GOST tables (exact existing behavior)
    tables = _run_pass((0.45, 0.35), min_span_ratio=0.48, max_tables=3)
    if tables:
        return _maybe_remove_stamp_fake_cols(bgr, tables) if (_allow_split and not _use_illum_norm) else tables
    # Pass 2: narrow side/embedded tables on wide A2/A3 sheets (only if Pass 1 found nothing)
    tables = _run_pass((0.26,), min_span_ratio=0.28, max_tables=4)
    if tables:
        return _maybe_remove_stamp_fake_cols(bgr, tables) if (_allow_split and not _use_illum_norm) else tables
    # Pass 3: side-by-side two-page spread separated by a clean vertical white gutter
    if _allow_split and w > int(h * 1.15):
        combined = ((h_mask > 0) | (v_mask > 0)).astype(np.uint8)
        col_proj = np.sum(combined, axis=0)
        x_lo = max(5, int(w * 0.42))
        x_hi = min(w - 5, int(w * 0.58))
        if x_hi > x_lo:
            best_x = x_lo
            best_sum = int(combined.shape[0]) * 9
            for cx in range(x_lo, x_hi + 1):
                strip_sum = int(np.sum(col_proj[cx - 4 : cx + 5]))
                if strip_sum < best_sum:
                    best_sum = strip_sum
                    best_x = cx
            if best_sum <= 4:
                left_tables = detect_tables(bgr[:, :best_x], _allow_split=False, _use_illum_norm=_use_illum_norm)
                right_tables = detect_tables(bgr[:, best_x:], _allow_split=False, _use_illum_norm=_use_illum_norm)
                if len(left_tables) + len(right_tables) >= 2:
                    merged: list[TableRegion] = []
                    for t in left_tables:
                        merged.append(
                            TableRegion(
                                bbox=t.bbox,
                                col_cuts=list(t.col_cuts),
                                row_cuts=list(t.row_cuts),
                                page_width=w,
                                page_height=h,
                            )
                        )
                    for t in right_tables:
                        merged.append(
                            TableRegion(
                                bbox=(t.bbox[0] + best_x, t.bbox[1], t.bbox[2] + best_x, t.bbox[3]),
                                col_cuts=[c + best_x for c in t.col_cuts],
                                row_cuts=list(t.row_cuts),
                                page_width=w,
                                page_height=h,
                            )
                        )
                    return merged
    if not _use_illum_norm and _allow_split and float(np.std(gray)) >= 8.0:
        illum_tables = detect_tables(bgr, _allow_split=True, _use_illum_norm=True)
        if illum_tables:
            return illum_tables
        # Final fallback: suppress bright red/blue/green rubber stamps via max(R, G, B)
        # strictly for ruling-line geometry when the image is chromatic and earlier passes missed.
        if bgr.ndim == 3 and bgr.shape[2] >= 3:
            rgb_view = bgr[:, :, :3]
            chroma = np.max(rgb_view, axis=2) - np.min(rgb_view, axis=2)
            if float(np.mean(chroma >= 35)) >= 0.001:
                gmax = np.max(rgb_view, axis=2)
                stamp_free = cv2.cvtColor(gmax, cv2.COLOR_GRAY2BGR)
                stamp_tables = detect_tables(stamp_free, _allow_split=False, _use_illum_norm=True)
                if stamp_tables:
                    return stamp_tables
    return []


def extract_table_caption_text(bgr: np.ndarray, table: TableRegion, ocr_fn) -> str:
    """Extract caption text directly above a detected table bbox."""
    h, w = bgr.shape[:2]
    y1_t, x1_t, x2_t = table.bbox[1], table.bbox[0], table.bbox[2]
    cy1 = max(0, y1_t - max(90, int(h * 0.08)))
    cy2 = y1_t
    cx1 = max(0, x1_t - 40)
    cx2 = min(w, x2_t + 40)
    if cy2 - cy1 < 12 or cx2 <= cx1:
        return ""
    crop = bgr[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return ""
    boxes = ocr_fn(crop)
    return " ".join(b.text for b in boxes)


def extract_title_block_text(bgr: np.ndarray, ocr_fn) -> str:
    """Extract text from the bottom-right GOST title block area (основная надпись)."""
    h, w = bgr.shape[:2]
    crop = bgr[int(h * 0.72):, int(w * 0.35):]
    if crop.size == 0:
        return ""
    boxes = ocr_fn(crop)
    return " ".join(b.text for b in boxes)