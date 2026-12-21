"""Tests for offline Smetchik Studio (xlsx_export + loopback HTTP server security & demo E2E)."""
from __future__ import annotations

import http.client
import io
import json
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import studio_app  # noqa: E402
import xlsx_export  # noqa: E402


def _sample_payload() -> dict:
    return {
        "doc_name": "demo_sample.pdf",
        "currency": "BYN",
        "materials": [
            {
                "page": 3,
                "pos": "1.1",
                "name": "Кабель оптический",
                "mark": "ОКЛ-8",
                "unit": "км",
                "qty": 0.5,
                "price": 1200.0,
                "status": "verified",
                "edited": True,
            },
            {
                "page": 4,
                "pos": "1.2",
                "name": "Кабель оптический",
                "mark": "ОКЛ-8",
                "unit": "км",
                "qty": 1.5,
                "price": 1000.0,
                "status": "auto",
                "edited": False,
            },
            {
                "page": 4,
                "pos": "2.1",
                "name": "=CMD|' /C calc'!A0\x00test",
                "mark": "ПНД-63",
                "unit": "м",
                "qty": 10,
                "price": None,
                "status": "auto",
                "edited": False,
            },
        ],
        "works": [
            {
                "page": 2,
                "name": "Прокладка кабеля в трубе",
                "unit": "км",
                "qty": 2.0,
                "price": 500.0,
                "status": "verified",
                "edited": False,
            }
        ],
        "summary": {"elapsed_s": 1.23, "pages": []},
        "audit_log": [
            {
                "section": "Материалы",
                "row_label": "1.1",
                "field": "qty",
                "before": "0.4",
                "after": "0.5",
                "ts": "12:00:00",
            }
        ],
    }


def test_xlsx_export_structure_formulas_and_injection_guard():
    data = xlsx_export.build_xlsx_bytes(_sample_payload())
    assert data.startswith(b"PK\x03\x04")
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        names = set(zf.namelist())
        for part in (
            "[Content_Types].xml",
            "xl/workbook.xml",
            "xl/styles.xml",
            "xl/worksheets/sheet1.xml",
            "xl/worksheets/sheet2.xml",
            "xl/worksheets/sheet3.xml",
            "xl/worksheets/sheet4.xml",
        ):
            assert part in names
        wb = zf.read("xl/workbook.xml").decode("utf-8")
        assert "Сводная_СО" in wb
        assert "СО_по_листам" in wb
        assert "ВОР" in wb
        assert "Аудит" in wb

        s1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "SUM(G2:G" in s1
        assert "&#x27;=CMD" in s1 or "'=CMD" in s1
        assert "\x00" not in s1

        s2 = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
        assert "SUM(H2:H" in s2
        s4 = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
        assert "'СО_по_листам'!H" in s4
        assert "'ВОР'!F" in s4
        assert "SUM(B8:B9)" in s4


def test_csv_export_bom_presets_and_injection_guard():
    payload = _sample_payload()
    mat_csv = xlsx_export.build_csv_bytes(payload, preset="1c_materials")
    assert mat_csv.startswith(b"\xef\xbb\xbf")
    mat_txt = mat_csv.decode("utf-8-sig")
    assert ";" in mat_txt
    assert "'=CMD" in mat_txt
    assert "\x00" not in mat_txt
    # Aggregated 0.5 + 1.5 = 2 for identical ОКЛ-8
    assert "ОКЛ-8;км;2;" in mat_txt

    wrk_csv = xlsx_export.build_csv_bytes(payload, preset="grand_works")
    assert wrk_csv.startswith(b"\xef\xbb\xbf")
    wrk_txt = wrk_csv.decode("utf-8-sig")
    assert "Прокладка кабеля в трубе" in wrk_txt


def test_studio_server_security_demo_and_exports(tmp_path):
    import threading
    from http.server import ThreadingHTTPServer

    token = "test-session-token-123456"
    ctx = studio_app.StudioContext(temp_root=tmp_path / "jobs", token=token, idle_timeout=0)
    server = ThreadingHTTPServer(("127.0.0.1", 0), studio_app._make_handler(ctx))
    ctx.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        def req(method: str, path: str, body: bytes | None = None, headers: dict | None = None):
            c = http.client.HTTPConnection("127.0.0.1", ctx.port, timeout=15)
            try:
                c.request(method, path, body=body, headers=headers or {})
                resp = c.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                c.close()

        # 1. Missing/wrong token -> 403
        assert req("GET", "/")[0] == 403
        assert req("POST", "/api/upload", body=b"%PDF-", headers={"X-Studio-Token": "wrong"})[0] == 403

        # 2. Demo endpoint removed -> 404
        assert req("POST", "/api/demo", headers={"X-Studio-Token": token})[0] == 404

        # 3. Invalid Host (DNS-rebinding guard) -> 403
        assert req("GET", f"/?token={token}", headers={"Host": "evil.example.com"})[0] == 403

        # 4. Valid token root -> 200 HTML with strict CSP, zero Demo controls, and industrial UI contracts
        st, hdrs, raw_body = req("GET", f"/?token={token}")
        body = raw_body.decode("utf-8")
        assert st == 200
        assert "default-src 'self'" in (hdrs.get("Content-Security-Policy") or "")
        assert token in body
        assert "btnRunDemo" not in body and "btnWelcomeDemo" not in body
        assert "#F1F0EC" not in body and "#FAF9F6" not in body
        assert "steps-strip" not in body
        for req_id in ('id="btnTheme"', 'id="btnUndo"', 'id="btnRedo"', 'id="btnSearchGo"'):
            assert req_id in body

        # 5. Non-PDF upload -> 400
        assert req(
            "POST",
            "/api/upload",
            body=b"not a pdf",
            headers={"X-Studio-Token": token, "X-File-Name": urllib.parse.quote("fake.pdf")},
        )[0] == 400

        # 6. Path traversal on artifacts -> 400
        assert req("GET", f"/artifacts/0123456789abcdef/..%2Fsecret.png?token={token}")[0] == 400

        # 7. Real PDF upload -> completes with 4 materials, 8 works & real PNG overlays
        tests_dir = str(ROOT / "tests")
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        from generate_synthetic_pdfs import generate_synthetic_project

        sample_pdf = tmp_path / "sample.pdf"
        generate_synthetic_project(sample_pdf, noisy=False)
        st, _, raw = req(
            "POST",
            "/api/upload",
            body=sample_pdf.read_bytes(),
            headers={
                "X-Studio-Token": token,
                "Content-Type": "application/pdf",
                "X-File-Name": urllib.parse.quote("sample.pdf"),
            },
        )
        upload = json.loads(raw.decode("utf-8"))
        assert st == 200
        job_id = upload["job_id"]

        deadline = time.monotonic() + 90
        status_data = {}
        while time.monotonic() < deadline:
            _, _, sraw = req("GET", f"/api/jobs/{job_id}/status", headers={"X-Studio-Token": token})
            status_data = json.loads(sraw.decode("utf-8"))
            if status_data["status"] in ("done", "error"):
                break
            time.sleep(0.5)
        assert status_data.get("status") == "done", f"Upload job failed: {status_data}"
        assert len(status_data["result"]["materials"]) == 4
        assert len(status_data["result"]["works"]) == 8
        assert len(status_data["overlays"]) >= 2

        ov_file = status_data["overlays"][0]["file"]
        ost, _, png_bytes = req("GET", f"/artifacts/{job_id}/{ov_file}?token={token}")
        assert ost == 200 and png_bytes.startswith(b"\x89PNG")

        # 8. Export XLSX & CSV endpoints
        payload_bytes = json.dumps(_sample_payload(), ensure_ascii=False).encode("utf-8")
        xst, _, xb = req(
            "POST",
            "/api/export/xlsx",
            body=payload_bytes,
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
        )
        assert xst == 200 and xb.startswith(b"PK\x03\x04")

        cst, _, cb = req(
            "POST",
            "/api/export/csv",
            body=payload_bytes,
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
        )
        assert cst == 200 and cb.startswith(b"\xef\xbb\xbf")
    finally:
        server.shutdown()
        server.server_close()
        ctx.shutdown_all()
