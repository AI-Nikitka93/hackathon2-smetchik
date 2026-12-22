#!/usr/bin/env python3
"""100% offline, zero-new-dependency local desktop studio server for Smetchik.

Wraps `solve.py` as an isolated subprocess WITHOUT modifying `solve.py` or `smetchik/*`.
Binds strictly to `127.0.0.1`, enforces a per-session cryptographic token, DNS-rebinding
Host check, strict offline CSP, bounded PDF uploads, and pure-stdlib .xlsx / CSV exports.
"""
from __future__ import annotations

import argparse
import atexit
import hmac
import io
import json
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Frozen-safe resource/path resolution
_SCRIPT_DIR = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _SCRIPT_DIR.parent
if str(_CANDIDATE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CANDIDATE_ROOT))
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from smetchik import __version__ as APP_VERSION  # noqa: E402
from smetchik.memory import detect_memory_info, resolve_memory_profile  # noqa: E402
from smetchik.paths import (  # noqa: E402
    get_models_dir,
    get_prefs_file,
    get_resource_dir,
    is_frozen,
)
from smetchik.win_job import ProcessJobGuard  # noqa: E402

ROOT_DIR = get_resource_dir()
UI_HTML_PATH = ROOT_DIR / "scripts" / "studio_ui.html"
if not UI_HTML_PATH.is_file():
    UI_HTML_PATH = _SCRIPT_DIR / "studio_ui.html"
SOLVE_PY = ROOT_DIR / "solve.py"
MODELS_DIR = get_models_dir()
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_BATCH_UPLOAD_BYTES = 150 * 1024 * 1024
MAX_BATCH_IMAGES = 200
MAX_IMAGE_PIXELS = 120_000_000
MAX_KEPT_JOBS = 12
JOB_TIMEOUT_SEC = 600
FIRST_CLIENT_TIMEOUT_SEC = 120
STALE_TEMP_MAX_AGE_SEC = 24 * 3600
SUPPORTED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_COOKIE_NAME = "sm_tok"
_PREF_ALLOWED_KEYS = frozenset({"theme", "currency", "showCost", "split", "lowMem"})

_PAGE_LINE_RE = re.compile(
    r"^\[P(\d+)(?:_t(\d+))?\]\s+rot=(\d+)\s+skew=([-\d.]+)\s+(.*)$"
)
_DONE_LINE_RE = re.compile(r"^Done in ([\d.]+)s:\s+(\d+) materials,\s+(\d+) works")
_OVERLAY_RE = re.compile(r"^page_(\d+)(?:_t(\d+))?_(materials|works|ignore)(?:_clean)?\.png\Z")
_OVERLAY_GRID_RE = re.compile(r"^page_(\d+)(?:_t(\d+))?_(materials|works|ignore)\.png\Z")
_CELLS_JSON_RE = re.compile(r"^page_(\d+)(?:_t(\d+))?_(materials|works)_cells\.json\Z")
_JOB_ID_RE = re.compile(r"^[a-f0-9]{16}\Z")

# Import pure-stdlib exporter from package or sibling script directory
try:
    from scripts import xlsx_export  # noqa: E402
except ImportError:
    import xlsx_export  # type: ignore[no-redef] # noqa: E402


def _parse_page_event(line: str) -> dict[str, Any] | None:
    m = _PAGE_LINE_RE.match(line.strip())
    if not m:
        return None
    page_num = int(m.group(1))
    table_idx = int(m.group(2)) if m.group(2) is not None else 0
    rot = int(m.group(3))
    skew = float(m.group(4))
    tail = m.group(5).strip()
    kind = "no_table"
    rows: int | None = None
    m_cls = re.search(r"->\s+(MATERIALS|WORKS|IGNORE)(?:\s+\((\d+)\s+rows\))?", tail)
    if m_cls:
        kind = m_cls.group(1).lower()
        if m_cls.group(2) is not None:
            rows = int(m_cls.group(2))
    return {
        "page": page_num,
        "table_index": table_idx,
        "rot": rot,
        "skew": skew,
        "kind": kind,
        "rows": rows,
        "detail": tail,
    }


def _scan_overlays(debug_dir: Path) -> list[dict[str, Any]]:
    if not debug_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(debug_dir.iterdir()):
        if not p.is_file():
            continue
        m = _OVERLAY_GRID_RE.match(p.name)
        if not m:
            continue
        clean_name = p.name[:-4] + "_clean.png"
        clean_file = clean_name if (debug_dir / clean_name).is_file() else ""
        out.append(
            {
                "file": p.name,
                "clean_file": clean_file,
                "page": int(m.group(1)),
                "table_index": int(m.group(2)) if m.group(2) is not None else 0,
                "kind": m.group(3),
            }
        )
    out.sort(key=lambda o: (o["page"], o["table_index"]))
    return out


def _scan_table_geom(debug_dir: Path) -> dict[str, dict[str, Any]]:
    """Load normalized table geometry & column roles per overlay file for Studio highlighting."""
    if not debug_dir.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(debug_dir.iterdir()):
        if not p.is_file():
            continue
        m = _CELLS_JSON_RE.match(p.name)
        if not m:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        geom = data.get("geometry")
        if not isinstance(geom, dict):
            continue
        bbox = geom.get("bbox")
        col_cuts = geom.get("col_cuts")
        row_cuts = geom.get("row_cuts")
        if (
            not isinstance(bbox, list)
            or len(bbox) != 4
            or not isinstance(col_cuts, list)
            or len(col_cuts) < 2
            or not isinstance(row_cuts, list)
            or len(row_cuts) < 2
        ):
            continue
        table_file = str(data.get("table_file") or "")
        if not _OVERLAY_GRID_RE.match(table_file):
            pg = int(m.group(1))
            t_idx = int(m.group(2)) if m.group(2) is not None else 0
            kind = m.group(3)
            suffix = f"_t{t_idx}" if t_idx > 0 else ""
            table_file = f"page_{pg}{suffix}_{kind}.png"
        col_roles = data.get("col_roles") if isinstance(data.get("col_roles"), dict) else {}
        out[table_file] = {
            "page": int(data.get("page", m.group(1))),
            "table_index": int(data.get("table_index", m.group(2) or 0)),
            "kind": str(data.get("kind") or m.group(3)),
            "header_rows": int(data.get("header_rows", 0)),
            "col_roles": {
                str(k): int(v)
                for k, v in col_roles.items()
                if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
            },
            "bbox": [float(v) for v in bbox],
            "col_cuts": [float(v) for v in col_cuts],
            "row_cuts": [float(v) for v in row_cuts],
        }
    return out


def _load_source_map(debug_dir: Path) -> dict[str, list[dict[str, Any]]]:
    path = debug_dir / "studio_source_map.json"
    if not path.is_file():
        return {"materials": [], "works": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"materials": [], "works": []}
    if not isinstance(data, dict):
        return {"materials": [], "works": []}
    out: dict[str, list[dict[str, Any]]] = {"materials": [], "works": []}
    for sec in ("materials", "works"):
        raw_list = data.get(sec)
        if not isinstance(raw_list, list):
            continue
        clean_list: list[dict[str, Any]] = []
        for entry in raw_list:
            spans_clean: list[dict[str, Any]] = []
            raw_spans = entry.get("spans") if isinstance(entry, dict) else None
            if isinstance(raw_spans, list):
                for sp in raw_spans:
                    if not isinstance(sp, dict):
                        continue
                    tf = str(sp.get("table") or "")
                    if not _OVERLAY_GRID_RE.match(tf):
                        continue
                    rows = sp.get("rows")
                    if not isinstance(rows, list):
                        continue
                    r_clean = [int(r) for r in rows if isinstance(r, int) and not isinstance(r, bool) and r >= 0]
                    if not r_clean:
                        continue
                    spans_clean.append(
                        {
                            "page": int(sp.get("page", 1)),
                            "table": tf,
                            "kind": "primary" if sp.get("kind") == "primary" else "context",
                            "rows": r_clean,
                        }
                    )
            clean_list.append({"spans": spans_clean})
        out[sec] = clean_list
    return out


def _norm_dedup_key(text: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", (text or "").lower())


def _scan_unresolved_rows(debug_dir: Path, parsed_result: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect table rows with a valid unit but missing/unreadable qty for manual Studio review."""
    if not debug_dir.is_dir():
        return []
    root_str = str(ROOT_DIR)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    from smetchik.parsers import (
        _clean_text,
        _is_pos_like,
        _is_required_materials_header,
        _is_section_heading_materials,
        _is_summary_row,
        _normalize_mark,
        expand_dual_values,
        is_column_number_row,
        is_title_block_row,
        is_valid_unit,
        normalize_unit,
        parse_qty,
    )

    emitted_items: dict[tuple[str, int], list[tuple[str, str, str]]] = {}
    for sec in ("materials", "works"):
        for item in parsed_result.get(sec) or []:
            try:
                pg = int(item.get("page", 1))
            except (TypeError, ValueError):
                continue
            epos = str(item.get("pos") or "").strip().rstrip(".)") if sec == "materials" else ""
            eunit = normalize_unit(str(item.get("unit") or ""))
            enk = _norm_dedup_key(str(item.get("name") or ""))
            if enk or epos:
                emitted_items.setdefault((sec, pg), []).append((epos, eunit, enk))

    files: list[tuple[int, int, Path]] = []
    for p in debug_dir.iterdir():
        if not p.is_file():
            continue
        m = _CELLS_JSON_RE.match(p.name)
        if not m:
            continue
        pg_num = int(m.group(1))
        t_idx = int(m.group(2)) if m.group(2) is not None else 0
        files.append((pg_num, t_idx, p))
    files.sort(key=lambda item: (item[0], item[1]))

    flat_align = {"has_ink": 1.0, "left_gap": 0.0, "right_gap": 0.0, "center_offset": 0.0}
    unresolved: list[dict[str, Any]] = []

    for _pg, _tidx, path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        kind = str(data.get("kind") or "")
        if kind not in ("materials", "works"):
            continue
        try:
            page_num = int(data.get("page", _pg))
            header_rows = int(data.get("header_rows", 0))
        except (TypeError, ValueError):
            continue
        col_roles = data.get("col_roles") if isinstance(data.get("col_roles"), dict) else {}
        rows = data.get("rows") if isinstance(data.get("rows"), list) else []

        def _col_idx(key: str, default: int) -> int:
            val = col_roles.get(key)
            return int(val) if val is not None else default

        if kind == "materials":
            i_pos = _col_idx("pos", 0)
            i_name = _col_idx("name", 1)
            i_mark = _col_idx("mark", 2)
            i_unit = _col_idx("unit", 5)
            i_qty = _col_idx("qty", 6)
        else:
            i_pos = _col_idx("num", 0)
            i_name = _col_idx("name", 1)
            i_mark = -1
            i_unit = _col_idx("unit", 2)
            i_qty = _col_idx("qty", 3)

        def _cell_str(row_cells: list[Any], idx: int) -> str:
            if 0 <= idx < len(row_cells) and row_cells[idx] is not None:
                return str(row_cells[idx])
            return ""

        existing_page_items = emitted_items.get((kind, page_num), [])
        in_required_materials = False
        for r_idx, row_cells in enumerate(rows):
            if r_idx < header_rows or not isinstance(row_cells, list):
                continue
            row_strs = [str(c or "") for c in row_cells]
            if is_title_block_row(row_strs):
                break
            if is_column_number_row(row_strs):
                continue
            raw_pos = _clean_text(_cell_str(row_cells, i_pos))
            raw_name = _cell_str(row_cells, i_name)
            raw_mark = _cell_str(row_cells, i_mark) if i_mark >= 0 else ""
            raw_unit = _cell_str(row_cells, i_unit).strip()
            raw_qty = _cell_str(row_cells, i_qty).strip()

            name = _clean_text(raw_name)
            if kind == "works":
                if _is_required_materials_header(name):
                    in_required_materials = True
                    continue
                if in_required_materials:
                    if re.fullmatch(
                        r"\d+(?:\.\d+)*[а-яёa-z]?",
                        raw_pos.rstrip(".)"),
                        flags=re.IGNORECASE,
                    ):
                        in_required_materials = False
                    else:
                        continue
            if sum(1 for ch in name if ch.isalpha()) < 3:
                continue
            if _is_summary_row(name):
                continue
            if any(is_valid_unit(u) and q > 0 for u, q in expand_dual_values(raw_unit, raw_qty)):
                continue
            norm_u = normalize_unit(raw_unit)
            if not is_valid_unit(norm_u):
                continue
            qty_val = parse_qty(raw_qty)
            if qty_val is not None and qty_val > 0:
                continue
            if raw_qty and re.fullmatch(r"[-–—−_/\\|.\s]+|0+(?:[.,]0+)?", raw_qty):
                continue
            if (
                kind == "materials"
                and not _is_pos_like(raw_pos)
                and not raw_mark.strip()
                and _is_section_heading_materials(name, raw_pos, flat_align, has_unit_and_qty=False)
            ):
                continue
            nk = _norm_dedup_key(name)
            if not nk:
                continue
            pos_clean = raw_pos.strip().rstrip(".)") if (kind == "materials" and _is_pos_like(raw_pos)) else ""
            is_dup = any(
                (pos_clean and pos_clean == epos and norm_u == eunit)
                or (nk == enk and norm_u == eunit)
                or ((not pos_clean or pos_clean == epos) and norm_u == eunit and len(nk) >= 12 and nk in enk)
                for epos, eunit, enk in existing_page_items
            )
            if is_dup:
                continue
            reason = (
                f"OCR «{raw_qty[:24]}» — не число"
                if raw_qty
                else "Кол-во не читается / пусто"
            )
            table_file = str(data.get("table_file") or "")
            if not _OVERLAY_GRID_RE.match(table_file):
                suffix = f"_t{_tidx}" if _tidx > 0 else ""
                table_file = f"page_{_pg}{suffix}_{kind}.png"
            unresolved.append(
                {
                    "section": kind,
                    "page": page_num,
                    "table_index": _tidx,
                    "table_file": table_file,
                    "row_index": r_idx,
                    "pos": pos_clean,
                    "name": name,
                    "mark": _normalize_mark(raw_mark) if kind == "materials" else "",
                    "unit": norm_u,
                    "raw_qty": raw_qty,
                    "reason": reason,
                }
            )
    return unresolved


def _kill_proc_tree(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                creationflags=_WIN_NO_WINDOW,
            )
        else:
            proc.terminate()
            proc.wait(timeout=4)
        proc.wait(timeout=2)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _count_pdf_pages(pdf_path: Path) -> int:
    root_str = str(ROOT_DIR)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    from smetchik.pdf_loader import validate_pdf_file

    return validate_pdf_file(pdf_path)


def _sanitize_doc_name(raw_name: str | None, default: str) -> str:
    decoded = urllib.parse.unquote(raw_name or "")
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "", decoded).strip()
    name = Path(cleaned).name.strip() if cleaned else ""
    if not name or name in (".", ".."):
        name = default
    if len(name) > 120:
        ext = Path(name).suffix
        if 0 < len(ext) <= 16 and len(ext) < len(name):
            name = name[: 120 - len(ext)] + ext
        else:
            name = name[:120]
    return name


def _is_valid_image_bytes(data: bytes) -> bool:
    if not data:
        return False
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
                return False
            im.verify()
        return True
    except Exception:
        return False


def _is_valid_image_file(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(path) as im:
            w, h = im.size
            if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
                return False
            im.verify()
        return True
    except Exception:
        return False


def _iter_batch_images_file(path: Path):
    """Stream-decode binary batch format from disk, yielding one validated (name, bytes) item at a time."""
    total_size = path.stat().st_size
    if total_size < 4:
        raise ValueError("Пустой или повреждённый пакет изображений")
    with path.open("rb") as fh:
        hdr = fh.read(4)
        if len(hdr) != 4:
            raise ValueError("Пустой или повреждённый пакет изображений")
        (count,) = struct.unpack(">I", hdr)
        if count < 1 or count > MAX_BATCH_IMAGES:
            raise ValueError(f"Число изображений должно быть от 1 до {MAX_BATCH_IMAGES}")
        for _ in range(count):
            nlen_b = fh.read(2)
            if len(nlen_b) != 2:
                raise ValueError("Некорректный заголовок пакета изображений")
            (name_len,) = struct.unpack(">H", nlen_b)
            if name_len < 1 or name_len > 512:
                raise ValueError("Некорректная длина имени файла в пакете")
            raw_name_b = fh.read(name_len)
            if len(raw_name_b) != name_len:
                raise ValueError("Некорректная длина имени файла в пакете")
            raw_name = raw_name_b.decode("utf-8", errors="strict")
            safe_name = Path(raw_name).name or "image.png"
            ext = Path(safe_name).suffix.lower()
            if ext not in SUPPORTED_IMAGE_EXTS:
                raise ValueError(f"Неподдерживаемый формат файла: {safe_name}")
            ilen_b = fh.read(4)
            if len(ilen_b) != 4:
                raise ValueError(f"Повреждённые данные файла: {safe_name}")
            (img_len,) = struct.unpack(">I", ilen_b)
            if img_len < 1 or img_len > MAX_UPLOAD_BYTES:
                raise ValueError(f"Повреждённые данные файла: {safe_name}")
            img_bytes = fh.read(img_len)
            if len(img_bytes) != img_len:
                raise ValueError(f"Повреждённые данные файла: {safe_name}")
            if not _is_valid_image_bytes(img_bytes):
                raise ValueError(f"Файл не является корректным изображением: {safe_name}")
            yield (safe_name, img_bytes)
        if fh.read(1):
            raise ValueError("Лишние байты в конце пакета изображений")


def _stream_batch_file_to_pdf(batch_path: Path, out_pdf: Path) -> int:
    try:
        from scripts import pdf_build
    except ImportError:
        import pdf_build  # type: ignore[no-redef]

    return pdf_build.pack_image_stream_to_pdf(
        _iter_batch_images_file(batch_path),
        out_pdf,
        max_images=MAX_BATCH_IMAGES,
        max_pixels=MAX_IMAGE_PIXELS,
    )


def _count_input_pages(path: Path) -> int:
    if path.suffix.lower() in SUPPORTED_IMAGE_EXTS:
        from PIL import Image

        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
        with Image.open(path) as im:
            return int(getattr(im, "n_frames", 1))
    return _count_pdf_pages(path)


def _pack_images_to_pdf(items: list[tuple[str, bytes]], out_pdf: Path) -> int:
    """Pack one or more uploaded images (EXIF-oriented, alpha flattened) into a temporary PDF."""
    try:
        from scripts import pdf_build
    except ImportError:
        import pdf_build  # type: ignore[no-redef]

    return pdf_build.pack_images_to_pdf(
        items,
        out_pdf,
        max_images=MAX_BATCH_IMAGES,
        max_pixels=MAX_IMAGE_PIXELS,
    )


def _parse_batch_images_payload(data: bytes) -> list[tuple[str, bytes]]:
    """Decode binary batch format: >I count, then per item (>H name_len, utf8 name, >I data_len, bytes)."""
    if len(data) < 4:
        raise ValueError("Пустой или повреждённый пакет изображений")
    offset = 0
    (count,) = struct.unpack_from(">I", data, offset)
    offset += 4
    if count < 1 or count > MAX_BATCH_IMAGES:
        raise ValueError(f"Число изображений должно быть от 1 до {MAX_BATCH_IMAGES}")
    items: list[tuple[str, bytes]] = []
    for _ in range(count):
        if offset + 2 > len(data):
            raise ValueError("Некорректный заголовок пакета изображений")
        (name_len,) = struct.unpack_from(">H", data, offset)
        offset += 2
        if name_len < 1 or name_len > 512 or offset + name_len + 4 > len(data):
            raise ValueError("Некорректная длина имени файла в пакете")
        raw_name = data[offset : offset + name_len].decode("utf-8", errors="strict")
        offset += name_len
        safe_name = Path(raw_name).name or "image.png"
        ext = Path(safe_name).suffix.lower()
        if ext not in SUPPORTED_IMAGE_EXTS:
            raise ValueError(f"Неподдерживаемый формат файла: {safe_name}")
        (img_len,) = struct.unpack_from(">I", data, offset)
        offset += 4
        if img_len < 1 or img_len > MAX_UPLOAD_BYTES or offset + img_len > len(data):
            raise ValueError(f"Повреждённые данные файла: {safe_name}")
        img_bytes = data[offset : offset + img_len]
        offset += img_len
        if not _is_valid_image_bytes(img_bytes):
            raise ValueError(f"Файл не является корректным изображением: {safe_name}")
        items.append((safe_name, img_bytes))
    if offset != len(data):
        raise ValueError("Лишние байты в конце пакета изображений")
    return items


@dataclass
class JobState:
    job_id: str
    doc_name: str
    job_dir: Path
    input_pdf: Path
    output_json: Path
    debug_dir: Path
    total_pages: int = 0
    status: str = "running"  # running | done | error
    events: list[dict[str, Any]] = field(default_factory=list)
    overlays: list[dict[str, Any]] = field(default_factory=list)
    table_geom: dict[str, dict[str, Any]] = field(default_factory=dict)
    source_map: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {"materials": [], "works": []})
    result: dict[str, Any] = field(default_factory=lambda: {"materials": [], "works": []})
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    raw_answer_json: str = ""
    summary: dict[str, Any] = field(default_factory=dict)
    elapsed_s: float = 0.0
    error: str = ""
    independent_pages: bool = False
    cancelled: bool = False
    in_flight_reads: int = 0
    proc: subprocess.Popen[str] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


def _load_prefs() -> dict[str, Any]:
    path = get_prefs_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    if data.get("theme") in ("light", "dark"):
        out["theme"] = data["theme"]
    if data.get("currency") in ("BYN", "RUB"):
        out["currency"] = data["currency"]
    if isinstance(data.get("showCost"), bool):
        out["showCost"] = data["showCost"]
    split = data.get("split")
    if isinstance(split, (int, float)) and not isinstance(split, bool) and 24 <= float(split) <= 72:
        out["split"] = float(split)
    if data.get("lowMem") in ("auto", "on", "off"):
        out["lowMem"] = data["lowMem"]
    return out


_PREFS_LOCK = threading.Lock()


def _save_prefs(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Preferences must be a JSON object")
    with _PREFS_LOCK:
        current = _load_prefs()
        for k in _PREF_ALLOWED_KEYS:
            if k in payload:
                current[k] = payload[k]
        # Re-validate merged dict strictly
        clean: dict[str, Any] = {}
        if current.get("theme") in ("light", "dark"):
            clean["theme"] = current["theme"]
        if current.get("currency") in ("BYN", "RUB"):
            clean["currency"] = current["currency"]
        if isinstance(current.get("showCost"), bool):
            clean["showCost"] = current["showCost"]
        split = current.get("split")
        if isinstance(split, (int, float)) and not isinstance(split, bool) and 24 <= float(split) <= 72:
            clean["split"] = float(split)
        if current.get("lowMem") in ("auto", "on", "off"):
            clean["lowMem"] = current["lowMem"]
        path = get_prefs_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
                tmp.flush()
                os.fsync(tmp.fileno())
            for attempt in range(4):
                try:
                    os.replace(tmp_path, path)
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        return clean


def _auto_cpu_threads() -> int:
    """Pick balanced CPU thread count for interactive Studio OCR (avoids 1-thread laptop lag)."""
    cpus = os.cpu_count() or 2
    return max(1, min(8, max(2, cpus // 2) if cpus >= 4 else cpus))


def _build_worker_cmd(job: JobState, low_mem_mode: str = "auto", threads: int | None = None) -> list[str]:
    eff_threads = threads if (threads is not None and threads >= 1) else _auto_cpu_threads()
    base_args = [
        str(job.input_pdf),
        str(job.output_json),
        "--models-dir",
        str(MODELS_DIR),
        "--debug-dir",
        str(job.debug_dir),
        "--threads",
        str(eff_threads),
        "--low-mem",
        low_mem_mode if low_mem_mode in ("auto", "on", "off") else "auto",
        "-v",
    ]
    if job.independent_pages:
        base_args.append("--independent-pages")
    if is_frozen():
        return [sys.executable, "--worker-solve", *base_args]
    return [sys.executable, "-X", "utf8", "-u", str(SOLVE_PY), *base_args]


class StudioContext:
    def __init__(self, temp_root: Path, token: str, idle_timeout: int = 60, low_mem: str = "auto") -> None:
        self.temp_root = temp_root
        self.token = token
        self.idle_timeout = idle_timeout
        self.low_mem_mode = low_mem if low_mem in ("auto", "on", "off") else "auto"
        self.mem_profile = resolve_memory_profile(self.low_mem_mode)
        self.max_kept_jobs = self.mem_profile.max_kept_jobs
        self.jobs: dict[str, JobState] = {}
        self.lock = threading.Lock()
        self._run_sem = threading.Semaphore(1)
        self._upload_sem = threading.Semaphore(1)
        self._export_sem = threading.Semaphore(2)
        self._job_guard = ProcessJobGuard()
        self.client_seen = False
        self.started_at = time.monotonic()
        self.last_ping = self.started_at
        self.port = 0
        self.stopping = False
        self.ui_html = UI_HTML_PATH.read_text(encoding="utf-8")

    def mark_ping(self) -> None:
        with self.lock:
            self.client_seen = True
            self.last_ping = time.monotonic()

    def has_running_job(self) -> bool:
        with self.lock:
            return any(j.status == "running" for j in self.jobs.values())

    def get_job(self, job_id: str) -> JobState | None:
        with self.lock:
            return self.jobs.get(job_id)

    def acquire_job_for_read(self, job_id: str) -> JobState | None:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            job.in_flight_reads += 1
            return job

    def release_job_read(self, job: JobState) -> None:
        with self.lock:
            job.in_flight_reads = max(0, job.in_flight_reads - 1)

    def cancel_job(self, job_id: str) -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return False
            with job.lock:
                if job.status != "running":
                    return False
                job.cancelled = True
                proc = job.proc
        if proc is not None:
            _kill_proc_tree(proc)
        return True

    def _prune_old_jobs_locked(self) -> list[Path]:
        if len(self.jobs) <= self.max_kept_jobs:
            return []
        to_remove: list[Path] = []
        for jid, job in list(self.jobs.items()):
            if len(self.jobs) <= self.max_kept_jobs:
                break
            if job.status in ("done", "error") and job.in_flight_reads == 0:
                del self.jobs[jid]
                to_remove.append(job.job_dir)
        return to_remove

    def refresh_memory_profile(self) -> None:
        with _PREFS_LOCK:
            prefs = _load_prefs()
        eff_mode = self.low_mem_mode
        if eff_mode == "auto" and prefs.get("lowMem") in ("on", "off"):
            eff_mode = str(prefs["lowMem"])
        prof = resolve_memory_profile(eff_mode)
        with self.lock:
            self.mem_profile = prof
            self.max_kept_jobs = prof.max_kept_jobs
            stale_dirs = self._prune_old_jobs_locked()
        for stale in stale_dirs:
            shutil.rmtree(stale, ignore_errors=True)

    def create_job_from_file(self, doc_name: str, src_path: Path, input_ext: str = ".pdf") -> JobState:
        ext = input_ext.lower()
        if ext != ".pdf" and ext not in SUPPORTED_IMAGE_EXTS:
            raise ValueError(f"Unsupported input extension: {input_ext}")
        self.refresh_memory_profile()
        job_id = secrets.token_hex(8)
        job_dir = self.temp_root / job_id
        debug_dir = job_dir / "dbg"
        job_dir.mkdir(parents=True, exist_ok=True)
        in_path = job_dir / f"input{ext}"
        out_json = job_dir / "answer.json"
        try:
            shutil.move(str(src_path), str(in_path))
            total_pages = _count_input_pages(in_path)
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        job = JobState(
            job_id=job_id,
            doc_name=doc_name,
            job_dir=job_dir,
            input_pdf=in_path,
            output_json=out_json,
            debug_dir=debug_dir,
            total_pages=total_pages,
        )
        with self.lock:
            self.jobs[job_id] = job
            stale_dirs = self._prune_old_jobs_locked()
        for stale in stale_dirs:
            shutil.rmtree(stale, ignore_errors=True)
        t = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        t.start()
        return job

    def create_batch_image_job_from_file(self, doc_name: str, batch_path: Path) -> JobState:
        self.refresh_memory_profile()
        job_id = secrets.token_hex(8)
        job_dir = self.temp_root / job_id
        debug_dir = job_dir / "dbg"
        job_dir.mkdir(parents=True, exist_ok=True)
        in_pdf = job_dir / "input.pdf"
        out_json = job_dir / "answer.json"
        try:
            total_pages = _stream_batch_file_to_pdf(batch_path, in_pdf)
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        job = JobState(
            job_id=job_id,
            doc_name=doc_name,
            job_dir=job_dir,
            input_pdf=in_pdf,
            output_json=out_json,
            debug_dir=debug_dir,
            total_pages=total_pages,
            independent_pages=True,
        )
        with self.lock:
            self.jobs[job_id] = job
            stale_dirs = self._prune_old_jobs_locked()
        for stale in stale_dirs:
            shutil.rmtree(stale, ignore_errors=True)
        t = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        t.start()
        return job

    def create_job(self, doc_name: str, file_bytes: bytes, input_ext: str = ".pdf") -> JobState:
        ext = input_ext.lower()
        if ext != ".pdf" and ext not in SUPPORTED_IMAGE_EXTS:
            raise ValueError(f"Unsupported input extension: {input_ext}")
        job_id = secrets.token_hex(8)
        job_dir = self.temp_root / job_id
        debug_dir = job_dir / "dbg"
        job_dir.mkdir(parents=True, exist_ok=True)
        in_path = job_dir / f"input{ext}"
        out_json = job_dir / "answer.json"
        try:
            in_path.write_bytes(file_bytes)
            total_pages = _count_input_pages(in_path)
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        job = JobState(
            job_id=job_id,
            doc_name=doc_name,
            job_dir=job_dir,
            input_pdf=in_path,
            output_json=out_json,
            debug_dir=debug_dir,
            total_pages=total_pages,
        )
        with self.lock:
            self.jobs[job_id] = job
            stale_dirs = self._prune_old_jobs_locked()
        for stale in stale_dirs:
            shutil.rmtree(stale, ignore_errors=True)
        t = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        t.start()
        return job

    def create_batch_image_job(self, doc_name: str, items: list[tuple[str, bytes]]) -> JobState:
        job_id = secrets.token_hex(8)
        job_dir = self.temp_root / job_id
        debug_dir = job_dir / "dbg"
        job_dir.mkdir(parents=True, exist_ok=True)
        in_pdf = job_dir / "input.pdf"
        out_json = job_dir / "answer.json"
        try:
            total_pages = _pack_images_to_pdf(items, in_pdf)
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

        job = JobState(
            job_id=job_id,
            doc_name=doc_name,
            job_dir=job_dir,
            input_pdf=in_pdf,
            output_json=out_json,
            debug_dir=debug_dir,
            total_pages=total_pages,
            independent_pages=True,
        )
        with self.lock:
            self.jobs[job_id] = job
            stale_dirs = self._prune_old_jobs_locked()
        for stale in stale_dirs:
            shutil.rmtree(stale, ignore_errors=True)
        t = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        t.start()
        return job

    def _run_job(self, job: JobState) -> None:
        prefs = _load_prefs()
        low_mem_mode = self.low_mem_mode
        if low_mem_mode == "auto" and prefs.get("lowMem") in ("on", "off"):
            low_mem_mode = str(prefs["lowMem"])
        cmd = _build_worker_cmd(job, low_mem_mode=low_mem_mode)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        last_lines: list[str] = []
        proc: subprocess.Popen[str] | None = None
        worker_cwd = str(job.job_dir if is_frozen() else ROOT_DIR)
        with self._run_sem:
            with self.lock:
                stopping_now = self.stopping
            with job.lock:
                cancelled_now = job.cancelled
                if stopping_now or cancelled_now:
                    job.status = "error"
                    job.error = "Отменено пользователем" if cancelled_now else "Остановлено"
                    return
            t0 = time.perf_counter()
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=worker_cwd,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=_WIN_NO_WINDOW,
                )
                self._job_guard.assign(proc)
                abort_reason: str | None = None
                with self.lock:
                    if self.stopping:
                        abort_reason = "Остановлено"
                    else:
                        with job.lock:
                            if job.cancelled:
                                abort_reason = "Отменено пользователем"
                            else:
                                job.proc = proc
                if abort_reason is not None:
                    _kill_proc_tree(proc)
                    with job.lock:
                        job.status = "error"
                        job.error = abort_reason
                    return
                timed_out = False

                def _kill_on_timeout() -> None:
                    nonlocal timed_out
                    timed_out = True
                    _kill_proc_tree(proc)

                watchdog = threading.Timer(JOB_TIMEOUT_SEC, _kill_on_timeout)
                watchdog.daemon = True
                watchdog.start()
                try:
                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        line = raw_line.rstrip("\r\n")
                        if not line:
                            continue
                        last_lines.append(line)
                        if len(last_lines) > 20:
                            last_lines.pop(0)
                        ev = _parse_page_event(line)
                        if ev is not None:
                            ovs = _scan_overlays(job.debug_dir)
                            with job.lock:
                                job.events.append(ev)
                                job.overlays = ovs
                        else:
                            md = _DONE_LINE_RE.match(line.strip())
                            if md:
                                with job.lock:
                                    job.elapsed_s = float(md.group(1))
                    rc = proc.wait()
                finally:
                    watchdog.cancel()
                with job.lock:
                    was_cancelled = job.cancelled
                if was_cancelled:
                    with job.lock:
                        job.status = "error"
                        job.error = "Отменено пользователем"
                    return
                if timed_out:
                    with job.lock:
                        job.status = "error"
                        job.error = f"Превышен лимит времени ({JOB_TIMEOUT_SEC} сек)"
                    return
                if rc != 0:
                    err_msg = last_lines[-1] if last_lines else f"solve.py завершился с кодом {rc}"
                    with job.lock:
                        job.status = "error"
                        job.error = err_msg
                    return
                raw_json = job.output_json.read_text(encoding="utf-8")
                parsed = json.loads(raw_json)
                summary_path = job.debug_dir / "pipeline_summary.json"
                summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
                try:
                    unresolved = _scan_unresolved_rows(job.debug_dir, parsed)
                except Exception as exc:
                    print(f"Warning: _scan_unresolved_rows failed: {exc}", file=sys.stderr)
                    unresolved = []
                    if isinstance(summary, dict):
                        summary["unresolved_warning"] = f"Не удалось просканировать спорные строки: {exc}"
                ovs_final = _scan_overlays(job.debug_dir)
                table_geom = _scan_table_geom(job.debug_dir)
                source_map = _load_source_map(job.debug_dir)
                with job.lock:
                    job.raw_answer_json = raw_json
                    job.result = parsed
                    job.unresolved = unresolved
                    job.summary = summary
                    job.overlays = ovs_final
                    job.table_geom = table_geom
                    job.source_map = source_map
                    if job.elapsed_s <= 0:
                        job.elapsed_s = round(time.perf_counter() - t0, 2)
                    job.status = "done"
            except Exception as exc:
                with job.lock:
                    job.status = "error"
                    job.error = str(exc)
            finally:
                if proc is not None and proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass

    def shutdown_all(self) -> None:
        with self.lock:
            if self.stopping:
                return
            self.stopping = True
            procs = [j.proc for j in self.jobs.values() if j.proc is not None]
        for p in procs:
            _kill_proc_tree(p)
        self._job_guard.close()
        for _ in range(10):
            try:
                if self.temp_root.exists():
                    shutil.rmtree(self.temp_root, ignore_errors=False)
                break
            except OSError:
                time.sleep(0.15)
        if self.temp_root.exists():
            shutil.rmtree(self.temp_root, ignore_errors=True)


def _make_handler(ctx: StudioContext) -> type[BaseHTTPRequestHandler]:
    class StudioHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # keep console clean

        def _valid_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            allowed = {
                f"127.0.0.1:{ctx.port}",
                f"localhost:{ctx.port}",
            }
            return host in allowed

        def _check_cookie_token(self) -> bool:
            raw_cookie = self.headers.get("Cookie") or ""
            if not raw_cookie:
                return False
            c = SimpleCookie()
            try:
                c.load(raw_cookie)
            except Exception:
                return False
            morsel = c.get(_COOKIE_NAME)
            if morsel is None:
                return False
            return hmac.compare_digest(morsel.value, ctx.token)

        def _is_authenticated_get(self, query: str) -> bool:
            return (
                self._check_header_token()
                or self._check_query_token(query)
                or self._check_cookie_token()
            )

        def _is_authenticated_post(self) -> bool:
            # Always require custom header token on mutating POST endpoints to block
            # cross-port CSRF from other apps on 127.0.0.1 (SameSite ignores port).
            return self._check_header_token()

        def _check_header_token(self) -> bool:
            tok = self.headers.get("X-Studio-Token") or ""
            return bool(tok) and hmac.compare_digest(tok, ctx.token)

        def _check_query_token(self, query: str) -> bool:
            qs = urllib.parse.parse_qs(query)
            tok = (qs.get("token") or [""])[0]
            return bool(tok) and hmac.compare_digest(tok, ctx.token)

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _send_bytes(self, code: int, data: bytes, ctype: str, download_name: str | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if download_name:
                safe_ascii = re.sub(r"[^A-Za-z0-9._\-]", "_", download_name)
                encoded = urllib.parse.quote(download_name)
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{encoded}',
                )
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._send_json(403, {"error": "Invalid Host header"})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == "/":
                has_qtok = self._check_query_token(parsed.query)
                has_ctok = self._check_cookie_token()
                if not (has_qtok or has_ctok):
                    self._send_json(403, {"error": "Invalid or missing session token"})
                    return
                ctx.mark_ping()
                nonce = secrets.token_urlsafe(16)
                tok_script = f'<script nonce="{nonce}">window.__STUDIO_TOKEN__ = {json.dumps(ctx.token)};</script></head>'
                html = (
                    ctx.ui_html
                    .replace("<script>", f'<script nonce="{nonce}">', 1)
                    .replace("</head>", tok_script, 1)
                    .encode("utf-8")
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if has_qtok:
                    self.send_header(
                        "Set-Cookie",
                        f"{_COOKIE_NAME}={ctx.token}; HttpOnly; SameSite=Strict; Path=/",
                    )
                self.send_header(
                    "Content-Security-Policy",
                    f"default-src 'self'; script-src 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                )
                self.end_headers()
                self.wfile.write(html)
                return

            if path == "/api/prefs":
                if not self._is_authenticated_get(parsed.query):
                    self._send_json(403, {"error": "Forbidden"})
                    return
                ctx.mark_ping()
                self._send_json(200, _load_prefs())
                return

            if path == "/api/info":
                if not self._is_authenticated_get(parsed.query):
                    self._send_json(403, {"error": "Forbidden"})
                    return
                ctx.mark_ping()
                mi = detect_memory_info()
                prefs = _load_prefs()
                eff_mode = ctx.low_mem_mode
                if eff_mode == "auto" and prefs.get("lowMem") in ("on", "off"):
                    eff_mode = str(prefs["lowMem"])
                eff_prof = resolve_memory_profile(eff_mode)
                from smetchik.parsers import export_valid_units

                self._send_json(
                    200,
                    {
                        "name": "Сметчик",
                        "version": APP_VERSION,
                        "company": "AI_Nikitka93",
                        "author": "Кизевич Никита",
                        "copyright": "© 2026 AI_Nikitka93 — Кизевич Никита.",
                        "license": "MIT",
                        "frozen": is_frozen(),
                        "total_ram_gib": round(mi.total_gib, 1) if mi else None,
                        "available_ram_gib": round(mi.available_gib, 1) if mi else None,
                        "low_mem_active": eff_prof.low_mem,
                        "low_mem_mode": eff_mode,
                        "low_mem_reason": eff_prof.reason,
                        "ocr_threads": _auto_cpu_threads(),
                        "valid_units": export_valid_units(),
                    },
                )
                return

            if path.startswith("/api/jobs/") and path.endswith("/status"):
                if not self._is_authenticated_get(parsed.query):
                    self._send_json(403, {"error": "Forbidden"})
                    return
                ctx.mark_ping()
                parts = path.split("/")
                if len(parts) != 5 or not _JOB_ID_RE.match(parts[3]):
                    self._send_json(400, {"error": "Invalid job id"})
                    return
                job = ctx.get_job(parts[3])
                if job is None:
                    self._send_json(404, {"error": "Job not found"})
                    return
                with job.lock:
                    resp = {
                        "job_id": job.job_id,
                        "doc_name": job.doc_name,
                        "total_pages": job.total_pages,
                        "status": job.status,
                        "events": list(job.events),
                        "overlays": list(job.overlays),
                        "table_geom": dict(job.table_geom),
                        "source_map": dict(job.source_map),
                        "result": job.result,
                        "unresolved": list(job.unresolved),
                        "raw_answer_json": job.raw_answer_json,
                        "summary": job.summary,
                        "elapsed_s": job.elapsed_s,
                        "error": job.error,
                    }
                self._send_json(200, resp)
                return

            if path.startswith("/artifacts/"):
                if not self._is_authenticated_get(parsed.query):
                    self._send_json(403, {"error": "Forbidden"})
                    return
                parts = path.split("/")
                if len(parts) != 4:
                    self._send_json(400, {"error": "Invalid artifact path"})
                    return
                job_id, fname = parts[2], urllib.parse.unquote(parts[3])
                if not _JOB_ID_RE.match(job_id) or not _OVERLAY_RE.match(fname):
                    self._send_json(400, {"error": "Invalid artifact name"})
                    return
                job = ctx.acquire_job_for_read(job_id)
                if job is None:
                    self._send_json(404, {"error": "Job not found"})
                    return
                try:
                    dbg_root = job.debug_dir.resolve()
                    target = (dbg_root / fname).resolve()
                    if not target.is_relative_to(dbg_root) or not target.is_file():
                        self._send_json(404, {"error": "Artifact not found"})
                        return
                    img_bytes = target.read_bytes()
                finally:
                    ctx.release_job_read(job)
                self._send_bytes(200, img_bytes, "image/png")
                return

            self._send_json(404, {"error": "Not found"})

        def _read_body(self, max_bytes: int) -> bytes | None:
            if (self.headers.get("Transfer-Encoding") or "").strip():
                self.close_connection = True
                self._send_json(400, {"error": "Transfer-Encoding is not supported; send Content-Length"})
                return None
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                return b""
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length < 0:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length > max_bytes:
                self.close_connection = True
                self._send_json(413, {"error": f"Payload exceeds {max_bytes // (1024 * 1024)} MiB limit"})
                return None
            buf = bytearray()
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                buf.extend(chunk)
                remaining -= len(chunk)
            if remaining > 0:
                self._send_json(400, {"error": "Truncated request body"})
                return None
            return bytes(buf)

        def _read_body_to_file(self, dst_path: Path, max_bytes: int) -> int | None:
            if (self.headers.get("Transfer-Encoding") or "").strip():
                self.close_connection = True
                self._send_json(400, {"error": "Transfer-Encoding is not supported; send Content-Length"})
                return None
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                dst_path.write_bytes(b"")
                return 0
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length < 0:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length > max_bytes:
                self.close_connection = True
                self._send_json(413, {"error": f"Payload exceeds {max_bytes // (1024 * 1024)} MiB limit"})
                return None
            remaining = length
            try:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                with dst_path.open("wb") as out_f:
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 1 << 20))
                        if not chunk:
                            break
                        out_f.write(chunk)
                        remaining -= len(chunk)
            except OSError as exc:
                dst_path.unlink(missing_ok=True)
                self._send_json(500, {"error": f"Upload write error: {exc}"})
                return None
            if remaining > 0:
                dst_path.unlink(missing_ok=True)
                self._send_json(400, {"error": "Truncated request body"})
                return None
            return length

        def do_POST(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._send_json(403, {"error": "Invalid Host header"})
                return
            if not self._is_authenticated_post():
                self._send_json(403, {"error": "Forbidden"})
                return
            ctx.mark_ping()
            path = urllib.parse.urlsplit(self.path).path

            if path == "/api/prefs":
                data = self._read_body(64 * 1024)
                if data is None:
                    return
                try:
                    saved = _save_prefs(json.loads(data.decode("utf-8")))
                    ctx.refresh_memory_profile()
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, saved)
                return

            if path == "/api/ping":
                self._send_json(200, {"ok": True})
                return

            if path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                parts = path.split("/")
                if len(parts) != 5 or not _JOB_ID_RE.match(parts[3]):
                    self._send_json(400, {"error": "Invalid job id"})
                    return
                ok = ctx.cancel_job(parts[3])
                self._send_json(200 if ok else 404, {"ok": ok})
                return

            if path == "/api/upload":
                if not ctx._upload_sem.acquire(blocking=False):
                    self._send_json(429, {"error": "Уже выполняется загрузка другого файла. Повторите через секунду."})
                    return
                try:
                    raw_name = self.headers.get("X-File-Name") or "document.pdf"
                    doc_name = _sanitize_doc_name(raw_name, "document.pdf")
                    ext = Path(doc_name).suffix.lower() or ".pdf"
                    if ext != ".pdf" and ext not in SUPPORTED_IMAGE_EXTS:
                        self.close_connection = True
                        self._send_json(400, {"error": "Поддерживаются только PDF и изображения (.png, .jpg, .webp, .bmp, .tif)"})
                        return
                    tmp_up = ctx.temp_root / f".up_{secrets.token_hex(8)}{ext}"
                    try:
                        n_bytes = self._read_body_to_file(tmp_up, MAX_UPLOAD_BYTES)
                        if n_bytes is None:
                            return
                        if ext == ".pdf":
                            with tmp_up.open("rb") as fh:
                                head = fh.read(5)
                            if head != b"%PDF-":
                                self._send_json(400, {"error": "Файл не является корректным PDF (нет заголовка %PDF-)"})
                                return
                        elif not _is_valid_image_file(tmp_up):
                            self._send_json(400, {"error": "Файл не является корректным изображением"})
                            return
                        job = ctx.create_job_from_file(doc_name, tmp_up, input_ext=ext)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    finally:
                        tmp_up.unlink(missing_ok=True)
                finally:
                    ctx._upload_sem.release()
                self._send_json(
                    200,
                    {"job_id": job.job_id, "doc_name": job.doc_name, "total_pages": job.total_pages},
                )
                return

            if path == "/api/upload-images":
                if not ctx._upload_sem.acquire(blocking=False):
                    self._send_json(429, {"error": "Уже выполняется загрузка другого пакета. Повторите через секунду."})
                    return
                try:
                    tmp_batch = ctx.temp_root / f".batch_{secrets.token_hex(8)}.bin"
                    try:
                        n_bytes = self._read_body_to_file(tmp_batch, MAX_BATCH_UPLOAD_BYTES)
                        if n_bytes is None:
                            return
                        raw_name = self.headers.get("X-File-Name") or "Фото (пакет)"
                        doc_name = _sanitize_doc_name(raw_name, "Фото (пакет)")
                        job = ctx.create_batch_image_job_from_file(doc_name, tmp_batch)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    finally:
                        tmp_batch.unlink(missing_ok=True)
                finally:
                    ctx._upload_sem.release()
                self._send_json(
                    200,
                    {"job_id": job.job_id, "doc_name": job.doc_name, "total_pages": job.total_pages},
                )
                return

            if path == "/api/export/xlsx":
                if not ctx._export_sem.acquire(blocking=False):
                    self._send_json(429, {"error": "Уже выполняется экспорт. Повторите через секунду."})
                    return
                try:
                    data = self._read_body(20 * 1024 * 1024)
                    if data is None:
                        return
                    try:
                        payload = xlsx_export.validate_export_payload(json.loads(data.decode("utf-8")))
                        xlsx = xlsx_export.build_xlsx_bytes(payload)
                    except Exception as exc:
                        self._send_json(400, {"error": f"Export error: {exc}"})
                        return
                finally:
                    ctx._export_sem.release()
                self._send_bytes(
                    200,
                    xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    download_name="smeta.xlsx",
                )
                return

            if path == "/api/export/csv":
                if not ctx._export_sem.acquire(blocking=False):
                    self._send_json(429, {"error": "Уже выполняется экспорт. Повторите через секунду."})
                    return
                try:
                    data = self._read_body(20 * 1024 * 1024)
                    if data is None:
                        return
                    try:
                        payload = xlsx_export.validate_export_payload(json.loads(data.decode("utf-8")))
                        preset = str(payload.get("preset") or "1c_materials")
                        if preset not in ("1c_materials", "grand_works"):
                            preset = "1c_materials"
                        csv_bytes = xlsx_export.build_csv_bytes(payload, preset=preset)
                    except Exception as exc:
                        self._send_json(400, {"error": f"Export error: {exc}"})
                        return
                finally:
                    ctx._export_sem.release()
                self._send_bytes(
                    200,
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    download_name=f"{preset}.csv",
                )
                return

            self._send_json(404, {"error": "Not found"})

    return StudioHandler


def _find_chromium_app_browser() -> str | None:
    candidates = [
        shutil.which("msedge"),
        shutil.which("msedge.exe"),
        shutil.which("chrome"),
        shutil.which("chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def _launch_app_window(url: str, profile_dir: Path) -> None:
    exe = _find_chromium_app_browser()
    if exe:
        profile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                exe,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1440,900",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        webbrowser.open(url)


def _sweep_stale_temp_dirs() -> None:
    try:
        tmp_base = Path(tempfile.gettempdir())
        cutoff = time.time() - STALE_TEMP_MAX_AGE_SEC
        for entry in tmp_base.iterdir():
            if entry.name.startswith("sm_st_") and not entry.is_symlink() and entry.is_dir():
                try:
                    if entry.stat().st_mtime < cutoff:
                        shutil.rmtree(entry, ignore_errors=True)
                except OSError:
                    pass
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch Smetchik Studio local offline desktop app.")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="Port (0 = ephemeral free port)")
    parser.add_argument("--no-browser", action="store_true", help="Start server without opening a window")
    parser.add_argument("--idle-timeout", type=int, default=60, help="Auto-shutdown idle seconds (0 disables)")
    parser.add_argument(
        "--low-mem",
        choices=("auto", "on", "off"),
        default="auto",
        help="Memory profile for 8 GB PCs: auto (default), on, off",
    )
    parser.add_argument("--version", action="version", version=f"smetchik-studio {APP_VERSION}")
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost"):
        print("Error: Smetchik Studio refuses to bind to non-loopback addresses.", file=sys.stderr)
        return 2

    _sweep_stale_temp_dirs()
    temp_root = Path(tempfile.mkdtemp(prefix="sm_st_"))
    token = secrets.token_urlsafe(32)
    ctx = StudioContext(temp_root=temp_root, token=token, idle_timeout=args.idle_timeout, low_mem=args.low_mem)
    atexit.register(ctx.shutdown_all)

    server = ThreadingHTTPServer((args.host, args.port), _make_handler(ctx))
    server.daemon_threads = True
    if hasattr(signal, "SIGTERM"):
        signal.signal(
            signal.SIGTERM,
            lambda _signum, _frame: threading.Thread(target=server.shutdown, daemon=True).start(),
        )
    ctx.port = server.server_address[1]
    url = f"http://{args.host}:{ctx.port}/?token={token}"

    print(f"Smetchik Studio {APP_VERSION} running offline at http://{args.host}:{ctx.port}/ ({ctx.mem_profile.reason})", flush=True)
    if not args.no_browser:
        _launch_app_window(url, temp_root / "browser_profile")
    else:
        print(f"READY_URL={url}", flush=True)

    if args.idle_timeout > 0:
        def _watchdog() -> None:
            while not ctx.stopping:
                time.sleep(3)
                now = time.monotonic()
                if ctx.client_seen and not ctx.has_running_job():
                    if now - ctx.last_ping > args.idle_timeout:
                        server.shutdown()
                        break
                elif not ctx.client_seen and not args.no_browser:
                    if now - ctx.started_at > FIRST_CLIENT_TIMEOUT_SEC:
                        server.shutdown()
                        break

        threading.Thread(target=_watchdog, daemon=True).start()

    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ctx.shutdown_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
