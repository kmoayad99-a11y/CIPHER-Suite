"""Measurement units, sheet presets, custom preset persistence, and page-range parsers."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

PT_PER_IN = 72.0
PT_PER_CM = 72.0 / 2.54
PT_PER_MM = 72.0 / 25.4

BUILTIN_SHEET_PRESETS: List[Dict] = [
    {"id": "digital_sheet", "name": "شيت ديجيتال (33.00 × 48.70 سم)", "w_cm": 33.0, "h_cm": 48.7, "builtin": True},
    {"id": "sra3", "name": "SRA3 (32.00 × 45.00 سم)", "w_cm": 32.0, "h_cm": 45.0, "builtin": True},
    {"id": "a3", "name": "A3 (29.70 × 42.00 سم)", "w_cm": 29.7, "h_cm": 42.0, "builtin": True},
    {"id": "a4", "name": "A4 (21.00 × 29.70 سم)", "w_cm": 21.0, "h_cm": 29.7, "builtin": True},
    {"id": "a5", "name": "A5 (14.80 × 21.00 سم)", "w_cm": 14.8, "h_cm": 21.0, "builtin": True},
    {"id": "b4", "name": "B4 (25.00 × 35.30 سم)", "w_cm": 25.0, "h_cm": 35.3, "builtin": True},
    {"id": "letter", "name": "US Letter (21.59 × 27.94 سم)", "w_cm": 21.59, "h_cm": 27.94, "builtin": True},
]

_PRESET_LOCK = threading.Lock()
_DEFAULT_PRESET_FILE = os.path.join(
    os.path.expanduser("~"), ".printshop_pdf_studio", "sheets.json"
)


def cm_to_pt(val_cm: float) -> float:
    return float(val_cm) * PT_PER_CM


def mm_to_pt(val_mm: float) -> float:
    return float(val_mm) * PT_PER_MM


def pt_to_cm(val_pt: float) -> float:
    return float(val_pt) / PT_PER_CM


def pt_to_mm(val_pt: float) -> float:
    return float(val_pt) / PT_PER_MM


def to_pt(val: float, unit: str = "cm") -> float:
    u = (unit or "cm").strip().lower()
    if u == "pt":
        return float(val)
    if u == "mm":
        return mm_to_pt(val)
    if u in ("in", "inch"):
        return float(val) * PT_PER_IN
    return cm_to_pt(val)


def from_pt(val_pt: float, unit: str = "cm") -> float:
    u = (unit or "cm").strip().lower()
    if u == "pt":
        return float(val_pt)
    if u == "mm":
        return pt_to_mm(val_pt)
    if u in ("in", "inch"):
        return float(val_pt) / PT_PER_IN
    return pt_to_cm(val_pt)


def _preset_path(store_path: Optional[str] = None) -> str:
    return store_path or _DEFAULT_PRESET_FILE


def _read_custom_sheets(store_path: Optional[str] = None) -> List[Dict]:
    path = _preset_path(store_path)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id", "")).strip()
            name = str(item.get("name", "")).strip()
            try:
                w_cm = float(item.get("w_cm", 0))
                h_cm = float(item.get("h_cm", 0))
            except (TypeError, ValueError):
                continue
            if sid and name and w_cm > 0 and h_cm > 0:
                out.append({
                    "id": sid,
                    "name": name,
                    "w_cm": round(w_cm, 4),
                    "h_cm": round(h_cm, 4),
                    "builtin": False,
                })
        return out
    except Exception:
        return []


def _write_custom_sheets(items: List[Dict], store_path: Optional[str] = None) -> None:
    path = _preset_path(store_path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
            f.flush()
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def list_sheet_presets(store_path: Optional[str] = None) -> List[Dict]:
    with _PRESET_LOCK:
        customs = _read_custom_sheets(store_path)
    return [dict(x) for x in BUILTIN_SHEET_PRESETS] + customs


def save_custom_sheet(
    name: str, w_cm: float, h_cm: float, store_path: Optional[str] = None
) -> Dict:
    clean_name = str(name or "").strip()
    if not clean_name:
        clean_name = f"مقاس مخصص ({w_cm:.2f} × {h_cm:.2f} سم)"
    w_v = float(w_cm)
    h_v = float(h_cm)
    if w_v <= 0.1 or h_v <= 0.1:
        raise ValueError("أبعاد الشيت يجب أن تكون أكبر من 0.1 سم.")
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", clean_name).strip("_").lower()
    sid = f"custom_{slug or 'sheet'}_{int(time.time() * 1000) % 1000000}"
    entry = {
        "id": sid,
        "name": f"{clean_name} ({w_v:.2f} × {h_v:.2f} سم)" if "سم" not in clean_name else clean_name,
        "w_cm": round(w_v, 4),
        "h_cm": round(h_v, 4),
        "builtin": False,
    }
    with _PRESET_LOCK:
        customs = _read_custom_sheets(store_path)
        customs.append(entry)
        _write_custom_sheets(customs, store_path)
    return entry


def delete_custom_sheet(preset_id: str, store_path: Optional[str] = None) -> bool:
    pid = str(preset_id or "").strip()
    if not pid:
        return False
    with _PRESET_LOCK:
        customs = _read_custom_sheets(store_path)
        kept = [x for x in customs if x.get("id") != pid]
        if len(kept) == len(customs):
            return False
        _write_custom_sheets(kept, store_path)
        return True


_UI_PREFS_LOCK = threading.Lock()


def _ui_prefs_path(store_path: Optional[str] = None) -> str:
    if store_path:
        return store_path
    return os.path.join(os.path.expanduser("~"), ".printshop_pdf_studio", "ui_prefs.json")


def get_ui_prefs(store_path: Optional[str] = None) -> Dict:
    """Load persisted UI preferences (theme) from user profile so they survive refreshes, restarts & updates."""
    path = _ui_prefs_path(store_path)
    out = {"theme": "dark"}
    with _UI_PREFS_LOCK:
        if not os.path.isfile(path):
            return out
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                t = str(raw.get("theme") or "dark").strip().lower()
                if t in ("dark", "light"):
                    out["theme"] = t
        except Exception:
            pass
    return out


def save_ui_prefs(updates: Optional[Dict], store_path: Optional[str] = None) -> Dict:
    """Persist UI preferences atomically to %USERPROFILE%\\.printshop_pdf_studio\\ui_prefs.json."""
    path = _ui_prefs_path(store_path)
    upd = updates or {}
    with _UI_PREFS_LOCK:
        cur = {"theme": "dark"}
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and str(raw.get("theme") or "").lower() in ("dark", "light"):
                    cur["theme"] = str(raw["theme"]).lower()
            except Exception:
                pass
        if "theme" in upd:
            t = str(upd.get("theme") or "").strip().lower()
            if t in ("dark", "light"):
                cur["theme"] = t
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(cur, f, ensure_ascii=False, indent=2)
                f.flush()
            os.replace(tmp_path, path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise
        return dict(cur)


def resolve_single_page_expr(expr: str | int, total_pages: int) -> int:
    """Resolve 1-based page expression ('3', 'LAST', 'LAST-1', etc.) clamped to [0, total_pages]."""
    if total_pages <= 0:
        return 0
    if isinstance(expr, int):
        return max(1, min(total_pages, expr))
    s = str(expr or "").strip().upper()
    if not s or s == "LAST":
        return total_pages
    m = re.match(r"^LAST\s*-\s*(\d+)$", s)
    if m:
        offset = int(m.group(1))
        return max(0, total_pages - offset)
    m_plus = re.match(r"^LAST\s*\+\s*(\d+)$", s)
    if m_plus:
        return total_pages
    try:
        n = int(s)
        return max(1, min(total_pages, n))
    except ValueError:
        return 1


def parse_range_list(expr: str, total_pages: int) -> List[int]:
    """Parse expressions like '1-3, 5, LAST-1' into sorted unique 0-based page indices."""
    if total_pages <= 0:
        return []
    raw = str(expr or "").strip()
    if not raw:
        return list(range(total_pages))
    seen = set()
    ordered: List[int] = []
    tokens = [t.strip() for t in re.split(r"[,،;]+", raw) if t.strip()]
    for tok in tokens:
        if "-" in tok and not re.match(r"^LAST\s*-\s*\d+$", tok.strip().upper()):
            parts = tok.split("-", 1)
            a = resolve_single_page_expr(parts[0], total_pages)
            b = resolve_single_page_expr(parts[1], total_pages)
            if a <= 0:
                a = 1
            if b <= 0:
                b = 1
            lo, hi = (a, b) if a <= b else (b, a)
            for pno in range(lo, hi + 1):
                idx = pno - 1
                if 0 <= idx < total_pages and idx not in seen:
                    seen.add(idx)
                    ordered.append(idx)
        else:
            pno = resolve_single_page_expr(tok, total_pages)
            if pno > 0:
                idx = pno - 1
                if 0 <= idx < total_pages and idx not in seen:
                    seen.add(idx)
                    ordered.append(idx)
    return ordered


def resolve_page_indices(
    total_pages: int,
    scope: str = "all",
    current_page: int = 1,
    start_page: int = 1,
    end_page: Optional[int] = None,
    subset: str = "all",
    custom_expr: Optional[str] = None,
) -> List[int]:
    """Return 0-based page indices filtered by scope ('current'|'all'|'range'|'custom') & subset."""
    if total_pages <= 0:
        return []
    sc = (scope or "all").strip().lower()
    if sc == "current":
        cur = max(1, min(total_pages, int(current_page or 1)))
        base = [cur - 1]
    elif sc == "range":
        s = max(1, min(total_pages, resolve_single_page_expr(start_page or 1, total_pages)))
        e = max(1, min(total_pages, resolve_single_page_expr(end_page if end_page is not None else total_pages, total_pages)))
        lo, hi = (s, e) if s <= e else (e, s)
        base = list(range(lo - 1, hi))
    elif sc == "custom":
        base = parse_range_list(custom_expr or "", total_pages)
    else:
        base = list(range(total_pages))

    sub = (subset or "all").strip().lower()
    if sub == "odd":
        return [idx for idx in base if ((idx + 1) % 2 == 1)]
    if sub == "even":
        return [idx for idx in base if ((idx + 1) % 2 == 0)]
    return base


def get_sheet_dimensions_cm(
    preset_id: str, custom_w_cm: Optional[float] = None, custom_h_cm: Optional[float] = None,
    store_path: Optional[str] = None
) -> Tuple[float, float]:
    pid = str(preset_id or "").strip()
    if pid == "custom" and custom_w_cm and custom_h_cm:
        return float(custom_w_cm), float(custom_h_cm)
    for item in list_sheet_presets(store_path):
        if item["id"] == pid:
            return float(item["w_cm"]), float(item["h_cm"])
    if custom_w_cm and custom_h_cm:
        return float(custom_w_cm), float(custom_h_cm)
    return 33.0, 48.7


def get_page_visual_boxes(pg) -> Dict:
    """Return visual (y-down, origin at visible page.rect top-left) boxes & bleed margins in points."""
    vr = pg.rect
    rot_m = pg.rotation_matrix
    v_cb = pg.cropbox * rot_m
    v_tb = pg.trimbox * rot_m
    v_bb = pg.bleedbox * rot_m
    ox = float(v_cb.x0)
    oy = float(v_cb.y0)

    def norm(r):
        return (
            round(float(r.x0) - ox, 3),
            round(float(r.y0) - oy, 3),
            round(float(r.x1) - ox, 3),
            round(float(r.y1) - oy, 3),
        )

    cb_n = norm(v_cb)
    tb_n = norm(v_tb)
    bb_n = norm(v_bb)

    b_top = max(0.0, round(tb_n[1] - bb_n[1], 2))
    b_bot = max(0.0, round(bb_n[3] - tb_n[3], 2))
    b_left = max(0.0, round(tb_n[0] - bb_n[0], 2))
    b_right = max(0.0, round(bb_n[2] - tb_n[2], 2))
    has_bleed = any(v > 0.5 for v in (b_top, b_bot, b_left, b_right)) or any(
        abs(tb_n[i] - cb_n[i]) > 0.5 for i in range(4)
    )
    return {
        "vis_w": round(float(vr.width), 3),
        "vis_h": round(float(vr.height), 3),
        "crop_vis": list(cb_n),
        "trim_vis": list(tb_n),
        "bleed_vis": list(bb_n),
        "bleed_margins_pt": {
            "top": b_top,
            "bottom": b_bot,
            "left": b_left,
            "right": b_right,
        },
        "has_bleed": has_bleed,
    }
