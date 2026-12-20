"""Offline deterministic local OCR engine (RapidOCR ONNX + optional Tesseract backup)."""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None

from rapidocr import RapidOCR

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_DIR = ROOT_DIR / "models"


@dataclass
class OCRBox:
    box: np.ndarray  # (4, 2) float32
    text: str
    score: float

    @property
    def xyxy(self) -> tuple[int, int, int, int]:
        pts = self.box.reshape(-1, 2)
        return (
            int(np.floor(pts[:, 0].min())),
            int(np.floor(pts[:, 1].min())),
            int(np.ceil(pts[:, 0].max())),
            int(np.ceil(pts[:, 1].max())),
        )


def _pad_white(img: np.ndarray, pad: int = 16) -> np.ndarray:
    val = (255, 255, 255) if img.ndim == 3 else 255
    return cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=val)


def _ensure_bgr(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return img


def _trim_cell_borders(img: np.ndarray, margin: int = 3) -> np.ndarray:
    """Trim ruling lines touching cell edges without cutting glyphs."""
    h, w = img.shape[:2]
    if h <= 2 * margin + 6 or w <= 2 * margin + 6:
        return img
    trimmed = img[margin:h - margin, margin:w - margin]
    gray = cv2.cvtColor(trimmed, cv2.COLOR_BGR2GRAY) if trimmed.ndim == 3 else trimmed
    th, tw = gray.shape
    top = 0
    while top < min(6, th // 4) and np.mean(gray[top, :] < 160) > 0.75:
        top += 1
    bot = th
    while bot > max(th - 6, th * 3 // 4) and np.mean(gray[bot - 1, :] < 160) > 0.75:
        bot -= 1
    left = 0
    while left < min(6, tw // 4) and np.mean(gray[:, left] < 160) > 0.75:
        left += 1
    right = tw
    while right > max(tw - 6, tw * 3 // 4) and np.mean(gray[:, right - 1] < 160) > 0.75:
        right -= 1
    if bot - top < 4 or right - left < 4:
        return trimmed
    return trimmed[top:bot, left:right]


def _tight_ink_bbox(gray: np.ndarray, thresh: int = 200) -> tuple[int, int, int, int] | None:
    mask = gray < thresh
    ys, xs = np.where(mask)
    if len(xs) < 6:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def has_ink(img: np.ndarray, min_pixels: int = 10) -> bool:
    """Return True if a trimmed cell image contains enough dark pixels to be non-empty."""
    inner = _trim_cell_borders(img, margin=4)
    if inner.size == 0:
        return False
    gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY) if inner.ndim == 3 else inner
    return int((gray < 190).sum()) >= min_pixels


def ink_alignment(img: np.ndarray) -> dict[str, float]:
    """Compute horizontal alignment features of ink inside a table cell (ignoring ruling lines)."""
    inner = _trim_cell_borders(img, margin=5)
    if inner.size == 0:
        return {"has_ink": 0.0, "left_gap": 1.0, "right_gap": 1.0, "center_offset": 0.0, "ink_w_ratio": 0.0}
    gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY) if inner.ndim == 3 else inner
    _, w = gray.shape
    if int((gray < 190).sum()) < 10:
        return {"has_ink": 0.0, "left_gap": 1.0, "right_gap": 1.0, "center_offset": 0.0, "ink_w_ratio": 0.0}
    bbox = _tight_ink_bbox(gray, thresh=190)
    if bbox is None or w <= 0:
        return {"has_ink": 0.0, "left_gap": 1.0, "right_gap": 1.0, "center_offset": 0.0, "ink_w_ratio": 0.0}
    x1, y1, x2, y2 = bbox
    bw, bh = x2 - x1, y2 - y1
    # Reject flat horizontal ruling line artifacts inside empty cells (keep thin dashes & '1' glyphs!)
    if bw < 2 or bh < 2 or (bw / max(1, bh) > 18.0 and bh < 10):
        return {"has_ink": 0.0, "left_gap": 1.0, "right_gap": 1.0, "center_offset": 0.0, "ink_w_ratio": 0.0}
    left_gap = x1 / float(w)
    right_gap = (w - x2) / float(w)
    center_offset = abs(((x1 + x2) * 0.5) / float(w) - 0.5)
    return {
        "has_ink": 1.0,
        "left_gap": left_gap,
        "right_gap": right_gap,
        "center_offset": center_offset,
        "ink_w_ratio": bw / float(w),
    }


def _upscale_to_min_h(img: np.ndarray, target_h: int = 64, max_scale: float = 3.0) -> np.ndarray:
    h, w = img.shape[:2]
    if h <= 0 or w <= 0:
        return img
    if h < target_h:
        s = min(max_scale, target_h / float(h))
        return cv2.resize(img, (max(1, int(round(w * s))), max(1, int(round(h * s)))), interpolation=cv2.INTER_CUBIC)
    return img


def _normalize_contrast(gray: np.ndarray) -> np.ndarray:
    bg = cv2.GaussianBlur(gray, (0, 0), sigmaX=25, sigmaY=25)
    norm = cv2.divide(gray, np.maximum(bg, 1), scale=255)
    return np.clip(norm, 0, 255).astype(np.uint8)


def _detect_superscript_digit(inner_bgr: np.ndarray, tess_ok: bool) -> str | None:
    """Detect geometric superscript '2' or '3' to the right of a base 'м' in a unit cell."""
    if not tess_ok or pytesseract is None:
        return None
    gray = cv2.cvtColor(inner_bgr, cv2.COLOR_BGR2GRAY) if inner_bgr.ndim == 3 else inner_bgr
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    num, _, stats, centroids = cv2.connectedComponentsWithStats(bw, connectivity=8)
    comps = []
    for i in range(1, num):
        x, y, w, h, area = stats[i]
        if area < 8 or h < 4 or w < 3:
            continue
        comps.append((x, y, w, h, area, centroids[i][1]))
    if len(comps) < 2:
        return None
    comps.sort(key=lambda c: c[0])
    main = max(comps, key=lambda c: c[4])
    mx, my, mw, mh, marea, _ = main
    sup_cands = [
        c for c in comps
        if c[0] >= mx + mw * 0.55
        and c[3] <= mh * 0.72
        and (c[1] + c[3] * 0.5) <= my + mh * 0.55
        and 10 <= c[4] <= marea * 0.7
    ]
    if not sup_cands:
        return None
    sx, sy, sw, sh, _, _ = sup_cands[0]
    pad = max(4, sh // 3)
    crop = gray[max(0, sy - pad):min(gray.shape[0], sy + sh + pad),
                max(0, sx - pad):min(gray.shape[1], sx + sw + pad)]
    if crop.size == 0:
        return None
    padded = _pad_white(cv2.resize(crop, None, fx=4.0, fy=4.0, interpolation=cv2.INTER_CUBIC), 16)
    try:
        txt = pytesseract.image_to_string(
            padded, config="--psm 10 -c tessedit_char_whitelist=23"
        ).strip()
        if txt in ("2", "3"):
            return txt
    except (RuntimeError, OSError):
        return None
    return None


def _sort_boxes_reading_order(boxes: list[OCRBox]) -> list[OCRBox]:
    if len(boxes) <= 1:
        return boxes
    heights = [max(1, b.xyxy[3] - b.xyxy[1]) for b in boxes]
    med_h = float(np.median(heights))
    items = [(0.5 * (b.xyxy[1] + b.xyxy[3]), b.xyxy[0], b) for b in boxes]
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
    return ordered


def _disable_rapidocr_info_logs() -> None:
    logging.getLogger("RapidOCR").setLevel(logging.ERROR)


def _erase_grid_lines(bgr: np.ndarray) -> np.ndarray:
    """Inpaint long horizontal & vertical table grid lines so full-table OCR sees crisp text."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 10)
    bw_h = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3)), iterations=1)
    bw_v = cv2.dilate(bw, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)), iterations=1)
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, w // 45), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(30, h // 45)))
    h_mask = cv2.morphologyEx(bw_h, cv2.MORPH_OPEN, hk)
    v_mask = cv2.morphologyEx(bw_v, cv2.MORPH_OPEN, vk)
    h_mask = cv2.morphologyEx(h_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
    v_mask = cv2.morphologyEx(v_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 25)))
    grid = cv2.bitwise_or(h_mask, v_mask)
    grid = cv2.dilate(grid, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)
    cleaned = bgr.copy()
    cleaned[grid > 0] = (255, 255, 255)
    return cleaned


class LocalOCREngine:
    """Strictly offline OCR wrapper backed by local RapidOCR ONNX models.

    Uses a SINGLE RapidOCR engine instance configured with local ONNX files and
    performs ONE full-table detection+recognition pass per table (10-20x faster
    than per-cell DBNet!) with targeted per-cell fallback for missed/ambiguous cells.
    """

    def __init__(self, models_dir: str | Path = DEFAULT_MODELS_DIR, num_threads: int = 2) -> None:
        _disable_rapidocr_info_logs()
        self.models_dir = Path(models_dir)
        det_path = self.models_dir / "ch_PP-OCRv5_det_mobile.onnx"
        cls_path = self.models_dir / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"
        rec_path = self.models_dir / "eslav_PP-OCRv5_rec_mobile.onnx"
        dict_path = self.models_dir / "ppocrv5_eslav_dict.txt"

        missing = [p for p in (det_path, cls_path, rec_path, dict_path) if not p.exists()]
        if missing:
            raise FileNotFoundError(
                "Missing local OCR model files (run scripts/download_models.py once while online):\n"
                + "\n".join(f"  - {p}" for p in missing)
            )

        os.environ.setdefault("OMP_NUM_THREADS", str(num_threads))
        cv2.setNumThreads(1)
        common_ort = {
            "EngineConfig.onnxruntime.intra_op_num_threads": num_threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
        # Single RapidOCR instance for det / cls / rec / full pipelines
        self._engine = RapidOCR(
            params={
                "Global.use_det": True,
                "Global.use_cls": False,
                "Global.use_rec": True,
                "Global.text_score": 0.25,
                "Det.model_path": str(det_path),
                "Det.limit_side_len": 2200,
                "Det.box_thresh": 0.45,
                "Det.unclip_ratio": 1.6,
                "Cls.model_path": str(cls_path),
                "Rec.model_path": str(rec_path),
                "Rec.rec_keys_path": str(dict_path),
                **common_ort,
            }
        )
        self._tess_ok = self._check_tesseract()
        # Optional secondary Cyrillic recognizer (metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx)
        # used strictly for high-precision engineering mark refinement (~10ms/cell).
        self._mark_rec = None
        v6_rec = self.models_dir / "cyr_PP-OCRv6_small_rec.onnx"
        v6_dict = self.models_dir / "ppocrv6_cyr_dict.txt"
        if v6_rec.exists() and v6_dict.exists():
            self._mark_rec = RapidOCR(
                params={
                    "Global.use_det": False,
                    "Global.use_cls": False,
                    "Global.use_rec": True,
                    "Global.text_score": 0.1,
                    "Det.model_path": str(det_path),
                    "Cls.model_path": str(cls_path),
                    "Rec.model_path": str(v6_rec),
                    "Rec.rec_keys_path": str(v6_dict),
                    "Rec.rec_img_shape": [3, 48, 640],
                    **common_ort,
                }
            )

    @staticmethod
    def _check_tesseract() -> bool:
        if pytesseract is None:
            return False
        try:
            _ = pytesseract.get_tesseract_version()
            return True
        except (OSError, RuntimeError):
            return False

    def detect_boxes(self, img: np.ndarray) -> list[np.ndarray]:
        bgr = _ensure_bgr(img)
        res = self._engine(bgr, use_det=True, use_cls=False, use_rec=False)
        if res is None or res.boxes is None:
            return []
        return [np.asarray(b, dtype=np.float32) for b in res.boxes]

    def classify_orientation(self, crop: np.ndarray) -> tuple[str, float]:
        bgr = _ensure_bgr(crop)
        res = self._engine(bgr, use_det=False, use_cls=True, use_rec=False)
        if res is None or not getattr(res, "cls_res", None):
            return ("0", 0.0)
        label, score = res.cls_res[0]
        return (str(label), float(score))

    def recognize_line(self, crop: np.ndarray) -> tuple[str, float]:
        bgr = _ensure_bgr(crop)
        res = self._engine(bgr, use_det=False, use_cls=False, use_rec=True)
        if res is None or not res.txts:
            return ("", 0.0)
        return (str(res.txts[0]).strip(), float(res.scores[0]))

    def detect_and_recognize(self, img: np.ndarray, pad: int = 16, erase_lines: bool = False) -> list[OCRBox]:
        src = _erase_grid_lines(_ensure_bgr(img)) if erase_lines else _ensure_bgr(img)
        bgr = _pad_white(src, pad) if pad > 0 else src
        res = self._engine(bgr, use_det=True, use_cls=False, use_rec=True)
        if res is None or res.boxes is None or res.txts is None:
            return []
        out: list[OCRBox] = []
        for box, txt, score in zip(res.boxes, res.txts, res.scores):
            b = np.asarray(box, dtype=np.float32) - float(pad)
            t = str(txt).strip()
            if t:
                out.append(OCRBox(box=b, text=t, score=float(score)))
        return _sort_boxes_reading_order(out)

    def _tesseract_cell(self, bgr: np.ndarray, mode: str) -> str:
        if not self._tess_ok or pytesseract is None:
            return ""
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
        up = _upscale_to_min_h(gray, target_h=96, max_scale=3.5)
        padded = _pad_white(up, 18)
        if mode == "numeric":
            cfg = "--psm 7 -c tessedit_char_whitelist=0123456789,./-–—"
            lang = "eng"
        elif mode == "unit":
            cfg = "--psm 7"
            lang = "rus+eng"
        else:
            cfg = "--psm 6"
            lang = "rus+eng"
        try:
            return pytesseract.image_to_string(padded, lang=lang, config=cfg).strip()
        except (OSError, RuntimeError):
            return ""

    def refine_cell(self, cell_img: np.ndarray, initial_text: str, initial_score: float, mode: str) -> tuple[str, float]:
        """Targeted refinement/fallback for a single cell (only called when empty or suspicious)."""
        if cell_img is None or cell_img.size == 0:
            return (initial_text, initial_score)
        inner = _trim_cell_borders(cell_img, margin=3)
        if inner.size == 0:
            return (initial_text, initial_score)
        bgr = _ensure_bgr(inner)

        # If full-table pass missed a cell that actually has ink, run tight crop rec / cell det+rec
        if not initial_text:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            bbox = _tight_ink_bbox(gray, thresh=195)
            if bbox is None:
                return ("", 0.0)
            x1, y1, x2, y2 = bbox
            bw, bh = x2 - x1, y2 - y1
            if bw < 2 or bh < 2 or (bw / max(1, bh) > 18.0 and bh < 10):
                return ("", 0.0)
            tight = _pad_white(_upscale_to_min_h(bgr[y1:y2, x1:x2], target_h=48, max_scale=3.5), 10)
            t, s = self.recognize_line(tight)
            if t and s >= 0.40:
                initial_text, initial_score = t, s
            elif bh >= 36:
                boxes = self.detect_and_recognize(_upscale_to_min_h(bgr, target_h=72, max_scale=2.5), pad=18)
                if boxes:
                    initial_text = " ".join(b.text for b in boxes).strip()
                    initial_score = float(np.mean([b.score for b in boxes]))

        if not initial_text:
            if mode in ("numeric", "unit"):
                tt = self._tesseract_cell(bgr, mode)
                if tt:
                    return (tt, 0.50)
            return ("", 0.0)

        if mode == "numeric":
            cleaned = initial_text.replace(" ", "")
            if initial_score < 0.80 or not re.fullmatch(r"[\d,./\-–—]+", cleaned):
                tt = self._tesseract_cell(bgr, "numeric").replace(" ", "")
                if tt and re.fullmatch(r"[\d,./\-–—]+", tt):
                    if not re.search(r"\d", cleaned) or not re.fullmatch(r"[\d,./\-–—]+", cleaned):
                        return (tt, 0.72)

        elif mode == "unit":
            base_check = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]+", "", initial_text).lower()
            if base_check in ("м", "m") and "/" not in initial_text:
                # Tight-cropped upscaled 4x rec_only catches touching italic superscripts (м² / м³ / M$)
                # Trim extra border margin so residual 1px ruling lines never inflate glyph bbox
                unit_inner = _trim_cell_borders(cell_img, margin=5)
                if unit_inner.size == 0:
                    unit_inner = bgr
                gray = cv2.cvtColor(unit_inner, cv2.COLOR_BGR2GRAY) if unit_inner.ndim == 3 else unit_inner
                # Clear thin residual edge strips (<= 2px) that span > 60% of width/height
                uh, uw = gray.shape
                if uh > 12 and uw > 12:
                    g_clean = gray.copy()
                    for yy in (0, 1, uh - 2, uh - 1):
                        if np.mean(g_clean[yy, :] < 180) > 0.60:
                            g_clean[yy, :] = 255
                    for xx in (0, 1, uw - 2, uw - 1):
                        if np.mean(g_clean[:, xx] < 180) > 0.60:
                            g_clean[:, xx] = 255
                else:
                    g_clean = gray
                bbox = _tight_ink_bbox(g_clean, thresh=195)
                if bbox is not None:
                    gx1, gy1, gx2, gy2 = bbox
                    pad_g = 2
                    glyph = g_clean[
                        max(0, gy1 - pad_g):min(g_clean.shape[0], gy2 + pad_g),
                        max(0, gx1 - pad_g):min(g_clean.shape[1], gx2 + pad_g),
                    ]
                    if glyph.size > 0 and glyph.shape[0] <= 48 and glyph.shape[1] <= 64:
                        fg = _pad_white(
                            cv2.resize(glyph, None, fx=4.0, fy=4.0, interpolation=cv2.INTER_CUBIC), 16
                        )
                        rt, rs = self.recognize_line(fg)
                        rt_clean = re.sub(r"[^A-Za-zА-Яа-яЁё0-9²³]+", "", rt).lower()
                        if rs >= 0.45 and re.fullmatch(r"[мm][2²]", rt_clean):
                            return ("м2", max(initial_score, rs))
                        if rs >= 0.45 and re.fullmatch(r"[мm][3³вbз]", rt_clean):
                            return ("м3", max(initial_score, rs))
                sup = _detect_superscript_digit(bgr, self._tess_ok)
                if sup in ("2", "3"):
                    return (f"м{sup}", max(initial_score, 0.75))

        elif mode == "mark" and initial_score < 0.78:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            norm = cv2.cvtColor(_normalize_contrast(gray), cv2.COLOR_GRAY2BGR)
            boxes = self.detect_and_recognize(_upscale_to_min_h(norm, 72, 2.5), pad=20)
            if boxes:
                t2 = " ".join(b.text for b in boxes).strip()
                s2 = float(np.mean([b.score for b in boxes]))
                if s2 > initial_score + 0.05:
                    return (t2, s2)

        return (initial_text, initial_score)

    def refine_mark_with_secondary(
        self, cell_img: np.ndarray, initial_text: str, initial_score: float
    ) -> tuple[str, float]:
        """Cross-check a single-line engineering mark cell with PP-OCRv6 Cyrillic rec.

        Only replaces ``initial_text`` when the secondary recognizer is confident (>= 0.90),
        preserves digit structure (or compact length when adding Cyrillic), and does not
        risk corrupting international/Belarusian Latin standards (BY/EN/ISO/IEC/DIN).
        """
        if self._mark_rec is None or not initial_text or cell_img is None or cell_img.size == 0:
            return (initial_text, initial_score)
        if re.search(r"\b(?:BY|EN|ISO|IEC|DIN)\b", initial_text):
            return (initial_text, initial_score)
        inner = _trim_cell_borders(cell_img, margin=4)
        if inner.size == 0:
            return (initial_text, initial_score)
        bgr = _ensure_bgr(inner)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        bbox = _tight_ink_bbox(gray, thresh=195)
        if bbox is None:
            return (initial_text, initial_score)
        x1, y1, x2, y2 = bbox
        # Skip tall multi-line crops so single-line rec_only never drops a line
        if (y2 - y1) < 8 or (x2 - x1) < 8 or (y2 - y1) > 52:
            return (initial_text, initial_score)
        tight = _pad_white(
            bgr[max(0, y1 - 3):min(bgr.shape[0], y2 + 3), max(0, x1 - 3):min(bgr.shape[1], x2 + 3)],
            10,
        )
        res = self._mark_rec(tight, use_det=False, use_cls=False, use_rec=True)
        if res is None or not res.txts:
            return (initial_text, initial_score)
        t6 = str(res.txts[0]).strip()
        s6 = float(res.scores[0])
        if not t6 or s6 < 0.90:
            return (initial_text, initial_score)
        # Ensure uniquely Latin tokens (e.g. DF, IP, UV, LG) are never dropped/Cyrillicized
        uniq_lat = set("DFGIJLNQRSUVWZdfgijlnqrsuvwz")
        lat5 = sorted(tok for tok in re.findall(r"[A-Za-z]+", initial_text) if any(c in uniq_lat for c in tok))
        lat6 = sorted(tok for tok in re.findall(r"[A-Za-z]+", t6) if any(c in uniq_lat for c in tok))
        if lat5 and lat5 != lat6:
            return (initial_text, initial_score)
        cyr5 = sum(1 for c in initial_text if "\u0400" <= c <= "\u04ff")
        cyr6 = sum(1 for c in t6 if "\u0400" <= c <= "\u04ff")
        dig5 = re.sub(r"\D", "", initial_text)
        dig6 = re.sub(r"\D", "", t6)
        len5 = len(re.sub(r"\s+", "", initial_text))
        len6 = len(re.sub(r"\s+", "", t6))
        if dig6 == dig5 and (cyr6 > cyr5 or s6 >= initial_score + 0.05):
            return (t6, s6)
        # Allow len-preserving Cyrillic upgrade ONLY when no digit changes to another digit
        # and every digit<->letter substitution is adjacent to a letter (e.g. 'М3В' -> 'МЗВ',
        # 'P310' -> 'ПЭ10'), NEVER silently altering numeric decimals like '(1,5)' -> '(1,3)'.
        if len6 == len5 and cyr6 > cyr5 and s6 >= 0.92:
            c5 = re.sub(r"\s+", "", initial_text)
            c6 = re.sub(r"\s+", "", t6)
            unsafe_digit_change = False
            for idx, (a, b) in enumerate(zip(c5, c6)):
                if a != b and (a.isdigit() or b.isdigit()):
                    if a.isdigit() and b.isdigit():
                        unsafe_digit_change = True
                        break
                    left_is_alpha = idx > 0 and c5[idx - 1].isalpha()
                    right_is_alpha = idx + 1 < len(c5) and c5[idx + 1].isalpha()
                    if not (left_is_alpha or right_is_alpha):
                        unsafe_digit_change = True
                        break
            if not unsafe_digit_change:
                return (t6, s6)
        return (initial_text, initial_score)
