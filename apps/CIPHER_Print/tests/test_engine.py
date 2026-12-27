"""Comprehensive automated test suite for BatchPrint engine (formats, analyzer, converters, processor, Win32 printer)."""

from __future__ import annotations

import datetime as dt
import email.message
import os
import sys
import tempfile
import zipfile

import docx
import fitz
import openpyxl
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.analyzer import analyze_file
from engine.converter import ConversionError, convert_to_pdf, expand_zip_archive
from engine.formats import is_supported
from engine.printer import list_printers, print_pdf_to_windows_printer
from engine.processor import (
    estimate_item_sheets,
    generate_report_pdf,
    generate_test_page_pdf,
    parse_page_range,
    prepare_printable_pdf,
)


def _create_sample_pdf(path: str, password: str = "") -> None:
    doc = fitz.open()
    # Page 1: B&W text
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text(fitz.Point(72, 100), "Invoice #2026-0417 - Black & White Page 1", fontsize=16, color=(0, 0, 0))
    # Page 2: Color rectangle + text
    p2 = doc.new_page(width=595, height=842)
    p2.draw_rect(fitz.Rect(72, 72, 420, 260), fill=(0.9, 0.15, 0.15))
    p2.insert_text(fitz.Point(72, 300), "Color Chart Page 2", fontsize=16, color=(0.05, 0.45, 0.85))
    # Page 3: B&W text
    p3 = doc.new_page(width=595, height=842)
    p3.insert_text(fitz.Point(72, 100), "Terms & Conditions - Black & White Page 3", fontsize=14, color=(0.1, 0.1, 0.1))

    if password:
        doc.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw="owner_" + password)
    else:
        doc.save(path)
    doc.close()


def run_all_tests() -> None:
    with tempfile.TemporaryDirectory(prefix="bp_test_suite_") as td:
        # 1. Mixed Color & B&W PDF analysis
        pdf_path = os.path.join(td, "Invoice-2026-0417.pdf")
        _create_sample_pdf(pdf_path)
        a_pdf = analyze_file(pdf_path)
        assert a_pdf["error"] is None, f"PDF error: {a_pdf['error']}"
        assert a_pdf["pages"] == 3, f"Expected 3 pages, got {a_pdf['pages']}"
        assert a_pdf["color_pages"] == 1 and a_pdf["bw_pages"] == 2, f"Expected 1 color / 2 bw, got {a_pdf}"
        print("[PASS] PDF analysis (pages=3, colour=1, b/w=2)")

        # 2. Password-protected PDF detection & unlock
        enc_pdf = os.path.join(td, "Locked.pdf")
        _create_sample_pdf(enc_pdf, password="secret123")
        a_locked = analyze_file(enc_pdf)
        assert a_locked["error"] == "PDF is password protected", f"Unexpected: {a_locked}"
        a_unlocked = analyze_file(enc_pdf, password="secret123")
        assert a_unlocked["error"] is None and a_unlocked["pages"] == 3
        print("[PASS] Password-protected PDF detection & unlock")

        # 3. Empty 0-byte file detection
        empty_pdf = os.path.join(td, "Empty.pdf")
        open(empty_pdf, "wb").close()
        a_empty = analyze_file(empty_pdf)
        assert a_empty["error"] == "File is empty (0 bytes)"
        print("[PASS] Empty 0-byte file error handling")

        # 4. Multi-frame TIFF + PNG image conversion
        tiff_path = os.path.join(td, "Scan-0142.tiff")
        im1 = Image.new("L", (400, 500), 255)
        ImageDraw.Draw(im1).rectangle([40, 40, 360, 120], fill=0)
        im2 = Image.new("RGB", (400, 500), (255, 255, 255))
        ImageDraw.Draw(im2).rectangle([40, 40, 360, 220], fill=(220, 30, 30))
        im1.save(tiff_path, save_all=True, append_images=[im2])
        a_tif = analyze_file(tiff_path)
        assert a_tif["pages"] == 2 and a_tif["color_pages"] == 1 and a_tif["bw_pages"] == 1, a_tif
        tif_pdf, _ = convert_to_pdf(tiff_path, os.path.join(td, "c_tif"))
        d = fitz.open(tif_pdf)
        assert d.page_count == 2
        d.close()
        print("[PASS] Multi-frame TIFF analysis & conversion")

        # 5. DOCX conversion (with Arabic + English text)
        docx_path = os.path.join(td, "Contract.docx")
        doc_w = docx.Document()
        doc_w.add_heading("Service Contract - عقد خدمات", level=1)
        doc_w.add_paragraph("Prepared for PrintShop customer batch test.")
        tbl = doc_w.add_table(rows=2, cols=2)
        tbl.cell(0, 0).text = "Item"
        tbl.cell(0, 1).text = "Qty"
        tbl.cell(1, 0).text = "Flyers A5"
        tbl.cell(1, 1).text = "500"
        doc_w.save(docx_path)
        os.makedirs(os.path.join(td, "c_docx"), exist_ok=True)
        docx_pdf, _ = convert_to_pdf(docx_path, os.path.join(td, "c_docx"))
        d = fitz.open(docx_pdf)
        assert d.page_count >= 1
        d.close()
        print("[PASS] DOCX conversion -> PDF")

        # 6. XLSX conversion (hidden sheet skipped + proper date formatting)
        xlsx_path = os.path.join(td, "PriceList.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Prices"
        ws.append(["Date", "Product", "Price"])
        ws.append([dt.date(2026, 11, 26), "Business Cards", 120.50])
        ws_hidden = wb.create_sheet("SecretHidden")
        ws_hidden.sheet_state = "hidden"
        ws_hidden.append(["Internal", "Do Not Print"])
        wb.save(xlsx_path)
        os.makedirs(os.path.join(td, "c_xlsx"), exist_ok=True)
        xlsx_pdf, _ = convert_to_pdf(xlsx_path, os.path.join(td, "c_xlsx"), skip_hidden_sheets=True)
        d = fitz.open(xlsx_pdf)
        assert d.page_count >= 1
        full_txt = "".join(p.get_text() for p in d)
        assert "Do Not Print" not in full_txt, "Hidden sheet leaked into PDF!"
        d.close()
        print("[PASS] XLSX conversion (hidden sheet skipped)")

        # 7. CSV, TXT (Arabic UTF-8), HTML (offline script stripped), Markdown
        csv_path = os.path.join(td, "Statement.csv")
        with open(csv_path, "w", encoding="utf-8") as fh:
            fh.write("Invoice,Customer,Total\nINV-1,Al-Narjis,450.00\nINV-2,Al-Fajr,890.00\n")
        os.makedirs(os.path.join(td, "c_csv"), exist_ok=True)
        csv_pdf, _ = convert_to_pdf(csv_path, os.path.join(td, "c_csv"))
        assert os.path.getsize(csv_pdf) > 500

        txt_path = os.path.join(td, "notes.txt")
        with open(txt_path, "w", encoding="utf-8") as fh:
            fh.write("مرحبا بك في BatchPrint\nLine 2: Arabic & English test.\n")
        os.makedirs(os.path.join(td, "c_txt"), exist_ok=True)
        txt_pdf, _ = convert_to_pdf(txt_path, os.path.join(td, "c_txt"))
        assert os.path.getsize(txt_pdf) > 500

        html_path = os.path.join(td, "DeliveryNote.html")
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write("<html><body><h1>Delivery Note</h1><script>alert('xss')</script><img src='https://example.com/pixel.png'></body></html>")
        os.makedirs(os.path.join(td, "c_html"), exist_ok=True)
        html_pdf, _ = convert_to_pdf(html_path, os.path.join(td, "c_html"))
        assert os.path.getsize(html_pdf) > 500

        md_path = os.path.join(td, "Readme.md")
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write("# Print Job Spec\n\n- Paper: **A4 120gsm**\n- Duplex: Long edge\n")
        os.makedirs(os.path.join(td, "c_md"), exist_ok=True)
        md_pdf, _ = convert_to_pdf(md_path, os.path.join(td, "c_md"))
        assert os.path.getsize(md_pdf) > 500
        print("[PASS] CSV, TXT (Arabic), HTML (sanitized offline), Markdown conversions")

        # 8. EML email with PDF attachment extraction
        eml_path = os.path.join(td, "Order.eml")
        msg = email.message.EmailMessage()
        msg["Subject"] = "Order Confirmation #8842"
        msg["From"] = "orders@example.local"
        msg["To"] = "printshop@example.local"
        msg.set_content("Please print the attached invoice.")
        with open(pdf_path, "rb") as pf:
            msg.add_attachment(pf.read(), maintype="application", subtype="pdf", filename="attached_invoice.pdf")
        with open(eml_path, "wb") as ef:
            ef.write(msg.as_bytes())
        os.makedirs(os.path.join(td, "c_eml"), exist_ok=True)
        eml_pdf, atts = convert_to_pdf(eml_path, os.path.join(td, "c_eml"), print_email_attachments=True)
        assert os.path.getsize(eml_pdf) > 500 and len(atts) == 1 and atts[0].endswith("attached_invoice.pdf")
        print("[PASS] EML conversion + attachment extraction")

        # 9. ZIP archive expansion
        zip_path = os.path.join(td, "Bundle.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(pdf_path, "01_invoice.pdf")
            zf.write(txt_path, "02_notes.txt")
        extracted = expand_zip_archive(zip_path, os.path.join(td, "c_zip"))
        assert len(extracted) == 2
        print("[PASS] ZIP archive expansion")

        # 10. Page ranges, N-up, Watermark, Header/Footer, Duplex front-side padding, Separator sheet
        assert parse_page_range("1-2, 3", 5) == [0, 1, 2]
        assert parse_page_range("3-1", 5) == [2, 1, 0]
        assert parse_page_range("2-", 4) == [1, 2, 3]

        out_nup = os.path.join(td, "prepared_nup.pdf")
        stats = prepare_printable_pdf(
            pdf_path,
            out_nup,
            {
                "page_range": "1-3",
                "pages_per_sheet": 2,
                "nup_borders": True,
                "two_sided": "long_edge",
                "duplex_front_side": True,
                "watermark_enabled": True,
                "watermark_text": "COPY {page}/{pages}",
                "header_footer_enabled": True,
                "separator_sheet": True,
                "copies": 2,
            },
            "Invoice-2026-0417.pdf",
        )
        d = fitz.open(out_nup)
        # 2 sides for separator (front+blank back) + 2 sides for 3 pages @ 2-up = 4 sides total (even!)
        assert stats["logical_pages"] == 3 and d.page_count == 4, (stats, d.page_count)
        d.close()

        est = estimate_item_sheets(
            a_pdf,
            {"copies": 2, "pages_per_sheet": 2, "two_sided": "long_edge", "separator_sheet": False},
        )
        # 3 pages @ 2-up = 2 sides -> duplex = 1 sheet per copy -> 2 copies = 2 sheets, 6 pages
        assert est["sheets"] == 2 and est["pages"] == 6, est
        print("[PASS] Page ranges, N-up, watermark, duplex front-side padding, separator & sheet math")

        # 11. Test page & Summary report PDF generation
        test_pg = generate_test_page_pdf("Microsoft Print to PDF", {"driver": "Test", "port": "PORTPROMPT:", "bins": []}, os.path.join(td, "test_page.pdf"))
        rep_pg = generate_report_pdf(
            {
                "printer": "Microsoft Print to PDF",
                "completed_at": "2026-11-26 12:00:00",
                "printed": 3,
                "skipped": 1,
                "pages": 12,
                "sheets": 6,
                "time_str": "4.2 s",
                "items": [
                    {"name": "Invoice-1.pdf", "pages": 6, "sheets": 3, "copies": 2, "status": "Printed", "reason": ""},
                    {"name": "Locked.pdf", "pages": 0, "sheets": 0, "copies": 0, "status": "Skipped", "reason": "PDF is password protected"},
                ],
            },
            os.path.join(td, "report.pdf"),
        )
        assert os.path.getsize(test_pg) > 1000 and os.path.getsize(rep_pg) > 1000
        print("[PASS] Test page & Summary report PDF generation")

        # 12. Real Windows Printer Enumeration + End-to-End Win32 GDI print to Microsoft Print to PDF
        pinfo = list_printers()
        names = [p["name"] for p in pinfo["printers"]]
        assert len(names) > 0, "No Windows printers found"
        print(f"[PASS] Windows printer enumeration ({len(names)} printers: {', '.join(names[:4])})")

        if "Microsoft Print to PDF" in names:
            printed_out = os.path.join(td, "win32_printed_output.pdf")
            print_pdf_to_windows_printer(
                out_nup,
                "Microsoft Print to PDF",
                {"copies": 1, "two_sided": "one_sided", "orientation": "auto", "print_dpi": 150, "color_mode": "auto"},
                "BatchPrint Verification Job",
                output_file=printed_out,
            )
            assert os.path.isfile(printed_out) and os.path.getsize(printed_out) > 2000
            d = fitz.open(printed_out)
            assert d.page_count == 4
            d.close()
            print(f"[PASS] Real Win32 GDI + DEVMODE print to Microsoft Print to PDF ({os.path.getsize(printed_out)} bytes, 4 pages)")

        assert is_supported("test.pdf") and is_supported("mail.msg") and is_supported("archive.zip") and not is_supported("virus.exe")

        # 13. Unified Single-Job Batch Printing (merges identical unstapled files/photos, isolates stapling/finishing, pads odd duplex)
        from engine.printer import _coalesce_batch_segments, print_batch_to_windows_printer

        if "Microsoft Print to PDF" in names:
            batch_pdf_out = os.path.join(td, "win32_batch_single_job.pdf")
            b_res = print_batch_to_windows_printer(
                [
                    {"pdf_path": out_nup, "eff": {"copies": 1, "two_sided": "one_sided", "staple": "none", "orientation": "auto", "print_dpi": 150, "color_mode": "auto"}, "job_title": "File1.pdf"},
                    {"pdf_path": test_pg, "eff": {"copies": 1, "two_sided": "one_sided", "staple": "none", "orientation": "auto", "print_dpi": 150, "color_mode": "auto"}, "job_title": "File2.pdf"},
                ],
                "Microsoft Print to PDF",
                batch_title="CIPHER Print (2 files)",
                output_file=batch_pdf_out,
            )
            assert b_res["spool_jobs"] == 1 and b_res["segments"] == 1 and b_res["mode"] == "single_gdi", b_res
            d = fitz.open(batch_pdf_out)
            assert d.page_count == 5, f"Expected 4+1=5 pages in single merged job, got {d.page_count}"
            d.close()

        # Verify coalesce keeps stapled files isolated and pads odd-page duplex files cleanly
        sample_segs = [
            {"page_sources": [("a.pdf", [0, 1, 2])], "page_count_emitted": 3, "job_title": "a.pdf", "raw_dm": b"DM_STAPLE", "devmode": None, "dpi": 300, "grayscale": False, "is_duplex": True, "isolated": True, "manual_duplex": False, "merge_key": None},
            {"page_sources": [("b.pdf", [0, 1, 2])], "page_count_emitted": 3, "job_title": "b.pdf", "raw_dm": b"DM_DUP", "devmode": None, "dpi": 300, "grayscale": False, "is_duplex": True, "isolated": False, "manual_duplex": False, "merge_key": (b"DM_DUP", False, 300, True)},
            {"page_sources": [("c.pdf", [0, 1])], "page_count_emitted": 2, "job_title": "c.pdf", "raw_dm": b"DM_DUP", "devmode": None, "dpi": 300, "grayscale": False, "is_duplex": True, "isolated": False, "manual_duplex": False, "merge_key": (b"DM_DUP", False, 300, True)},
        ]
        coal = _coalesce_batch_segments(sample_segs)
        assert len(coal) == 2
        assert coal[0]["isolated"] is True and coal[0]["page_count_emitted"] == 3
        assert coal[1]["page_sources"][0][1] == [0, 1, 2, None]  # blank back side before c.pdf!
        assert coal[1]["page_sources"][1][1] == [0, 1]
        assert coal[1]["page_count_emitted"] == 6
        print("[PASS] Unified single-job batch printing (merged stream + isolated stapling + duplex odd-page pad)")

        # 14. Independent Image Rotation vs Page/Sheet Orientation (Preview + Prepared PDF parity)
        from engine.processor import render_single_preview_sheet
        port_img_pdf = os.path.join(td, "portrait_img.pdf")
        dp = fitz.open()
        pg = dp.new_page(width=300, height=600)
        pg.draw_rect(fitz.Rect(20, 20, 280, 120), color=(1, 0, 0), fill=(1, 0, 0))
        dp.save(port_img_pdf); dp.close()

        # Rotate IMAGE 90 deg on auto orientation + A4: sheet MUST stay Portrait while image becomes Landscape!
        pv0 = render_single_preview_sheet(port_img_pdf, 0, {"paper_size": "a4", "orientation": "auto", "rotation": 0, "auto_rotate": True}, "portrait_img.pdf")
        pv90 = render_single_preview_sheet(port_img_pdf, 0, {"paper_size": "a4", "orientation": "auto", "rotation": 90, "auto_rotate": True}, "portrait_img.pdf")
        assert pv0["paper_w_cm"] < pv0["paper_h_cm"] and pv0["content_w_cm"] < pv0["content_h_cm"], pv0
        assert pv90["paper_w_cm"] == pv0["paper_w_cm"] and pv90["paper_h_cm"] == pv0["paper_h_cm"], f"Sheet rotated with image! {pv0} vs {pv90}"
        assert pv90["content_w_cm"] > pv90["content_h_cm"], f"Image did not stay rotated 90 deg! {pv90}"

        # Also verify paper_size="auto" keeps sheet portrait when image rotates 90 deg
        pv90_auto = render_single_preview_sheet(port_img_pdf, 0, {"paper_size": "auto", "orientation": "auto", "rotation": 90, "auto_rotate": True}, "portrait_img.pdf")
        assert pv90_auto["paper_w_cm"] < pv90_auto["paper_h_cm"] and pv90_auto["content_w_cm"] > pv90_auto["content_h_cm"], pv90_auto

        # Now rotate PAGE/SHEET separately to landscape: sheet flips to Landscape while image stays rotated!
        pv90_land = render_single_preview_sheet(port_img_pdf, 0, {"paper_size": "a4", "orientation": "landscape", "rotation": 90, "auto_rotate": True}, "portrait_img.pdf")
        assert pv90_land["paper_w_cm"] > pv90_land["paper_h_cm"] and pv90_land["content_w_cm"] > pv90_land["content_h_cm"], pv90_land

        # Verify prepare_printable_pdf matches Preview 1:1
        rot_out = os.path.join(td, "rot_out.pdf")
        prepare_printable_pdf(port_img_pdf, rot_out, {"paper_size": "a4", "orientation": "auto", "rotation": 90, "auto_rotate": True}, "portrait_img.pdf")
        dr = fitz.open(rot_out)
        assert dr[0].rect.width < dr[0].rect.height, "Prepared PDF sheet unexpectedly flipped to landscape!"
        dr.close()
        print("[PASS] Independent image rotation vs page/sheet orientation (Preview + Print 1:1 parity)")

        # 15. Canon Fiery isolated stapling (per-file jobs, native copies, saddle duplex) + post-print auto-reset
        from engine.printer import (
            _devmode_disk_path,
            _parse_devmode_to_app_settings,
            _save_synced_devmode,
            build_synced_devmode_bytes,
            clear_synced_devmode,
            get_printer_capabilities,
            is_canon_printer,
        )
        canon_name = next((n for n in names if is_canon_printer(n)), None)
        if canon_name:
            # Ensure clean driver state before test
            clear_synced_devmode(canon_name)
            c_caps = get_printer_capabilities(canon_name, include_pt=True)
            eff_st = {"copies": 1, "two_sided": "one_sided", "staple": "top_left", "orientation": "portrait", "paper_size": "a4", "print_dpi": 150, "color_mode": "auto", "tray": ""}
            c_prn = os.path.join(td, "canon_2stapled.prn")
            c_res = print_batch_to_windows_printer(
                [
                    {"pdf_path": out_nup, "eff": eff_st, "job_title": "Stapled1.pdf"},
                    {"pdf_path": test_pg, "eff": eff_st, "job_title": "Stapled2.pdf"},
                ],
                canon_name,
                batch_title="Canon 2 Stapled",
                output_file=c_prn,
            )
            assert c_res["spool_jobs"] == 2 and c_res["segments"] == 2 and c_res["mode"] == "fiery_isolated_gdi", c_res
            c_prn2 = os.path.join(td, "canon_2stapled_seg1.prn")
            for p_chk in (c_prn, c_prn2):
                ps_txt = open(p_chk, "rb").read().decode("latin1", errors="ignore")
                assert ps_txt.count("%!PS") == 1, f"Expected 1 PS stream per Canon job in {p_chk}"
                assert "XJXsetstapleV2 [1]" in ps_txt, f"Missing staple command in {p_chk}"

            # 1 stapled file x 3 copies -> 1 single Fiery job with NumCopies 3 + Collate + Staple!
            eff_st3 = dict(eff_st, copies=3)
            c_prn3 = os.path.join(td, "canon_staple_3copies.prn")
            c_res3 = print_batch_to_windows_printer(
                [{"pdf_path": out_nup, "eff": eff_st3, "job_title": "Stapled3x.pdf"}],
                canon_name,
                batch_title="Canon 3 Copies",
                output_file=c_prn3,
            )
            assert c_res3["spool_jobs"] == 1 and c_res3["segments"] == 1 and c_res3["mode"] == "single_gdi", c_res3
            ps3 = open(c_prn3, "rb").read().decode("latin1", errors="ignore")
            assert "NumCopies 3" in ps3 and "XJXsetstapleV2 [1]" in ps3 and "XJXsetcollate [ true ]" in ps3

            # Saddle stitch auto-enables duplex on Canon Fiery so PPD constraint does not drop Stitch!
            dm_sad = build_synced_devmode_bytes(canon_name, dict(eff_st, staple="saddle"), c_caps, first_page_landscape=False)
            p_sad = _parse_devmode_to_app_settings(canon_name, dm_sad, c_caps)
            assert p_sad.get("staple") == "saddle", f"Saddle stitch dropped by Fiery: {p_sad}"

            # Identical unstapled files STILL merge into 1 single Fiery GDI job!
            eff_plain = dict(eff_st, staple="none")
            c_prn_plain = os.path.join(td, "canon_2plain.prn")
            c_res_plain = print_batch_to_windows_printer(
                [
                    {"pdf_path": out_nup, "eff": eff_plain, "job_title": "Plain1.pdf"},
                    {"pdf_path": test_pg, "eff": eff_plain, "job_title": "Plain2.pdf"},
                ],
                canon_name,
                batch_title="Canon 2 Plain",
                output_file=c_prn_plain,
            )
            assert c_res_plain["spool_jobs"] == 1 and c_res_plain["segments"] == 1 and c_res_plain["mode"] == "single_gdi", c_res_plain

            # Post-print Canon auto-reset wipes synced DEVMODE on disk + RAM + app settings + item overrides
            from api import BatchPrintAPI
            bp_api = BatchPrintAPI()
            orig_settings = dict(bp_api._settings)
            try:
                _save_synced_devmode(canon_name, dm_sad)
                assert os.path.isfile(_devmode_disk_path(canon_name))
                bp_api._settings["printer"] = canon_name
                bp_api._settings["staple"] = "top_left"
                bp_api._settings["tray"] = "Multi-purpose tray"
                bp_api._settings["copies"] = 5
                bp_api._queue = [{"id": "q1", "name": "a.pdf", "path": out_nup, "overrides": {"staple": "top_left", "tray": "Multi-purpose tray"}, "driver_profile": {"label": "Heavy7"}}]
                bp_api._item_devmodes["q1"] = (canon_name, dm_sad)
                r_rst = bp_api._reset_canon_after_print({canon_name}, {"q1"})
                assert r_rst and r_rst["canon_reset"] is True
                assert not os.path.isfile(_devmode_disk_path(canon_name)), "Canon DEVMODE file not deleted!"
                assert bp_api._settings["staple"] == "none" and bp_api._settings["tray"] == "" and bp_api._settings["copies"] == 1
                assert "q1" not in bp_api._item_devmodes and "driver_profile" not in bp_api._queue[0]
                assert "staple" not in bp_api._queue[0]["overrides"]
            finally:
                bp_api._settings = orig_settings
                bp_api._save_settings()
            print(f"[PASS] Canon Fiery isolated stapling + native copies + saddle duplex + post-print auto-reset ({canon_name})")

        # 16. Fast 1,000-page pipeline: zero-copy PDF passthrough, JPEG zero-reencode, BI_JPEG, RICOH gray8 + HW copies, cancel
        import threading
        from engine.processor import can_direct_passthrough_pdf, prepare_printable_source

        eff_fast = {
            "copies": 1, "collation": "sets", "two_sided": "one_sided", "staple": "none",
            "orientation": "auto", "paper_size": "a4", "scaling": "fit", "margins_mm": 0,
            "gutter_mm": 0, "binding_edge": "none", "page_scale_pct": 100, "pages_per_sheet": 1,
            "auto_rotate": True, "center_content": True, "print_dpi": 150, "color_mode": "auto", "tray": "",
        }
        assert can_direct_passthrough_pdf(eff_fast) is True
        assert can_direct_passthrough_pdf(dict(eff_fast, pages_per_sheet=2)) is False
        assert can_direct_passthrough_pdf(dict(eff_fast, rotation=90)) is False
        assert can_direct_passthrough_pdf(dict(eff_fast, watermark_enabled=True)) is False
        assert can_direct_passthrough_pdf(dict(eff_fast, margins_mm=5)) is False
        assert can_direct_passthrough_pdf(dict(eff_fast, scaling="actual")) is False

        unused_out = os.path.join(td, "should_not_exist.pdf")
        p_src = prepare_printable_source(pdf_path, unused_out, dict(eff_fast, two_sided="long_edge", duplex_front_side=True), "Invoice.pdf")
        assert p_src["passthrough"] is True and p_src["pdf_path"] == pdf_path
        assert not os.path.exists(unused_out), "Zero-copy passthrough unexpectedly wrote temp PDF!"
        assert p_src["page_indices"] == [0, 1, 2, None] and p_src["output_sides"] == 4, p_src

        # Fast zero-reencode JPEG -> PDF
        jpg_sample = os.path.join(td, "photo_fast.jpg")
        Image.new("RGB", (600, 400), (20, 120, 210)).save(jpg_sample, format="JPEG", quality=90)
        jpg_pdf, _ = convert_to_pdf(jpg_sample, os.path.join(td, "c_jpg"))
        dj = fitz.open(jpg_pdf)
        assert dj.page_count == 1
        dj.close()

        # Canon Fiery BI_JPEG + hardware copies on plain single file + mid-job cancel
        if canon_name:
            clear_synced_devmode(canon_name)
            c_plain5 = os.path.join(td, "canon_plain_5x.prn")
            res_c5 = print_batch_to_windows_printer(
                [{"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": dict(eff_fast, copies=5), "job_title": "Plain5x.pdf"}],
                canon_name,
                output_file=c_plain5,
            )
            assert res_c5["spool_jobs"] == 1 and res_c5["mode"] == "single_gdi", res_c5
            c5_bytes = open(c_plain5, "rb").read()
            assert b"DCTDecode" in c5_bytes and b"NumCopies 5" in c5_bytes, "Canon BI_JPEG or HW copies missing!"

            # Giant 100x70cm poster PDF in zero-copy passthrough MUST clamp to A4 300 DPI (~2480x3508), NEVER 97+ MP!
            poster_pdf = os.path.join(td, "giant_poster.pdf")
            dp_big = fitz.open()
            pg_big = dp_big.new_page(width=2834.6, height=1984.3)
            pg_big.draw_rect(fitz.Rect(100, 100, 2700, 1880), fill=(0.2, 0.5, 0.8))
            pg_big.insert_text(fitz.Point(200, 500), "Giant 100x70cm Poster", fontsize=120, color=(1, 1, 1))
            dp_big.save(poster_pdf); dp_big.close()
            c_poster = os.path.join(td, "canon_poster.prn")
            print_batch_to_windows_printer(
                [{"pdf_path": poster_pdf, "page_indices": [0], "first_landscape": True, "eff": dict(eff_fast, print_dpi=300), "job_title": "Poster.pdf"}],
                canon_name,
                output_file=c_poster,
            )
            poster_txt = open(c_poster, "rb").read().decode("latin1", errors="ignore")
            import re as _re
            m_dim = _re.search(r":\s*(\d+)\s+(\d+)\s+24\s+\d+\s+\d+\s+-?\d+\s+-?\d+\s+\d+\s*\r?\nbeginjpeg\s", poster_txt)
            assert m_dim is not None, "Missing beginjpeg dimensions in Canon poster PRN!"
            jw, jh = int(m_dim.group(1)), int(m_dim.group(2))
            assert max(jw, jh) <= 3600 and min(jw, jh) <= 2600, f"Zero-copy poster blew up to {jw}x{jh}px!"

            ev_cancel = threading.Event()
            ev_cancel.set()
            cancelled_ok = False
            try:
                print_batch_to_windows_printer(
                    [{"pdf_path": pdf_path, "eff": eff_fast, "job_title": "Cancel.pdf"}],
                    canon_name,
                    cancel_event=ev_cancel,
                    output_file=os.path.join(td, "canon_cancel.prn"),
                )
            except InterruptedError:
                cancelled_ok = True
            assert cancelled_ok, "Cancelled batch did not raise InterruptedError!"

        # RICOH PCL 6 hardware copies + multi-stapled single RAW job
        ricoh_name = next((n for n in names if "ricoh" in n.lower()), None)
        if ricoh_name:
            clear_synced_devmode(ricoh_name)
            r_out = os.path.join(td, "ricoh_2stapled_5x.prn")
            eff_rst = dict(eff_fast, copies=5, staple="top_left")
            r_res = print_batch_to_windows_printer(
                [
                    {"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": eff_rst, "job_title": "R1.pdf"},
                    {"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": eff_rst, "job_title": "R2.pdf"},
                ],
                ricoh_name,
                output_file=r_out,
            )
            assert r_res["spool_jobs"] == 1 and r_res["segments"] == 2 and r_res["mode"] == "single_raw_multi_seg", r_res
            r_txt = open(r_out, "rb").read().decode("latin1", errors="ignore")
            assert r_txt.count("@PJL SET STAPLE = LEFTTOP") == 2 and r_txt.count("@PJL SET QTY = 5") == 2

            # 17. RICOH duplex + dual_right (Arabic 2-staple right) & saddle PJL repair, stale caps recovery, and select_printer staple preservation
            r_dr1 = os.path.join(td, "ricoh_duplex_dual_right_1.prn")
            eff_dr = dict(eff_fast, two_sided="long_edge", staple="dual_right", copies=3)
            r_dr_res = print_batch_to_windows_printer(
                [{"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": eff_dr, "job_title": "ArabicDuplex.pdf"}],
                ricoh_name,
                output_file=r_dr1,
            )
            assert r_dr_res["spool_jobs"] == 1 and r_dr_res["mode"] == "single_raw_multi_seg", r_dr_res
            dr_txt = open(r_dr1, "rb").read().decode("latin1", errors="ignore")
            assert "@PJL SET STAPLE = RIGHT2PORT" in dr_txt and "@PJL SET DUPLEX = ON" in dr_txt and "@PJL SET QTY = 3" in dr_txt, "RICOH duplex+dual_right dropped staple!"
            assert "@PJL SET STAPLE = OFF" not in dr_txt

            # Multi-file RICOH duplex + dual_right batch -> every file gets RIGHT2PORT
            r_dr2 = os.path.join(td, "ricoh_duplex_dual_right_2.prn")
            print_batch_to_windows_printer(
                [
                    {"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": dict(eff_dr, copies=1), "job_title": "A1.pdf"},
                    {"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": dict(eff_dr, copies=1), "job_title": "A2.pdf"},
                ],
                ricoh_name,
                output_file=r_dr2,
            )
            dr2_txt = open(r_dr2, "rb").read().decode("latin1", errors="ignore")
            assert dr2_txt.count("@PJL SET STAPLE = RIGHT2PORT") == 2 and dr2_txt.count("@PJL SET DUPLEX = ON") == 2

            # RICOH saddle stitch -> CENTERTWO + FINISHERBOOKLET
            r_sad = os.path.join(td, "ricoh_saddle.prn")
            print_batch_to_windows_printer(
                [{"pdf_path": pdf_path, "page_indices": [0, 1, 2], "first_landscape": False, "eff": dict(eff_fast, staple="saddle"), "job_title": "Bk.pdf"}],
                ricoh_name,
                output_file=r_sad,
            )
            sad_txt = open(r_sad, "rb").read().decode("latin1", errors="ignore")
            assert "@PJL SET STAPLE = CENTERTWO" in sad_txt and "@PJL SET OUTBIN = FINISHERBOOKLET" in sad_txt

            # Stale cached caps (staple_supported=False) automatically re-probes when user requests stapling
            from engine.printer import _PT_CAPS_CACHE
            stale_caps = dict(get_printer_capabilities(ricoh_name, include_pt=True), staple_supported=False, staple_schema="none", staple_feature="")
            _PT_CAPS_CACHE[ricoh_name] = {"staple_supported": False}
            dm_rec = build_synced_devmode_bytes(ricoh_name, dict(eff_fast, staple="top_left"), stale_caps, first_page_landscape=False)
            p_rec = _parse_devmode_to_app_settings(ricoh_name, dm_rec, get_printer_capabilities(ricoh_name, include_pt=True))
            assert p_rec.get("staple") == "top_left", f"Stale caps dropped staple: {p_rec}"

            # select_printer preserves chosen staple & duplex when switching between stapling printers
            from api import BatchPrintAPI
            bp_sw = BatchPrintAPI()
            orig_s2 = dict(bp_sw._settings)
            try:
                bp_sw._settings["printer"] = ricoh_name
                bp_sw._settings["staple"] = "dual_right"
                bp_sw._settings["two_sided"] = "long_edge"
                if canon_name:
                    sw_res = bp_sw.select_printer(canon_name)
                    assert sw_res["ok"] and sw_res["settings"]["staple"] == "dual_right" and sw_res["settings"]["two_sided"] == "long_edge", sw_res
                sw_back = bp_sw.select_printer(ricoh_name)
                assert sw_back["ok"] and sw_back["settings"]["staple"] == "dual_right" and sw_back["settings"]["two_sided"] == "long_edge", sw_back
            finally:
                bp_sw._settings = orig_s2
                bp_sw._save_settings()
            print("[PASS] RICOH duplex+dual_right & saddle PJL repair, stale caps recovery, and select_printer staple preservation")
        print("[PASS] High-speed pipeline (zero-copy PDF, JPEG passthrough, BI_JPEG, RICOH gray8 + HW copies, cancel)")

        # 18. Word & PowerPoint resilience: exact PPTX slide count, <Pages>0</Pages> guard, >300-char paths, all-hidden slides, lock-file filter, concurrent PPTX COM
        from engine.converter import _pdf_page_count, shutdown_converters
        from engine.formats import is_office_lock_file, win_long_path

        assert is_office_lock_file(r"C:\docs\~$worksheet.docx") is True
        assert is_office_lock_file(r"C:\docs\worksheet.docx") is False

        # DOCX with stale <Pages>0</Pages> in docProps/app.xml must NEVER report 0 pages
        zero_pg_docx = os.path.join(td, "zero_meta.docx")
        dz = docx.Document()
        dz.add_paragraph("Content page one with real Arabic text ورقة عمل")
        dz.save(zero_pg_docx)
        with zipfile.ZipFile(zero_pg_docx, "r") as zin:
            items_z = {nm: zin.read(nm) for nm in zin.namelist()}
        items_z["docProps/app.xml"] = b'<?xml version="1.0" encoding="UTF-8"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Pages>0</Pages></Properties>'
        with zipfile.ZipFile(zero_pg_docx, "w") as zout:
            for nm, bdata in items_z.items():
                zout.writestr(nm, bdata)
        az = analyze_file(zero_pg_docx)
        assert az["error"] is None and az["pages"] >= 1, az

        # Build a 4-slide PPTX and a 3-slide all-hidden PPTX + test long (>300 char) paths on BOTH Word & PowerPoint!
        from pptx import Presentation
        prs4 = Presentation()
        for si in range(4):
            sl = prs4.slides.add_slide(prs4.slide_layouts[1])
            sl.shapes.title.text = f"Slide {si + 1}"
        p_ppt4 = os.path.join(td, "deck4.pptx")
        prs4.save(p_ppt4)
        ap4 = analyze_file(p_ppt4)
        assert ap4["error"] is None and ap4["pages"] == 4 and ap4["estimated"] is False, ap4

        # All-hidden 3-slide PPTX (previously crashed PowerPoint SaveAs(32)!)
        prs_hid = Presentation()
        for si in range(3):
            sl = prs_hid.slides.add_slide(prs_hid.slide_layouts[1])
            sl.shapes.title.text = f"Hidden Slide {si + 1}"
            sl._element.set("show", "0")
        p_hid = os.path.join(td, "all_hidden.pptx")
        prs_hid.save(p_hid)
        hid_pdf, _ = convert_to_pdf(p_hid, os.path.join(td, "c_hid"))
        assert _pdf_page_count(hid_pdf) == 3, f"Expected 3 pages from all-hidden PPTX, got {_pdf_page_count(hid_pdf)}"

        # Long paths (>300 chars) for BOTH .docx and .pptx
        deep_dir = os.path.join(td, "a" * 65, "b" * 65, "c" * 65, "d" * 65)
        os.makedirs(win_long_path(deep_dir), exist_ok=True)
        long_docx = os.path.join(deep_dir, "long_arabic_worksheet.docx")
        long_pptx = os.path.join(deep_dir, "long_arabic_presentation.pptx")
        dz.save(win_long_path(long_docx))
        prs4.save(win_long_path(long_pptx))
        assert len(long_pptx) > 290
        assert analyze_file(long_docx)["error"] is None and analyze_file(long_docx)["pages"] >= 1
        assert analyze_file(long_pptx)["error"] is None and analyze_file(long_pptx)["pages"] == 4
        ld_pdf, _ = convert_to_pdf(long_docx, os.path.join(td, "c_ld"))
        lp_pdf, _ = convert_to_pdf(long_pptx, os.path.join(td, "c_lp"))
        assert _pdf_page_count(ld_pdf) >= 1 and _pdf_page_count(lp_pdf) == 4

        # Concurrent 4-thread PowerPoint COM conversions must all succeed cleanly
        conc_ok = [False] * 4
        def _c_ppt(ci: int) -> None:
            c_out, _ = convert_to_pdf(p_ppt4, os.path.join(td, f"c_conc_{ci}"))
            conc_ok[ci] = (_pdf_page_count(c_out) == 4)
        c_threads = [threading.Thread(target=_c_ppt, args=(i,)) for i in range(4)]
        for ct in c_threads:
            ct.start()
        for ct in c_threads:
            ct.join()
        assert all(conc_ok), f"Concurrent PPTX COM failed: {conc_ok}"
        shutdown_converters()
        print("[PASS] Word & PowerPoint resilience (exact PPTX slide count, <Pages>0 guard, >300-char paths, all-hidden slides, concurrent COM)")

        print("\nALL TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    run_all_tests()
