"""Clean-room multi-format document converter to PDF (50+ extensions, offline & private).

Supports:
- PDF / XPS / OXPS directly via PyMuPDF (no Adobe Reader needed)
- Images (JPG, PNG, BMP, GIF, multi-page TIFF, WEBP, ICO, EMF, WMF) via Pillow + PyMuPDF
- Word / RTF / ODT via Microsoft Word COM (if installed) OR built-in python-docx reader (no Office required)
- Excel / ODS via Microsoft Excel COM (if installed, skipping hidden sheets) OR built-in openpyxl reader (no Office required, proper dates!)
- PowerPoint via PowerPoint COM (if installed)
- Text / LOG / CSV / INI / JSON / XML with encoding detection (UTF-8, Arabic CP1256, CP1252) & CSV repeating headers
- HTML / HTM / MHT / MD / SVG rendered strictly offline (scripts stripped, external images blocked!)
- Email EML / MSG without Outlook (plus optional attachment extraction)
- ZIP archives extracted into a temporary folder and expanded cleanly
"""

from __future__ import annotations

import atexit
import csv
import datetime as dt
import email
from email import policy as email_policy
import html as html_lib
import io
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import zipfile
from typing import Any

import fitz  # PyMuPDF
import markdown as md_lib
from PIL import Image, ImageOps, ImageSequence

from .formats import get_extension, get_format_group, is_supported, read_text_safely, win_long_path


class ConversionError(Exception):
    """Raised when a document cannot be converted for printing."""


def _pdf_page_count(pdf_path: str) -> int:
    """Return valid page count of a PDF (>0), or 0 if missing/corrupt/empty."""
    io_p = win_long_path(pdf_path)
    if not os.path.isfile(io_p) or os.path.getsize(io_p) < 100:
        return 0
    try:
        doc = fitz.open(io_p)
        try:
            return int(doc.page_count or 0)
        finally:
            doc.close()
    except Exception:
        return 0


def _stage_office_input(src_path: str, stage_dir: str, tag: str) -> str:
    """Copy raw bytes to a short ASCII temp path to strip NTFS Zone.Identifier (Protected View),
    avoid Office's 218/259-char MAX_PATH crash, avoid locked-file errors, and avoid #/% URL bugs."""
    os.makedirs(stage_dir, exist_ok=True)
    ext = get_extension(src_path) or ".bin"
    staged = os.path.join(stage_dir, f"in_{tag}{ext}")
    shutil.copyfile(win_long_path(src_path), staged)
    return staged


def _find_edge_or_chrome() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def _sanitize_html_offline(raw_html: str) -> str:
    """Strip scripts and block external network loads so nothing leaves the PC."""
    # Remove <script> blocks
    cleaned = re.sub(r"<script\b[^>]*>.*?</script>", "", raw_html, flags=re.S | re.I)
    # Remove inline event handlers
    cleaned = re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", cleaned, flags=re.I)
    # Neutralize external http(s) src/href images/styles/iframes so offline privacy is guaranteed
    cleaned = re.sub(r'\bsrc\s*=\s*(["\'])https?://[^"\']*\1', 'src=""', cleaned, flags=re.I)
    cleaned = re.sub(r"<iframe\b[^>]*>.*?</iframe>", "", cleaned, flags=re.S | re.I)
    csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:;">'
    if re.search(r"<head\b", cleaned, flags=re.I):
        cleaned = re.sub(r"(<head\b[^>]*>)", r"\1" + csp, cleaned, count=1, flags=re.I)
    else:
        cleaned = f"<!DOCTYPE html><html><head><meta charset='utf-8'>{csp}</head><body>{cleaned}</body></html>"
    return cleaned


def _html_to_pdf_via_edge(html_text: str, out_pdf: str, temp_dir: str) -> bool:
    """Render sanitized HTML to PDF using headless Edge/Chrome (supports full CSS, Arabic RTL, tables, page-break)."""
    browser = _find_edge_or_chrome()
    if not browser:
        return False
    html_file = os.path.join(temp_dir, "render_input.html")
    with open(html_file, "w", encoding="utf-8") as fh:
        fh.write(html_text)
    file_url = "file:///" + html_file.replace("\\", "/")
    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-javascript",
        "--disable-extensions",
        "--disable-background-networking",
        "--no-pdf-header-footer",
        f"--print-to-pdf={out_pdf}",
        file_url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=35,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0 and os.path.isfile(out_pdf) and os.path.getsize(out_pdf) > 200
    except Exception:
        return False


def _html_to_pdf_via_fitz_story(html_text: str, out_pdf: str) -> None:
    """Pure PyMuPDF HTML-to-PDF fallback (zero browser required)."""
    story = fitz.Story(html=html_text)
    writer = fitz.DocumentWriter(out_pdf)
    mediabox = fitz.paper_rect("a4")
    margin = 36  # 0.5 inch
    where = fitz.Rect(margin, margin, mediabox.width - margin, mediabox.height - margin)
    more = True
    pages = 0
    while more and pages < 2000:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        pages += 1
    writer.close()


def _render_html_to_pdf(html_text: str, out_pdf: str, temp_dir: str) -> str:
    safe_html = _sanitize_html_offline(html_text)
    if _html_to_pdf_via_edge(safe_html, out_pdf, temp_dir):
        return out_pdf
    _html_to_pdf_via_fitz_story(safe_html, out_pdf)
    return out_pdf


def _convert_image_to_pdf(path: str, out_pdf: str) -> str:
    doc = fitz.open()
    ext = get_extension(path)
    try:
        with Image.open(path) as img:
            is_multi = getattr(img, "n_frames", 1) > 1
            # Zero-reencode fast path for standard single-frame RGB/L JPEGs with upright EXIF
            if not is_multi and ext in (".jpg", ".jpeg") and img.mode in ("RGB", "L"):
                try:
                    exif_orient = int(img.getexif().get(274, 1) or 1)
                except Exception:
                    exif_orient = 1
                if exif_orient == 1:
                    w, h = img.size
                    dpi_info = img.info.get("dpi")
                    if isinstance(dpi_info, tuple) and len(dpi_info) == 2 and dpi_info[0] > 10 and dpi_info[1] > 10:
                        dpi_x, dpi_y = float(dpi_info[0]), float(dpi_info[1])
                    else:
                        dpi_x, dpi_y = 150.0, 150.0
                    pt_w = max(72.0, (w / dpi_x) * 72.0)
                    pt_h = max(72.0, (h / dpi_y) * 72.0)
                    page = doc.new_page(width=pt_w, height=pt_h)
                    page.insert_image(fitz.Rect(0, 0, pt_w, pt_h), filename=path)
                    doc.save(out_pdf, deflate=False)
                    return out_pdf

            frames = ImageSequence.Iterator(img) if is_multi else [ImageOps.exif_transpose(img)]
            use_jpeg_enc = (not is_multi) and ext in (".jpg", ".jpeg", ".webp")
            for frame in frames:
                rgb = frame.convert("RGB")
                w, h = rgb.size
                dpi_info = frame.info.get("dpi")
                if isinstance(dpi_info, tuple) and len(dpi_info) == 2 and dpi_info[0] > 10 and dpi_info[1] > 10:
                    dpi_x, dpi_y = float(dpi_info[0]), float(dpi_info[1])
                else:
                    dpi_x, dpi_y = 150.0, 150.0
                pt_w = max(72.0, (w / dpi_x) * 72.0)
                pt_h = max(72.0, (h / dpi_y) * 72.0)
                buf = io.BytesIO()
                if use_jpeg_enc:
                    rgb.save(buf, format="JPEG", quality=94)
                else:
                    rgb.save(buf, format="PNG", compress_level=1)
                page = doc.new_page(width=pt_w, height=pt_h)
                page.insert_image(fitz.Rect(0, 0, pt_w, pt_h), stream=buf.getvalue())
        if doc.page_count == 0:
            raise ConversionError("Image contains no readable frames")
        doc.save(out_pdf, deflate=False)
        return out_pdf
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Failed to read image: {exc}") from exc
    finally:
        doc.close()


class _WarmWordWorker:
    """Dedicated single-threaded STA COM worker that keeps one hidden Word.Application warm.

    Features:
    - Priority queue so interactive Preview/Print ALWAYS jumps ahead of background pre-conversions
    - Fast single-page export (wdExportFromTo) for instant preview of huge multi-page Word docs
    - Atomic temp-file write + os.replace so concurrent readers never hit locked/partial PDFs
    - Disables spellcheck/grammar/macro security scans on hidden instance for 2x faster open/export
    - Auto-quits after 10 minutes idle or cleanly on app exit so WINWORD.EXE never lingers
    """

    def __init__(self) -> None:
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop = False
        atexit.register(self.shutdown)

    def _next_seq(self) -> int:
        with self._seq_lock:
            self._seq += 1
            return self._seq

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._stop = False
                self._thread = threading.Thread(target=self._loop, name="WarmWordCOM", daemon=True)
                self._thread.start()

    def warm_up(self) -> None:
        """Start hidden Word.Application asynchronously before the user clicks Preview/Print."""
        self._ensure_started()
        self._q.put((5, self._next_seq(), "warmup", None))

    def convert(
        self,
        src_path: str,
        out_pdf: str,
        timeout: float = 60.0,
        priority: int = 2,
        page_from: int | None = None,
        page_to: int | None = None,
        fast_preview: bool = False,
        password: str = "",
    ) -> bool:
        self._ensure_started()
        done = threading.Event()
        box: dict[str, Any] = {"ok": False}
        payload = (
            os.path.abspath(src_path),
            os.path.abspath(out_pdf),
            page_from,
            page_to,
            fast_preview,
            str(password or ""),
            done,
            box,
        )
        self._q.put((priority, self._next_seq(), "convert", payload))
        done.wait(timeout=timeout)
        return bool(box["ok"])

    def shutdown(self) -> None:
        self._stop = True
        try:
            self._q.put((-10, self._next_seq(), "quit", None))
        except Exception:
            pass

    def _loop(self) -> None:
        try:
            import pythoncom
            import win32com.client
        except Exception:
            return

        pythoncom.CoInitialize()
        word_app = None

        def _ensure_word():
            nonlocal word_app
            if word_app is not None:
                try:
                    _ = word_app.Version
                    return word_app
                except Exception:
                    word_app = None
            word_app = win32com.client.DispatchEx("Word.Application")
            word_app.Visible = False
            word_app.DisplayAlerts = 0
            try:
                word_app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
            except Exception:
                pass
            try:
                word_app.ScreenUpdating = False
                word_app.Options.UpdateLinksAtOpen = False
                word_app.Options.CheckSpellingAsYouType = False
                word_app.Options.CheckGrammarAsYouType = False
                word_app.Options.BackgroundSave = False
                word_app.Options.SaveNormalPrompt = False
            except Exception:
                pass
            return word_app

        def _quit_word():
            nonlocal word_app
            if word_app is not None:
                try:
                    word_app.Quit(SaveChanges=0)
                except Exception:
                    pass
                word_app = None

        try:
            while not self._stop:
                try:
                    _prio, _seq, cmd, payload = self._q.get(timeout=600.0)
                except queue.Empty:
                    _quit_word()
                    continue

                if cmd == "quit":
                    break
                if cmd == "warmup":
                    try:
                        _ensure_word()
                    except Exception:
                        pass
                    continue
                if cmd == "convert":
                    src, dst, page_from, page_to, fast_preview, password, done, box = payload
                    doc = None
                    stage_dir = tempfile.mkdtemp(prefix="bp_w_")
                    tmp_dst = os.path.join(stage_dir, f"out_{_seq}.pdf")
                    try:
                        staged_src = _stage_office_input(src, stage_dir, str(_seq))
                        app = _ensure_word()
                        open_kwargs: dict[str, Any] = {
                            "ConfirmConversions": False,
                            "ReadOnly": True,
                            "AddToRecentFiles": False,
                            "PasswordDocument": password,
                            "WritePasswordDocument": "",
                            "Visible": False,
                            "OpenAndRepair": False,
                            "NoEncodingDialog": True,
                        }
                        try:
                            doc = app.Documents.Open(staged_src, **open_kwargs)
                        except Exception:
                            # Retry once with OpenAndRepair=True (rescues corrupt/third-party/mobile DOCX/DOC files)
                            try:
                                _ = app.Version
                            except Exception:
                                _quit_word()
                                app = _ensure_word()
                            open_kwargs["OpenAndRepair"] = True
                            doc = app.Documents.Open(staged_src, **open_kwargs)

                        export_kwargs: dict[str, Any] = {
                            "OpenAfterExport": False,
                            "OptimizeFor": 1 if fast_preview else 0,
                            "Item": 0,
                            "IncludeDocProps": False,
                            "KeepIRM": False,
                            "CreateBookmarks": 0,
                            "DocStructureTags": False,
                            "BitmapMissingFonts": False,
                        }
                        if page_from is not None and page_to is not None:
                            export_kwargs["Range"] = 3  # wdExportFromTo
                            export_kwargs["From"] = max(1, int(page_from))
                            export_kwargs["To"] = max(int(page_from), int(page_to))
                        else:
                            export_kwargs["Range"] = 0  # wdExportAllDocument

                        doc.ExportAsFixedFormat(tmp_dst, 17, **export_kwargs)
                        if _pdf_page_count(tmp_dst) > 0:
                            os.makedirs(os.path.dirname(dst), exist_ok=True)
                            shutil.copyfile(tmp_dst, win_long_path(dst))
                            box["ok"] = True
                        else:
                            box["ok"] = False
                    except Exception:
                        # If single-page range failed (e.g. page out of range), don't kill Word unless COM died
                        try:
                            if word_app is not None:
                                _ = word_app.Version
                        except Exception:
                            _quit_word()
                        box["ok"] = False
                    finally:
                        if doc is not None:
                            try:
                                doc.Close(SaveChanges=0)
                            except Exception:
                                pass
                        shutil.rmtree(stage_dir, ignore_errors=True)
                        done.set()
        finally:
            _quit_word()
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


class _WarmPowerPointWorker:
    """Dedicated single-threaded STA COM worker for PowerPoint.

    PowerPoint is a single-instance COM server: serializing all conversions on one worker thread prevents
    concurrent Preview/Print calls from killing POWERPNT.EXE underneath each other, fixes the 0-arg Close()
    bug, strips Protected View/long paths via staging, and recovers all-hidden slide decks automatically.
    """

    def __init__(self) -> None:
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._stop = False
        atexit.register(self.shutdown)

    def _next_seq(self) -> int:
        with self._seq_lock:
            self._seq += 1
            return self._seq

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._stop = False
                self._thread = threading.Thread(target=self._loop, name="WarmPowerPointCOM", daemon=True)
                self._thread.start()

    def warm_up(self) -> None:
        self._ensure_started()
        self._q.put((6, self._next_seq(), "warmup", None))

    def convert(self, src_path: str, out_pdf: str, timeout: float = 75.0, priority: int = 2) -> bool:
        self._ensure_started()
        done = threading.Event()
        box: dict[str, Any] = {"ok": False}
        self._q.put((priority, self._next_seq(), "convert", (os.path.abspath(src_path), os.path.abspath(out_pdf), done, box)))
        done.wait(timeout=timeout)
        return bool(box["ok"])

    def shutdown(self) -> None:
        self._stop = True
        try:
            self._q.put((-10, self._next_seq(), "quit", None))
        except Exception:
            pass

    def _loop(self) -> None:
        try:
            import pythoncom
            import win32com.client
        except Exception:
            return

        pythoncom.CoInitialize()
        ppt_app = None
        had_existing_user_docs = False

        def _ensure_ppt():
            nonlocal ppt_app, had_existing_user_docs
            if ppt_app is not None:
                try:
                    _ = ppt_app.Version
                    return ppt_app
                except Exception:
                    ppt_app = None
            ppt_app = win32com.client.DispatchEx("PowerPoint.Application")
            try:
                had_existing_user_docs = int(ppt_app.Presentations.Count) > 0
            except Exception:
                had_existing_user_docs = False
            try:
                ppt_app.DisplayAlerts = 1  # ppAlertsNone
            except Exception:
                pass
            try:
                ppt_app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
            except Exception:
                pass
            return ppt_app

        def _quit_ppt():
            nonlocal ppt_app, had_existing_user_docs
            if ppt_app is not None:
                try:
                    if not had_existing_user_docs and int(ppt_app.Presentations.Count) == 0:
                        ppt_app.Quit()
                except Exception:
                    pass
                ppt_app = None
                had_existing_user_docs = False

        try:
            while not self._stop:
                try:
                    _prio, _seq, cmd, payload = self._q.get(timeout=300.0)
                except queue.Empty:
                    _quit_ppt()
                    continue

                if cmd == "quit":
                    break
                if cmd == "warmup":
                    try:
                        _ensure_ppt()
                    except Exception:
                        pass
                    continue
                if cmd == "convert":
                    src, dst, done, box = payload
                    pres = None
                    stage_dir = tempfile.mkdtemp(prefix="bp_p_")
                    tmp_dst = os.path.join(stage_dir, f"out_{_seq}.pdf")
                    try:
                        staged_src = _stage_office_input(src, stage_dir, str(_seq))
                        app = _ensure_ppt()
                        try:
                            pres = app.Presentations.Open(staged_src, ReadOnly=True, Untitled=False, WithWindow=False)
                        except Exception:
                            try:
                                _ = app.Version
                            except Exception:
                                _quit_ppt()
                                app = _ensure_ppt()
                            try:
                                pv = app.ProtectedViewWindows.Open(staged_src)
                                pres = pv.Edit()
                            except Exception:
                                pres = app.Presentations.Open(staged_src, ReadOnly=True, Untitled=False, WithWindow=True)

                        saved_ok = False
                        try:
                            pres.SaveAs(tmp_dst, 32)  # ppSaveAsPDF
                            saved_ok = _pdf_page_count(tmp_dst) > 0
                        except Exception:
                            saved_ok = False

                        # If SaveAs failed or produced 0 pages (e.g. ALL slides marked hidden), unhide in staged copy & retry
                        if not saved_ok:
                            try:
                                if int(pres.Slides.Count) > 0:
                                    for sl_com in pres.Slides:
                                        try:
                                            sl_com.SlideShowTransition.Hidden = 0
                                        except Exception:
                                            pass
                                    if os.path.isfile(tmp_dst):
                                        os.remove(tmp_dst)
                                    pres.SaveAs(tmp_dst, 32)
                                    saved_ok = _pdf_page_count(tmp_dst) > 0
                            except Exception:
                                saved_ok = False

                        if saved_ok:
                            os.makedirs(os.path.dirname(dst), exist_ok=True)
                            shutil.copyfile(tmp_dst, win_long_path(dst))
                            box["ok"] = True
                        else:
                            box["ok"] = False
                    except Exception:
                        try:
                            if ppt_app is not None:
                                _ = ppt_app.Version
                        except Exception:
                            _quit_ppt()
                        box["ok"] = False
                    finally:
                        if pres is not None:
                            try:
                                pres.Close()
                            except Exception:
                                pass
                        shutil.rmtree(stage_dir, ignore_errors=True)
                        done.set()
        finally:
            _quit_ppt()
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


_WARM_WORD = _WarmWordWorker()
_WARM_PPT = _WarmPowerPointWorker()


def prewarm_word_engine() -> None:
    """Kick off background warm-up of hidden Word COM worker."""
    _WARM_WORD.warm_up()


def prewarm_powerpoint_engine() -> None:
    """Kick off background warm-up of hidden PowerPoint COM worker."""
    _WARM_PPT.warm_up()


def shutdown_converters() -> None:
    """Cleanly close background Word & PowerPoint COM instances when BatchPrint exits."""
    _WARM_WORD.shutdown()
    _WARM_PPT.shutdown()


def convert_word_page_fast(
    path: str, out_pdf: str, page_num_1based: int = 1, priority: int = 0, password: str = ""
) -> bool:
    """Export ONLY a single Word page to PDF at highest priority for instant preview of large docs."""
    return _WARM_WORD.convert(
        path,
        out_pdf,
        timeout=30.0,
        priority=priority,
        page_from=page_num_1based,
        page_to=page_num_1based,
        fast_preview=True,
        password=password,
    )


def _convert_office_com(
    path: str,
    out_pdf: str,
    group: str,
    skip_hidden_sheets: bool = True,
    priority: int = 2,
    password: str = "",
) -> bool:
    """Convert Word/Excel/PowerPoint via local Microsoft Office COM if available."""
    if group == "word":
        return _WARM_WORD.convert(path, out_pdf, priority=priority, password=password)
    if group == "powerpoint":
        return _WARM_PPT.convert(path, out_pdf, priority=priority)

    try:
        import pythoncom
        import win32com.client
    except Exception:
        return False

    pythoncom.CoInitialize()
    app = None
    doc = None
    stage_dir = tempfile.mkdtemp(prefix="bp_x_")
    try:
        staged_in = _stage_office_input(path, stage_dir, "xl")
        tmp_out = os.path.join(stage_dir, "out.pdf")

        if group == "excel":
            app = win32com.client.DispatchEx("Excel.Application")
            app.Visible = False
            app.DisplayAlerts = False
            try:
                app.AutomationSecurity = 3
            except Exception:
                pass
            doc = app.Workbooks.Open(staged_in, ReadOnly=True, UpdateLinks=0, Password=password or "")
            if skip_hidden_sheets:
                visible_names = [ws.Name for ws in doc.Worksheets if ws.Visible == -1]
                if not visible_names:
                    return False
                doc.Worksheets(visible_names).Select()
                app.ActiveSheet.ExportAsFixedFormat(0, tmp_out)
            else:
                doc.ExportAsFixedFormat(0, tmp_out)
            if _pdf_page_count(tmp_out) > 0:
                os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
                shutil.copyfile(tmp_out, win_long_path(os.path.abspath(out_pdf)))
                return True
            return False
    except Exception:
        return False
    finally:
        try:
            if doc is not None:
                doc.Close(False)
        except Exception:
            pass
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        shutil.rmtree(stage_dir, ignore_errors=True)
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    return False


def _convert_libreoffice(path: str, out_pdf: str, temp_dir: str) -> bool:
    soffice = shutil.which("soffice") or (
        r"C:\Program Files\LibreOffice\program\soffice.exe"
        if os.path.isfile(r"C:\Program Files\LibreOffice\program\soffice.exe")
        else None
    )
    if not soffice:
        return False
    try:
        subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", temp_dir, os.path.abspath(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        stem = os.path.splitext(os.path.basename(path))[0]
        generated = os.path.join(temp_dir, stem + ".pdf")
        if os.path.isfile(generated):
            shutil.move(generated, out_pdf)
            return True
    except Exception:
        pass
    return False


def _convert_docx_builtin(path: str, out_pdf: str, temp_dir: str) -> str:
    """Built-in Office-free DOCX reader -> clean HTML -> PDF."""
    import docx

    document = docx.Document(path)
    parts: list[str] = []
    for p in document.paragraphs:
        txt = html_lib.escape(p.text)
        if not txt.strip():
            parts.append("<p>&nbsp;</p>")
            continue
        style_name = (p.style.name or "").lower() if p.style else ""
        if "heading 1" in style_name:
            parts.append(f"<h1>{txt}</h1>")
        elif "heading 2" in style_name:
            parts.append(f"<h2>{txt}</h2>")
        elif "heading 3" in style_name:
            parts.append(f"<h3>{txt}</h3>")
        else:
            parts.append(f"<p>{txt}</p>")

    for table in document.tables:
        rows_html = []
        for r_idx, row in enumerate(table.rows):
            tag = "th" if r_idx == 0 else "td"
            cells = "".join(f"<{tag}>{html_lib.escape(c.text.strip())}</{tag}>" for c in row.cells)
            rows_html.append(f"<tr>{cells}</tr>")
        parts.append("<table>" + "".join(rows_html) + "</table>")

    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 16mm; }}
body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 11pt; line-height: 1.5; color: #111; }}
h1 {{ font-size: 18pt; margin: 12pt 0 6pt; }}
h2 {{ font-size: 14pt; margin: 10pt 0 5pt; }}
h3 {{ font-size: 12pt; margin: 8pt 0 4pt; }}
p {{ margin: 0 0 6pt; }}
table {{ border-collapse: collapse; width: 100%; margin: 10pt 0; font-size: 9.5pt; }}
th, td {{ border: 1px solid #cbd5e1; padding: 5px 7px; text-align: start; }}
th {{ background: #f1f5f9; font-weight: 600; }}
</style></head><body>{''.join(parts)}</body></html>"""
    return _render_html_to_pdf(html_doc, out_pdf, temp_dir)


def _format_excel_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, dt.datetime):
        if val.hour == 0 and val.minute == 0 and val.second == 0:
            return val.strftime("%Y-%m-%d")
        return val.strftime("%Y-%m-%d %H:%M")
    if isinstance(val, dt.date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:,.2f}"
    return str(val)


def _convert_xlsx_builtin(path: str, out_pdf: str, temp_dir: str, skip_hidden_sheets: bool = True) -> str:
    """Built-in Office-free XLSX reader: skips hidden sheets, formats dates cleanly, repeats headers."""
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)
    sections: list[str] = []
    for ws in wb.worksheets:
        if skip_hidden_sheets and ws.sheet_state != "visible":
            continue
        rows = list(ws.iter_rows(values_only=True))
        # Trim completely empty trailing rows
        while rows and all(c is None or str(c).strip() == "" for c in rows[-1]):
            rows.pop()
        if not rows:
            continue
        max_col = max((i + 1 for r in rows for i, c in enumerate(r) if c is not None and str(c) != ""), default=1)
        head_cells = "".join(f"<th>{html_lib.escape(_format_excel_cell(c))}</th>" for c in rows[0][:max_col])
        body_rows = []
        for r in rows[1:]:
            tds = "".join(f"<td>{html_lib.escape(_format_excel_cell(c))}</td>" for c in r[:max_col])
            body_rows.append(f"<tr>{tds}</tr>")
        sections.append(
            f"<section class='sheet'><h2>{html_lib.escape(ws.title)}</h2>"
            f"<table><thead><tr>{head_cells}</tr></thead><tbody>{''.join(body_rows)}</tbody></table></section>"
        )
    wb.close()
    if not sections:
        raise ConversionError("Workbook has no visible non-empty sheets")

    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: A4 landscape; margin: 12mm; }}
body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 9pt; color: #111; }}
.sheet {{ page-break-after: always; }}
.sheet:last-child {{ page-break-after: auto; }}
h2 {{ font-size: 12pt; margin: 0 0 8pt; color: #0f4c81; }}
table {{ border-collapse: collapse; width: 100%; table-layout: auto; }}
thead {{ display: table-header-group; }}
tr {{ page-break-inside: avoid; }}
th, td {{ border: 1px solid #cbd5e1; padding: 4px 6px; text-align: start; word-break: break-word; }}
th {{ background: #e8f1fa; font-weight: 600; }}
tbody tr:nth-child(even) {{ background: #f8fafc; }}
</style></head><body>{''.join(sections)}</body></html>"""
    return _render_html_to_pdf(html_doc, out_pdf, temp_dir)


def _convert_csv_to_pdf(path: str, out_pdf: str, temp_dir: str) -> str:
    text = read_text_safely(path)
    ext = get_extension(path)
    delimiter = "\t" if ext == ".tsv" else ","
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        delimiter = dialect.delimiter
    except Exception:
        pass
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    if not rows:
        raise ConversionError("CSV file is empty")
    headers = rows[0]
    head_html = "".join(f"<th>{html_lib.escape(c)}</th>" for c in headers)
    body_html = []
    for row in rows[1:]:
        tds = "".join(f"<td>{html_lib.escape(c)}</td>" for c in row)
        body_html.append(f"<tr>{tds}</tr>")
    title = html_lib.escape(os.path.basename(path))
    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: A4 landscape; margin: 12mm; }}
body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 9pt; color: #111; }}
h3 {{ margin: 0 0 8pt; color: #1e3a5f; font-size: 11pt; }}
table {{ border-collapse: collapse; width: 100%; }}
thead {{ display: table-header-group; }}
tr {{ page-break-inside: avoid; }}
th, td {{ border: 1px solid #cbd5e1; padding: 4px 6px; text-align: start; }}
th {{ background: #eef4fb; font-weight: 600; }}
tbody tr:nth-child(even) {{ background: #f8fafc; }}
</style></head><body><h3>{title}</h3><table><thead><tr>{head_html}</tr></thead><tbody>{''.join(body_html)}</tbody></table></body></html>"""
    return _render_html_to_pdf(html_doc, out_pdf, temp_dir)


def _convert_plain_text_to_pdf(path: str, out_pdf: str, temp_dir: str) -> str:
    text = read_text_safely(path)
    title = html_lib.escape(os.path.basename(path))
    escaped = html_lib.escape(text)
    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 14mm; }}
body {{ font-family: 'Cascadia Mono', 'Consolas', 'Courier New', monospace; font-size: 9.5pt; line-height: 1.45; color: #111; }}
.hdr {{ font-family: 'Segoe UI', sans-serif; font-size: 10pt; font-weight: 600; color: #475569; border-bottom: 1px solid #cbd5e1; padding-bottom: 4pt; margin-bottom: 10pt; }}
pre {{ white-space: pre-wrap; word-wrap: break-word; margin: 0; font-family: inherit; }}
</style></head><body><div class="hdr">{title}</div><pre>{escaped}</pre></body></html>"""
    return _render_html_to_pdf(html_doc, out_pdf, temp_dir)


def _convert_web_to_pdf(path: str, out_pdf: str, temp_dir: str) -> str:
    ext = get_extension(path)
    if ext == ".svg":
        # PyMuPDF opens SVG natively and converts cleanly to vector PDF
        try:
            svg_doc = fitz.open(path)
            pdf_bytes = svg_doc.convert_to_pdf()
            svg_doc.close()
            with open(out_pdf, "wb") as fh:
                fh.write(pdf_bytes)
            return out_pdf
        except Exception:
            pass
    raw = read_text_safely(path)
    if ext in (".md", ".markdown"):
        body_html = md_lib.markdown(raw, extensions=["tables", "fenced_code", "nl2br"])
        html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 16mm; }}
body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 10.5pt; line-height: 1.55; color: #111; }}
h1, h2, h3 {{ color: #0f3d6e; }}
code, pre {{ font-family: Consolas, monospace; background: #f1f5f9; border-radius: 4px; }}
pre {{ padding: 8px 10px; white-space: pre-wrap; }}
table {{ border-collapse: collapse; width: 100%; margin: 10px 0; }}
th, td {{ border: 1px solid #cbd5e1; padding: 5px 8px; }}
th {{ background: #f1f5f9; }}
</style></head><body>{body_html}</body></html>"""
        return _render_html_to_pdf(html_doc, out_pdf, temp_dir)
    return _render_html_to_pdf(raw, out_pdf, temp_dir)


def _convert_email_to_pdf(
    path: str, out_pdf: str, temp_dir: str, extract_attachments: bool = True
) -> tuple[str, list[str]]:
    """Convert .eml or .msg to PDF without Outlook, returning (pdf_path, attachment_paths)."""
    ext = get_extension(path)
    attachments: list[str] = []
    att_dir = os.path.join(temp_dir, "email_attachments")

    sender = recipient = cc = date_str = subject = ""
    body_html = ""
    body_text = ""

    if ext == ".eml":
        with open(path, "rb") as fh:
            msg = email.message_from_binary_file(fh, policy=email_policy.default)
        sender = str(msg.get("From", ""))
        recipient = str(msg.get("To", ""))
        cc = str(msg.get("Cc", ""))
        date_str = str(msg.get("Date", ""))
        subject = str(msg.get("Subject", "(No Subject)"))
        if msg.is_multipart():
            for part in msg.walk():
                disp = str(part.get_content_disposition() or "")
                ctype = part.get_content_type()
                if disp == "attachment":
                    if extract_attachments:
                        fname = part.get_filename()
                        if fname and is_supported(fname):
                            os.makedirs(att_dir, exist_ok=True)
                            safe_name = os.path.basename(fname)
                            dest = os.path.join(att_dir, safe_name)
                            payload = part.get_payload(decode=True)
                            if payload:
                                with open(dest, "wb") as afh:
                                    afh.write(payload)
                                attachments.append(dest)
                elif ctype == "text/html" and not body_html:
                    try:
                        body_html = part.get_content()
                    except Exception:
                        pass
                elif ctype == "text/plain" and not body_text:
                    try:
                        body_text = part.get_content()
                    except Exception:
                        pass
        else:
            try:
                content = msg.get_content()
                if msg.get_content_type() == "text/html":
                    body_html = str(content)
                else:
                    body_text = str(content)
            except Exception:
                body_text = str(msg.get_payload())
    elif ext == ".msg":
        import extract_msg

        m = extract_msg.Message(path)
        try:
            sender = str(m.sender or "")
            recipient = str(m.to or "")
            cc = str(m.cc or "")
            date_str = str(m.date or "")
            subject = str(m.subject or "(No Subject)")
            if m.htmlBody:
                body_html = m.htmlBody.decode("utf-8", errors="replace") if isinstance(m.htmlBody, bytes) else str(m.htmlBody)
            else:
                body_text = str(m.body or "")
            if extract_attachments:
                for att in m.attachments:
                    fname = getattr(att, "longFilename", None) or getattr(att, "shortFilename", None)
                    data = getattr(att, "data", None)
                    if fname and isinstance(data, (bytes, bytearray)) and is_supported(fname):
                        os.makedirs(att_dir, exist_ok=True)
                        dest = os.path.join(att_dir, os.path.basename(fname))
                        with open(dest, "wb") as afh:
                            afh.write(data)
                        attachments.append(dest)
        finally:
            m.close()

    body_section = body_html if body_html else f"<pre style='white-space:pre-wrap;font-family:inherit;'>{html_lib.escape(body_text)}</pre>"
    att_names = ", ".join(os.path.basename(a) for a in attachments)
    header_rows = [
        ("Subject", subject),
        ("From", sender),
        ("To", recipient),
    ]
    if cc:
        header_rows.append(("Cc", cc))
    if date_str:
        header_rows.append(("Date", date_str))
    if att_names:
        header_rows.append(("Attachments", att_names))

    meta_html = "".join(
        f"<tr><td class='lbl'>{html_lib.escape(k)}:</td><td>{html_lib.escape(v)}</td></tr>"
        for k, v in header_rows
    )
    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 14mm; }}
body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 10pt; color: #111; line-height: 1.5; }}
.mail-header {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px 12px; margin-bottom: 14px; }}
.mail-header table {{ width: 100%; border-collapse: collapse; font-size: 9.5pt; }}
.mail-header td {{ padding: 2px 4px; vertical-align: top; }}
.mail-header td.lbl {{ width: 95px; font-weight: 600; color: #475569; }}
</style></head><body>
<div class="mail-header"><table>{meta_html}</table></div>
<div class="mail-body">{body_section}</div>
</body></html>"""
    return _render_html_to_pdf(html_doc, out_pdf, temp_dir), attachments


def _natural_sort_key(text: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(text or ""))]


def _decode_zip_filename(info: zipfile.ZipInfo) -> str:
    """Repair non-UTF8 ZIP filenames (e.g. Arabic CP1256 / UTF-8 without flag bit 11)."""
    name = info.filename
    if not (info.flag_bits & 0x800):
        try:
            raw = name.encode("cp437")
            for enc in ("utf-8", "cp1256"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
        except Exception:
            pass
    return name


def expand_zip_archive(zip_path: str, temp_dir: str, _depth: int = 0) -> list[str]:
    """Extract all supported images & printable files from a ZIP archive in natural order (NEVER returns the ZIP itself)."""
    extracted: list[str] = []
    extract_root = os.path.join(temp_dir, "zip_extract") if _depth == 0 else temp_dir
    os.makedirs(extract_root, exist_ok=True)
    used_names: set[str] = set()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = sorted(zf.infolist(), key=lambda m: _natural_sort_key(_decode_zip_filename(m)))
            for m in members:
                if m.is_dir():
                    continue
                decoded_name = _decode_zip_filename(m)
                norm = decoded_name.replace("\\", "/")
                if norm.startswith("__MACOSX/") or "/__MACOSX/" in norm:
                    continue
                base = os.path.basename(norm).strip()
                if not base or base.startswith("._") or base.lower() in ("thumbs.db", "desktop.ini", ".ds_store"):
                    continue
                # Sanitize Windows-illegal filename chars while keeping Arabic/Unicode intact
                safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")
                if not safe_base:
                    continue
                ext = get_extension(safe_base)
                if not is_supported(safe_base):
                    continue

                # Pick clean unique filename inside extract_root (preserve original filename!)
                stem, fext = os.path.splitext(safe_base)
                cand = safe_base
                n = 2
                while cand.lower() in used_names:
                    cand = f"{stem} ({n}){fext}"
                    n += 1
                used_names.add(cand.lower())
                dest = os.path.join(extract_root, cand)

                with zf.open(m, "r") as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)

                if ext == ".zip" and _depth < 2:
                    # Recursively unpack nested ZIPs into a subfolder and discard the nested ZIP itself
                    sub_dir = os.path.join(extract_root, f"{stem}_inner")
                    try:
                        nested = expand_zip_archive(dest, sub_dir, _depth=_depth + 1)
                        extracted.extend(nested)
                    except ConversionError:
                        pass
                    try:
                        os.remove(dest)
                    except OSError:
                        pass
                elif ext != ".zip":
                    extracted.append(dest)
    except zipfile.BadZipFile as exc:
        raise ConversionError("Corrupted ZIP archive") from exc
    if not extracted:
        raise ConversionError("ZIP archive contains no supported files")
    return extracted


def convert_to_pdf(
    path: str,
    temp_dir: str,
    password: str = "",
    skip_hidden_sheets: bool = True,
    print_email_attachments: bool = True,
    priority: int = 2,
) -> tuple[str, list[str]]:
    """Convert any supported document to a print-ready PDF.

    Returns (pdf_path, extra_child_files) where extra_child_files may contain
    extracted email attachments.
    """
    io_path = win_long_path(path)
    if not os.path.isfile(io_path):
        raise ConversionError("File not found")
    if os.path.getsize(io_path) == 0:
        raise ConversionError("File is empty (0 bytes)")

    os.makedirs(temp_dir, exist_ok=True)
    ext = get_extension(path)
    group = get_format_group(path)
    out_pdf = os.path.join(temp_dir, "converted.pdf")

    if group == "pdf":
        # Verify openable & unlocked
        doc = fitz.open(io_path)
        try:
            if doc.is_encrypted:
                ok = False
                if password:
                    ok = bool(doc.authenticate(password))
                if not ok:
                    ok = bool(doc.authenticate(""))
                if not ok:
                    raise ConversionError("PDF is password protected")
                doc.save(out_pdf)
                return out_pdf, []
            if doc.page_count == 0:
                raise ConversionError("PDF contains 0 pages")
            return io_path, []
        finally:
            doc.close()

    if group == "xps":
        doc = fitz.open(io_path)
        try:
            pdf_bytes = doc.convert_to_pdf()
            with open(out_pdf, "wb") as fh:
                fh.write(pdf_bytes)
            return out_pdf, []
        finally:
            doc.close()

    if group == "image":
        return _convert_image_to_pdf(io_path, out_pdf), []

    if group in ("word", "excel", "powerpoint"):
        if _convert_office_com(path, out_pdf, group, skip_hidden_sheets=skip_hidden_sheets, priority=priority, password=password):
            return out_pdf, []
        if _convert_libreoffice(path, out_pdf, temp_dir) and _pdf_page_count(out_pdf) > 0:
            return out_pdf, []
        if ext == ".docx":
            return _convert_docx_builtin(io_path, out_pdf, temp_dir), []
        if ext in (".xlsx", ".xlsm"):
            return _convert_xlsx_builtin(io_path, out_pdf, temp_dir, skip_hidden_sheets=skip_hidden_sheets), []
        raise ConversionError(f"Microsoft Office or LibreOffice is required to print {ext.upper()} files")

    if group == "text":
        if ext in (".csv", ".tsv"):
            return _convert_csv_to_pdf(path, out_pdf, temp_dir), []
        return _convert_plain_text_to_pdf(path, out_pdf, temp_dir), []

    if group == "web":
        return _convert_web_to_pdf(path, out_pdf, temp_dir), []

    if group == "email":
        return _convert_email_to_pdf(path, out_pdf, temp_dir, extract_attachments=print_email_attachments)

    if group == "cad":
        raise ConversionError(f"AutoCAD or Visio is required to print {ext.upper()} drawings")

    raise ConversionError(f"Unsupported file format: {ext or 'unknown'}")
