"""Tests for offline Smetchik Studio (xlsx_export + loopback HTTP server security & demo E2E)."""
from __future__ import annotations

import http.client
import io
import json
import re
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
        assert hdrs.get("X-Content-Type-Options") == "nosniff"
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
        xst, xhdrs, xb = req(
            "POST",
            "/api/export/xlsx",
            body=payload_bytes,
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
        )
        assert xst == 200 and xb.startswith(b"PK\x03\x04")
        assert xhdrs.get("X-Content-Type-Options") == "nosniff"

        cst, _, cb = req(
            "POST",
            "/api/export/csv",
            body=payload_bytes,
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
        )
        assert cst == 200 and cb.startswith(b"\xef\xbb\xbf")

        # 9. Single PNG upload + 2-image batch upload + corrupt image rejected (400)
        import io
        import struct
        import pypdfium2 as pdfium
        from PIL import Image

        sdoc = pdfium.PdfDocument(str(sample_pdf))
        try:
            b0 = sdoc[0].render(scale=150 / 72.0)
            b1 = sdoc[1].render(scale=150 / 72.0)
            try:
                p_buf = io.BytesIO()
                Image.fromarray(b0.to_numpy()[:, :, :3][:, :, ::-1]).save(p_buf, format="PNG")
                p_png = p_buf.getvalue()
                j_buf = io.BytesIO()
                Image.fromarray(b1.to_numpy()[:, :, :3][:, :, ::-1]).save(j_buf, format="JPEG")
                p_jpg = j_buf.getvalue()
            finally:
                b0.close()
                b1.close()
        finally:
            sdoc.close()

        assert req(
            "POST",
            "/api/upload",
            body=b"corrupt-image",
            headers={"X-Studio-Token": token, "X-File-Name": urllib.parse.quote("bad.png")},
        )[0] == 400

        ist, _, iraw = req(
            "POST",
            "/api/upload",
            body=p_png,
            headers={"X-Studio-Token": token, "X-File-Name": urllib.parse.quote("page1.png")},
        )
        assert ist == 200
        ijob = json.loads(iraw.decode("utf-8"))
        assert ijob["total_pages"] == 1

        def _pack_batch(items: list[tuple[str, bytes]]) -> bytes:
            out = bytearray(struct.pack(">I", len(items)))
            for name, content in items:
                nb = name.encode("utf-8")
                out.extend(struct.pack(">H", len(nb)))
                out.extend(nb)
                out.extend(struct.pack(">I", len(content)))
                out.extend(content)
            return bytes(out)

        assert req(
            "POST",
            "/api/upload-images",
            body=_pack_batch([("bad.png", b"broken")]),
            headers={"X-Studio-Token": token},
        )[0] == 400

        blank_buf = io.BytesIO()
        Image.new("RGB", (600, 400), (255, 255, 255)).save(blank_buf, format="PNG")
        bst, _, braw = req(
            "POST",
            "/api/upload-images",
            body=_pack_batch([("a.png", blank_buf.getvalue()), ("b.jpg", p_jpg)]),
            headers={"X-Studio-Token": token, "X-File-Name": urllib.parse.quote("batch.pdf")},
        )
        assert bst == 200
        bjob = json.loads(braw.decode("utf-8"))
        assert bjob["total_pages"] == 2
        b_deadline = time.monotonic() + 60
        b_status = {}
        while time.monotonic() < b_deadline:
            _, _, sraw = req("GET", f"/api/jobs/{bjob['job_id']}/status", headers={"X-Studio-Token": token})
            b_status = json.loads(sraw.decode("utf-8"))
            if b_status["status"] in ("done", "error"):
                break
            time.sleep(0.4)
        assert b_status.get("status") == "done", f"Batch image job failed: {b_status}"
        assert ctx.jobs[bjob["job_id"]].independent_pages is True

        # 10. Long (>120 char) image filename preserves extension; %00 null byte handled cleanly (no 500)
        long_name = ("спецификация_" * 12) + "лист1.png"
        assert len(long_name) > 120
        lst, _, lraw = req(
            "POST",
            "/api/upload",
            body=p_png,
            headers={"X-Studio-Token": token, "X-File-Name": urllib.parse.quote(long_name)},
        )
        assert lst == 200, f"Long .png filename failed: {lst} {lraw}"
        ljob = json.loads(lraw.decode("utf-8"))
        assert ljob["doc_name"].endswith(".png") and len(ljob["doc_name"]) <= 120

        nst, _, _ = req(
            "POST",
            "/api/upload",
            body=p_png,
            headers={"X-Studio-Token": token, "X-File-Name": "bad%00name.png"},
        )
        assert nst in (200, 400)

        # 11. Unresolved tab UI markers & zero /* ... */ comments in Studio HTML
        assert 'id="tabUnresolved"' in body
        assert 'id="cntUnresolved"' in body
        assert 'id="unresolvedBanner"' in body
        assert not re.search(r"/\*.*?\*/", body, re.DOTALL)

        # 12. Unsupported input extension rejected strictly (no silent .pdf fallback)
        import pytest
        with pytest.raises(ValueError):
            ctx.create_job("bad.exe", b"123", input_ext=".exe")

        # 13. Truncated PDF upload & Transfer-Encoding: chunked rejected with 400
        sp_raw = sample_pdf.read_bytes()
        assert req(
            "POST",
            "/api/upload",
            body=sp_raw[: len(sp_raw) // 3],
            headers={"X-Studio-Token": token, "X-File-Name": urllib.parse.quote("trunc.pdf")},
        )[0] == 400
        assert req(
            "POST",
            "/api/upload",
            body=b"5\r\nhello\r\n0\r\n\r\n",
            headers={
                "X-Studio-Token": token,
                "X-File-Name": urllib.parse.quote("chunk.pdf"),
                "Transfer-Encoding": "chunked",
            },
        )[0] == 400
    finally:
        server.shutdown()
        server.server_close()
        ctx.shutdown_all()


def test_scan_unresolved_rows_deduplicates_emitted_and_extracts_missing_qty(tmp_path: Path):
    import sys

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import studio_app

    dbg = tmp_path / "dbg"
    dbg.mkdir()
    cells_payload = {
        "page": 1,
        "table_index": 0,
        "kind": "materials",
        "reason": "header_match",
        "header_rows": 1,
        "col_roles": {"pos": 0, "name": 1, "mark": 2, "unit": 4, "qty": 5},
        "rows": [
            ["Поз.", "Наименование", "Марка", "", "Ед.", "Кол-во"],
            ["1", "Кабель ВВГнг-LS", "3x2,5", "", "м", "25"],
            ["2", "Оптический кросс LC", "LC-8", "", "шт.", "ee"],
            ["3", "Итого по разделу", "", "", "шт.", ""],
            ["4", "Шкаф телекоммуникационный 19\"", "ШК-19", "", "шт.", ""],
        ],
    }
    (dbg / "page_1_materials_cells.json").write_text(
        json.dumps(cells_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    parsed = {
        "materials": [{"page": 1, "pos": "1", "name": "Кабель ВВГнг-LS", "mark": "3x2,5", "unit": "м", "qty": 25}],
        "works": [],
    }
    unres = studio_app._scan_unresolved_rows(dbg, parsed)
    assert len(unres) == 2
    assert unres[0]["pos"] == "2" and unres[0]["name"] == "Оптический кросс LC"
    assert unres[0]["unit"] == "шт" and unres[0]["raw_qty"] == "ee"
    assert "ee" in unres[0]["reason"]
    assert unres[1]["pos"] == "4" and unres[1]["unit"] == "шт" and unres[1]["raw_qty"] == ""


def test_scan_unresolved_rows_handles_reserve_dash_works_materials_and_exact_dedup(tmp_path: Path):
    import sys

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import studio_app

    dbg = tmp_path / "dbg"
    dbg.mkdir()
    mat_payload = {
        "page": 1,
        "table_index": 0,
        "kind": "materials",
        "reason": "header_match",
        "header_rows": 1,
        "col_roles": {"pos": 0, "name": 1, "mark": 2, "unit": 4, "qty": 5},
        "rows": [
            ["Поз.", "Наименование", "Марка", "", "Ед.", "Кол-во"],
            ["1", "Кабель силовой медный", "ВВГ", "", "м", "10"],
            ["2", "Кабель", "КГ", "", "м", ""],
            ["2.2", "Резервная позиция", "—", "", "шт", "—"],
            ["2.3", "Резерв 2", "", "", "шт", "/"],
            ["2.4", "Нулевая строка", "", "", "шт", "0"],
            ["3", "Патч-панель", "PP-24", "", "шт", "ee"],
        ],
    }
    wrk_payload = {
        "page": 2,
        "table_index": 0,
        "kind": "works",
        "reason": "header_match",
        "header_rows": 1,
        "col_roles": {"num": 0, "name": 1, "unit": 2, "qty": 3},
        "rows": [
            ["№", "Наименование", "Ед.", "Кол-во"],
            ["", "Потребное количество материалов", "", ""],
            ["", "Кабель внутри блока материалов", "м", ""],
            ["2", "Монтаж муфты", "шт", ""],
        ],
    }
    (dbg / "page_1_materials_cells.json").write_text(json.dumps(mat_payload, ensure_ascii=False), encoding="utf-8")
    (dbg / "page_2_works_cells.json").write_text(json.dumps(wrk_payload, ensure_ascii=False), encoding="utf-8")
    parsed = {
        "materials": [{"page": 1, "pos": "1", "name": "Кабель силовой медный", "mark": "ВВГ", "unit": "м", "qty": 10}],
        "works": [],
    }
    unres = studio_app._scan_unresolved_rows(dbg, parsed)
    got = [(u["section"], u["page"], u["pos"], u["name"]) for u in unres]
    assert got == [
        ("materials", 1, "2", "Кабель"),
        ("materials", 1, "3", "Патч-панель"),
        ("works", 2, "", "Монтаж муфты"),
    ]


def test_xlsx_export_formula_escape_leading_ws_and_mixed_page_types():
    assert xlsx_export._safe_text("\n=SUM(A1)").startswith("'")
    assert xlsx_export._safe_text(" =1+1").startswith("'")
    assert xlsx_export._safe_text("\t@cmd").startswith("'")
    agg = xlsx_export._aggregate_materials([
        {"page": 1, "name": "Кабель", "mark": "M1", "unit": "м", "qty": 5},
        {"page": "2", "name": "Кабель", "mark": "M1", "unit": "м", "qty": 3},
    ])
    assert len(agg) == 1 and agg[0]["qty"] == 8.0 and agg[0]["pages"] == "1, 2"


def test_scan_unresolved_rows_skips_valid_dual_values_and_keeps_unreadable_dual(tmp_path: Path):
    import sys

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import studio_app

    dbg = tmp_path / "dbg"
    dbg.mkdir()
    wrk_payload = {
        "page": 2,
        "table_index": 0,
        "kind": "works",
        "reason": "header_match",
        "header_rows": 1,
        "col_roles": {"num": 0, "name": 1, "unit": 2, "qty": 3},
        "rows": [
            ["№", "Наименование", "Ед.", "Кол-во"],
            ["2", "Установка опорных плит", "шт./м2", "4/1"],
            ["3", "Разработка грунта", "м3", "-/1,5"],
            ["4", "Монтаж кронштейна", "шт./м2", "ee/??"],
        ],
    }
    (dbg / "page_2_works_cells.json").write_text(json.dumps(wrk_payload, ensure_ascii=False), encoding="utf-8")
    parsed = {
        "materials": [],
        "works": [
            {"page": 2, "name": "Установка опорных плит", "unit": "шт", "qty": 4},
            {"page": 2, "name": "Установка опорных плит", "unit": "м2", "qty": 1},
            {"page": 2, "name": "Разработка грунта", "unit": "м3", "qty": 1.5},
        ],
    }
    unres = studio_app._scan_unresolved_rows(dbg, parsed)
    assert [(u["section"], u["page"], u["name"], u["raw_qty"]) for u in unres] == [
        ("works", 2, "Монтаж кронштейна", "ee/??"),
    ]
    ui_html = (ROOT / "scripts" / "studio_ui.html").read_text(encoding="utf-8")
    assert "Материалы в этом документе не обнаружены." in ui_html
    assert 'e.key === "Enter"' in ui_html


def test_v110_xlsx_cached_formula_values_and_schema_validation():
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    import pytest

    payload = {
        "doc_name": "test.pdf",
        "currency": "BYN",
        "materials": [
            {"page": 1, "pos": "1", "name": "Кабель", "mark": "ВВГ", "unit": "м", "qty": 10, "price": 5.5},
        ],
        "works": [
            {"page": 2, "name": "Прокладка", "unit": "м", "qty": 4, "price": 12.25},
        ],
        "audit_log": [],
    }
    raw = xlsx_export.build_xlsx_bytes(payload)
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        found_formulas = 0
        for sname in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml", "xl/worksheets/sheet4.xml"):
            root = ET.fromstring(zf.read(sname))
            for c in root.findall(".//m:c", ns):
                f_el = c.find("m:f", ns)
                if f_el is not None:
                    found_formulas += 1
                    v_el = c.find("m:v", ns)
                    assert v_el is not None and v_el.text, f"Missing cached <v> for {c.attrib.get('r')} in {sname}"
        assert found_formulas == 9  # 2*3 (s1,s2,s3) + 3 (s4)
        s4 = ET.fromstring(zf.read("xl/worksheets/sheet4.xml"))
        vals = {c.attrib["r"]: c.find("m:v", ns).text for c in s4.findall(".//m:c", ns) if c.find("m:v", ns) is not None}
        assert float(vals["B8"]) == 55.0
        assert float(vals["B9"]) == 49.0
        assert float(vals["B10"]) == 104.0

    for bad in ([], "str", {"materials": "bad"}, {"works": ["not-dict"]}, {"materials": [{} for _ in range(50_001)]}):
        with pytest.raises(ValueError):
            xlsx_export.validate_export_payload(bad)


def test_v110_studio_csp_nonce_strict_host_cancel_and_pdf_build(tmp_path: Path):
    import http.client
    import re
    import secrets
    import sys
    import threading
    from http.server import ThreadingHTTPServer
    from PIL import Image
    from pypdf import PdfReader

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import studio_app
    import pdf_build
    from smetchik.pdf_loader import iter_pdf_pages

    # 1. Verify lossless JPEG + RGBA flattening in pure-pypdf pdf_build
    import io
    jb = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 20, 200)).save(jb, format="JPEG", quality=92)
    pb = io.BytesIO()
    Image.new("RGBA", (64, 48), (0, 0, 0, 0)).save(pb, format="PNG")
    packed = tmp_path / "packed.pdf"
    assert pdf_build.pack_images_to_pdf([("a.jpg", jb.getvalue()), ("b.png", pb.getvalue())], packed) == 2
    reader = PdfReader(str(packed))
    im0 = reader.pages[0]["/Resources"]["/XObject"]["/Im0"].get_object()
    assert str(im0.get("/Filter")) == "/DCTDecode"
    loaded = list(iter_pdf_pages(packed))
    assert len(loaded) == 2 and int(loaded[1].image.mean()) == 255

    # 2. Verify run_studio.bat ASCII + CRLF + zero BOM + gated pause
    bat_bytes = (ROOT / "run_studio.bat").read_bytes()
    assert not bat_bytes.startswith(b"\xef\xbb\xbf")
    assert all(b < 128 for b in bat_bytes)
    assert b"\n" not in bat_bytes.replace(b"\r\n", b"")
    assert b'if "%NO_PAUSE%"=="" pause' in bat_bytes

    # 3. Verify CSP nonce, strict Host (port required), invalid export schema (400), cancel endpoint
    token = secrets.token_urlsafe(16)
    ctx = studio_app.StudioContext(temp_root=tmp_path / "st", token=token, idle_timeout=0)
    ctx.temp_root.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), studio_app._make_handler(ctx))
    ctx.port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", ctx.port, timeout=10)
        conn.request("GET", f"/?token={token}")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        csp = resp.getheader("Content-Security-Policy") or ""
        assert resp.status == 200
        m = re.search(r"script-src 'nonce-([^']+)'", csp)
        assert m, f"Missing nonce in CSP: {csp}"
        nonce = m.group(1)
        nonces = re.findall(r'<script nonce="([^"]+)">', body)
        assert len(nonces) == 2 and all(n == nonce for n in nonces)
        assert "<script>" not in body

        # Portless Host must be rejected (403)
        conn.request("POST", "/api/ping", headers={"Host": "127.0.0.1", "X-Studio-Token": token})
        assert conn.getresponse().status == 403
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", ctx.port, timeout=10)
        conn.request("POST", "/api/export/xlsx", body=b"[]", headers={"X-Studio-Token": token, "Content-Type": "application/json"})
        r_bad = conn.getresponse()
        r_bad.read()
        assert r_bad.status == 400

        conn.request("POST", "/api/jobs/0123456789abcdef/cancel", headers={"X-Studio-Token": token})
        r_c404 = conn.getresponse()
        r_c404.read()
        assert r_c404.status == 404

        conn.request("POST", "/api/jobs/bad!/cancel", headers={"X-Studio-Token": token})
        r_c400 = conn.getresponse()
        r_c400.read()
        assert r_c400.status == 400
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        ctx.shutdown_all()

    ui_html = (ROOT / "scripts" / "studio_ui.html").read_text(encoding="utf-8")
    for tok in ("beforeunload", "btnAddRow", "btnCancelJob", "windows-1251", "parseCsvLine", "deleteRow", "prefers-reduced-motion", 'cell("pos"', "btnAbout", "lowMemSel"):
        assert tok in ui_html, f"Missing UI contract token: {tok}"


def test_studio_cookie_f5_reload_and_csrf_post_guard(tmp_path):
    """Cookie enables F5 GET / reload, while mutating POST MUST reject cookie-only CSRF."""
    import threading
    from http.server import ThreadingHTTPServer

    token = "beta-csrf-test-token-7890"
    ctx = studio_app.StudioContext(temp_root=tmp_path / "jobs", token=token, idle_timeout=0)
    server = ThreadingHTTPServer(("127.0.0.1", 0), studio_app._make_handler(ctx))
    ctx.port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        def req(method: str, path: str, body: bytes | None = None, headers: dict | None = None):
            c = http.client.HTTPConnection("127.0.0.1", ctx.port, timeout=10)
            try:
                c.request(method, path, body=body, headers=headers or {})
                resp = c.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                c.close()

        # 1. GET /?token=... issues HttpOnly SameSite=Strict cookie
        st1, h1, _ = req("GET", f"/?token={token}")
        sc = h1.get("Set-Cookie") or ""
        assert st1 == 200 and "HttpOnly" in sc and "SameSite=Strict" in sc
        cookie_hdr = sc.split(";", 1)[0]

        # 2. F5 reload: GET / with cookie only -> 200 OK
        st2, _, _ = req("GET", "/", headers={"Cookie": cookie_hdr})
        assert st2 == 200

        # 3. Popperian negative test: cross-port CSRF POST with cookie ONLY (no X-Studio-Token) -> 403!
        st3, _, _ = req("POST", "/api/shutdown", body=b"", headers={"Cookie": cookie_hdr})
        assert st3 == 403

        st4, _, _ = req(
            "POST",
            "/api/prefs",
            body=b'{"lowMem":"off"}',
            headers={"Cookie": cookie_hdr, "Content-Type": "application/json"},
        )
        assert st4 == 403

        # 4. GET /api/info returns 1.3.0-beta and AI_Nikitka93 metadata
        st5, _, b5 = req("GET", "/api/info", headers={"X-Studio-Token": token})
        info = json.loads(b5.decode("utf-8"))
        assert st5 == 200 and info["version"] == "1.3.0-beta" and info["company"] == "AI_Nikitka93"
    finally:
        server.shutdown()
        server.server_close()
        ctx.shutdown_all()


def test_memory_profile_and_xlsx_unicode_digit_guard():
    """Verify low_mem profile thresholds & xlsx_export superscript page sorting safety."""
    from smetchik.memory import resolve_memory_profile

    p_on = resolve_memory_profile("on")
    p_off = resolve_memory_profile("off")
    assert p_on.low_mem is True and p_on.det_limit_side_len == 2000 and p_on.max_kept_jobs == 3
    assert p_off.low_mem is False and p_off.det_limit_side_len == 3600

    # Negative counterexample: Unicode superscript '²' as page must not crash with ValueError
    payload = _sample_payload()
    payload["materials"][0]["page"] = "²"
    data = xlsx_export.build_xlsx_bytes(payload)
    assert data.startswith(b"PK\x03\x04")
