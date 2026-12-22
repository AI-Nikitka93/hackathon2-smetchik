"""Offline deterministic local OCR engine (RapidOCR ONNX + optional Tesseract backup)."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None

from rapidocr import RapidOCR
from rapidocr.ch_ppocr_rec import TextRecInput, TextRecognizer

from .memory import DEFAULT_PROFILE, MemoryProfile, resolve_memory_profile
from .paths import get_models_dir, is_frozen

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_DIR = get_models_dir()

MODEL_SHA256 = {
    "ch_PP-OCRv5_det_mobile.onnx": "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae",
    "eslav_PP-OCRv5_rec_mobile.onnx": "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab",
    "ppocrv5_eslav_dict.txt": "3e95f1581557162870cacdba5af91a4c6be2890710d395b0c3c7578e7ee5e6eb",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    "cyr_PP-OCRv6_small_rec.onnx": "2a65cb1e61be839195045783d6d85413374232cbaa7c9713a0c163c0ebf76e53",
    "ppocrv6_cyr_dict.txt": "db40aa52ceb112055be80c694afdf655d5d2c4f7873704524cc16a447ca913ba",
    "PP-LCNet_x1_0_doc_ori.onnx": "af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92",
}

_DOC_ORI_LABELS = (0, 90, 180, 270)
_DOC_ORI_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_DOC_ORI_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_model_sha256(path: Path) -> None:
    expected = MODEL_SHA256.get(path.name)
    if expected is None:
        raise ValueError(f"Model file has no pinned SHA-256 checksum: {path.name}")
    got = _sha256_file(path)
    if got != expected:
        raise ValueError(
            f"Model SHA-256 mismatch for {path.name}: expected {expected}, got {got}. "
            "Re-run scripts/download_models.py to restore verified model files."
        )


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


def _classify_sup_crop(
    crop_gray: np.ndarray,
    tess_ok: bool,
    recognize_fn=None,
    min_score: float = 0.65,
) -> str | None:
    if crop_gray.size == 0:
        return None
    padded_g = _pad_white(cv2.resize(crop_gray, None, fx=4.0, fy=4.0, interpolation=cv2.INTER_CUBIC), 16)
    if recognize_fn is not None:
        rt, rs = recognize_fn(cv2.cvtColor(padded_g, cv2.COLOR_GRAY2BGR))
        rt_s = str(rt).strip()
        m_sup = re.fullmatch(r"[1lI|/\\]?([23])", rt_s)
        if m_sup and float(rs) >= min_score:
            return m_sup.group(1)
    if tess_ok and pytesseract is not None:
        try:
            txt = pytesseract.image_to_string(
                padded_g, config="--psm 10 -c tessedit_char_whitelist=23"
            ).strip()
            if txt in ("2", "3"):
                return txt
        except (RuntimeError, OSError):
            return None
    return None


def _detect_superscript_digit(inner_bgr: np.ndarray, tess_ok: bool, recognize_fn=None) -> str | None:
    """Detect geometric superscript '2' or '3' to the right of a base 'м' in a unit cell.

    Works purely offline via isolated connected-component RapidOCR recognition (no Tesseract
    required), with an optional Tesseract fallback when ``tess_ok`` is True. Also handles
    italic touching superscripts where the right leg of 'м' meets the raised digit.
    """
    if recognize_fn is None and (not tess_ok or pytesseract is None):
        return None
    gray = cv2.cvtColor(inner_bgr, cv2.COLOR_BGR2GRAY) if inner_bgr.ndim == 3 else inner_bgr
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    num, labels, stats, centroids = cv2.connectedComponentsWithStats(bw, connectivity=8)
    comps = []
    for i in range(1, num):
        x, y, w, h, area = stats[i]
        if area < 8 or h < 4 or w < 3:
            continue
        comps.append((i, int(x), int(y), int(w), int(h), int(area), float(centroids[i][1])))
    if not comps:
        return None
    main = max(comps, key=lambda c: c[5])
    _, mx, my, mw, mh, marea, _ = main

    # Case A: Detached superscript component to the upper-right of the main glyph
    sup_cands = [
        c for c in comps
        if c[1] >= mx + mw * 0.55
        and c[4] <= mh * 0.72
        and (c[2] + c[4] * 0.5) <= my + mh * 0.55
        and 10 <= c[5] <= marea * 0.70
    ]
    if sup_cands:
        # Prefer the largest valid superscript component, breaking ties by proximity to main right edge
        sup_cands.sort(key=lambda c: (-c[5], abs(c[1] - (mx + mw))))
        ci, sx, sy, sw, sh, _, _ = sup_cands[0]
        # Isolate ONLY the superscript component on clean white background (no adjacent '/' bleed)
        mask = labels[sy:sy + sh, sx:sx + sw] == ci
        iso = np.full((sh, sw), 255, dtype=np.uint8)
        iso[mask] = gray[sy:sy + sh, sx:sx + sw][mask]
        res = _classify_sup_crop(iso, tess_ok, recognize_fn=recognize_fn, min_score=0.65)
        if res in ("2", "3"):
            return res

    # Case B: Touching italic superscript (1 connected component with upper-right overhang)
    if not sup_cands and mw >= 14 and mh >= 12 and mw / float(mh) >= 1.12:
        low_y1 = my + int(mh * 0.68)
        lower_band = bw[low_y1:my + mh, mx:mx + mw]
        ink_cols = np.where(np.any(lower_band > 0, axis=0))[0]
        if len(ink_cols) > 0:
            x_leg = int(ink_cols.max())
            # Include 1px of the leg-superscript junction so the left curve of 2/3 is not clipped
            ov_x1 = max(mx, mx + x_leg - 1)
            ov_x2 = mx + mw
            ov_y1 = my
            ov_y2 = low_y1
            if (ov_x2 - ov_x1) >= 4 and int((bw[ov_y1:ov_y2, ov_x1:ov_x2] > 0).sum()) >= 10:
                ov_crop = gray[ov_y1:ov_y2, ov_x1:ov_x2]
                res = _classify_sup_crop(ov_crop, tess_ok, recognize_fn=recognize_fn, min_score=0.60)
                if res in ("2", "3"):
                    return res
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
    h_len = max(40, min(140, w // 25))
    v_len = max(45, min(140, h // 10))
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len))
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

    def __init__(
        self,
        models_dir: str | Path = DEFAULT_MODELS_DIR,
        num_threads: int = 1,
        use_tesseract: bool = False,
        backend: str = "onnxruntime",
        low_mem: bool | str = False,
    ) -> None:
        _disable_rapidocr_info_logs()
        if backend not in ("onnxruntime", "openvino"):
            raise ValueError(f"Unsupported OCR backend: {backend!r} (expected 'onnxruntime' or 'openvino')")
        self.backend = backend
        self.models_dir = Path(models_dir)
        self.mem_profile: MemoryProfile = (
            resolve_memory_profile(low_mem)
            if isinstance(low_mem, str) or low_mem
            else DEFAULT_PROFILE
        )
        det_path = self.models_dir / "ch_PP-OCRv5_det_mobile.onnx"
        cls_path = self.models_dir / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"
        rec_path = self.models_dir / "eslav_PP-OCRv5_rec_mobile.onnx"
        dict_path = self.models_dir / "ppocrv5_eslav_dict.txt"

        missing = [p for p in (det_path, cls_path, rec_path, dict_path) if not p.exists()]
        if missing:
            hint = (
                "Reinstall Smetchik or restore the bundled models folder"
                if is_frozen()
                else "run scripts/download_models.py once while online"
            )
            raise FileNotFoundError(
                f"Missing local OCR model files ({hint}):\n"
                + "\n".join(f"  - {p}" for p in missing)
            )
        for req_path in (det_path, cls_path, rec_path, dict_path):
            _verify_model_sha256(req_path)

        os.environ.setdefault("OMP_NUM_THREADS", str(num_threads))
        cv2.setNumThreads(1)
        if backend == "openvino":
            try:
                import openvino  # noqa: F401
            except ImportError as exc:
                raise RuntimeError(
                    "OpenVINO backend requested, but 'openvino' is not installed. "
                    "Install optional accelerator via: pip install -r requirements-openvino.txt"
                ) from exc
            from rapidocr.utils.typings import EngineType

            eng_params: dict[str, object] = {
                "Det.engine_type": EngineType.OPENVINO,
                "Cls.engine_type": EngineType.OPENVINO,
                "Rec.engine_type": EngineType.OPENVINO,
                "EngineConfig.openvino.inference_num_threads": num_threads,
            }
        else:
            eng_params = {
                "EngineConfig.onnxruntime.intra_op_num_threads": num_threads,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            }
        det_limit = int(self.mem_profile.det_limit_side_len)
        rec_batch = int(self.mem_profile.rec_batch_num)
        # Single RapidOCR instance for det / cls / rec / full pipelines
        self._engine = RapidOCR(
            params={
                "Global.log_level": "error",
                "Global.use_det": True,
                "Global.use_cls": False,
                "Global.use_rec": True,
                "Global.text_score": 0.25,
                "Global.max_side_len": det_limit,
                "Det.model_path": str(det_path),
                "Det.limit_type": "max",
                "Det.limit_side_len": det_limit,
                "Det.box_thresh": 0.45,
                "Det.unclip_ratio": 1.6,
                "Cls.model_path": str(cls_path),
                "Rec.model_path": str(rec_path),
                "Rec.rec_keys_path": str(dict_path),
                "Rec.rec_batch_num": rec_batch,
                **eng_params,
            }
        )
        # Enforce limit_side_len/rec_batch_num directly on live detector/recognizer objects as well
        if hasattr(self._engine, "text_det"):
            td = self._engine.text_det
            if hasattr(td, "limit_side_len"):
                td.limit_side_len = det_limit
            if hasattr(td, "pre_process") and hasattr(td.pre_process, "limit_side_len"):
                td.pre_process.limit_side_len = det_limit
        if hasattr(self._engine, "text_rec") and hasattr(self._engine.text_rec, "rec_batch_num"):
            self._engine.text_rec.rec_batch_num = rec_batch
        _disable_rapidocr_info_logs()
        self._tess_ok = self._check_tesseract() if use_tesseract else False
        # Fast page-level orientation classifier (PP-LCNet_x1_0_doc_ori.onnx, ~7ms/page vs ~1.2s heuristic)
        self._doc_ori_sess = None
        self._doc_ori_input = ""
        ori_path = self.models_dir / "PP-LCNet_x1_0_doc_ori.onnx"
        if ori_path.exists():
            _verify_model_sha256(ori_path)
            import onnxruntime as ort

            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, int(num_threads))
            so.inter_op_num_threads = 1
            so.log_severity_level = 3
            self._doc_ori_sess = ort.InferenceSession(
                str(ori_path), sess_options=so, providers=["CPUExecutionProvider"]
            )
            self._doc_ori_input = self._doc_ori_sess.get_inputs()[0].name
        # Optional secondary Cyrillic recognizer (metrika-labs/PP-OCRv6_small_rec_cyrillic_onnx)
        # used strictly for high-precision engineering mark refinement (~10ms/cell).
        # Build TextRecognizer directly to avoid loading duplicate det/cls ONNX sessions.
        self._mark_rec: TextRecognizer | None = None
        v6_rec = self.models_dir / "cyr_PP-OCRv6_small_rec.onnx"
        v6_dict = self.models_dir / "ppocrv6_cyr_dict.txt"
        if v6_rec.exists() and v6_dict.exists():
            _verify_model_sha256(v6_rec)
            _verify_model_sha256(v6_dict)
            rec_cfg = deepcopy(self._engine.cfg.Rec)
            if "engine_cfg" not in rec_cfg and "EngineConfig" in self._engine.cfg:
                eng_key = getattr(rec_cfg.engine_type, "value", str(rec_cfg.engine_type))
                rec_cfg.engine_cfg = deepcopy(self._engine.cfg.EngineConfig[eng_key])
            if "font_path" not in rec_cfg and "Global" in self._engine.cfg and "font_path" in self._engine.cfg.Global:
                rec_cfg.font_path = self._engine.cfg.Global.font_path
            if "model_root_dir" not in rec_cfg and "Global" in self._engine.cfg and "model_root_dir" in self._engine.cfg.Global:
                rec_cfg.model_root_dir = self._engine.cfg.Global.model_root_dir
            rec_cfg.model_path = str(v6_rec)
            rec_cfg.rec_keys_path = str(v6_dict)
            rec_cfg.rec_img_shape = [3, 48, 640]
            self._mark_rec = TextRecognizer(rec_cfg)
            _disable_rapidocr_info_logs()
        else:
            print(
                f"Warning: secondary mark recognizer files missing in {self.models_dir}; "
                "continuing with primary PP-OCRv5 only.",
                file=sys.stderr,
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

    def classify_page_orientation(self, img: np.ndarray) -> tuple[int, float] | None:
        """Predict clockwise correction angle (0/90/180/270) and probability via PP-LCNet_x1_0_doc_ori."""
        if self._doc_ori_sess is None or img is None or img.size == 0:
            return None
        bgr = _ensure_bgr(img)
        h, w = bgr.shape[:2]
        if h <= 0 or w <= 0:
            return None
        scale = 256.0 / float(min(h, w))
        nw = max(224, int(round(w * scale)))
        nh = max(224, int(round(h * scale)))
        resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        y0 = (nh - 224) // 2
        x0 = (nw - 224) // 2
        crop = resized[y0 : y0 + 224, x0 : x0 + 224]
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
        chw = np.transpose((rgb - _DOC_ORI_MEAN) / _DOC_ORI_STD, (2, 0, 1))[None, :, :, :]
        probs = np.asarray(self._doc_ori_sess.run(None, {self._doc_ori_input: chw})[0][0], dtype=np.float32)
        if probs.size != 4 or not bool(np.isfinite(probs).all()):
            return None
        idx = int(np.argmax(probs))
        detected_cw = _DOC_ORI_LABELS[idx]
        # Model reports current clockwise orientation -> rotate (360 - angle) % 360 CW to make upright
        return ((360 - detected_cw) % 360, float(probs[idx]))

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
        scale = 1.0
        # Upscale full tables modestly so thin italic CAD glyphs stay crisp for DBNet
        # without ever exploding thin single-cell/header strips to dozens of megapixels.
        sh, sw = src.shape[:2]
        max_up = float(self.mem_profile.table_upscale_max)
        det_lim = float(self.mem_profile.det_limit_side_len)
        if erase_lines and max_up > 1.05 and min(sh, sw) >= 400 and min(sh, sw) < 2200:
            scale = min(max_up, 2200.0 / float(min(sh, sw)), det_lim / float(max(sh, sw)))
            if scale > 1.05:
                src = cv2.resize(src, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
            else:
                scale = 1.0
        bgr = _pad_white(src, pad) if pad > 0 else src
        res = self._engine(bgr, use_det=True, use_cls=False, use_rec=True)
        if res is None or res.boxes is None or res.txts is None:
            return []
        out: list[OCRBox] = []
        for box, txt, score in zip(res.boxes, res.txts, res.scores):
            b = (np.asarray(box, dtype=np.float32) - float(pad)) / float(scale)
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
            if bw < 2 or bh < 2 or (bw / max(1, bh) > 12.0 and bh < 14):
                return ("", 0.0)
            tight_gray = gray[y1:y2, x1:x2]
            ink_pixels = int((tight_gray < 195).sum())
            tight = _pad_white(_upscale_to_min_h(bgr[y1:y2, x1:x2], target_h=48, max_scale=3.5), 10)
            t, s = self.recognize_line(tight)
            if t and s >= 0.40:
                initial_text, initial_score = t, s
            elif bh >= 36:
                if mode == "mark":
                    if ink_pixels < 40:
                        return ("", 0.0)
                    num_c, _, stats_c, _ = cv2.connectedComponentsWithStats(
                        (tight_gray < 195).astype(np.uint8), connectivity=8
                    )
                    valid_comps = 0
                    for ci in range(1, num_c):
                        cw_c = int(stats_c[ci, cv2.CC_STAT_WIDTH])
                        ch_c = int(stats_c[ci, cv2.CC_STAT_HEIGHT])
                        area_c = int(stats_c[ci, cv2.CC_STAT_AREA])
                        if ch_c >= 8 and area_c >= 10 and (cw_c / max(1, ch_c)) < 8.0:
                            valid_comps += 1
                    if valid_comps < 2:
                        return ("", 0.0)
                if ink_pixels >= 30:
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
            is_malformed = (
                not re.search(r"\d", cleaned)
                or cleaned.endswith((",", "."))
                or cleaned.startswith((",", "."))
            )
            if is_malformed:
                padded = cv2.copyMakeBorder(
                    bgr, 14, 14, 24, 24, cv2.BORDER_CONSTANT, value=(255, 255, 255)
                )
                p_txt, p_score = self.recognize_line(padded)
                p_clean = (p_txt or "").replace(" ", "")
                if (
                    p_clean
                    and p_score >= 0.45
                    and re.fullmatch(r"[\d,./\-–—]+", p_clean)
                    and re.search(r"\d", p_clean)
                    and not p_clean.endswith((",", "."))
                    and not p_clean.startswith((",", "."))
                ):
                    return (p_txt.strip(), float(p_score))
            if initial_score < 0.80 or not re.fullmatch(r"[\d,./\-–—]+", cleaned):
                tt = self._tesseract_cell(bgr, "numeric").replace(" ", "")
                if tt and re.fullmatch(r"[\d,./\-–—]+", tt):
                    if not re.search(r"\d", cleaned) or not re.fullmatch(r"[\d,./\-–—]+", cleaned):
                        return (tt, 0.72)

        elif mode == "unit":
            base_check = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]+", "", initial_text).lower()
            if "/" in initial_text:
                parts = initial_text.split("/")
                last_clean = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]+", "", parts[-1]).lower()
                if last_clean in ("м", "m"):
                    # Restrict superscript search to the right half after the '/' separator
                    # so glyphs from the left unit (e.g. 'шт') can never be chosen as `main`.
                    w_bgr = bgr.shape[1]
                    right_crop = bgr[:, int(w_bgr * 0.52):] if w_bgr >= 24 else bgr
                    sup = _detect_superscript_digit(right_crop, self._tess_ok, recognize_fn=self.recognize_line)
                    if sup in ("2", "3"):
                        parts[-1] = f"м{sup}"
                        return ("/".join(parts), max(initial_score, 0.75))
            if (base_check in ("м", "m", "мр", "mp") and "/" not in initial_text) or (
                initial_score < 0.80 and len(base_check) <= 6 and "/" not in initial_text
            ):
                # Tight-cropped upscaled rec_only catches touching italic superscripts (м² / м³ / M$)
                # and low-confidence short unit OCR artifacts (e.g. 'MP', 'км.р')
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
                    if (
                        glyph.size > 0
                        and glyph.shape[0] <= max(48, int(uh * 0.92))
                        and glyph.shape[1] <= max(64, int(uw * 0.85))
                    ):
                        scale_g = min(4.0, max(2.0, 140.0 / max(12.0, float(glyph.shape[0]))))
                        fg = _pad_white(
                            cv2.resize(glyph, None, fx=scale_g, fy=scale_g, interpolation=cv2.INTER_CUBIC), 16
                        )
                        rt, rs = self.recognize_line(fg)
                        rt_clean = re.sub(r"[^A-Za-zА-Яа-яЁё0-9²³]+", "", rt).lower()
                        if rs >= 0.45 and re.fullmatch(r"[мm][2²]", rt_clean):
                            return ("м2", max(initial_score, rs))
                        if rs >= 0.45 and re.fullmatch(r"[мm][3³вbз]", rt_clean):
                            return ("м3", max(initial_score, rs))
                        if (
                            self._mark_rec is not None
                            and initial_score < 0.80
                            and base_check not in ("м", "m", "мр", "mp")
                        ):
                            r6 = self._mark_rec(TextRecInput(img=[cv2.cvtColor(fg, cv2.COLOR_GRAY2BGR)]))
                            if r6 is not None and r6.txts:
                                t6 = str(r6.txts[0]).strip()
                                s6 = float(r6.scores[0])
                                if s6 >= 0.90 and s6 >= initial_score + 0.10 and len(re.sub(r"\s+", "", t6)) >= 2:
                                    return (t6, s6)
                sup = _detect_superscript_digit(bgr, self._tess_ok, recognize_fn=self.recognize_line)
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
        # Skip tall or multi-line crops so single-line rec_only never drops a line
        bw_m, bh_m = x2 - x1, y2 - y1
        max_single_h = min(96, max(64, int(bgr.shape[0] * 0.78)))
        if bh_m < 8 or bw_m < 8 or bh_m > max_single_h:
            return (initial_text, initial_score)
        row_has_ink = np.sum(gray[y1:y2, x1:x2] < 195, axis=1) >= max(2, int(bw_m * 0.01))
        bands = 0
        in_band = False
        band_len = 0
        gap_len = 0
        for has_ink_row in row_has_ink:
            if has_ink_row:
                if not in_band:
                    in_band = True
                    band_len = 1
                else:
                    band_len += 1
                gap_len = 0
            elif in_band:
                gap_len += 1
                if gap_len >= 4:
                    if band_len >= 8:
                        bands += 1
                    in_band = False
                    band_len = 0
        if in_band and band_len >= 8:
            bands += 1
        if bands >= 2:
            return (initial_text, initial_score)
        tight = _pad_white(
            bgr[max(0, y1 - 3):min(bgr.shape[0], y2 + 3), max(0, x1 - 3):min(bgr.shape[1], x2 + 3)],
            10,
        )
        res = self._mark_rec(TextRecInput(img=[tight]))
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

    def _pen_strength_and_mask(self, bgr: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        s, v = hsv[:, :, 1], hsv[:, :, 2]
        b = bgr[:, :, 0].astype(np.int16)
        g = bgr[:, :, 1].astype(np.int16)
        r = bgr[:, :, 2].astype(np.int16)
        blue_str = np.clip(b - np.maximum(r, g - 15), 0, 255).astype(np.uint8)
        red_str = np.clip(r - np.maximum(b, g + 10), 0, 255).astype(np.uint8)
        pen_str = np.maximum(blue_str, red_str)
        pen_mask = (s >= 42) & (v <= 225) & (pen_str >= 20)
        return pen_str, pen_mask, s

    def _ocr_colored_strip(self, strip_bgr: np.ndarray, scale: float = 2.5) -> tuple[str, float] | None:
        if strip_bgr is None or strip_bgr.size == 0:
            return None
        pen_str, _pen_mask, s = self._pen_strength_and_mask(strip_bgr)
        inv = np.clip(255.0 - pen_str.astype(np.float32) * 3.5, 0, 255).astype(np.uint8)
        inv[s < 30] = 255
        ys, xs = np.where(inv < 210)
        if len(ys) < 40:
            return None
        y1, y2 = max(0, int(ys.min()) - 2), min(inv.shape[0], int(ys.max()) + 3)
        x1, x2 = max(0, int(xs.min()) - 2), min(inv.shape[1], int(xs.max()) + 3)
        if (x2 - x1) < 12 or (y2 - y1) < 8:
            return None
        sub = inv[y1:y2, x1:x2]
        up = cv2.resize(sub, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        up = _pad_white(up, 16)
        up_bgr = cv2.cvtColor(up, cv2.COLOR_GRAY2BGR)

        def _clean_strip_txt(val: str) -> str:
            return re.sub(r"^[\-–—_•·\s]+|[\-–—_•·\s]+$", "", val or "").strip()

        def _has_alnum(val: str) -> bool:
            return sum(ch.isalnum() for ch in val) >= 2

        t5, s5 = self.recognize_line(up_bgr)
        t5 = _clean_strip_txt(t5)
        t6, s6 = "", 0.0
        if self._mark_rec is not None:
            r6 = self._mark_rec(TextRecInput(img=[up_bgr]))
            if r6 is not None and r6.txts:
                t6 = _clean_strip_txt(str(r6.txts[0]))
                s6 = float(r6.scores[0])

        cands: list[tuple[str, float]] = []
        if len(t6) >= 3 and _has_alnum(t6) and s6 >= 0.65 and s6 >= s5 - 0.08:
            return (t6, s6)
        if len(t5) >= 3 and _has_alnum(t5) and s5 >= 0.60:
            cands.append((t5, s5))
        if len(t6) >= 3 and _has_alnum(t6) and s6 >= 0.60:
            cands.append((t6, s6))
        if not cands:
            return None
        return max(cands, key=lambda kv: kv[1])

    def extract_colored_handwritten_correction(
        self,
        cell_img: np.ndarray,
        adjacent_img: np.ndarray | None = None,
        top_extra: int = 0,
    ) -> tuple[str, float] | None:
        """Separate blue/red handwritten correction when printed black mark text is struck through.

        Returns ``None`` immediately on grayscale / B&W scans (zero impact on standard PDFs).
        """
        if cell_img is None or cell_img.size == 0:
            return None
        bgr = _ensure_bgr(cell_img)
        h, w = bgr.shape[:2]
        if h < 12 or w < 24:
            return None
        _pen_str, pen_mask, s = self._pen_strength_and_mask(bgr)
        if int(pen_mask.sum()) < 80:
            return None

        v = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)[:, :, 2]
        black_mask = (v <= 150) & (s < 40)
        y_start = min(top_extra + 3, max(0, h - 1))
        bk_rows = np.where(black_mask[y_start:].sum(axis=1) >= max(12, int(w * 0.05)))[0] + y_start
        if len(bk_rows) < 4:
            return None
        bk_y1, bk_y2 = int(bk_rows.min()), int(bk_rows.max())

        kh = max(22, int(w * 0.22))
        h_line = cv2.morphologyEx(
            pen_mask.astype(np.uint8) * 255,
            cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_RECT, (kh, 2)),
        )
        has_h_strike = int((h_line[max(0, bk_y1 - 2):min(h, bk_y2 + 3)] > 0).sum()) >= kh
        band_pen = pen_mask[bk_y1:bk_y2 + 1, :]
        band_pen_rows = band_pen.sum(axis=1)
        overlap_rows = int((band_pen_rows >= 10).sum())
        peak_overlap = int(band_pen_rows.max()) if len(band_pen_rows) else 0
        band_pen_px = int(band_pen.sum())
        band_pen_cols = np.where(band_pen.any(axis=0))[0]
        pen_x_span = int(band_pen_cols[-1] - band_pen_cols[0]) if len(band_pen_cols) >= 2 else 0
        has_diag_strike = (
            overlap_rows >= max(6, int((bk_y2 - bk_y1 + 1) * 0.45))
            and band_pen_px >= 180
            and pen_x_span >= max(28, int(w * 0.20))
        )
        is_struck = (
            has_h_strike
            or has_diag_strike
            or (overlap_rows >= 4 and peak_overlap >= max(35, int(w * 0.16)))
        )
        if not is_struck:
            return None

        above_mask = pen_mask[:bk_y1, :]
        below_mask = pen_mask[bk_y2 + 1:, :]
        above_px = int(above_mask.sum())
        below_px = int(below_mask.sum())
        if max(above_px, below_px) >= 120:
            strip = bgr[:bk_y1, :] if above_px >= below_px else bgr[bk_y2 + 1:, :]
            res = self._ocr_colored_strip(strip, scale=2.5)
            if res is not None:
                return res

        if adjacent_img is not None and adjacent_img.size > 0:
            adj_bgr = _ensure_bgr(adjacent_img)
            _adj_str, adj_pen_mask, adj_s = self._pen_strength_and_mask(adj_bgr)
            adj_pen_px = int(adj_pen_mask.sum())
            if adj_pen_px >= 120:
                adj_v = cv2.cvtColor(adj_bgr, cv2.COLOR_BGR2HSV)[:, :, 2]
                adj_black_px = int(((adj_v <= 150) & (adj_s < 40)).sum())
                if adj_black_px < adj_pen_px * 0.8:
                    res = self._ocr_colored_strip(adj_bgr, scale=2.5)
                    if res is not None and res[1] >= 0.70:
                        return res
        return None

    def extract_colored_numeric_correction(self, cell_img: np.ndarray) -> tuple[str, float] | None:
        """Read a blue/red handwritten replacement number written beside a struck-through printed number.

        Returns ``None`` immediately on grayscale / B&W cells (zero impact on clean scans).
        """
        if cell_img is None or cell_img.size == 0:
            return None
        inner = _trim_cell_borders(cell_img, margin=4)
        if inner.size == 0:
            return None
        bgr = _ensure_bgr(inner)
        h, w = bgr.shape[:2]
        if h < 12 or w < 16:
            return None
        _pen_str, pen_mask, s = self._pen_strength_and_mask(bgr)
        pen_px = int(pen_mask.sum())
        if pen_px < 80 or pen_px > int(h * w * 0.22):
            return None

        v = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)[:, :, 2]
        bk_mask = (v <= 150) & (s < 40)
        bk_px = int(bk_mask.sum())
        if bk_px < 60 or pen_px > bk_px * 12:
            return None
        bk_ys, bk_xs = np.where(bk_mask)
        bk_y1, bk_y2 = int(bk_ys.min()), int(bk_ys.max())
        bk_x1, bk_x2 = int(bk_xs.min()), int(bk_xs.max())
        bk_w = max(1, bk_x2 - bk_x1 + 1)
        pen_on_bk = pen_mask[bk_y1:bk_y2 + 1, bk_x1:bk_x2 + 1]
        kh_num = max(12, int(bk_w * 0.45))
        h_strike_num = cv2.morphologyEx(
            pen_on_bk.astype(np.uint8) * 255,
            cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_RECT, (kh_num, 2)),
        )
        pen_cols_hit = int(pen_on_bk.any(axis=0).sum())
        has_num_strike = int((h_strike_num > 0).sum()) >= kh_num or (
            pen_cols_hit >= max(16, int(bk_w * 0.60)) and int(pen_on_bk.sum()) >= max(35, int(bk_w * 0.9))
        )
        if not has_num_strike:
            return None

        bk_dil = cv2.dilate(bk_mask.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))) > 0
        pure = bgr.copy()
        pure[bk_dil] = 255
        # Also clear residual horizontal strikethrough tails overlapping the black number bbox
        pure[max(0, bk_y1 - 2):min(h, bk_y2 + 3), max(0, bk_x1 - 8):min(w, bk_x2 + 12)] = 255
        pen_str_pure, _pen_mask_pure, s_pure = self._pen_strength_and_mask(pure)
        inv = np.clip(255.0 - pen_str_pure.astype(np.float32) * 3.5, 0, 255).astype(np.uint8)
        inv[s_pure < 30] = 255
        ys, xs = np.where(inv < 210)
        if len(ys) < 30:
            return None
        y1, y2 = max(0, int(ys.min()) - 2), min(inv.shape[0], int(ys.max()) + 3)
        x1, x2 = max(0, int(xs.min()) - 2), min(inv.shape[1], int(xs.max()) + 3)
        if (x2 - x1) < 6 or (y2 - y1) < 8:
            return None
        sub = inv[y1:y2, x1:x2]
        up = cv2.resize(sub, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
        up = _pad_white(up, 16)
        up_bgr = cv2.cvtColor(up, cv2.COLOR_GRAY2BGR)

        def _clean_num_cand(val: str) -> str:
            return re.sub(r"^[\-–—•·.,\s]+|[\-–—•·.,\s]+$", "", val or "").strip()

        def _is_pure_num(val: str) -> bool:
            if not val or not any(ch.isdigit() for ch in val) or not re.fullmatch(r"[\d\s.,]+", val):
                return False
            compact = re.sub(r"\s+", "", val).replace(",", ".")
            if re.fullmatch(r"20[1-3]\d|(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:19|20)?\d{2}", compact):
                return False
            return True

        cands: list[tuple[str, float]] = []
        t5, s5 = self.recognize_line(up_bgr)
        t5 = _clean_num_cand(t5)
        if _is_pure_num(t5) and s5 >= 0.78:
            cands.append((t5, s5))
        if self._mark_rec is not None:
            r6 = self._mark_rec(TextRecInput(img=[up_bgr]))
            if r6 is not None and r6.txts:
                t6 = _clean_num_cand(str(r6.txts[0]))
                s6 = float(r6.scores[0])
                if _is_pure_num(t6) and s6 >= 0.78:
                    cands.append((t6, s6))
        if not cands:
            return None
        return max(cands, key=lambda kv: kv[1])

    def refine_stamped_cell(self, cell_img: np.ndarray, mode: str) -> tuple[str, float] | None:
        """Suppress overlapping blue/red rubber-stamp ink to recover black printed unit/numeric text.

        Returns ``None`` immediately on grayscale / B&W cells (zero impact on clean scans).
        """
        if cell_img is None or cell_img.size == 0 or mode not in ("unit", "numeric"):
            return None
        inner = _trim_cell_borders(cell_img, margin=4)
        if inner.size == 0:
            return None
        bgr = _ensure_bgr(inner)
        h, w = bgr.shape[:2]
        if h < 12 or w < 12:
            return None

        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        s = hsv[:, :, 1]
        b = bgr[:, :, 0].astype(np.int16)
        r = bgr[:, :, 2].astype(np.int16)
        blue_diff = b - r
        red_diff = r - b
        blue_mask = (s >= 35) & (blue_diff >= 18) & (b >= 75)
        red_mask = (s >= 35) & (red_diff >= 18) & (r >= 75)
        blue_px = int(blue_mask.sum())
        red_px = int(red_mask.sum())
        if max(blue_px, red_px) < 120:
            return None

        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        if blue_px >= red_px:
            clean = np.maximum(gray, bgr[:, :, 2]).copy()
            clean[blue_mask] = 255
            clean[(s >= 28) & (blue_diff >= 12) & (r >= 95)] = 255
        else:
            clean = np.maximum(gray, bgr[:, :, 0]).copy()
            clean[red_mask] = 255
            clean[(s >= 28) & (red_diff >= 12) & (b >= 95)] = 255

        up = cv2.resize(clean, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        boxes = self.detect_and_recognize(cv2.cvtColor(up, cv2.COLOR_GRAY2BGR), pad=16)
        if boxes:
            txt = " ".join(bx.text for bx in boxes).strip()
            score = float(np.mean([bx.score for bx in boxes]))
            if txt:
                return (txt, score)

        bbox = _tight_ink_bbox(clean, thresh=165)
        if bbox is not None:
            x1, y1, x2, y2 = bbox
            bw, bh = x2 - x1, y2 - y1
            if bw >= 2 and bh >= 4:
                sub = clean[y1:y2, x1:x2]
                up_tight = _pad_white(_upscale_to_min_h(sub, target_h=56, max_scale=4.0), 14)
                t_line, s_line = self.recognize_line(cv2.cvtColor(up_tight, cv2.COLOR_GRAY2BGR))
                if t_line and s_line >= 0.35:
                    return (t_line, s_line)
        return None
