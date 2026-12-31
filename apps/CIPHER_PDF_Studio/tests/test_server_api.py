#!/usr/bin/env python3
"""End-to-end HTTP API integration tests for PrintShop PDF Studio server."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
import zipfile

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine.units import PT_PER_CM
from server import create_server
from tests.test_pdf_ops import make_sample_pdf


class TestServerApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def req_json(self, method: str, path: str, body=None, raw_bytes=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if raw_bytes is not None:
            data = raw_bytes
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
        req = Request(self.base + path, data=data, headers=hdrs, method=method)
        with urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def req_bytes(self, method: str, path: str):
        req = Request(self.base + path, method=method)
        with urlopen(req, timeout=15) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def test_full_rest_workflow(self):
        # 1. Static index & health & presets
        st_html, ct_html, html_b = self.req_bytes("GET", "/")
        self.assertEqual(st_html, 200)
        self.assertIn("text/html", ct_html)
        self.assertIn(b"PrintShop PDF Studio", html_b)

        st_h, h_json = self.req_json("GET", "/api/health")
        self.assertEqual(st_h, 200)
        self.assertTrue(h_json["ok"])

        _, pr_json = self.req_json("GET", "/api/presets/sheets")
        self.assertTrue(any(p["id"] == "digital_sheet" for p in pr_json["presets"]))

        # 2. Upload Arabic-named vector PDF
        pdf_4 = make_sample_pdf([(9.0 * PT_PER_CM, 5.0 * PT_PER_CM)] * 4, labels=[f"API_P{i}" for i in range(1, 5)])
        _, up_res = self.req_json(
            "POST",
            "/api/docs/upload",
            raw_bytes=pdf_4,
            headers={"X-Filename": quote("كارت_عمل.pdf")},
        )
        self.assertTrue(up_res["ok"])
        did = up_res["doc"]["doc_id"]
        self.assertEqual(up_res["doc"]["page_count"], 4)

        # 3. Render PNG, Thumb, Raw PDF & Search
        _, ct_png, png_b = self.req_bytes("GET", f"/api/docs/{did}/page/2.png?scale=1.2")
        self.assertEqual(ct_png, "image/png")
        self.assertTrue(png_b.startswith(b"\x89PNG"))

        _, ct_pdf, _pdf_b = self.req_bytes("GET", f"/api/docs/{did}/pdf")
        self.assertEqual(ct_pdf, "application/pdf")

        _, sr_res = self.req_json("POST", f"/api/docs/{did}/search", {"query": "API_P3"})
        self.assertEqual(sr_res["total_hits"], 1)
        self.assertEqual(sr_res["matches"][0]["page"], 3)

        # 4. Previews + Ops for Booklet, Step&Repeat, N-Up, Trim&Shift, Bleed, Insert, PageTools, Split, Merge
        _, g_prev = self.req_json("POST", f"/api/docs/{did}/preview/grid", {
            "mode": "step_repeat", "sheet_w_pt": 33 * PT_PER_CM, "sheet_h_pt": 48.7 * PT_PER_CM, "orientation": "wide"
        })
        self.assertGreaterEqual(g_prev["preview"]["pages_per_sheet"], 20)

        _, sr_op = self.req_json("POST", f"/api/docs/{did}/ops/step-repeat", {
            "sheet_w_pt": 33 * PT_PER_CM, "sheet_h_pt": 48.7 * PT_PER_CM, "orientation": "wide",
            "add_crop_marks": True, "create_new": True,
        })
        self.assertEqual(len(sr_op["created_docs"]), 1)
        sr_did = sr_op["created_docs"][0]["doc_id"]

        _, bk_op = self.req_json("POST", f"/api/docs/{did}/ops/booklet", {
            "reading_dir": "rtl", "size_mode": "double_largest", "front_back_mode": "interleave_normal"
        })
        self.assertEqual(bk_op["created_docs"][0]["page_count"], 2)

        # Multi-copy booklet + 0.1pt crop marks + Acrobat print preview & printers API
        _, bk2_prev = self.req_json("POST", f"/api/docs/{did}/preview/booklet", {
            "reading_dir": "rtl", "size_mode": "custom_sheet",
            "sheet_w_pt": 33 * PT_PER_CM, "sheet_h_pt": 48.7 * PT_PER_CM,
            "copies_per_sheet": 2, "add_crop_marks": True, "crop_width_pt": 0.1,
        })
        self.assertEqual(bk2_prev["preview"]["copies_per_sheet"], 2)
        self.assertEqual(len(bk2_prev["preview"]["slots"]), 2)

        _, pr_list = self.req_json("GET", "/api/printers")
        self.assertTrue(pr_list["ok"])
        self.assertIn("printers", pr_list)

        for hm in ("size", "poster", "multiple", "booklet"):
            _, pr_prev = self.req_json("POST", f"/api/docs/{did}/preview/print", {
                "handling_mode": hm, "paper_w_mm": 210, "paper_h_mm": 297,
            })
            self.assertTrue(pr_prev["ok"])
            self.assertGreaterEqual(pr_prev["preview"]["sheet_count"], 1)

        # Slides preview + ops + Clipboard copy/paste
        _, sl_prev = self.req_json("POST", f"/api/docs/{did}/preview/slides", {
            "slides_per_sheet": 4, "notes_lines": True,
        })
        self.assertEqual(sl_prev["preview"]["total_sheets"], 1)
        _, sl_op = self.req_json("POST", f"/api/docs/{did}/ops/slides", {
            "slides_per_sheet": 4, "notes_lines": True, "create_new": True,
        })
        self.assertEqual(sl_op["created_docs"][0]["page_count"], 1)

        # Resize design & place on target page with crop marks
        _, rp_prev = self.req_json("POST", f"/api/docs/{did}/preview/resize-place", {
            "design_mode": "custom", "design_w_pt": 10.0 * PT_PER_CM, "design_h_pt": 15.0 * PT_PER_CM,
            "page_size_mode": "preset", "page_w_pt": 21.0 * PT_PER_CM, "page_h_pt": 29.7 * PT_PER_CM,
            "add_crop_marks": True, "crop_width_pt": 0.1,
        })
        self.assertEqual(rp_prev["preview"]["total_pages"], 4)
        _, rp_op = self.req_json("POST", f"/api/docs/{did}/ops/resize-place", {
            "design_mode": "custom", "design_w_pt": 10.0 * PT_PER_CM, "design_h_pt": 15.0 * PT_PER_CM,
            "page_size_mode": "preset", "page_w_pt": 21.0 * PT_PER_CM, "page_h_pt": 29.7 * PT_PER_CM,
            "add_crop_marks": True, "crop_width_pt": 0.1, "create_new": True,
        })
        self.assertEqual(rp_op["created_docs"][0]["page_count"], 4)

        # Compress PDF resolution/size preview + ops
        _, cmp_prev = self.req_json("POST", f"/api/docs/{did}/preview/compress", {
            "target_dpi": 200, "jpeg_quality": 84,
        })
        self.assertIn("estimated_bytes", cmp_prev["preview"])
        _, cmp_op = self.req_json("POST", f"/api/docs/{did}/ops/compress", {
            "target_dpi": 200, "jpeg_quality": 84, "create_new": True,
        })
        self.assertEqual(cmp_op["created_docs"][0]["page_count"], 4)
        self.assertIn("saved_pct", cmp_op["meta"])

        # Async background job compress-start + poll /api/jobs/<id>
        import time as _time
        _, start_res = self.req_json("POST", f"/api/docs/{did}/ops/compress-start", {
            "target_dpi": 150, "jpeg_quality": 76, "create_new": True,
        })
        job_id = start_res["job_id"]
        job_data = None
        for _ in range(40):
            _, j_res = self.req_json("GET", f"/api/jobs/{job_id}")
            job_data = j_res["job"]
            if job_data["status"] != "running":
                break
            _time.sleep(0.05)
        self.assertIsNotNone(job_data)
        self.assertEqual(job_data["status"], "done")
        self.assertEqual(job_data["percent"], 100)
        self.assertEqual(job_data["result"]["created_docs"][0]["page_count"], 4)

        _, cp_res = self.req_json("POST", f"/api/docs/{did}/clipboard/copy", {"pages": [2]})
        self.assertTrue(cp_res["ok"])
        clip_tid = cp_res["clipboard"]["temp_id"]
        _, paste_res = self.req_json("POST", f"/api/docs/{did}/ops/insert-pages", {
            "insert_type": "from_file", "source_temp_id": clip_tid, "where": "after_current", "current_page": 4,
        })
        self.assertEqual(paste_res["updated_doc"]["page_count"], 5)
        self.req_json("POST", f"/api/docs/{did}/undo", {})

        _, bl_op = self.req_json("POST", f"/api/docs/{did}/ops/bleed", {
            "bleed_mode": "fixed_all", "bleed_pt": 8.5, "bleed_outside_visible": True
        })
        self.assertTrue(bl_op["updated_doc"]["has_any_bleed"])

        # Undo restores original page size & clears bleed
        _, undo_op = self.req_json("POST", f"/api/docs/{did}/undo", {})
        self.assertFalse(undo_op["doc"]["has_any_bleed"])

        # Merge two open docs cleanly
        _, m_op = self.req_json("POST", "/api/ops/merge", {"doc_ids": [did, sr_did], "output_name": "مدمج.pdf"})
        self.assertEqual(m_op["doc"]["page_count"], 8)

        # Temp upload + mixed items merge + insert from source_temp_id
        pdf_2 = make_sample_pdf([(9.0 * PT_PER_CM, 5.0 * PT_PER_CM)] * 2, labels=["TMP_1", "TMP_2"])
        _, tmp_res = self.req_json(
            "POST",
            "/api/temp-upload",
            raw_bytes=pdf_2,
            headers={"X-Filename": quote("ملحق.pdf")},
        )
        self.assertTrue(tmp_res["ok"])
        tid = tmp_res["temp"]["temp_id"]
        self.assertEqual(tmp_res["temp"]["page_count"], 2)

        _, m_mix = self.req_json("POST", "/api/ops/merge", {
            "items": [{"type": "doc", "doc_id": did}, {"type": "temp", "temp_id": tid}],
            "output_name": "دمج_مختلط.pdf",
        })
        self.assertEqual(m_mix["doc"]["page_count"], 6)

        _, ins_res = self.req_json("POST", f"/api/docs/{did}/ops/insert-pages", {
            "insert_type": "from_file",
            "source_temp_id": tid,
            "where": "after_last",
            "current_page": 1,
        })
        self.assertEqual(ins_res["updated_doc"]["page_count"], 6)

        # mark-clean resets dirty flag and updates filename
        _, mc_res = self.req_json("POST", f"/api/docs/{did}/mark-clean", {"name": "محفوظ_نهائي.pdf"})
        self.assertFalse(mc_res["doc"]["dirty"])
        self.assertEqual(mc_res["doc"]["name"], "محفوظ_نهائي.pdf")

        # Split buffers and zip output modes
        _, sp_buf = self.req_json("POST", f"/api/docs/{did}/ops/split", {
            "split_mode": "every_n", "every_n": 3, "output_mode": "buffers"
        })
        self.assertEqual(len(sp_buf["files"]), 2)
        self.assertTrue(base64.b64decode(sp_buf["files"][0]["data_base64"]).startswith(b"%PDF"))

        _, sp_zip = self.req_json("POST", f"/api/docs/{did}/ops/split", {
            "split_mode": "every_n", "every_n": 3, "output_mode": "zip"
        })
        self.assertEqual(sp_zip["count"], 2)
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(sp_zip["zip_base64"])), "r") as zf:
            self.assertEqual(len(zf.namelist()), 2)

        # Split into N equal parts and open directly in app tabs (6 pages -> 4 parts: 2, 2, 1, 1)
        _, sp_eq = self.req_json("POST", f"/api/docs/{did}/ops/split", {
            "split_mode": "equal_parts", "num_parts": 4, "output_mode": "tabs"
        })
        self.assertEqual(len(sp_eq["created_docs"]), 4)
        self.assertEqual([d["page_count"] for d in sp_eq["created_docs"]], [2, 2, 1, 1])
        self.assertTrue(sp_eq["created_docs"][0]["name"].endswith("جزء 1.pdf"))
        for cd in sp_eq["created_docs"]:
            self.req_json("DELETE", f"/api/docs/{cd['doc_id']}")

        # Close created doc
        _, cl_op = self.req_json("DELETE", f"/api/docs/{sr_did}")
        self.assertTrue(cl_op["ok"])

        # External single-instance open-path & heartbeat notification
        import tempfile
        _, hb0 = self.req_json("POST", "/api/heartbeat", {})
        seq0 = int(hb0.get("external_open_seq", 0))
        with tempfile.TemporaryDirectory() as td:
            ext_path = os.path.join(td, "external_open_test.pdf")
            with open(ext_path, "wb") as ef:
                ef.write(make_sample_pdf([(400, 500), (400, 500)]))
            _, op_ext = self.req_json("POST", "/api/docs/open-path", {"path": ext_path, "external": True})
            self.assertTrue(op_ext["ok"])
            ext_id = op_ext["docs"][0]["doc_id"]
            _, hb1 = self.req_json("POST", "/api/heartbeat", {})
            self.assertEqual(hb1["external_open_seq"], seq0 + 1)
            self.assertEqual(hb1["external_open_doc_id"], ext_id)
            self.req_json("DELETE", f"/api/docs/{ext_id}")

        # Windows PDF file-association status & registration (without opening Settings UI)
        _, st_def = self.req_json("GET", "/api/system/default-pdf-status")
        self.assertTrue(st_def["ok"])
        self.assertEqual(st_def["prog_id"], "PrintShopPDFStudio.PDF")
        _, set_def = self.req_json("POST", "/api/system/set-default-pdf", {"open_settings": False})
        self.assertTrue(set_def["ok"])
        self.assertTrue(set_def["registered"])
        self.assertFalse(set_def["settings_opened"])

        # Two-way printer sync API against virtual Microsoft Print to PDF (never physical printers)
        _, pr_list = self.req_json("GET", "/api/printers")
        self.assertIn("cached_settings", pr_list)
        virt_name = next((p["name"] for p in pr_list.get("printers", []) if "microsoft print to pdf" in p["name"].lower()), None)
        if virt_name:
            _, sync_r = self.req_json("POST", "/api/printers/sync", {
                "printer": virt_name,
                "copies": 4,
                "orientation": "landscape",
                "grayscale": True,
                "duplex": "short_edge",
                "collate": False,
                "paper_id": 0,
                "paper_w_mm": 330.0,
                "paper_h_mm": 487.0,
                "changed_fields": ["copies", "orientation", "grayscale", "duplex", "collate", "paper"],
            })
            self.assertTrue(sync_r["ok"])
            from urllib.parse import quote as _q
            _, get_r = self.req_json("GET", "/api/printers/settings?printer=" + _q(virt_name))
            self.assertTrue(get_r["ok"])
            self.assertEqual(get_r["settings"]["copies"], 4)
            self.assertEqual(get_r["settings"]["orientation"], "landscape")
            self.assertTrue(get_r["settings"]["grayscale"])
            self.assertEqual(get_r["settings"]["duplex"], "short_edge")
            self.assertFalse(get_r["settings"]["collate"])
            self.assertEqual(get_r["settings"]["paper_w_mm"], 330.0)
            self.assertEqual(get_r["settings"]["paper_h_mm"], 487.0)
            self.req_json("POST", "/api/printers/sync", {
                "printer": virt_name, "copies": 1, "orientation": "portrait",
                "grayscale": False, "duplex": "simplex", "collate": True, "paper_id": 9,
            })

        for p_mode in ("size", "poster", "multiple", "booklet"):
            _, p_prev = self.req_json("POST", f"/api/docs/{did}/preview/print", {
                "handling_mode": p_mode, "paper_w_mm": 210.0, "paper_h_mm": 297.0,
            })
            self.assertTrue(p_prev["ok"])
            self.assertGreater(p_prev["preview"]["sheet_count"], 0)
            self.assertGreater(len(p_prev["preview"]["sheets"]), 0)

    def test_zombie_instance_not_forwarded_when_window_closed(self):
        import app as studio_app

        pdf_b = make_sample_pdf([(14.0 * PT_PER_CM, 20.0 * PT_PER_CM)], labels=["EXT_FWD"])
        with tempfile.TemporaryDirectory() as td:
            inst_path = os.path.join(td, "instance.json")
            pdf_path = os.path.join(td, "second_open.pdf")
            with open(pdf_path, "wb") as f:
                f.write(pdf_b)

            # Case A: Window closed (zombie server still alive) -> refuse forwarding, trigger shutdown & remove stale instance.json
            stop_ev = threading.Event()
            srv1 = create_server("127.0.0.1", 0, on_shutdown=stop_ev.set)
            p1 = srv1.server_address[1]
            threading.Thread(target=srv1.serve_forever, daemon=True).start()
            try:
                srv1.has_client_ping = True
                srv1.last_heartbeat = srv1.last_heartbeat - 300.0
                with open(inst_path, "w", encoding="utf-8") as f:
                    json.dump({"port": p1, "pid": 999999}, f)

                with urlopen(f"http://127.0.0.1:{p1}/api/health", timeout=2) as hr:
                    hdata = json.loads(hr.read().decode("utf-8"))
                self.assertIn("has_client_ping", hdata)
                self.assertIn("last_heartbeat_age", hdata)

                with (
                    mock.patch.object(studio_app, "INSTANCE_FILE", inst_path),
                    mock.patch.object(studio_app, "_has_visible_app_window", return_value=False),
                ):
                    fwd = studio_app._try_forward_to_running_instance([pdf_path])
                self.assertFalse(fwd)
                self.assertTrue(stop_ev.wait(1.0), "Zombie server shutdown was not triggered!")
                self.assertFalse(os.path.exists(inst_path), "Stale instance.json must be cleaned up!")
                self.assertEqual(srv1.external_open_seq, 0)
            finally:
                srv1.shutdown()
                srv1.server_close()

            # Case B: Window open + active heartbeat -> forwards PDF cleanly into existing instance
            srv2 = create_server("127.0.0.1", 0)
            p2 = srv2.server_address[1]
            threading.Thread(target=srv2.serve_forever, daemon=True).start()
            try:
                with open(inst_path, "w", encoding="utf-8") as f:
                    json.dump({"port": p2, "pid": os.getpid()}, f)
                hb_req = Request(f"http://127.0.0.1:{p2}/api/heartbeat", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(hb_req, timeout=2) as hbr:
                    self.assertEqual(hbr.status, 200)
                with (
                    mock.patch.object(studio_app, "INSTANCE_FILE", inst_path),
                    mock.patch.object(studio_app, "_has_visible_app_window", return_value=True),
                    mock.patch.object(studio_app, "_focus_existing_window", return_value=True),
                ):
                    fwd_ok = studio_app._try_forward_to_running_instance([pdf_path])
                self.assertTrue(fwd_ok)
                self.assertEqual(srv2.external_open_seq, 1)
            finally:
                srv2.shutdown()
                srv2.server_close()

    def test_audit_atomic_save_and_frozen_dialog_guard(self):
        import server as srv_mod
        from engine.doc_store import DocumentStore

        # 1. DocumentStore.save_doc writes atomically with no leftover .tmp files
        pdf_b = make_sample_pdf([(14.0 * PT_PER_CM, 20.0 * PT_PER_CM)], labels=["ATOMIC"])
        store = DocumentStore()
        try:
            dinfo = store.create_from_bytes("atomic.pdf", pdf_b, dirty=True)
            did = dinfo["doc_id"]
            with tempfile.TemporaryDirectory() as td:
                out_path = os.path.join(td, "saved_atomic.pdf")
                saved_info = store.save_doc(did, out_path)
                self.assertFalse(saved_info["dirty"])
                self.assertEqual(os.path.abspath(out_path), saved_info["source_path"])
                with open(out_path, "rb") as f:
                    self.assertEqual(f.read(), store.get_bytes(did))
                leftovers = [fn for fn in os.listdir(td) if ".tmp." in fn]
                self.assertEqual(leftovers, [])
        finally:
            store.shutdown()

        # 2. _run_native_dialog must never spawn subprocess when frozen (even if Win32 dialog fails)
        with (
            mock.patch.object(srv_mod, "_win32_file_dialog", side_effect=RuntimeError("mock_win32_unavailable")),
            mock.patch.object(srv_mod.sys, "frozen", True, create=True),
            mock.patch.object(srv_mod.subprocess, "run") as m_sub,
        ):
            dlg_res = srv_mod._run_native_dialog("open", "Test")
            self.assertTrue(dlg_res.get("cancelled"))
            self.assertTrue(dlg_res.get("unsupported"))
            m_sub.assert_not_called()

        # 3. Static and /assets/ traversal paths must return 404
        for bad_path in ("/../server.py", "/%2e%2e/server.py", "/assets/../server.py", "/assets/%2e%2e/server.py"):
            try:
                with urlopen(f"{self.base}{bad_path}", timeout=3) as resp:
                    self.fail(f"Expected 404 for {bad_path}, got {resp.status}")
            except HTTPError as he:
                self.assertEqual(he.code, 404)

    def test_undo_redo_all_tools_including_booklet_and_derived_tabs(self):
        pdf_4p = make_sample_pdf([(14.8 * PT_PER_CM, 21.0 * PT_PER_CM)] * 4, labels=["P1", "P2", "P3", "P4"])

        def _upload(name: str, data: bytes) -> str:
            req = Request(
                f"{self.base}/api/docs/upload",
                data=data,
                headers={"X-Filename": name, "Content-Type": "application/pdf"},
                method="POST",
            )
            with urlopen(req, timeout=5) as resp:
                up = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(up["ok"])
            return up["doc"]["doc_id"]

        orig_id = _upload("source_book.pdf", pdf_4p)

        # 1. Booklet (single file): Undo closes booklet tab & returns to orig; Redo reopens booklet tab
        _, bk = self.req_json("POST", f"/api/docs/{orig_id}/ops/booklet", {"reading_dir": "rtl", "size_mode": "double_largest"})
        self.assertTrue(bk["ok"])
        bk_doc = bk["created_docs"][0]
        self.assertTrue(bk_doc["can_undo"])
        self.assertEqual(bk_doc["undo_label"], "إنشاء كتيّب")

        _, u1 = self.req_json("POST", f"/api/docs/{bk_doc['doc_id']}/undo", {})
        self.assertTrue(u1["ok"])
        self.assertEqual(u1["doc"]["doc_id"], orig_id)
        self.assertEqual(u1["doc"]["page_count"], 4)
        self.assertEqual(u1["undone_label"], "إنشاء كتيّب")
        self.assertTrue(u1["doc"]["can_redo"])
        self.assertNotIn(bk_doc["doc_id"], [d["doc_id"] for d in u1["all_docs"]])

        _, r1 = self.req_json("POST", f"/api/docs/{orig_id}/redo", {})
        self.assertTrue(r1["ok"])
        self.assertNotEqual(r1["doc"]["doc_id"], orig_id)
        self.assertTrue(r1["doc"]["can_undo"])
        self.assertEqual(r1["redone_label"], "إنشاء كتيّب")
        # Undo again to return to orig_id cleanly
        _, u1b = self.req_json("POST", f"/api/docs/{r1['doc']['doc_id']}/undo", {})
        self.assertEqual(u1b["doc"]["doc_id"], orig_id)

        # 2. Booklet (2 files: front + back) -> single Undo closes BOTH tabs & returns to orig_id; Redo reopens BOTH
        _, bk2 = self.req_json("POST", f"/api/docs/{orig_id}/ops/booklet", {
            "reading_dir": "rtl", "size_mode": "double_largest", "front_back_mode": "two_docs_normal",
        })
        self.assertEqual(len(bk2["created_docs"]), 2)
        f_id, b_id = bk2["created_docs"][0]["doc_id"], bk2["created_docs"][1]["doc_id"]
        _, u2 = self.req_json("POST", f"/api/docs/{b_id}/undo", {})
        self.assertEqual(u2["doc"]["doc_id"], orig_id)
        open_ids = [d["doc_id"] for d in u2["all_docs"]]
        self.assertNotIn(f_id, open_ids)
        self.assertNotIn(b_id, open_ids)

        _, r2 = self.req_json("POST", f"/api/docs/{orig_id}/redo", {})
        self.assertEqual(len(r2["all_docs"]), len(open_ids) + 2)
        _, u2b = self.req_json("POST", f"/api/docs/{r2['doc']['doc_id']}/undo", {})
        self.assertEqual(u2b["doc"]["doc_id"], orig_id)

        # 3. Derived booklet + in-place edit (delete page) -> 1st Undo restores page, 2nd Undo closes booklet & returns to orig
        _, bk3 = self.req_json("POST", f"/api/docs/{orig_id}/ops/booklet", {"reading_dir": "rtl", "size_mode": "double_largest"})
        bk3_id = bk3["created_docs"][0]["doc_id"]
        bk3_pc = bk3["created_docs"][0]["page_count"]
        self.assertGreaterEqual(bk3_pc, 2)
        _, del_r = self.req_json("POST", f"/api/docs/{bk3_id}/ops/page-tools", {"action": "delete", "scope": "current", "current_page": 1})
        self.assertEqual(del_r["updated_doc"]["page_count"], bk3_pc - 1)
        _, u3a = self.req_json("POST", f"/api/docs/{bk3_id}/undo", {})
        self.assertEqual(u3a["doc"]["doc_id"], bk3_id)
        self.assertEqual(u3a["doc"]["page_count"], bk3_pc)
        self.assertTrue(u3a["doc"]["can_undo"])
        _, u3b = self.req_json("POST", f"/api/docs/{bk3_id}/undo", {})
        self.assertEqual(u3b["doc"]["doc_id"], orig_id)

        # 4. Derived booklet when origin tab is closed -> Undo reverts in-place to original 4-page PDF!
        orig2_id = _upload("temp_origin.pdf", pdf_4p)
        _, bk4 = self.req_json("POST", f"/api/docs/{orig2_id}/ops/booklet", {"reading_dir": "rtl", "size_mode": "double_largest"})
        bk4_id = bk4["created_docs"][0]["doc_id"]
        self.req_json("DELETE", f"/api/docs/{orig2_id}")
        _, u4 = self.req_json("POST", f"/api/docs/{bk4_id}/undo", {})
        self.assertEqual(u4["doc"]["doc_id"], bk4_id)
        self.assertEqual(u4["doc"]["page_count"], 4)
        self.assertTrue(u4["doc"]["can_redo"])
        self.req_json("DELETE", f"/api/docs/{bk4_id}")

        # 5. All remaining derived-tab tools support Undo cleanly
        tool_cases = [
            (f"/api/docs/{orig_id}/ops/slides", {"slides_per_sheet": 4, "create_new": True}),
            (f"/api/docs/{orig_id}/ops/resize-place", {
                "target_w_pt": 14.0 * PT_PER_CM, "target_h_pt": 20.0 * PT_PER_CM,
                "sheet_w_pt": 21.0 * PT_PER_CM, "sheet_h_pt": 29.7 * PT_PER_CM, "create_new": True,
            }),
            (f"/api/docs/{orig_id}/ops/step-repeat", {"sheet_w_pt": 32.0 * PT_PER_CM, "sheet_h_pt": 45.0 * PT_PER_CM, "create_new": True}),
            (f"/api/docs/{orig_id}/ops/n-up", {"cols": 2, "rows": 2, "sheet_w_pt": 32.0 * PT_PER_CM, "sheet_h_pt": 45.0 * PT_PER_CM, "create_new": True}),
            (f"/api/docs/{orig_id}/ops/trim-shift", {"shift_x_pt": 10, "create_new": True}),
            (f"/api/docs/{orig_id}/ops/compress", {"target_dpi": 150, "create_new": True}),
            (f"/api/docs/{orig_id}/ops/insert-pages", {"insert_type": "blank", "count": 1, "where": "after_last", "create_new": True}),
            (f"/api/docs/{orig_id}/ops/split", {"split_mode": "every_n", "every_n": 2, "output_mode": "tabs"}),
        ]
        for ep, payload in tool_cases:
            _, res = self.req_json("POST", ep, payload)
            self.assertTrue(res["ok"], f"{ep} failed")
            created_list = res.get("created_docs") or []
            self.assertGreaterEqual(len(created_list), 1, f"{ep} created no docs")
            last_created = created_list[-1]
            self.assertTrue(last_created["can_undo"], f"{ep} derived doc must have can_undo=True")
            _, undo_res = self.req_json("POST", f"/api/docs/{last_created['doc_id']}/undo", {})
            self.assertTrue(undo_res["ok"], f"Undo failed for {ep}")
            self.assertEqual(undo_res["doc"]["doc_id"], orig_id, f"Undo for {ep} did not return to origin")

        # 6. Merge tool supports Undo cleanly
        other_id = _upload("other_merge.pdf", make_sample_pdf([(400, 500)], labels=["M1"]))
        _, m_res = self.req_json("POST", "/api/ops/merge", {
            "items": [{"type": "doc", "doc_id": orig_id}, {"type": "doc", "doc_id": other_id}],
            "output_name": "merged_undo_test.pdf",
        })
        self.assertTrue(m_res["doc"]["can_undo"])
        _, m_undo = self.req_json("POST", f"/api/docs/{m_res['doc']['doc_id']}/undo", {})
        self.assertEqual(m_undo["doc"]["doc_id"], orig_id)

        self.req_json("DELETE", f"/api/docs/{other_id}")
        self.req_json("DELETE", f"/api/docs/{orig_id}")

    def test_stable_page_keys_preserve_preview_cache_across_mutations(self):
        from PIL import Image
        import pymupdf

        pdf_6 = make_sample_pdf([(14.0 * PT_PER_CM, 20.0 * PT_PER_CM)] * 6, labels=[f"PK_{i}" for i in range(1, 7)])
        _, up = self.req_json(
            "POST",
            "/api/docs/upload",
            raw_bytes=pdf_6,
            headers={"X-Filename": "keys_test.pdf"},
        )
        did = up["doc"]["doc_id"]
        keys0 = [p["key"] for p in up["doc"]["pages"]]
        self.assertEqual(len(keys0), 6)
        self.assertEqual(len(set(keys0)), 6)

        # Fetch keyed thumb & page and verify immutable Cache-Control
        req = Request(f"{self.base}/api/docs/{did}/thumb/{keys0[2]}.jpg", method="GET")
        with urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("immutable", resp.headers.get("Cache-Control", ""))
            self.assertTrue(resp.read().startswith(b"\xff\xd8"))

        # Warm all 6 thumbs in server cache
        for k in keys0:
            st, ct, b = self.req_bytes("GET", f"/api/docs/{did}/thumb/{k}.jpg")
            self.assertEqual(st, 200)
            self.assertEqual(ct, "image/jpeg")
            self.assertTrue(b.startswith(b"\xff\xd8"))

        store = self.server.store
        # 1. Insert image after page 2 -> existing 6 keys preserved, only 1 new key at index 2!
        img_buf = io.BytesIO()
        Image.new("RGB", (300, 400), (40, 120, 200)).save(img_buf, format="JPEG", quality=85)
        _, ins_r = self.req_json(
            "POST",
            f"/api/docs/{did}/ops/insert-image?where=after_current&current_page=2&match_page_size=1",
            raw_bytes=img_buf.getvalue(),
            headers={"X-Filename": "photo.jpg"},
        )
        keys_ins = [p["key"] for p in ins_r["updated_doc"]["pages"]]
        self.assertEqual(len(keys_ins), 7)
        self.assertEqual(keys_ins[:2], keys0[:2])
        self.assertEqual(keys_ins[3:], keys0[2:])
        self.assertNotIn(keys_ins[2], keys0)
        # All 6 original thumbs must STILL be cached in RAM (0 evictions!)
        for k in keys0:
            self.assertIn((did, k, "th_1.00_jpg"), store._png_cache)

        # 2. Insert image with where=end must append at the very end (page 8)
        _, ins_end = self.req_json(
            "POST",
            f"/api/docs/{did}/ops/insert-image?where=end&current_page=1&match_page_size=1",
            raw_bytes=img_buf.getvalue(),
            headers={"X-Filename": "end_photo.jpg"},
        )
        keys_end = [p["key"] for p in ins_end["updated_doc"]["pages"]]
        self.assertEqual(len(keys_end), 8)
        self.assertEqual(keys_end[:7], keys_ins)

        # 3. Reorder (move page 5 to position 1) -> exact same keys, just reordered, 0 cache misses!
        new_ord = [5, 1, 2, 3, 4, 6, 7, 8]
        _, reo = self.req_json("POST", f"/api/docs/{did}/ops/page-tools", {"action": "reorder", "order": new_ord})
        keys_reo = [p["key"] for p in reo["updated_doc"]["pages"]]
        self.assertEqual(keys_reo, [keys_end[i - 1] for i in new_ord])
        for k in keys0:
            self.assertIn((did, k, "th_1.00_jpg"), store._png_cache)

        # 4. Delete page 2 -> remaining 7 keys untouched!
        _, del_r = self.req_json("POST", f"/api/docs/{did}/ops/page-tools", {"action": "delete", "scope": "current", "current_page": 2})
        keys_del = [p["key"] for p in del_r["updated_doc"]["pages"]]
        self.assertEqual(keys_del, [keys_reo[0]] + keys_reo[2:])

        # 5. Rotate ONLY page 1 -> ONLY page 1 gets a new key; pages 2..7 keep exact keys!
        _, rot_r = self.req_json("POST", f"/api/docs/{did}/ops/page-tools", {"action": "rotate", "scope": "current", "current_page": 1, "angle": "90"})
        keys_rot = [p["key"] for p in rot_r["updated_doc"]["pages"]]
        self.assertNotEqual(keys_rot[0], keys_del[0])
        self.assertEqual(keys_rot[1:], keys_del[1:])

        # 6. Copy page 1 to position 2 -> unique new key with O(1) copied cache bytes!
        self.req_bytes("GET", f"/api/docs/{did}/thumb/{keys_rot[0]}.jpg")
        _, cp_r = self.req_json("POST", f"/api/docs/{did}/ops/page-tools", {"action": "copy_to", "src_page": 1, "insert_index": 1})
        keys_cp = [p["key"] for p in cp_r["updated_doc"]["pages"]]
        self.assertEqual(len(keys_cp), len(set(keys_cp)))
        self.assertEqual(keys_cp[0], keys_rot[0])
        self.assertNotEqual(keys_cp[1], keys_rot[0])
        self.assertIn((did, keys_cp[1], "th_1.00_jpg"), store._png_cache)

        # 7. Undo restores exact prior page_keys!
        _, u_r = self.req_json("POST", f"/api/docs/{did}/undo", {})
        self.assertEqual([p["key"] for p in u_r["doc"]["pages"]], keys_rot)

        # 8. Batch insert-images inserts multiple images in ONE mutation + materializes valid PDF!
        import base64
        b64_img = base64.b64encode(img_buf.getvalue()).decode("ascii")
        _, batch_r = self.req_json(
            "POST",
            f"/api/docs/{did}/ops/insert-images",
            {
                "images": [
                    {"name": "b1.jpg", "data_base64": b64_img},
                    {"name": "b2.jpg", "data_base64": b64_img},
                ],
                "where": "after_current",
                "current_page": 1,
                "match_page_size": True,
            },
        )
        self.assertEqual(batch_r["added_count"], 2)
        self.assertEqual(batch_r["inserted_page"], 2)
        self.assertEqual(batch_r["updated_doc"]["page_count"], len(keys_rot) + 2)
        # Verify rotation metadata on page 1 (originally portrait 300x420 -> rotated 90 deg -> 420x300)
        p1_meta = batch_r["updated_doc"]["pages"][0]
        self.assertEqual(p1_meta["rotation"], 90)
        self.assertGreater(p1_meta["width_pt"], p1_meta["height_pt"])

        # 9. Materialized /pdf download must match the exact virtual page plan (count, rotation, images, order)!
        st_pdf, _, pdf_out = self.req_bytes("GET", f"/api/docs/{did}/pdf")
        self.assertEqual(st_pdf, 200)
        with pymupdf.open(stream=pdf_out, filetype="pdf") as mdoc:
            self.assertEqual(len(mdoc), len(keys_rot) + 2)
            self.assertEqual(int(mdoc[0].rotation) % 360, 90)
            self.assertGreater(mdoc[0].rect.width, mdoc[0].rect.height)
            self.assertGreaterEqual(len(mdoc[1].get_images()), 1)
            self.assertGreaterEqual(len(mdoc[2].get_images()), 1)

        # 10. Fast clipboard copy extracts the rotated page accurately without materializing full doc
        _, cb_r = self.req_json("POST", f"/api/docs/{did}/clipboard/copy", {"pages": [1]})
        self.assertEqual(cb_r["clipboard"]["page_count"], 1)

        self.req_json("DELETE", f"/api/docs/{did}")

    def test_windows_explorer_pdf_thumbnail_handler(self):
        if os.name != "nt":
            return
        from engine import win_assoc

        r1 = win_assoc.register_pdf_thumbnail_handler(notify=False)
        self.assertTrue(r1.get("ok"), f"Thumbnail registration failed: {r1}")
        self.assertTrue(os.path.isfile(r1["dll_path"]))
        r2 = win_assoc.ensure_pdf_thumbnail_handler()
        self.assertTrue(r2.get("ok") and not r2.get("changed"))

        import winreg
        hkcu = winreg.HKEY_CURRENT_USER
        clsid_key = rf"Software\Classes\CLSID\{win_assoc.THUMB_CLSID}"
        self.assertFalse(win_assoc._reg_value_exists(hkcu, clsid_key, "DisableProcessIsolation"))
        self.assertEqual(win_assoc._read_reg_str(hkcu, rf"{clsid_key}\InprocServer32", "ThreadingModel"), "Free")
        self.assertTrue(win_assoc._read_reg_str(hkcu, rf"Software\Classes\{win_assoc.PROG_ID}\DefaultIcon", "").endswith('cipher_pdf.ico",0'))
        self.assertEqual(win_assoc._read_reg_str(hkcu, rf"Software\Classes\{win_assoc.PROG_ID}", "TypeOverlay"), "")

        # Verify Windows Shell IShellItemImageFactory invokes our COM handler cleanly
        import subprocess
        with tempfile.TemporaryDirectory(prefix="ps_thumb_chk_") as td:
            pdf_p = os.path.join(td, "thumb_sample.pdf")
            with open(pdf_p, "wb") as fh:
                fh.write(make_sample_pdf([(595.0, 842.0)], labels=["EXPLORER PREVIEW"]))
            ps = (
                "Add-Type -TypeDefinition '"
                "using System; using System.Runtime.InteropServices;"
                "public static class TCheck {"
                "[StructLayout(LayoutKind.Sequential)] public struct SIZE { public int cx, cy; }"
                "[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid(\"bcc18b79-ba16-442f-80c4-8a59c30c463b\")]"
                "public interface IShellItemImageFactory { [PreserveSig] int GetImage(SIZE s, int f, out IntPtr h); }"
                "[DllImport(\"shell32.dll\", CharSet=CharSet.Unicode)] static extern int SHCreateItemFromParsingName(string p, IntPtr b, ref Guid g, out IShellItemImageFactory o);"
                "[DllImport(\"gdi32.dll\")] static extern bool DeleteObject(IntPtr h);"
                "public static int Check(string p) { Guid g = new Guid(\"bcc18b79-ba16-442f-80c4-8a59c30c463b\"); IShellItemImageFactory f; int hr = SHCreateItemFromParsingName(p, IntPtr.Zero, ref g, out f); if (hr != 0) return hr; IntPtr h; hr = f.GetImage(new SIZE{cx=128,cy=128}, 0x09, out h); if (h != IntPtr.Zero) DeleteObject(h); Marshal.ReleaseComObject(f); return hr; }"
                "}'; Write-Output ([TCheck]::Check('" + pdf_p.replace("'", "''") + "'))"
            )
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "0", f"IShellItemImageFactory failed HR={res.stdout.strip()}")

    def test_in_place_rotate_multiduplicate_tab_transfer_and_printer_reset(self):
        from engine import printer
        import pymupdf

        # Ensure clean slate of open docs for this test
        _, existing = self.req_json("GET", "/api/docs")
        for d in existing.get("docs", []):
            self.req_json("DELETE", f"/api/docs/{d['doc_id']}")

        def _upload_pdf(name: str, data: bytes) -> dict:
            req = Request(
                f"{self.base}/api/docs/upload",
                data=data,
                headers={"X-Filename": name, "Content-Type": "application/pdf"},
                method="POST",
            )
            with urlopen(req, timeout=5) as resp:
                up = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(up["ok"])
            return up["doc"]

        # 1. In-place page rotation & content rotation (same doc_id, no new tab, saves directly in same file)
        p3 = make_sample_pdf([(200.0, 300.0)] * 3, labels=["A1", "A2", "A3"])
        doc_a = _upload_pdf("file_a.pdf", p3)
        did_a = doc_a["doc_id"]

        _, rot_pg = self.req_json("POST", f"/api/docs/{did_a}/ops/page-tools", {
            "action": "rotate", "scope": "custom", "custom_expr": "2", "current_page": 2, "angle": "90",
        })
        self.assertTrue(rot_pg["ok"])
        self.assertEqual(rot_pg["updated_doc"]["doc_id"], did_a)
        self.assertEqual(rot_pg["updated_doc"]["page_count"], 3)
        self.assertEqual(len(rot_pg["all_docs"]), 1)
        self.assertEqual(rot_pg["updated_doc"]["pages"][0]["rotation"], 0)
        self.assertEqual(rot_pg["updated_doc"]["pages"][1]["rotation"], 90)
        self.assertEqual(rot_pg["updated_doc"]["pages"][2]["rotation"], 0)

        # Rotate content inside page 1 keeping page 1 dimensions (200x300) unchanged!
        _, rot_cnt = self.req_json("POST", f"/api/docs/{did_a}/ops/page-tools", {
            "action": "rotate_content", "scope": "custom", "custom_expr": "1", "current_page": 1, "angle": "90",
        })
        self.assertTrue(rot_cnt["ok"])
        self.assertEqual(rot_cnt["updated_doc"]["doc_id"], did_a)
        self.assertEqual(rot_cnt["updated_doc"]["page_count"], 3)
        self.assertAlmostEqual(rot_cnt["updated_doc"]["pages"][0]["width_pt"], 200.0, delta=0.5)
        self.assertAlmostEqual(rot_cnt["updated_doc"]["pages"][0]["height_pt"], 300.0, delta=0.5)

        # 2. Multi-page selection duplication (selecting pages 1 & 2 duplicates BOTH pages cleanly!)
        _, dup_multi = self.req_json("POST", f"/api/docs/{did_a}/ops/page-tools", {
            "action": "duplicate", "scope": "custom", "custom_expr": "1,2", "current_page": 1, "copies": 2, "collate": True,
        })
        self.assertTrue(dup_multi["ok"])
        self.assertEqual(dup_multi["updated_doc"]["page_count"], 5)
        with urlopen(f"{self.base}/api/docs/{did_a}/pdf", timeout=5) as resp:
            dup_bytes = resp.read()
        with pymupdf.open(stream=dup_bytes, filetype="pdf") as od:
            self.assertEqual([od[i].get_text().strip() for i in range(5)], ["A1", "A2", "A1", "A2", "A3"])

        # 3. Cross-tab page transfer (drag page(s) from File A onto File B's tab + onto "+" for new tab) & tab reorder
        p1_b = make_sample_pdf([(200.0, 300.0)], labels=["B1"])
        doc_b = _upload_pdf("file_b.pdf", p1_b)
        did_b = doc_b["doc_id"]

        _, tr_res = self.req_json("POST", f"/api/docs/{did_a}/ops/transfer-pages", {
            "target_doc_id": did_b, "pages": [1, 5],
        })
        self.assertTrue(tr_res["ok"])
        self.assertEqual(tr_res["updated_doc"]["doc_id"], did_b)
        self.assertEqual(tr_res["updated_doc"]["page_count"], 3)
        self.assertEqual(tr_res["inserted_page"], 2)
        with urlopen(f"{self.base}/api/docs/{did_b}/pdf", timeout=5) as resp:
            b_bytes = resp.read()
        with pymupdf.open(stream=b_bytes, filetype="pdf") as od_b:
            self.assertEqual([od_b[i].get_text().strip() for i in range(3)], ["B1", "A1", "A3"])

        # Transfer single page to a brand-new standalone tab
        _, tr_new = self.req_json("POST", f"/api/docs/{did_b}/ops/transfer-pages", {
            "create_new": True, "pages": [1],
        })
        self.assertTrue(tr_new["ok"])
        self.assertEqual(len(tr_new["created_docs"]), 1)
        did_c = tr_new["created_docs"][0]["doc_id"]
        self.assertEqual(tr_new["created_docs"][0]["page_count"], 1)

        # Tab reordering
        _, reord = self.req_json("POST", "/api/docs/reorder", {"order": [did_c, did_b, did_a]})
        self.assertEqual([d["doc_id"] for d in reord["all_docs"]], [did_c, did_b, did_a])

        # 4. Printer settings stay active while files remain open, and reset when closing the LAST open file!
        with printer._CACHE_LOCK:
            printer._PRINT_PREFS_DATA["last_printer"] = "MockCanon"
            printer._PRINT_PREFS_DATA["last_print_cfg"] = {"handling_mode": "booklet", "paper_w_mm": 330.0}
        _, del1 = self.req_json("DELETE", f"/api/docs/{did_c}")
        self.assertFalse(del1["printer_reset"])
        self.assertEqual(printer.get_saved_print_prefs()["last_printer"], "MockCanon")
        _, del2 = self.req_json("DELETE", f"/api/docs/{did_b}")
        self.assertFalse(del2["printer_reset"])
        self.assertEqual(printer.get_saved_print_prefs()["last_printer"], "MockCanon")
        _, del3 = self.req_json("DELETE", f"/api/docs/{did_a}")
        self.assertTrue(del3["printer_reset"])
        self.assertEqual(printer.get_saved_print_prefs()["last_printer"], "")
        self.assertEqual(printer.get_saved_print_prefs()["last_print_cfg"], {})

    def test_double_click_cli_recovery_startup_forward_and_persistent_theme(self):
        import app as studio_app
        from engine import units as units_mod

        # 1. CLI path extraction handles quoted paths, file:// URIs, unquoted space-split args, and >260 char paths
        pdf_b = make_sample_pdf([(200.0, 300.0)], labels=["DCLICK_OK"])
        with tempfile.TemporaryDirectory(prefix="dc_test_") as td:
            spaced_dir = os.path.join(td, "مجلد فيه مسافات")
            os.makedirs(spaced_dir, exist_ok=True)
            spaced_pdf = os.path.join(spaced_dir, "ملف خفيف (1).pdf")
            with open(spaced_pdf, "wb") as fh:
                fh.write(pdf_b)

            self.assertEqual(studio_app._extract_cli_file_paths([f'"{spaced_pdf}"']), [os.path.abspath(spaced_pdf)])
            uri_arg = "file:///" + spaced_pdf.replace("\\", "/")
            self.assertEqual(studio_app._extract_cli_file_paths([uri_arg]), [os.path.abspath(spaced_pdf)])
            # Unquoted %1 split on spaces
            self.assertEqual(studio_app._extract_cli_file_paths(spaced_pdf.split(" ")), [os.path.abspath(spaced_pdf)])

            # Leading stray bytes before %PDF- still open cleanly
            dirty_pdf = os.path.join(td, "bom_prefix.pdf")
            with open(dirty_pdf, "wb") as fh:
                fh.write(b"\xef\xbb\xbf   " + pdf_b)
            _, up_bom = self.req_json("POST", "/api/docs/open-path", {"paths": [dirty_pdf], "external": True})
            self.assertTrue(up_bom["ok"])
            self.assertEqual(len(up_bom["docs"]), 1)
            self.req_json("DELETE", f"/api/docs/{up_bom['docs'][0]['doc_id']}")

            # 2. Forwarding to a freshly starting instance (before browser window appears) does NOT kill it
            inst_path = os.path.join(td, "instance_start.json")
            stop_ev = threading.Event()
            srv = create_server("127.0.0.1", 0, on_shutdown=stop_ev.set)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                with open(inst_path, "w", encoding="utf-8") as fh:
                    json.dump({"port": port, "pid": os.getpid()}, fh)
                with (
                    mock.patch.object(studio_app, "INSTANCE_FILE", inst_path),
                    mock.patch.object(studio_app, "_has_visible_app_window", return_value=False),
                    mock.patch.object(studio_app, "_focus_existing_window", return_value=True),
                ):
                    fwd_ok = studio_app._try_forward_to_running_instance([spaced_pdf])
                self.assertTrue(fwd_ok)
                self.assertFalse(stop_ev.is_set())
                self.assertEqual(len(srv.store.list_docs()), 1)
                self.assertEqual(srv.external_open_seq, 1)

                # Heartbeat exposes doc_ids so UI always self-heals if initial /api/docs raced
                hb_req = Request(
                    f"http://127.0.0.1:{port}/api/heartbeat",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(hb_req, timeout=3) as hr:
                    hb = json.loads(hr.read().decode("utf-8"))
                self.assertEqual(len(hb["doc_ids"]), 1)
                self.assertEqual(hb["external_open_seq"], 1)
            finally:
                srv.shutdown()
                srv.server_close()

            # 3. Persistent Light/Dark Theme survives restarts, refreshes & updates (injected into HTML too!)
            ui_prefs_file = os.path.join(td, "ui_prefs.json")
            with mock.patch.object(units_mod, "_ui_prefs_path", return_value=ui_prefs_file):
                _, p0 = self.req_json("GET", "/api/prefs/ui")
                self.assertEqual(p0["prefs"]["theme"], "dark")

                _, p1 = self.req_json("POST", "/api/prefs/ui", {"theme": "light"})
                self.assertTrue(p1["ok"])
                self.assertEqual(p1["prefs"]["theme"], "light")
                self.assertTrue(os.path.isfile(ui_prefs_file))

                # HTML served by GET / immediately renders data-theme="light" (zero dark flash on refresh/update)
                with urlopen(f"{self.base}/", timeout=5) as hr:
                    html_txt = hr.read().decode("utf-8")
                self.assertIn('data-theme="light"', html_txt)

                # Fresh read after simulated restart still returns "light"
                self.assertEqual(units_mod.get_ui_prefs(ui_prefs_file)["theme"], "light")

            # 4. Taskbar AppUserModelID stamping on .lnk shortcuts & Relaunch command resolution
            if os.name == "nt":
                import pythoncom
                from win32com.propsys import propsys, pscon
                from win32com.shell import shell
                from engine import win_assoc

                pythoncom.CoInitialize()
                try:
                    lnk_p = os.path.join(td, "CIPHER PDF Studio.lnk")
                    sl = pythoncom.CoCreateInstance(
                        shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
                    )
                    sl.SetPath(sys.executable)
                    sl.QueryInterface(pythoncom.IID_IPersistFile).Save(lnk_p, 0)

                    self.assertTrue(win_assoc.stamp_shortcut_aumid(lnk_p))
                    # Second call is idempotent no-op
                    self.assertFalse(win_assoc.stamp_shortcut_aumid(lnk_p))
                    ps_r = propsys.SHGetPropertyStoreFromParsingName(lnk_p, None, 0, propsys.IID_IPropertyStore)
                    self.assertEqual(ps_r.GetValue(pscon.PKEY_AppUserModel_ID).GetValue(), win_assoc.APP_USER_MODEL_ID)

                    rcmd, rico, _raw = win_assoc._resolve_relaunch_and_icon()
                    self.assertTrue(bool(rcmd))
                    self.assertTrue(bool(rico))
                    self.assertFalse(rico.startswith('"'))
                finally:
                    pythoncom.CoUninitialize()

    def test_17_double_click_hardening_and_print_settings_cross_tab_sync(self):
        import time
        import app as studio_app
        from engine import printer, win_assoc

        # 1. CLI path normalization: apostrophe filename & UNC file:// URI
        self.assertEqual(studio_app._normalize_cli_candidate(r"C:\tmp\'.pdf"), r"C:\tmp\'.pdf")
        self.assertEqual(studio_app._normalize_cli_candidate('"C:\\tmp\\doc.pdf"'), r"C:\tmp\doc.pdf")
        self.assertEqual(
            studio_app._normalize_cli_candidate("file://fileserver/print%20jobs/order.pdf"),
            r"\\fileserver\print jobs\order.pdf",
        )

        # 2. Zombie windowless server (e.g. closed <5s ago, no visible HWND) must NOT swallow a double-clicked PDF
        with tempfile.TemporaryDirectory() as td:
            pdf_p = os.path.join(td, "order 1.pdf")
            with open(pdf_p, "wb") as fh:
                fh.write(make_sample_pdf([(21 * PT_PER_CM, 29.7 * PT_PER_CM)], labels=["P1"]))
            inst_path = os.path.join(td, "instance.json")
            stop_ev = threading.Event()
            srv = create_server("127.0.0.1", 0, on_shutdown=stop_ev.set)
            srv.started_at = time.time() - 60.0
            srv.has_client_ping = True
            srv.last_heartbeat = time.time() - 1.0
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                with open(inst_path, "w", encoding="utf-8") as fh:
                    json.dump({"port": port, "pid": os.getpid()}, fh)
                with (
                    mock.patch.object(studio_app, "INSTANCE_FILE", inst_path),
                    mock.patch.object(studio_app, "_has_visible_app_window", return_value=False),
                ):
                    fwd_ok = studio_app._try_forward_to_running_instance([pdf_p])
                self.assertFalse(fwd_ok, "Windowless closing instance must not swallow double-clicked PDF")
                self.assertFalse(os.path.exists(inst_path))
                self.assertTrue(stop_ev.wait(2.0))
            finally:
                srv.shutdown()
                srv.server_close()

            # Startup mutex acquires and releases cleanly
            mtx = studio_app._acquire_startup_mutex(2000)
            self.assertIsNotNone(mtx)
            studio_app._release_startup_mutex(mtx)

            # 3. ensure_pdf_open_command repairs UserChoice=Applications\pythonw.exe lacking app.py & dead legacy .exe
            fake_reg = {
                (r"Software\Classes\PrintShopPDFStudio.PDF\shell\open\command", ""): '"C:\\old\\pythonw.exe" "%1"',
                (r"Software\PrintShopPDFStudio\Capabilities\FileAssociations", ".pdf"): "PrintShopPDFStudio.PDF",
                (r"Software\Classes\Applications\pythonw.exe\shell\open\command", ""): '"C:\\Users\\X\\pythonw.exe" "%1"',
                (r"Software\Classes\Applications\CIPHER PDF Studio.exe\shell\open\command", ""): '"C:\\Deleted\\CIPHER PDF Studio.exe" "%1"',
            }
            writes = {}

            def _fake_read(_root, subkey, name=""):
                return fake_reg.get((subkey, name), "")

            def _fake_set(_root, subkey, name, _rtype, value):
                fake_reg[(subkey, name)] = value
                writes[(subkey, name)] = value

            with (
                mock.patch.object(win_assoc, "resolve_app_exe_path", return_value=None),
                mock.patch.object(win_assoc, "_read_reg_str", side_effect=_fake_read),
                mock.patch.object(win_assoc, "_reg_set", side_effect=_fake_set),
                mock.patch.object(win_assoc, "_reg_delete_value_if_exists", return_value=None),
                mock.patch.object(win_assoc, "_get_pdf_user_choice_prog_ids", return_value=[r"Applications\pythonw.exe"]),
                mock.patch.object(win_assoc, "_notify_shell_assoc_changed", return_value=None),
            ):
                rep = win_assoc.ensure_pdf_open_command()
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["changed"])
            want = rep["command"]
            self.assertIn("app.py", want)
            self.assertTrue(want.endswith('"%1"'))
            self.assertEqual(writes[(r"Software\Classes\PrintShopPDFStudio.PDF\shell\open\command", "")], want)
            self.assertEqual(writes[(r"Software\Classes\Applications\pythonw.exe\shell\open\command", "")], want)
            self.assertEqual(writes[(r"Software\Classes\Applications\CIPHER PDF Studio.exe\shell\open\command", "")], want)

        # 4. Printer settings edited on File 1 immediately sync to File 2 (and stay until ALL tabs close)
        # Clear any leftover tabs from earlier test cases on this shared test server
        _, existing_docs = self.req_json("GET", "/api/docs")
        for ed in existing_docs.get("docs") or []:
            self.req_json("DELETE", f"/api/docs/{ed['doc_id']}")
        printer.reset_session_print_settings()
        try:
            pdf1 = make_sample_pdf([(21 * PT_PER_CM, 29.7 * PT_PER_CM)] * 2, labels=["A1", "A2"])
            pdf2 = make_sample_pdf([(21 * PT_PER_CM, 29.7 * PT_PER_CM)] * 3, labels=["B1", "B2", "B3"])
            _, u1 = self.req_json("POST", "/api/docs/upload", raw_bytes=pdf1, headers={"X-Filename": "sync_file_1.pdf"})
            _, u2 = self.req_json("POST", "/api/docs/upload", raw_bytes=pdf2, headers={"X-Filename": "sync_file_2.pdf"})
            d1 = u1["doc"]["doc_id"]
            d2 = u2["doc"]["doc_id"]
            _, p_init = self.req_json("GET", "/api/printers")
            printers = p_init.get("printers") or []
            if not printers:
                return
            def_p = p_init.get("default_printer") or printers[0]["name"]
            alt_p = next((p["name"] for p in printers if p["name"] != def_p and "onenote" not in p["name"].lower()), def_p)

            # Edit printer, grayscale, duplex, paper & layout on File 1 (without clicking Print yet)
            _, sync1 = self.req_json("POST", "/api/printers/sync", {
                "printer": alt_p,
                "grayscale": True,
                "duplex": "long_edge",
                "paper_id": 0,
                "paper_w_mm": 330.0,
                "paper_h_mm": 487.0,
                "handling_mode": "booklet",
                "booklet_binding": "ltr",
                "changed_fields": ["grayscale", "duplex", "paper"],
            })
            self.assertTrue(sync1["ok"])
            self.assertEqual(sync1["last_printer"], alt_p)
            self.assertTrue(sync1["last_print_cfg"]["grayscale"])
            self.assertEqual(sync1["last_print_cfg"]["duplex"], "long_edge")
            self.assertEqual(sync1["last_print_cfg"]["handling_mode"], "booklet")
            self.assertAlmostEqual(sync1["last_print_cfg"]["paper_w_mm"], 330.0, delta=1.5)

            # Open Print on File 2 -> GET /api/printers immediately returns File 1's live synced settings
            _, p_tab2 = self.req_json("GET", "/api/printers")
            self.assertEqual(p_tab2["last_printer"], alt_p)
            self.assertTrue(p_tab2["last_print_cfg"]["grayscale"])
            self.assertEqual(p_tab2["last_print_cfg"]["duplex"], "long_edge")
            self.assertEqual(p_tab2["last_print_cfg"]["handling_mode"], "booklet")
            self.assertAlmostEqual(p_tab2["last_print_cfg"]["paper_w_mm"], 330.0, delta=1.5)
            self.assertTrue(p_tab2["cached_settings"][alt_p]["grayscale"])
            self.assertEqual(p_tab2["cached_settings"][alt_p]["duplex"], "long_edge")

            # Layout-only sync (ui_only=True) updates layout while keeping driver settings intact
            _, sync_ui = self.req_json("POST", "/api/printers/sync", {
                "printer": alt_p,
                "handling_mode": "multiple",
                "pages_per_sheet": 4,
                "ui_only": True,
            })
            self.assertTrue(sync_ui["ok"])
            self.assertEqual(sync_ui["last_print_cfg"]["handling_mode"], "multiple")
            self.assertEqual(sync_ui["last_print_cfg"]["pages_per_sheet"], 4)
            self.assertTrue(sync_ui["last_print_cfg"]["grayscale"])
            self.assertEqual(sync_ui["last_print_cfg"]["duplex"], "long_edge")

            # Switching printer via driver properties (_persist_printer_state ui_cfg=None) MUST update last_print_cfg
            printer._persist_printer_state(
                def_p,
                None,
                {"grayscale": False, "duplex": "short_edge", "paper_size_id": 8, "paper_w_mm": 297.0, "paper_h_mm": 420.0, "form_name": "A3"},
                app_overrides={},
                ui_cfg=None,
                set_as_last=True,
            )
            _, p_after_switch = self.req_json("GET", "/api/printers")
            self.assertEqual(p_after_switch["last_printer"], def_p)
            self.assertEqual(p_after_switch["last_print_cfg"]["printer"], def_p)
            self.assertTrue(p_after_switch["last_print_cfg"]["from_driver_properties"])
            self.assertEqual(p_after_switch["last_print_cfg"]["duplex"], "short_edge")
            self.assertAlmostEqual(p_after_switch["last_print_cfg"]["paper_w_mm"], 297.0, delta=0.5)

            # Closing only File 1 keeps synced settings for File 2; closing File 2 resets cleanly
            _, del1 = self.req_json("DELETE", f"/api/docs/{d1}")
            self.assertFalse(del1["printer_reset"])
            _, p_mid = self.req_json("GET", "/api/printers")
            self.assertEqual(p_mid["last_printer"], def_p)

            _, del2 = self.req_json("DELETE", f"/api/docs/{d2}")
            self.assertTrue(del2["printer_reset"])
            _, p_end = self.req_json("GET", "/api/printers")
            self.assertEqual(p_end["last_printer"], "")
            self.assertEqual(p_end["last_print_cfg"], {})
        finally:
            printer.reset_session_print_settings()


if __name__ == "__main__":
    unittest.main(verbosity=2)
