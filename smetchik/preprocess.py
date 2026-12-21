"""Deterministic orientation detection (0/90/180/270) and fine deskew."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import cv2
import numpy as np


@dataclass
class PreprocessResult:
    image: np.ndarray  # BGR uint8, oriented & deskewed
    rotation_cw: int  # 0, 90, 180, or 270 degrees clockwise applied
    skew_deg: float  # fine deskew angle applied (degrees)


def rotate_image(img: np.ndarray, rot_cw: int) -> np.ndarray:
    if rot_cw == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if rot_cw == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if rot_cw == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _count_cyrillic(text: str) -> int:
    return sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")


def _title_block_bottom_score(gray: np.ndarray) -> float:
    """GOST title blocks (основная надпись / штамп) sit in the bottom-right corner."""
    h, w = gray.shape
    bw = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 15
    )
    # Ink/line density in bottom 20% right 55% vs top 20% left 55%
    br = float(np.mean(bw[int(h * 0.80):, int(w * 0.45):]))
    tl = float(np.mean(bw[:int(h * 0.20), :int(w * 0.55)]))
    # Horizontal line density in bottom band vs top band
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 25), 1))
    hlines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
    br_l = float(np.mean(hlines[int(h * 0.78):, int(w * 0.35):]))
    tl_l = float(np.mean(hlines[:int(h * 0.22), :int(w * 0.65)]))
    return (br - tl) * 0.5 + (br_l - tl_l) * 2.0


def _score_upright_candidate(
    img: np.ndarray,
    boxes: list[tuple[int, int, int, int]],
    recognize_crop: Callable[[np.ndarray], tuple[str, float]],
    cls_predict: Callable[[np.ndarray], tuple[str, float]] | None = None,
) -> float:
    """Score whether ``img`` is upright (0 deg) vs upside-down (180 deg).

    Uses text-line recognition without auto-rotation so inverted text gets
    dramatically lower confidence and fewer valid Cyrillic characters.
    """
    h, w = img.shape[:2]
    # Pick up to 24 wide horizontal text boxes distributed across the page
    min_h = max(6, int(min(h, w) * 0.005))
    cand_boxes = [b for b in boxes if (b[2] - b[0]) > 1.3 * (b[3] - b[1]) and (b[3] - b[1]) >= min_h]
    cand_boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    selected = cand_boxes[:24]
    if not selected:
        return 0.0

    rec_score = 0.0
    cls_votes = 0.0
    for x1, y1, x2, y2 in selected:
        pad = 4
        cx1, cy1 = max(0, x1 - pad), max(0, y1 - pad)
        cx2, cy2 = min(w, x2 + pad), min(h, y2 + pad)
        crop = img[cy1:cy2, cx1:cx2]
        if crop.size == 0:
            continue
        txt, conf = recognize_crop(crop)
        if txt:
            cyr = _count_cyrillic(txt)
            # Valid Cyrillic + digits carry strong upright signal
            rec_score += conf * (1.0 + 0.35 * cyr + 0.1 * sum(c.isdigit() for c in txt))
        if cls_predict is not None:
            label, cconf = cls_predict(crop)
            if cconf >= 0.65:
                cls_votes += 1.0 if str(label).strip() == "0" else -1.0

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    stamp_prior = _title_block_bottom_score(gray) * 0.4
    return rec_score + cls_votes * 3.0 + stamp_prior


def _box_to_xyxy(box: np.ndarray) -> tuple[int, int, int, int]:
    pts = np.asarray(box, dtype=np.float32).reshape(-1, 2)
    x1 = int(np.floor(pts[:, 0].min()))
    y1 = int(np.floor(pts[:, 1].min()))
    x2 = int(np.ceil(pts[:, 0].max()))
    y2 = int(np.ceil(pts[:, 1].max()))
    return x1, y1, x2, y2


def _rotate_boxes(
    boxes: list[tuple[int, int, int, int]], w: int, h: int, rot_cw: int
) -> list[tuple[int, int, int, int]]:
    out: list[tuple[int, int, int, int]] = []
    for x1, y1, x2, y2 in boxes:
        if rot_cw == 0:
            out.append((x1, y1, x2, y2))
        elif rot_cw == 90:
            out.append((h - y2, x1, h - y1, x2))
        elif rot_cw == 180:
            out.append((w - x2, h - y2, w - x1, h - y1))
        elif rot_cw == 270:
            out.append((y1, w - x2, y2, w - x1))
    return out


def detect_orientation(
    bgr: np.ndarray,
    detect_boxes: Callable[[np.ndarray], list[np.ndarray]],
    recognize_crop: Callable[[np.ndarray], tuple[str, float]],
    cls_predict: Callable[[np.ndarray], tuple[str, float]] | None = None,
    doc_ori_predict: Callable[[np.ndarray], tuple[int, float] | None] | None = None,
    doc_ori_min_conf: float = 0.70,
) -> int:
    """Return clockwise rotation (0, 90, 180, 270) needed to make the page upright."""
    if doc_ori_predict is not None:
        fast = doc_ori_predict(bgr)
        if fast is not None:
            rot_cw, conf = fast
            if conf >= doc_ori_min_conf and rot_cw in (0, 90, 180, 270):
                return int(rot_cw)
    h, w = bgr.shape[:2]
    scale = min(1.0, 1600.0 / float(max(h, w)))
    small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
    sh, sw = small.shape[:2]

    raw_polys = detect_boxes(small)
    if not raw_polys:
        return 0
    boxes = [_box_to_xyxy(p) for p in raw_polys]

    horiz_weight = 0.0
    vert_weight = 0.0
    for x1, y1, x2, y2 in boxes:
        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)
        area = float(bw * bh)
        if bw > 1.35 * bh:
            horiz_weight += area
        elif bh > 1.35 * bw:
            vert_weight += area

    candidates = [0, 180] if horiz_weight >= vert_weight else [90, 270]
    best_rot = candidates[0]
    best_score = -1e18
    for rot in candidates:
        r_img = rotate_image(small, rot)
        r_boxes = _rotate_boxes(boxes, sw, sh, rot)
        score = _score_upright_candidate(r_img, r_boxes, recognize_crop, cls_predict)
        if score > best_score:
            best_score = score
            best_rot = rot
    return best_rot


def estimate_skew_angle(bgr: np.ndarray, max_abs_deg: float = 5.0) -> float:
    """Estimate fine scan skew angle (degrees) via two-stage projection-profile variance maximization."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    h, w = gray.shape
    scale = min(1.0, 1200.0 / float(max(h, w)))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else gray
    bw = cv2.adaptiveThreshold(
        small, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 12
    )
    if int(np.count_nonzero(bw)) < 50:
        return 0.0
    sh, sw = bw.shape
    center = (sw * 0.5, sh * 0.5)

    def _score(ang: float) -> float:
        mat = cv2.getRotationMatrix2D(center, float(ang), 1.0)
        rot = cv2.warpAffine(bw, mat, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        hp = np.sum(rot, axis=1, dtype=np.float64)
        vp = np.sum(rot, axis=0, dtype=np.float64)
        return float(np.sum(hp * hp) + np.sum(vp * vp))

    coarse = np.linspace(-max_abs_deg, max_abs_deg, 41)
    coarse_scores = [_score(float(a)) for a in coarse]
    if max(coarse_scores) - min(coarse_scores) <= 1e-9:
        return 0.0
    best = float(coarse[int(np.argmax(coarse_scores))])
    fine = np.linspace(best - 0.3, best + 0.3, 16)
    best = float(max(fine, key=_score))
    if abs(best) < 0.08:
        return 0.0
    return max(-max_abs_deg, min(max_abs_deg, best))


def estimate_hough_skew_angle(bgr: np.ndarray, max_abs_deg: float = 12.0) -> float:
    """Estimate larger skew angles (up to +/-12 deg) from dominant horizontal grid lines.

    Pass A inspects the full page; Pass B masks to the largest white paper sheet when
    Pass A sees 0 deg/chaotic angles caused by a textured or gridded background (e.g. cutting mat).
    """
    if bgr is None or np.asarray(bgr).size == 0:
        return 0.0
    h0, w0 = bgr.shape[:2]
    scale = min(1.0, 1600.0 / float(max(h0, w0)))
    small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
    edges = cv2.Canny(gray, 50, 150)

    def _median_angle(edge_img: np.ndarray, thresh: int, min_len: int, max_gap: int, min_count: int) -> float:
        lines = cv2.HoughLinesP(edge_img, 1, np.pi / 180.0, threshold=thresh, minLineLength=min_len, maxLineGap=max_gap)
        if lines is None:
            return 0.0
        angs: list[float] = []
        for row in lines.reshape(-1, 4):
            x1, y1, x2, y2 = row
            if x2 < x1:
                x1, y1, x2, y2 = x2, y2, x1, y1
            ang = float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))
            if -max_abs_deg < ang < max_abs_deg:
                angs.append(ang)
        if len(angs) < min_count:
            return 0.0
        p25, med, p75 = np.percentile(angs, [25, 50, 75])
        if float(p75 - p25) > 4.0:
            return 0.0
        return float(med) if abs(float(med)) >= 1.2 else 0.0

    ang = _median_angle(edges, thresh=90, min_len=max(80, int(sw * 0.08)), max_gap=12, min_count=8)
    if ang != 0.0 or small.ndim < 3:
        return ang

    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    paper = ((hsv[:, :, 1] < 50) & (hsv[:, :, 2] > 140)).astype(np.uint8) * 255
    k_close = max(15, int(min(sh, sw) * 0.015)) | 1
    paper_closed = cv2.morphologyEx(
        paper, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k_close, k_close))
    )
    num_l, labels, stats, _ = cv2.connectedComponentsWithStats(paper_closed, connectivity=8)
    if num_l <= 1:
        return 0.0
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    area_ratio = float(stats[largest, cv2.CC_STAT_AREA]) / float(max(1, sh * sw))
    if area_ratio < 0.15 or area_ratio > 0.92:
        return 0.0
    paper_solid = (labels == largest).astype(np.uint8) * 255
    paper_in = cv2.erode(paper_solid, cv2.getStructuringElement(cv2.MORPH_RECT, (19, 19)))
    edges_paper = cv2.bitwise_and(edges, paper_in)
    return _median_angle(edges_paper, thresh=60, min_len=max(70, int(sw * 0.06)), max_gap=14, min_count=6)


def deskew_image(bgr: np.ndarray, angle_deg: float) -> np.ndarray:
    if abs(angle_deg) < 0.08:
        return bgr
    h, w = bgr.shape[:2]
    center = (w * 0.5, h * 0.5)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    border = (255, 255, 255) if bgr.ndim == 3 else 255
    return cv2.warpAffine(
        bgr, mat, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=border
    )


def preprocess_page(
    bgr: np.ndarray,
    detect_boxes: Callable[[np.ndarray], list[np.ndarray]],
    recognize_crop: Callable[[np.ndarray], tuple[str, float]],
    cls_predict: Callable[[np.ndarray], tuple[str, float]] | None = None,
    doc_ori_predict: Callable[[np.ndarray], tuple[int, float] | None] | None = None,
) -> PreprocessResult:
    rot_cw = detect_orientation(
        bgr,
        detect_boxes,
        recognize_crop,
        cls_predict,
        doc_ori_predict=doc_ori_predict,
    )
    oriented = rotate_image(bgr, rot_cw)
    skew = estimate_skew_angle(oriented)
    deskewed = deskew_image(oriented, skew)
    return PreprocessResult(image=deskewed, rotation_cw=rot_cw, skew_deg=skew)