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
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_HTML_PATH = Path(__file__).resolve().parent / "studio_ui.html"
SOLVE_PY = ROOT_DIR / "solve.py"
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

_PAGE_LINE_RE = re.compile(
    r"^\[P(\d+)(?:_t(\d+))?\]\s+rot=(\d+)\s+skew=([-\d.]+)\s+(.*)$"
)
_DONE_LINE_RE = re.compile(r"^Done in ([\d.]+)s:\s+(\d+) materials,\s+(\d+) works")
_OVERLAY_RE = re.compile(r"^page_(\d+)(?:_t(\d+))?_(materials|works|ignore)\.png$")
_JOB_ID_RE = re.compile(r"^[a-f0-9]{16}$")

# Import pure-stdlib exporter from same directory
sys.path.insert(0, str(Path(__file__).resolve().parent))
import xlsx_export  # noqa: E402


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
        m = _OVERLAY_RE.match(p.name)
        if not m:
            continue
        out.append(
            {
                "file": p.name,
                "page": int(m.group(1)),
                "table_index": int(m.group(2)) if m.group(2) is not None else 0,
                "kind": m.group(3),
            }
        )
    out.sort(key=lambda o: (o["page"], o["table_index"]))
    return out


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
            )
        else:
            proc.terminate()
            proc.wait(timeout=4)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _count_pdf_pages(pdf_path: Path) -> int:
    import pymupdf

    with pymupdf.open(str(pdf_path)) as doc:
        if doc.is_encrypted:
            raise ValueError("PDF защищён паролем (encrypted)")
        return int(doc.page_count)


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
    result: dict[str, Any] = field(default_factory=lambda: {"materials": [], "works": []})
    raw_answer_json: str = ""
    summary: dict[str, Any] = field(default_factory=dict)
    elapsed_s: float = 0.0
    error: str = ""
    proc: subprocess.Popen[str] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class StudioContext:
    def __init__(self, temp_root: Path, token: str, idle_timeout: int = 60) -> None:
        self.temp_root = temp_root
        self.token = token
        self.idle_timeout = idle_timeout
        self.jobs: dict[str, JobState] = {}
        self.lock = threading.Lock()
        self.client_seen = False
        self.last_ping = time.monotonic()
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

    def create_job(self, doc_name: str, pdf_bytes: bytes) -> JobState:
        job_id = secrets.token_hex(8)
        job_dir = self.temp_root / job_id
        debug_dir = job_dir / "dbg"
        job_dir.mkdir(parents=True, exist_ok=True)
        in_pdf = job_dir / "input.pdf"
        out_json = job_dir / "answer.json"
        in_pdf.write_bytes(pdf_bytes)

        total_pages = _count_pdf_pages(in_pdf)
        job = JobState(
            job_id=job_id,
            doc_name=doc_name,
            job_dir=job_dir,
            input_pdf=in_pdf,
            output_json=out_json,
            debug_dir=debug_dir,
            total_pages=total_pages,
        )
        with self.lock:
            self.jobs[job_id] = job
        t = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        t.start()
        return job

    def _run_job(self, job: JobState) -> None:
        t0 = time.perf_counter()
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [
            sys.executable,
            "-X",
            "utf8",
            "-u",
            str(SOLVE_PY),
            str(job.input_pdf),
            str(job.output_json),
            "--debug-dir",
            str(job.debug_dir),
            "-v",
        ]
        last_lines: list[str] = []
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT_DIR),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            with job.lock:
                job.proc = proc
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
                    with job.lock:
                        job.events.append(ev)
                        job.overlays = _scan_overlays(job.debug_dir)
                else:
                    md = _DONE_LINE_RE.match(line.strip())
                    if md:
                        with job.lock:
                            job.elapsed_s = float(md.group(1))
            rc = proc.wait()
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
            with job.lock:
                job.raw_answer_json = raw_json
                job.result = parsed
                job.summary = summary
                job.overlays = _scan_overlays(job.debug_dir)
                if job.elapsed_s <= 0:
                    job.elapsed_s = round(time.perf_counter() - t0, 2)
                job.status = "done"
        except Exception as exc:
            with job.lock:
                job.status = "error"
                job.error = str(exc)

    def shutdown_all(self) -> None:
        with self.lock:
            if self.stopping:
                return
            self.stopping = True
            procs = [j.proc for j in self.jobs.values() if j.proc is not None]
        for p in procs:
            _kill_proc_tree(p)
        for _ in range(5):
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

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # keep console clean

        def _valid_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            allowed = {
                f"127.0.0.1:{ctx.port}",
                f"localhost:{ctx.port}",
                "127.0.0.1",
                "localhost",
            }
            return host in allowed

        def _check_header_token(self) -> bool:
            tok = self.headers.get("X-Studio-Token") or ""
            return hmac.compare_digest(tok, ctx.token)

        def _check_query_token(self, query: str) -> bool:
            qs = urllib.parse.parse_qs(query)
            tok = (qs.get("token") or [""])[0]
            return hmac.compare_digest(tok, ctx.token)

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_bytes(self, code: int, data: bytes, ctype: str, download_name: str | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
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
                if not self._check_query_token(parsed.query):
                    self._send_json(403, {"error": "Invalid or missing session token"})
                    return
                ctx.mark_ping()
                tok_script = f'<script>window.__STUDIO_TOKEN__ = {json.dumps(ctx.token)};</script></head>'
                html = ctx.ui_html.replace("</head>", tok_script, 1).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                )
                self.end_headers()
                self.wfile.write(html)
                return

            if path.startswith("/api/jobs/") and path.endswith("/status"):
                if not self._check_header_token():
                    self._send_json(403, {"error": "Forbidden"})
                    return
                ctx.mark_ping()
                parts = path.split("/")
                if len(parts) != 5 or not _JOB_ID_RE.match(parts[3]):
                    self._send_json(400, {"error": "Invalid job id"})
                    return
                job = ctx.jobs.get(parts[3])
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
                        "result": job.result,
                        "raw_answer_json": job.raw_answer_json,
                        "summary": job.summary,
                        "elapsed_s": job.elapsed_s,
                        "error": job.error,
                    }
                self._send_json(200, resp)
                return

            if path.startswith("/artifacts/"):
                if not (self._check_header_token() or self._check_query_token(parsed.query)):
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
                job = ctx.jobs.get(job_id)
                if job is None:
                    self._send_json(404, {"error": "Job not found"})
                    return
                dbg_root = job.debug_dir.resolve()
                target = (dbg_root / fname).resolve()
                if not target.is_relative_to(dbg_root) or not target.is_file():
                    self._send_json(404, {"error": "Artifact not found"})
                    return
                self._send_bytes(200, target.read_bytes(), "image/png")
                return

            self._send_json(404, {"error": "Not found"})

        def _read_body(self, max_bytes: int) -> bytes | None:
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
            return bytes(buf)

        def do_POST(self) -> None:  # noqa: N802
            if not self._valid_host():
                self._send_json(403, {"error": "Invalid Host header"})
                return
            if not self._check_header_token():
                self._send_json(403, {"error": "Forbidden"})
                return
            ctx.mark_ping()
            path = urllib.parse.urlsplit(self.path).path

            if path == "/api/ping":
                self._send_json(200, {"ok": True})
                return

            if path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if path == "/api/upload":
                data = self._read_body(MAX_UPLOAD_BYTES)
                if data is None:
                    return
                if not data.startswith(b"%PDF-"):
                    self._send_json(400, {"error": "Файл не является корректным PDF (нет заголовка %PDF-)"})
                    return
                raw_name = self.headers.get("X-File-Name") or "document.pdf"
                doc_name = Path(urllib.parse.unquote(raw_name)).name or "document.pdf"
                if len(doc_name) > 120:
                    doc_name = doc_name[:120]
                try:
                    job = ctx.create_job(doc_name, data)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(
                    200,
                    {"job_id": job.job_id, "doc_name": job.doc_name, "total_pages": job.total_pages},
                )
                return

            if path == "/api/export/xlsx":
                data = self._read_body(20 * 1024 * 1024)
                if data is None:
                    return
                try:
                    payload = json.loads(data.decode("utf-8"))
                    xlsx = xlsx_export.build_xlsx_bytes(payload)
                except Exception as exc:
                    self._send_json(400, {"error": f"Export error: {exc}"})
                    return
                self._send_bytes(
                    200,
                    xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    download_name="smeta.xlsx",
                )
                return

            if path == "/api/export/csv":
                data = self._read_body(20 * 1024 * 1024)
                if data is None:
                    return
                try:
                    payload = json.loads(data.decode("utf-8"))
                    preset = str(payload.get("preset") or "1c_materials")
                    if preset not in ("1c_materials", "grand_works"):
                        preset = "1c_materials"
                    csv_bytes = xlsx_export.build_csv_bytes(payload, preset=preset)
                except Exception as exc:
                    self._send_json(400, {"error": f"Export error: {exc}"})
                    return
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch Smetchik Studio local offline desktop app.")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=0, help="Port (0 = ephemeral free port)")
    parser.add_argument("--no-browser", action="store_true", help="Start server without opening a window")
    parser.add_argument("--idle-timeout", type=int, default=60, help="Auto-shutdown idle seconds (0 disables)")
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost"):
        print("Error: Smetchik Studio refuses to bind to non-loopback addresses.", file=sys.stderr)
        return 2

    temp_root = Path(tempfile.mkdtemp(prefix="sm_st_"))
    token = secrets.token_urlsafe(32)
    ctx = StudioContext(temp_root=temp_root, token=token, idle_timeout=args.idle_timeout)
    atexit.register(ctx.shutdown_all)

    server = ThreadingHTTPServer((args.host, args.port), _make_handler(ctx))
    server.daemon_threads = True
    ctx.port = server.server_address[1]
    url = f"http://{args.host}:{ctx.port}/?token={token}"

    print(f"Smetchik Studio running offline at http://{args.host}:{ctx.port}/", flush=True)
    if not args.no_browser:
        _launch_app_window(url, temp_root / "browser_profile")
    else:
        print(f"READY_URL={url}", flush=True)

    if args.idle_timeout > 0:
        def _watchdog() -> None:
            while not ctx.stopping:
                time.sleep(3)
                if ctx.client_seen and not ctx.has_running_job():
                    if time.monotonic() - ctx.last_ping > args.idle_timeout:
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
