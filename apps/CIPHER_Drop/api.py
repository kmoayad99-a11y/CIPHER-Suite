"""Python <-> JavaScript Bridge API for CIPHER Drop floating shelf application."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable

import webview

from engine.hooks import copy_files_to_clipboard
from engine.media_tools import compress_to_zip
from engine.router import (
    IMAGE_FORMATS,
    _unique_out_path,
    convert_single_file,
    detect_format,
    get_available_targets,
    is_supported_file,
)


APP_DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "CIPHER_Drop")
SETTINGS_FILE = os.path.join(APP_DATA_DIR, "settings.json")

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "dark",
    "shake_enabled": True,
    "drag_modifier": "any",  # "any" (Alt/Shift/Ctrl) | "alt" | "shift" | "ctrl" | "off"
    "on_top": True,
    "start_with_windows": True,
}


def set_windows_autostart(enabled: bool) -> None:
    """Register or remove CIPHER Drop from Windows HKCU Run (starts silently in System Tray with --minimized)."""
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        app_name = "CIPHER_Drop"
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE)
        try:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{os.path.abspath(sys.executable)}" --minimized'
                else:
                    script = os.path.abspath(os.path.join(os.path.dirname(__file__), "app.py"))
                    cmd = f'"{sys.executable}" "{script}" --minimized'
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, app_name)
                except FileNotFoundError:
                    pass
        finally:
            winreg.CloseKey(key)
    except Exception:
        pass

def _discover_sibling_apps() -> dict[str, list[str]]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    base_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    parent_dir = os.path.dirname(base_dir)
    grandparent_dir = os.path.dirname(parent_dir)

    print_cands = [
        os.path.join(local_app, "CIPHER", "CIPHER_Print", "runtime", "pythonw.exe"),
        os.path.join(parent_dir, "BatchPrint", "dist", "CIPHER_Print.exe"),
        os.path.join(grandparent_dir, "BatchPrint", "dist", "CIPHER_Print.exe"),
    ]
    pdf_cands = [
        os.path.join(local_app, "CIPHER", "CIPHER_PDF_Studio", "runtime", "pythonw.exe"),
        os.path.join(parent_dir, "PrintShop_PDF_Studio", "dist", "CIPHER PDF Studio.exe"),
        os.path.join(grandparent_dir, "PrintShop_PDF_Studio", "dist", "CIPHER PDF Studio.exe"),
    ]
    return {"cipher_print": print_cands, "cipher_pdf": pdf_cands}


def _find_sibling_launch_cmd(app_key: str) -> list[str] | None:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if app_key == "cipher_print":
        pyw = os.path.join(local_app, "CIPHER", "CIPHER_Print", "runtime", "pythonw.exe")
        app_py = os.path.join(local_app, "CIPHER", "CIPHER_Print", "app", "app.py")
        if os.path.isfile(pyw) and os.path.isfile(app_py):
            return [pyw, app_py]
    elif app_key == "cipher_pdf":
        pyw = os.path.join(local_app, "CIPHER", "CIPHER_PDF_Studio", "runtime", "pythonw.exe")
        app_py = os.path.join(local_app, "CIPHER", "CIPHER_PDF_Studio", "app", "app.py")
        if os.path.isfile(pyw) and os.path.isfile(app_py):
            return [pyw, app_py]
    for p in _discover_sibling_apps().get(app_key, []):
        if p.lower().endswith(".exe") and os.path.isfile(p):
            return [p]
    return None


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


def _summarize_conversion(res: dict[str, Any], target_id: str) -> str:
    """Build a crisp Arabic human-readable summary of what was preserved (editable shapes, text, pages, size)."""
    parts: list[str] = []
    out_paths = res.get("output_paths") or []
    if len(out_paths) > 1:
        parts.append(f"{len(out_paths)} ملفات")
    if res.get("slides"):
        parts.append(f"{res['slides']} شريحة")
    n_shapes = res.get("editable_shapes") or res.get("vector_shapes")
    if n_shapes:
        parts.append(f"{n_shapes} شكل فيكتور")
    n_texts = res.get("editable_texts") or res.get("text_boxes")
    if n_texts:
        parts.append(f"{n_texts} نص قابل للتعديل")
    if res.get("images"):
        parts.append(f"{res['images']} صورة مستقلة")
    if res.get("pages") and not res.get("slides"):
        parts.append(f"{res['pages']} صفحة")
    if res.get("tables"):
        parts.append(f"{res['tables']} جدول")
    if res.get("sheets"):
        parts.append(f"{res['sheets']} ورقة عمل")
    if res.get("count"):
        parts.append(f"{res['count']} ملف مضغوط")
    if res.get("orig_bytes") and res.get("new_bytes"):
        orig = max(1, int(res["orig_bytes"]))
        new = int(res["new_bytes"])
        pct = max(0, round((1.0 - new / orig) * 100))
        parts.append(f"توفير {pct}% ({_format_bytes(new)})")
    eng = res.get("engine") or res.get("mode") or ""
    if eng in (
        "word_native_reflow",
        "native_editable_docx",
        "image_layered_editable_docx",
        "image_reflow_editable_docx",
        "design_faithful_arabic_docx",
        "design_faithful_docx",
    ):
        parts.append("Word قابل للتعديل 100%")
    elif eng in ("pdf2docx", "pdf2docx_editable"):
        parts.append("Word قابل للتعديل")
    elif eng == "image_editable_pptx":
        parts.append("PowerPoint فيكتور ونصوص قابلة للتعديل")
    elif eng in ("vtracer_spline_svg", "vector_svg"):
        parts.append("فيكتور مفتوح المصدر (مسارات بيزير)")
    elif eng in (
        "illustrator_native_jsx_editable",
        "illustrator_native_svg_ai",
        "illustrator_native_open_ai",
        "clean_vector_svg_ai",
        "clean_vector_pdf_ai",
        "clean_unclipped_vector_ai",
        "illustrator_com_native",
        "illustrator_com",
        "pdf_compatible_ai",
    ):
        parts.append("ملف AI مفتوح المصدر وقابل للتعديل")
    elif eng == "legacy_office_upgrade":
        parts.append("ترقية Office بدون فقدان تنسيق")
    elif eng in ("isnet-general-use", "isnet-general-use-ext"):
        parts.append("خلفية شفافة AI")
    if not parts:
        out_p = res.get("output_path", "")
        if out_p and os.path.isfile(out_p):
            parts.append(_format_bytes(os.path.getsize(out_p)))
    return " • ".join(parts)


class CipherDropAPI:
    def __init__(
        self,
        on_hide_to_tray: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        on_shake_toggle: Callable[[bool], None] | None = None,
        on_modifier_change: Callable[[str], None] | None = None,
        on_top_toggle: Callable[[bool], None] | None = None,
        on_start_drag: Callable[[], None] | None = None,
        on_activate: Callable[[], None] | None = None,
    ) -> None:
        self._window: webview.Window | None = None
        self._lock = threading.RLock()
        self._settings = self._load_settings()
        self._items: list[dict[str, Any]] = []
        self._results: list[dict[str, Any]] = []
        self._busy = False
        self._on_hide_to_tray = on_hide_to_tray
        self._on_quit = on_quit
        self._on_shake_toggle = on_shake_toggle
        self._on_modifier_change = on_modifier_change
        self._on_top_toggle = on_top_toggle
        self._on_start_drag = on_start_drag
        self._on_activate = on_activate

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def _load_settings(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_SETTINGS)
        try:
            if os.path.isfile(SETTINGS_FILE):
                with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                if isinstance(saved, dict):
                    cfg.update(saved)
        except Exception:
            pass
        return cfg

    def _save_settings(self) -> None:
        try:
            os.makedirs(APP_DATA_DIR, exist_ok=True)
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(self._settings, fh, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def _emit_js(self, fn_name: str, payload: Any) -> None:
        if not self._window:
            return
        try:
            js_data = json.dumps(payload, ensure_ascii=False)
            self._window.evaluate_js(f"window.{fn_name} && window.{fn_name}({js_data});")
        except Exception:
            pass

    def _build_state_locked(self) -> dict[str, Any]:
        paths = [it["path"] for it in self._items if os.path.isfile(it["path"])]
        avail = get_available_targets(paths)
        return {
            "settings": dict(self._settings),
            "items": list(self._items),
            "results": list(self._results),
            "busy": self._busy,
            "targets": avail["targets"],
            "quick_actions": avail["quick_actions"],
            "source_formats": avail["source_formats"],
            "hidden_format": avail.get("hidden_format"),
            "sibling_apps": {
                "cipher_print": _find_sibling_launch_cmd("cipher_print") is not None,
                "cipher_pdf": _find_sibling_launch_cmd("cipher_pdf") is not None,
            },
        }

    # ── State & Settings ──────────────────────────────────────────────────────

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._build_state_locked()

    def get_font_stats(self) -> dict[str, Any]:
        from engine.font_registry import get_font_library_stats

        return get_font_library_stats()

    def refresh_fonts(self) -> dict[str, Any]:
        from engine.font_registry import ensure_bundled_fonts_installed, get_font_library_stats, invalidate_font_cache

        ensure_bundled_fonts_installed()
        invalidate_font_cache()
        return get_font_library_stats()

    def set_theme(self, theme: str) -> dict[str, Any]:
        with self._lock:
            self._settings["theme"] = "light" if theme == "light" else "dark"
            self._save_settings()
            return self._build_state_locked()

    def set_shake_enabled(self, enabled: bool) -> dict[str, Any]:
        val = bool(enabled)
        with self._lock:
            self._settings["shake_enabled"] = val
            self._save_settings()
        if self._on_shake_toggle:
            self._on_shake_toggle(val)
        with self._lock:
            return self._build_state_locked()

    def set_drag_modifier(self, modifier: str) -> dict[str, Any]:
        val = (modifier or "alt").lower()
        if val not in ("alt", "shift", "ctrl", "any", "off"):
            val = "alt"
        with self._lock:
            self._settings["drag_modifier"] = val
            self._save_settings()
        if self._on_modifier_change:
            self._on_modifier_change(val)
        with self._lock:
            return self._build_state_locked()

    def notify_drag_summoned(self) -> None:
        self._emit_js("onCipherDropSummoned", {"ts": time.time()})

    def set_on_top(self, enabled: bool) -> dict[str, Any]:
        val = bool(enabled)
        with self._lock:
            self._settings["on_top"] = val
            self._save_settings()
        if self._on_top_toggle:
            self._on_top_toggle(val)
        with self._lock:
            return self._build_state_locked()

    def set_autostart(self, enabled: bool) -> dict[str, Any]:
        val = bool(enabled)
        with self._lock:
            self._settings["start_with_windows"] = val
            self._save_settings()
        set_windows_autostart(val)
        with self._lock:
            return self._build_state_locked()

    def start_window_drag(self) -> None:
        """Native Win32 titlebar drag (ReleaseCapture + WM_NCLBUTTONDOWN HTCAPTION) — always works even after OLE drops!"""
        if self._on_start_drag:
            self._on_start_drag()

    def hide_to_tray(self) -> None:
        if self._on_hide_to_tray:
            self._on_hide_to_tray()
        elif self._window:
            self._window.hide()

    def quit_app(self) -> None:
        if self._on_quit:
            self._on_quit()
        elif self._window:
            self._window.destroy()

    # ── Drag & Drop / File Ingestion ──────────────────────────────────────────

    def consume_dropped_files(self) -> dict[str, Any]:
        """Zero-lag WebView2 CoreWebView2File path consumer."""
        from webview.dom import _dnd_state

        paths: list[str] = []
        for _ in range(60):
            raw = _dnd_state.get("paths")
            if raw:
                paths = [p[1] if isinstance(p, (list, tuple)) and len(p) > 1 else str(p) for p in raw]
                _dnd_state["paths"] = []
                break
            time.sleep(0.005)
        if not paths:
            return self.get_state()
        state = self.add_paths(paths)
        if self._on_activate:
            try:
                self._on_activate()
            except Exception:
                pass
        return state

    def pick_files(self) -> dict[str, Any]:
        if not self._window:
            return self.get_state()
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=os.path.expanduser("~"),
            allow_multiple=True,
            file_types=(
                "All Supported Files (*.ai;*.eps;*.svg;*.pdf;*.pptx;*.ppt;*.docx;*.doc;*.rtf;*.xlsx;*.xlsm;*.xls;*.csv;*.tsv;*.txt;*.md;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff;*.ico)",
                "Illustrator & Vector (*.ai;*.eps;*.svg;*.pdf)",
                "Microsoft Office (*.pptx;*.ppt;*.docx;*.doc;*.rtf;*.xlsx;*.xlsm;*.xls;*.csv;*.tsv;*.txt;*.md)",
                "Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff;*.ico)",
                "All Files (*.*)",
            ),
        )
        if not result:
            return self.get_state()
        return self.add_paths(list(result))

    def add_paths(self, paths: list[str], replace_shelf: bool = False) -> dict[str, Any]:
        collected: list[str] = []
        ignored_count = 0
        for p in paths or []:
            if not p:
                continue
            ap = os.path.abspath(p)
            if os.path.isfile(ap):
                if is_supported_file(ap):
                    collected.append(ap)
                else:
                    ignored_count += 1
            elif os.path.isdir(ap):
                for entry in sorted(os.listdir(ap), key=str.lower):
                    fp = os.path.join(ap, entry)
                    if os.path.isfile(fp):
                        if is_supported_file(fp):
                            collected.append(fp)
                        else:
                            ignored_count += 1

        if not collected and not replace_shelf:
            st = self.get_state()
            st["ignored_count"] = ignored_count
            return st

        with self._lock:
            if replace_shelf:
                self._items.clear()
            existing = {it["path"].lower() for it in self._items}
            for fp in collected:
                if fp.lower() in existing:
                    continue
                existing.add(fp.lower())
                try:
                    sz = os.path.getsize(fp)
                except OSError:
                    sz = 0
                fmt = detect_format(fp)
                self._items.append(
                    {
                        "id": uuid.uuid4().hex[:10],
                        "path": fp,
                        "name": os.path.basename(fp),
                        "folder": os.path.dirname(fp),
                        "ext": os.path.splitext(fp)[1].lower(),
                        "format": fmt,
                        "format_tag": fmt.upper(),
                        "size_bytes": sz,
                        "size_str": _format_bytes(sz),
                    }
                )
            state = self._build_state_locked()
            state["ignored_count"] = ignored_count
        self._emit_js("onCipherDropState", state)
        return state

    def remove_item(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            self._items = [it for it in self._items if it["id"] != item_id]
            return self._build_state_locked()

    def clear_shelf(self) -> dict[str, Any]:
        with self._lock:
            self._items.clear()
            return self._build_state_locked()

    def clear_results(self) -> dict[str, Any]:
        with self._lock:
            self._results.clear()
            return self._build_state_locked()

    def load_result_to_shelf(self, path: str) -> dict[str, Any]:
        """Put a converted result right back on the active shelf for chaining conversions!"""
        if not path or not os.path.isfile(path):
            return self.get_state()
        return self.add_paths([path], replace_shelf=True)

    # ── 100% Editable Conversions ─────────────────────────────────────────────

    def convert_items(self, target_id: str) -> dict[str, Any]:
        """Start converting all active shelf items to target_id on a background worker thread."""
        with self._lock:
            if self._busy:
                return {"ok": False, "error": "جاري تنفيذ تحويل حالياً..."}
            if not self._items:
                return {"ok": False, "error": "الرفّ فارغ — اسحب ملفاً أولاً"}
            work_items = list(self._items)
            self._busy = True
            state = self._build_state_locked()

        self._emit_js("onCipherDropState", state)
        t = threading.Thread(
            target=self._run_conversion_worker,
            args=(work_items, target_id),
            daemon=True,
            name="CipherDropWorker",
        )
        t.start()
        return {"ok": True}

    def _run_conversion_worker(self, work_items: list[dict[str, Any]], target_id: str) -> None:
        new_results: list[dict[str, Any]] = []
        converted_ids: set[str] = set()
        errors: list[str] = []
        total = len(work_items)
        tgt = (target_id or "").lower().lstrip(".")

        try:
            # Special multi-file ZIP: bundle ALL shelf items into ONE clean ZIP archive!
            if tgt == "zip" and total > 1:
                self._emit_js(
                    "onCipherDropProgress",
                    {"current": 1, "total": 1, "label": f"جاري ضغط {total} ملفات في أرشيف ZIP..."},
                )
                first_path = work_items[0]["path"]
                folder = os.path.dirname(os.path.abspath(first_path))
                out_zip = _unique_out_path(os.path.join(folder, "CIPHER_Archive.zip"), ".zip")
                t0 = time.perf_counter()
                res = compress_to_zip([it["path"] for it in work_items], out_zip)
                dt_s = round(time.perf_counter() - t0, 2)
                new_results.append(self._make_result_card(res, "zip", "أرشيف مضغوط", dt_s))
                converted_ids.update(it["id"] for it in work_items)
            else:
                # Filter mixed-batch items cleanly for format-specific quick actions & already-matching files
                filtered_items: list[dict[str, Any]] = []
                skipped_count = 0
                for it in work_items:
                    fmt = it.get("format") or detect_format(it["path"])
                    if tgt in ("remove_bg", "compress_img") and fmt not in IMAGE_FORMATS:
                        skipped_count += 1
                        continue
                    if tgt == "shrink_pdf" and fmt != "pdf":
                        skipped_count += 1
                        continue
                    if fmt == tgt and os.path.splitext(it["path"])[1].lower() in (f".{tgt}", ".jpeg" if tgt == "jpg" else f".{tgt}"):
                        skipped_count += 1
                        continue
                    filtered_items.append(it)

                eff_total = max(1, len(filtered_items))
                for idx, it in enumerate(filtered_items, start=1):
                    self._emit_js(
                        "onCipherDropProgress",
                        {
                            "current": idx,
                            "total": eff_total,
                            "label": f"تحويل ({idx}/{eff_total}): {it['name']} ⟶ {tgt.upper()}",
                        },
                    )
                    t0 = time.perf_counter()
                    try:
                        res = convert_single_file(it["path"], tgt)
                        if res.get("skipped"):
                            skipped_count += 1
                            continue
                        dt_s = round(time.perf_counter() - t0, 2)
                        new_results.append(self._make_result_card(res, tgt, it["name"], dt_s))
                        converted_ids.add(it["id"])
                    except Exception as exc:
                        errors.append(f"{it['name']}: {exc}")
                if not filtered_items and skipped_count > 0:
                    errors.append("كل الملفات الموجودة على الرفّ هي بالفعل بنفس الصيغة أو لا تنطبق عليها هذه العملية")
        except Exception as exc:
            errors.append(str(exc))
        finally:
            with self._lock:
                if converted_ids:
                    self._items = [it for it in self._items if it["id"] not in converted_ids]
                self._results = []
                self._busy = False
                state = self._build_state_locked()

            self._emit_js(
                "onCipherDropComplete",
                {
                    "state": state,
                    "created": new_results,
                    "errors": errors,
                },
            )

    def _make_result_card(self, res: dict[str, Any], target_id: str, src_name: str, elapsed_s: float) -> dict[str, Any]:
        out_p = os.path.abspath(res["output_path"])
        all_paths = [os.path.abspath(p) for p in (res.get("output_paths") or [out_p]) if p and os.path.exists(p)]
        if not all_paths:
            all_paths = [out_p]
        try:
            sz = sum(os.path.getsize(p) for p in all_paths if os.path.isfile(p))
        except OSError:
            sz = 0
        fmt = detect_format(out_p)
        return {
            "id": uuid.uuid4().hex[:10],
            "path": out_p,
            "output_paths": all_paths,
            "name": os.path.basename(out_p),
            "folder": os.path.dirname(out_p),
            "source_name": src_name,
            "target_id": target_id,
            "format": fmt,
            "format_tag": fmt.upper(),
            "size_bytes": sz,
            "size_str": _format_bytes(sz),
            "summary": _summarize_conversion(res, target_id),
            "elapsed_s": elapsed_s,
        }

    # ── Shelf Output Actions (Copy CF_HDROP, Open, Reveal, Send to CIPHER Apps) ─

    def copy_files(self, paths: list[str]) -> dict[str, Any]:
        try:
            ok = copy_files_to_clipboard(paths)
            return {"ok": ok, "count": len(paths) if ok else 0}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_file(self, path: str) -> dict[str, Any]:
        try:
            if path and os.path.exists(path):
                os.startfile(os.path.abspath(path))
                return {"ok": True}
            return {"ok": False, "error": "الملف غير موجود"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def reveal_file(self, path: str) -> dict[str, Any]:
        try:
            if path and os.path.exists(path):
                subprocess.Popen(["explorer", "/select,", os.path.abspath(path)])
                return {"ok": True}
            return {"ok": False, "error": "الملف غير موجود"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def send_to_app(self, app_key: str, paths: list[str] | None = None) -> dict[str, Any]:
        cmd = _find_sibling_launch_cmd(app_key)
        if not cmd:
            return {"ok": False, "error": "التطبيق غير مثبّت في المسار المتوقع"}
        target_paths = [p for p in (paths or []) if p and os.path.isfile(p)]
        if not target_paths:
            with self._lock:
                target_paths = [it["path"] for it in self._items if os.path.isfile(it["path"])]
        try:
            subprocess.Popen(cmd + target_paths)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
