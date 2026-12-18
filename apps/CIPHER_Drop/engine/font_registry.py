"""Unified System + Bundled Font Registry for CIPHER Drop (100% Pure Python, Portable & Live).

Connects CIPHER Drop dynamically to ALL fonts installed on ANY Windows PC:
1. Windows System Fonts (`%WINDIR%\\Fonts` + `HKLM\\...\\Fonts`)
2. Per-User Windows Fonts (`%LOCALAPPDATA%\\Microsoft\\Windows\\Fonts` + `HKCU\\...\\Fonts`)
3. Bundled Portable Arabic & English Font Library (`assets\\fonts`), auto-installed to the current user's
   Windows Fonts on first launch with zero admin privileges and true OpenType names!
4. Optional Adobe CoreSync / local user font caches (if present on the machine).

Features:
- Pure-Python OpenType/TrueType (`TTF` / `OTF` / `TTC`) binary `name` + `OS/2` + `cmap` parser (zero external libs).
- Reads exact Family (NameID 16/1), Full Name (NameID 4), PostScript Name (NameID 6 — exact PDF match!),
  Bold/Italic style flags, and Arabic Unicode glyph support (`U+0627`/`U+0628` or OS/2 Arabic range).
- Fast mtime-validated JSON disk cache (`%APPDATA%\\CIPHER_Drop\\font_index_v1.json`) + automatic live
  re-scan whenever Windows Fonts folders change (installing a new font works immediately without restarting!).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
from typing import Any


_FONT_EXTS = (".ttf", ".otf", ".ttc")
_CORE_ARABIC_CPS = (0x0627, 0x0628, 0x0633, 0x0645)  # Alef, Beh, Seen, Meem
_WEIGHT_WORDS_PAT = (
    r"extra\s*light|ultra\s*light|semi\s*light|semi\s*bold|demi\s*bold|"
    r"extra\s*bold|ultra\s*bold|extra\s*black|ultra\s*black|hair\s*line|"
    r"regular|normal|medium|semibold|demibold|extrabold|ultrabold|extralight|ultralight|"
    r"bold|italic|oblique|light|thin|black|heavy|condensed|narrow|book|(?<!new\s)(?<!new)roman|plain"
)
# Strip standalone weight tokens, CamelCase-attached suffixes (AlexandriaBold, DINNextLTArabicMedium),
# and lowercase-attached trailing weight chains (helveticaboldoblique) without mangling base family names.
_WEIGHT_STRIP_RE = re.compile(
    rf"(?:"
    rf"\b(?i:{_WEIGHT_WORDS_PAT})\b"
    rf"|(?<=[a-z0-9])(?=[A-Z])(?i:{_WEIGHT_WORDS_PAT})(?=\b|[A-Z]|(?i:mt|ps)?$)"
    rf"|(?<=[a-zA-Z0-9])(?i:(?:{_WEIGHT_WORDS_PAT})(?:[\s_-]*(?:bold|italic|oblique|condensed|narrow|mt|ps))*)$"
    rf")"
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|[\s_\-,]+")

# Standard PostScript / PDF / Arabic design font aliases -> installed Windows or bundled equivalents
_KNOWN_ALIASES: dict[str, str] = {
    "helvetica": "Arial",
    "helveticaneue": "Arial",
    "nimbussans": "Arial",
    "nimbussanl": "Arial",
    "liberationsans": "Arial",
    "arialmt": "Arial",
    "arialunicode": "Arial",
    "arialunicodems": "Arial",
    "times": "Times New Roman",
    "timesroman": "Times New Roman",
    "timesnewroman": "Times New Roman",
    "timesnewromanps": "Times New Roman",
    "timesnewromanpsmt": "Times New Roman",
    "nimbusroman": "Times New Roman",
    "nimbusromno9l": "Times New Roman",
    "liberationserif": "Times New Roman",
    "courier": "Courier New",
    "couriernew": "Courier New",
    "couriernewps": "Courier New",
    "couriernewpsmt": "Courier New",
    "nimbusmono": "Courier New",
    "nimbusmonl": "Courier New",
    "consolas": "Consolas",
    "menlo": "Consolas",
    "monaco": "Consolas",
    "sfmono": "Consolas",
    "liberationmono": "Consolas",
    "calibri": "Calibri",
    "cambria": "Cambria",
    "georgia": "Georgia",
    "garamond": "Georgia",
    "ebgaramond": "Georgia",
    "agaramondpro": "Georgia",
    "adobegaramondpro": "Georgia",
    "palatino": "Georgia",
    "minionpro": "Georgia",
    "verdana": "Verdana",
    "trebuchetms": "Trebuchet MS",
    "trebuchet": "Trebuchet MS",
    "comicsansms": "Comic Sans MS",
    "comicsans": "Comic Sans MS",
    "segoeui": "Segoe UI",
    "myriadpro": "Segoe UI",
    "tahoma": "Tahoma",
    "sfpro": "Inter",
    "sfprodisplay": "Inter",
    "sfprotext": "Inter",
    "avenir": "Inter",
    "avenirnext": "Inter",
    "proximanova": "Inter",
    "traditionalarabic": "Traditional Arabic",
    "simplifiedarabic": "Simplified Arabic",
    "sakkalmajalla": "Sakkal Majalla",
    "andalus": "Andalus",
    "arabictypesetting": "Arabic Typesetting",
    "dubai": "Dubai",
    "geezapro": "Alexandria",
    "sfarabic": "Alexandria",
    "dinnextltarabic": "IBM Plex Sans Arabic",
    "dinnextarabic": "IBM Plex Sans Arabic",
    "gesstwo": "Alexandria",
    "gesstext": "Alexandria",
    "bahijthesansarabic": "IBM Plex Sans Arabic",
    "thesansarabic": "IBM Plex Sans Arabic",
    "frutigerltarabic": "Almarai",
    "frutigerarabic": "Almarai",
    "helveticaneueltarabic": "IBM Plex Sans Arabic",
    "helveticaarabic": "IBM Plex Sans Arabic",
    "sstarabic": "Alexandria",
    "29ltbukra": "Alexandria",
    "bukra": "Alexandria",
    "adobearabic": "Amiri",
    "somar": "Alexandria",
    "somarsans": "Alexandria",
    "lamasans": "Alexandria",
    "kohinoorarabic": "Almarai",
}

_SIG_CHECK_TTL = 5.0
_LOCK = threading.RLock()
_INDEX_CACHE: dict[str, Any] | None = None
_INDEX_DIR_SIG: tuple[tuple[str, int], ...] | None = None
_LAST_SIG_CHECK_TS: float = 0.0
_RESOLVE_CACHE: dict[tuple[str, bool, bool, bool], dict[str, Any]] = {}


def _norm(text: str) -> str:
    return _NON_ALNUM_RE.sub("", (text or "").lower())


def _split_tokens(text: str) -> list[str]:
    return [tok for tok in (_norm(p) for p in _CAMEL_SPLIT_RE.split(text or "")) if tok]


def _strip_weight_suffixes(text: str) -> str:
    cleaned = re.sub(r"[-_]+", " ", text or "")
    for _ in range(3):
        nxt = _WEIGHT_STRIP_RE.sub(" ", cleaned)
        nxt = re.sub(r"\s{2,}", " ", nxt).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    return cleaned


def _infer_weight_and_style(clean_raw: str, is_bold: bool, is_italic: bool) -> tuple[bool, bool, int | None]:
    low = (clean_raw or "").lower()
    compact = _norm(clean_raw)
    explicit_weight: int | None = None
    if any(k in compact for k in ("extrablack", "ultrablack", "black", "heavy")):
        explicit_weight = 900
        is_bold = True
    elif any(k in compact for k in ("extrabold", "ultrabold")):
        explicit_weight = 800
        is_bold = True
    elif any(k in compact for k in ("semibold", "demibold")):
        explicit_weight = 600
        is_bold = True
    elif "bold" in compact:
        explicit_weight = 700
        is_bold = True
    elif "medium" in compact:
        explicit_weight = 500
    elif any(k in compact for k in ("extralight", "ultralight")):
        explicit_weight = 200
    elif any(k in compact for k in ("semilight", "light")):
        explicit_weight = 300
    elif any(k in compact for k in ("thin", "hairline")):
        explicit_weight = 100
    elif any(k in low for k in ("regular", "normal", "plain")):
        explicit_weight = 400

    if any(k in compact for k in ("italic", "oblique")):
        is_italic = True
    return is_bold, is_italic, explicit_weight


def _bundled_fonts_dir() -> str | None:
    candidates: list[str] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "assets", "fonts"))
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(root_dir, "assets", "fonts"))
    for c in candidates:
        if os.path.isdir(c):
            return c
    return None


def _system_font_dirs() -> list[str]:
    """Return all font directories present on this Windows PC (User Fonts -> System Fonts -> Bundled -> Adobe)."""
    dirs: list[str] = []
    seen: set[str] = set()

    def _add(p: str | None) -> None:
        if not p:
            return
        ap = os.path.normpath(os.path.expandvars(p))
        low = ap.lower()
        if low not in seen and os.path.isdir(ap):
            seen.add(low)
            dirs.append(ap)

    # 1. Per-user Windows Fonts (Windows 10/11 user-installed + CIPHER Drop bundled fonts)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        _add(os.path.join(local_app, "Microsoft", "Windows", "Fonts"))

    # 2. System-wide Windows Fonts
    windir = os.environ.get("WINDIR") or r"C:\Windows"
    _add(os.path.join(windir, "Fonts"))

    # 3. Bundled portable CIPHER Drop library (always available even if user fonts dir is restricted)
    _add(_bundled_fonts_dir())

    # 4. Optional Adobe Creative Cloud synced fonts (read-only discovery if installed)
    roaming = os.environ.get("APPDATA", "")
    if roaming:
        _add(os.path.join(roaming, "Adobe", "CoreSync", "plugins", "livetype", "r"))

    return dirs


def _cache_file_path() -> str:
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(appdata, "CIPHER_Drop", "font_index_v1.json")


def _compute_dirs_signature(dirs: list[str]) -> tuple[tuple[str, int], ...]:
    sig: list[tuple[str, int]] = []
    for d in dirs:
        try:
            sig.append((d.lower(), int(os.stat(d).st_mtime_ns)))
        except OSError:
            continue
    return tuple(sig)


def _cmap_fmt4_gid(data: bytes, sub_off: int, cp: int) -> int:
    n = len(data)
    if sub_off + 14 > n:
        return 0
    seg_x2 = struct.unpack_from(">H", data, sub_off + 6)[0]
    seg_count = seg_x2 // 2
    end_arr = sub_off + 14
    start_arr = end_arr + seg_x2 + 2
    delta_arr = start_arr + seg_x2
    range_arr = delta_arr + seg_x2
    if range_arr + seg_x2 > n:
        return 0
    lo, hi = 0, seg_count - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        ec = struct.unpack_from(">H", data, end_arr + mid * 2)[0]
        if ec < cp:
            lo = mid + 1
            continue
        sc = struct.unpack_from(">H", data, start_arr + mid * 2)[0]
        if cp < sc:
            hi = mid - 1
            continue
        id_delta = struct.unpack_from(">h", data, delta_arr + mid * 2)[0]
        id_range_off = struct.unpack_from(">H", data, range_arr + mid * 2)[0]
        if id_range_off == 0:
            return (cp + id_delta) & 0xFFFF
        gid_pos = (range_arr + mid * 2) + id_range_off + (cp - sc) * 2
        if gid_pos + 2 > n:
            return 0
        raw_gid = struct.unpack_from(">H", data, gid_pos)[0]
        return ((raw_gid + id_delta) & 0xFFFF) if raw_gid != 0 else 0
    return 0


def _cmap_fmt12_gid(data: bytes, sub_off: int, cp: int) -> int:
    n = len(data)
    if sub_off + 16 > n:
        return 0
    num_groups = struct.unpack_from(">I", data, sub_off + 12)[0]
    groups_base = sub_off + 16
    if groups_base + num_groups * 12 > n:
        num_groups = max(0, (n - groups_base) // 12)
    lo, hi = 0, num_groups - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        sc, ec, start_gid = struct.unpack_from(">III", data, groups_base + mid * 12)
        if ec < cp:
            lo = mid + 1
        elif cp < sc:
            hi = mid - 1
        else:
            return start_gid + (cp - sc)
    return 0


def _cmap_supports_arabic(data: bytes, c_off: int, c_len: int) -> bool | None:
    """Return True/False if a Unicode Format 4 or 12 cmap subtable was inspected, or None if unavailable."""
    n = len(data)
    if c_len < 4 or c_off + 4 > n:
        return None
    _cver, n_sub = struct.unpack_from(">HH", data, c_off)
    parsed_unicode_sub = False
    for i in range(min(n_sub, 32)):
        sp = c_off + 4 + i * 8
        if sp + 8 > c_off + c_len or sp + 8 > n:
            break
        p_id, e_id, sub_rel = struct.unpack_from(">HHI", data, sp)
        if not ((p_id == 3 and e_id in (1, 10)) or p_id == 0):
            continue
        sub_off = c_off + sub_rel
        if sub_off + 2 > n:
            continue
        cfmt = struct.unpack_from(">H", data, sub_off)[0]
        if cfmt == 4:
            parsed_unicode_sub = True
            if all(_cmap_fmt4_gid(data, sub_off, cp) != 0 for cp in _CORE_ARABIC_CPS):
                return True
        elif cfmt == 12:
            parsed_unicode_sub = True
            if all(_cmap_fmt12_gid(data, sub_off, cp) != 0 for cp in _CORE_ARABIC_CPS):
                return True
    return False if parsed_unicode_sub else None


# ── Pure-Python OpenType / TrueType (`name`, `OS/2`, `cmap`) Parser ──────────


def _parse_sfnt_face(data: bytes, offset: int = 0) -> dict[str, Any] | None:
    """Parse one TrueType/OpenType font face starting at `offset` inside `data`."""
    n = len(data)
    if offset + 12 > n:
        return None
    sfnt_ver, num_tables = struct.unpack_from(">IH", data, offset)
    if sfnt_ver not in (0x00010000, 0x4F54544F, 0x74727565) or num_tables <= 0 or num_tables > 128:
        return None

    tables: dict[bytes, tuple[int, int]] = {}
    pos = offset + 12
    for _ in range(num_tables):
        if pos + 16 > n:
            break
        tag = data[pos : pos + 4]
        t_off, t_len = struct.unpack_from(">II", data, pos + 8)
        if tag in (b"name", b"OS/2", b"cmap") and t_off + t_len <= n:
            tables[tag] = (t_off, t_len)
        pos += 16

    if b"name" not in tables:
        return None

    # 1. Parse `name` table (NameID 1=Family, 2=Subfamily, 4=Full, 6=PostScript, 16=TypoFamily, 17=TypoSubfamily)
    n_off, n_len = tables[b"name"]
    if n_len < 6:
        return None
    _fmt, count, str_off = struct.unpack_from(">HHH", data, n_off)
    str_base = n_off + str_off
    names: dict[int, tuple[int, str]] = {}  # name_id -> (priority, value)

    rec_pos = n_off + 6
    for _ in range(count):
        if rec_pos + 12 > n_off + n_len:
            break
        plat_id, enc_id, lang_id, name_id, length, offset_s = struct.unpack_from(">HHHHHH", data, rec_pos)
        rec_pos += 12
        if name_id not in (1, 2, 4, 6, 16, 17) or length <= 0:
            continue
        s_start = str_base + offset_s
        s_end = s_start + length
        if s_end > n:
            continue
        raw = data[s_start:s_end]

        prio = 0
        decoded = ""
        if plat_id == 3 and enc_id in (1, 10):
            # Windows Unicode BMP / UCS-4
            prio = 100 if lang_id == 0x0409 else (80 if (lang_id & 0xFF) == 0x09 else 50)
            try:
                decoded = raw.decode("utf-16-be", errors="ignore").strip("\x00 ").strip()
            except Exception:
                continue
        elif plat_id == 0:
            prio = 70
            try:
                decoded = raw.decode("utf-16-be", errors="ignore").strip("\x00 ").strip()
            except Exception:
                continue
        elif plat_id == 1 and enc_id == 0:
            prio = 40 if lang_id == 0 else 20
            try:
                decoded = raw.decode("latin-1", errors="ignore").strip("\x00 ").strip()
            except Exception:
                continue
        else:
            continue

        if decoded and (name_id not in names or prio > names[name_id][0]):
            names[name_id] = (prio, decoded)

    family = (names.get(16) or names.get(1) or (0, ""))[1]
    legacy_family = (names.get(1) or (0, ""))[1]
    subfamily = (names.get(17) or names.get(2) or (0, "Regular"))[1]
    full_name = (names.get(4) or (0, ""))[1]
    ps_name = (names.get(6) or (0, ""))[1]

    if not family and not full_name and not ps_name:
        return None
    if not family:
        family = legacy_family or full_name or ps_name

    # 2. Parse `OS/2` table for weight, bold/italic, and Arabic Unicode range bit!
    weight_class = 400
    is_bold = False
    is_italic = False
    supports_arabic = False
    if b"OS/2" in tables:
        o_off, o_len = tables[b"OS/2"]
        if o_len >= 64:
            weight_class = struct.unpack_from(">H", data, o_off + 4)[0]
            ul_range1, ul_range2 = struct.unpack_from(">II", data, o_off + 42)
            fs_sel = struct.unpack_from(">H", data, o_off + 62)[0]
            if weight_class >= 600 or (fs_sel & 0x0020):
                is_bold = True
            if fs_sel & 0x0001:
                is_italic = True
            # Bit 13 of ulUnicodeRange1 = Arabic (U+0600..U+06FF); Bit 63 (bit 31 of range2) = Arabic Pres. Forms-A
            if (ul_range1 & (1 << 13)) or (ul_range2 & (1 << 31)):
                supports_arabic = True

    sub_low = f"{subfamily} {full_name} {ps_name}".lower()
    if any(k in sub_low for k in ("bold", "black", "heavy", "extrabold", "semibold", "demibold")):
        is_bold = True
    if any(k in sub_low for k in ("italic", "oblique")):
        is_italic = True

    # 3. Authoritative `cmap` Format 4 & 12 check for non-zero glyph IDs on core Arabic letters
    if b"cmap" in tables:
        c_off, c_len = tables[b"cmap"]
        cmap_ar = _cmap_supports_arabic(data, c_off, c_len)
        if cmap_ar is not None:
            supports_arabic = cmap_ar

    return {
        "family": family,
        "legacy_family": legacy_family or family,
        "subfamily": subfamily,
        "full_name": full_name or (f"{family} {subfamily}".strip() if subfamily.lower() != "regular" else family),
        "ps_name": ps_name,
        "weight": int(weight_class),
        "is_bold": bool(is_bold),
        "is_italic": bool(is_italic),
        "supports_arabic": bool(supports_arabic),
    }


def parse_font_file_metadata(path: str) -> list[dict[str, Any]]:
    """Extract metadata for all faces inside a `.ttf`, `.otf`, or `.ttc` font file (pure Python)."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return []
    if len(data) < 12:
        return []

    faces: list[dict[str, Any]] = []
    tag = data[0:4]
    if tag == b"ttcf":
        if len(data) < 16:
            return []
        num_fonts = struct.unpack_from(">I", data, 8)[0]
        for i in range(min(num_fonts, 16)):
            if 12 + (i + 1) * 4 > len(data):
                break
            off = struct.unpack_from(">I", data, 12 + i * 4)[0]
            info = _parse_sfnt_face(data, off)
            if info:
                info["path"] = path
                info["ttc_index"] = i
                faces.append(info)
    else:
        info = _parse_sfnt_face(data, 0)
        if info:
            info["path"] = path
            info["ttc_index"] = 0
            faces.append(info)
    return faces


# ── Bundled Font Auto-Installer (Works on ANY Windows PC, Zero Admin Needed) ─


def ensure_bundled_fonts_installed() -> dict[str, int]:
    """Install CIPHER Drop's bundled Arabic & English fonts to the user's Windows Fonts automatically.

    Uses true internal OpenType font names for HKCU registration, calls `AddFontResourceW`,
    broadcasts `WM_FONTCHANGE`, and invalidates the live font index so Word, PowerPoint,
    Illustrator, and CIPHER Drop all see them immediately on ANY PC!
    """
    fonts_src = _bundled_fonts_dir()
    if not fonts_src:
        return {"bundled": 0, "installed": 0}

    bundled_count = 0
    newly_installed = 0
    loaded_session = 0
    try:
        import winreg

        local_fonts = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")
        if not local_fonts:
            return {"bundled": 0, "installed": 0}
        os.makedirs(local_fonts, exist_ok=True)
        gdi32 = ctypes.windll.gdi32
        user32 = ctypes.windll.user32

        reg_key = winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts",
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
        )
        try:
            existing_reg_paths: set[str] = set()
            idx = 0
            while True:
                try:
                    _vn, vv, _vt = winreg.EnumValue(reg_key, idx)
                    idx += 1
                    existing_reg_paths.add(os.path.normpath(str(vv)).lower())
                except OSError:
                    break

            for fn in os.listdir(fonts_src):
                if not fn.lower().endswith((".ttf", ".otf")):
                    continue
                bundled_count += 1
                src_p = os.path.join(fonts_src, fn)
                dst_p = os.path.join(local_fonts, fn)
                need_copy = not (os.path.isfile(dst_p) and os.path.getsize(dst_p) == os.path.getsize(src_p))
                need_reg = os.path.normpath(dst_p).lower() not in existing_reg_paths
                if not need_copy and not need_reg:
                    continue
                try:
                    if need_copy:
                        shutil.copy2(src_p, dst_p)
                    # Extract TRUE internal OpenType Full Name for crisp Windows Font registration!
                    faces = parse_font_file_metadata(dst_p)
                    display = faces[0]["full_name"] if faces and faces[0].get("full_name") else os.path.splitext(fn)[0].replace("-", " ").replace("_", " ")
                    ext_lbl = "(OpenType)" if fn.lower().endswith(".otf") else "(TrueType)"
                    reg_name = f"{display} {ext_lbl}"
                    winreg.SetValueEx(reg_key, reg_name, 0, winreg.REG_SZ, dst_p)
                    if gdi32.AddFontResourceW(dst_p):
                        loaded_session += 1
                    newly_installed += 1
                except Exception:
                    pass
        finally:
            winreg.CloseKey(reg_key)

        if newly_installed > 0 or loaded_session > 0:
            user32.SendMessageTimeoutW(0xFFFF, 0x001D, 0, 0, 0x0002, 1000, None)
            invalidate_font_cache()
    except Exception:
        pass
    return {"bundled": bundled_count, "installed": newly_installed}


# ── Live System + Bundled Font Index Builder ─────────────────────────────────


def _read_registry_font_names() -> dict[str, str]:
    """Read Windows HKLM + HKCU Fonts registry entries as an extra safety net for non-file/alias entries."""
    mapping: dict[str, str] = {}
    try:
        import winreg

        for root, sub in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
        ):
            try:
                key = winreg.OpenKey(root, sub)
                idx = 0
                while True:
                    try:
                        val_name, _val, _ = winreg.EnumValue(key, idx)
                        idx += 1
                        clean = re.sub(r"\s*\([^)]*\)\s*", " ", str(val_name))
                        clean = re.sub(r"\.(ttf|otf|ttc)$", "", clean, flags=re.IGNORECASE)
                        for part in clean.split("&"):
                            fam = _strip_weight_suffixes(part)
                            fam = re.sub(r"\s{2,}", " ", fam).strip()
                            if fam:
                                n = _norm(fam)
                                if n and n not in mapping:
                                    mapping[n] = fam
                    except OSError:
                        break
                winreg.CloseKey(key)
            except Exception:
                pass
    except Exception:
        pass
    return mapping


def _load_disk_cache() -> dict[str, dict[str, Any]]:
    p = _cache_file_path()
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict) and obj.get("version") == 2 and isinstance(obj.get("files"), dict):
            return obj["files"]
    except Exception:
        pass
    return {}


def _save_disk_cache(files_map: dict[str, dict[str, Any]]) -> None:
    p = _cache_file_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp_p = p + ".tmp"
        with open(tmp_p, "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "files": files_map}, fh, ensure_ascii=False)
        os.replace(tmp_p, p)
    except Exception:
        pass


def invalidate_font_cache() -> None:
    global _INDEX_CACHE, _INDEX_DIR_SIG, _LAST_SIG_CHECK_TS
    with _LOCK:
        _INDEX_CACHE = None
        _INDEX_DIR_SIG = None
        _LAST_SIG_CHECK_TS = 0.0
        _RESOLVE_CACHE.clear()


def _build_live_font_index() -> dict[str, Any]:
    """Scan all system + user + bundled font files (using mtime disk cache) and build fast lookup maps."""
    dirs = _system_font_dirs()
    disk_cache = _load_disk_cache()
    new_disk_cache: dict[str, dict[str, Any]] = {}
    cache_dirty = False

    all_faces: list[dict[str, Any]] = []
    bundled_dir_low = (_bundled_fonts_dir() or "").lower()
    system_font_files = 0
    bundled_font_files = 0

    for d in dirs:
        is_bundled_dir = bool(bundled_dir_low and os.path.normpath(d).lower() == os.path.normpath(bundled_dir_low).lower())
        try:
            with os.scandir(d) as it:
                for ent in it:
                    if not ent.is_file() or not ent.name.lower().endswith(_FONT_EXTS):
                        continue
                    fp = ent.path
                    try:
                        st = ent.stat()
                    except OSError:
                        continue
                    if is_bundled_dir:
                        bundled_font_files += 1
                    else:
                        system_font_files += 1

                    key = fp.lower()
                    cached = disk_cache.get(key)
                    if (
                        cached
                        and cached.get("size") == st.st_size
                        and cached.get("mtime_ns") == st.st_mtime_ns
                        and isinstance(cached.get("faces"), list)
                    ):
                        faces = cached["faces"]
                    else:
                        faces = parse_font_file_metadata(fp)
                        cache_dirty = True

                    new_disk_cache[key] = {
                        "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "faces": faces,
                    }
                    for fc in faces:
                        fc_copy = dict(fc)
                        fc_copy["is_bundled"] = is_bundled_dir
                        all_faces.append(fc_copy)
        except OSError:
            continue

    if cache_dirty or len(new_disk_cache) != len(disk_cache):
        _save_disk_cache(new_disk_cache)

    # Build fast lookup tables:
    # - by_ps: norm(ps_name) -> face
    # - by_full: norm(full_name) -> face
    # - by_family: norm(family) -> list[face]
    # - families: norm(family) -> exact display family string (merged with Windows Registry!)
    by_ps: dict[str, dict[str, Any]] = {}
    by_full: dict[str, dict[str, Any]] = {}
    by_family: dict[str, list[dict[str, Any]]] = {}
    families: dict[str, str] = {}

    for fc in all_faces:
        fam = fc.get("family") or ""
        leg = fc.get("legacy_family") or fam
        ps = fc.get("ps_name") or ""
        fn = fc.get("full_name") or ""

        n_fam = _norm(fam)
        n_leg = _norm(leg)
        n_ps = _norm(ps)
        n_full = _norm(fn)

        if n_fam:
            by_family.setdefault(n_fam, []).append(fc)
            if n_fam not in families:
                families[n_fam] = fam
        if n_leg and n_leg != n_fam:
            by_family.setdefault(n_leg, []).append(fc)
            if n_leg not in families:
                families[n_leg] = fam
        if n_ps and n_ps not in by_ps:
            by_ps[n_ps] = fc
        if n_full and n_full not in by_full:
            by_full[n_full] = fc

    # Merge Windows Registry families (catches any cloud/variable/localized registry names)
    reg_fams = _read_registry_font_names()
    for n_reg, reg_disp in reg_fams.items():
        if n_reg not in families:
            families[n_reg] = reg_disp

    return {
        "by_ps": by_ps,
        "by_full": by_full,
        "by_family": by_family,
        "families": families,
        "system_files": system_font_files,
        "bundled_files": bundled_font_files,
        "total_families": len(families),
        "total_faces": len(all_faces),
        "dirs": dirs,
    }


def get_font_index() -> dict[str, Any]:
    """Return live font index, re-checking directory mtimes at most once every 5 seconds."""
    global _INDEX_CACHE, _INDEX_DIR_SIG, _LAST_SIG_CHECK_TS
    now = time.monotonic()
    with _LOCK:
        if _INDEX_CACHE is not None and (now - _LAST_SIG_CHECK_TS) < _SIG_CHECK_TTL:
            return _INDEX_CACHE
        dirs = _system_font_dirs()
        sig = _compute_dirs_signature(dirs)
        _LAST_SIG_CHECK_TS = now
        if _INDEX_CACHE is not None and _INDEX_DIR_SIG == sig:
            return _INDEX_CACHE
        _INDEX_CACHE = _build_live_font_index()
        _INDEX_DIR_SIG = sig
        _RESOLVE_CACHE.clear()
        return _INDEX_CACHE


def get_installed_families_map() -> dict[str, str]:
    """Return {normalized_alnum_lower: exact_windows_family_name} across ALL system + user + bundled fonts."""
    return get_font_index()["families"]


def get_font_library_stats() -> dict[str, Any]:
    """Summary of linked system + bundled fonts on the current machine."""
    idx = get_font_index()
    return {
        "system_files": idx["system_files"],
        "bundled_files": idx["bundled_files"],
        "total_families": idx["total_families"],
        "total_faces": idx["total_faces"],
        "dirs": idx["dirs"],
    }


# ── Face Picking & Smart Font Resolution ─────────────────────────────────────


def _pick_best_face(
    faces: list[dict[str, Any]],
    is_bold: bool = False,
    is_italic: bool = False,
    prefer_ttf_otf: bool = True,
    target_weight: int | None = None,
) -> dict[str, Any] | None:
    if not faces:
        return None
    w_target = int(target_weight) if target_weight is not None else (700 if is_bold else 400)

    def _score(fc: dict[str, Any]) -> tuple[int, int, int, int]:
        bold_match = 1 if bool(fc.get("is_bold")) == bool(is_bold) else 0
        ital_match = 1 if bool(fc.get("is_italic")) == bool(is_italic) else 0
        p = str(fc.get("path") or "").lower()
        single_file = 1 if (not prefer_ttf_otf or p.endswith((".ttf", ".otf"))) else 0
        w_dist = -abs(int(fc.get("weight") or 400) - w_target)
        return (bold_match, ital_match, w_dist, single_file)

    return max(faces, key=_score)


def _pick_office_family(best: dict[str, Any] | None, fallback_family: str) -> str:
    if not best:
        return fallback_family
    fam = best.get("family") or fallback_family
    leg = best.get("legacy_family") or fam
    w = int(best.get("weight") or 400)
    # Word/PowerPoint OOXML only toggles 400/700 via <w:b/>; other weights require NameID 1
    if w not in (400, 700) and leg and leg != fam:
        return leg
    return fam


def _family_supports_arabic(faces: list[dict[str, Any]]) -> bool:
    return any(bool(fc.get("supports_arabic")) for fc in faces)


def _classify_font_style(raw_font: str, is_arabic: bool) -> str:
    compact = _norm(raw_font)
    if is_arabic:
        if any(k in compact for k in ("kufi", "koufi", "kufy", "reem")):
            return "arabic_kufi"
        if any(
            k in compact
            for k in (
                "naskh", "neskh", "amiri", "serif", "traditional", "simplified",
                "andalus", "typesetting", "majalla", "adobearabic", "scheherazade",
                "lateef", "markazi", "thuluth", "ruqaa", "uthman", "hafs", "lotus", "yakout",
            )
        ):
            return "arabic_naskh"
        return "arabic_sans"
    if any(k in compact for k in ("mono", "consolas", "courier", "code", "menlo", "monaco", "inconsolata", "fixed", "terminal")):
        return "latin_mono"
    if "sans" not in compact and any(
        k in compact
        for k in (
            "serif", "times", "georgia", "cambria", "garamond", "palatino",
            "baskerville", "minion", "playfair", "merriweather", "lora",
            "caslon", "bodoni", "didot", "century", "rockwell", "slab",
        )
    ):
        return "latin_serif"
    return "latin_sans"


_STYLE_FALLBACK_PREFS: dict[str, tuple[str, ...]] = {
    "arabic_naskh": ("Amiri", "Noto Naskh Arabic", "Traditional Arabic", "Alexandria", "Segoe UI", "Arial"),
    "arabic_kufi": ("Noto Kufi Arabic", "Reem Kufi", "Alexandria", "Almarai", "Segoe UI", "Arial"),
    "arabic_sans": ("Alexandria", "Almarai", "IBM Plex Sans Arabic", "Readex Pro", "Rubik", "Segoe UI", "Dubai", "Cairo", "Tahoma", "Arial"),
    "latin_serif": ("Cambria", "Georgia", "Times New Roman", "Playfair Display", "Arial"),
    "latin_mono": ("Consolas", "Courier New", "Segoe UI", "Arial"),
    "latin_sans": ("Inter", "Segoe UI", "Calibri", "Alexandria", "Almarai", "Arial"),
}


def pick_best_fallback_font(is_arabic: bool = False, style_hint: str | None = None) -> str:
    """Pick the cleanest installed font on THIS PC matching script and style (respecting Arabic glyphs & line-height)."""
    idx = get_font_index()
    families = idx["families"]
    by_family = idx["by_family"]
    key = style_hint if style_hint in _STYLE_FALLBACK_PREFS else ("arabic_sans" if is_arabic else "latin_sans")
    prefs = _STYLE_FALLBACK_PREFS[key]
    for fam in prefs:
        n = _norm(fam)
        if n in families:
            if is_arabic and n in by_family and not _family_supports_arabic(by_family[n]):
                continue
            return families[n]
    return "Segoe UI" if is_arabic else "Arial"


def resolve_font_spec(
    raw_font: str,
    is_arabic: bool = False,
    is_bold: bool = False,
    is_italic: bool = False,
) -> dict[str, Any]:
    """Resolve ANY PDF / Illustrator font string to the EXACT matching installed Windows System or Bundled font.

    Returns:
        {
          "family": str,          # Exact Windows typographic family name (NameID 16)
          "office_family": str,   # Weight-specific Office family (NameID 1 for Light/Medium/SemiBold/ExtraBold/Black)
          "ps_name": str,         # Exact PostScript name (Illustrator JSX)
          "file_path": str,       # Exact .ttf/.otf path on disk (PyMuPDF @font-face embedding)
          "matched_system": bool, # True if resolved to an actual matching system/bundled font
          "supports_arabic": bool,
        }
    """
    cache_key = (raw_font or "", bool(is_arabic), bool(is_bold), bool(is_italic))
    idx = get_font_index()
    with _LOCK:
        cached = _RESOLVE_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)

    by_ps = idx["by_ps"]
    by_full = idx["by_full"]
    by_family = idx["by_family"]
    families = idx["families"]

    raw = (raw_font or "").strip()
    clean_raw = raw.split("+")[-1].strip() if "+" in raw else raw
    is_bold, is_italic, explicit_weight = _infer_weight_and_style(clean_raw, bool(is_bold), bool(is_italic))
    n_clean_compact = _norm(clean_raw)
    need_arabic = bool(
        is_arabic
        or any(
            k in n_clean_compact
            for k in (
                "arab", "abdo", "kufi", "koufi", "naskh", "neskh", "hijaz", "amiri",
                "cairo", "tajawal", "almarai", "alexandria", "shamel", "majalla",
                "dubai", "vazirmatn", "gess", "bahij", "bukra", "somar", "lamasans",
                "kohinoor", "messiri", "changa", "readex", "andalus", "geeza", "sstarabic",
                "thuluth", "ruqaa", "diwani", "scheherazade", "lateef", "markazi",
            )
        )
    )

    def _finish(res: dict[str, Any]) -> dict[str, Any]:
        with _LOCK:
            _RESOLVE_CACHE[cache_key] = dict(res)
        return res

    def _from_face(fc: dict[str, Any], matched: bool = True, exact_face: bool = False) -> dict[str, Any]:
        fam = fc["family"]
        fam_faces = by_family.get(_norm(fam)) or [fc]
        if exact_face and bool(fc.get("is_bold")) == bool(is_bold) and bool(fc.get("is_italic")) == bool(is_italic):
            w_t = int(fc.get("weight") or 400)
        else:
            w_t = explicit_weight
        best = _pick_best_face(fam_faces, is_bold=is_bold, is_italic=is_italic, target_weight=w_t) or fc
        return {
            "family": fam,
            "office_family": _pick_office_family(best, fam),
            "ps_name": best.get("ps_name") or fc.get("ps_name") or "",
            "file_path": best.get("path") or fc.get("path") or "",
            "matched_system": matched,
            "supports_arabic": bool(best.get("supports_arabic") or fc.get("supports_arabic")),
        }

    def _from_family_key(n_key: str, matched: bool = True) -> dict[str, Any] | None:
        fam_faces = by_family.get(n_key)
        if fam_faces:
            if need_arabic and not _family_supports_arabic(fam_faces):
                return None
            best = _pick_best_face(fam_faces, is_bold=is_bold, is_italic=is_italic, target_weight=explicit_weight)
            if best:
                fam = best["family"]
                return {
                    "family": fam,
                    "office_family": _pick_office_family(best, fam),
                    "ps_name": best.get("ps_name") or "",
                    "file_path": best.get("path") or "",
                    "matched_system": matched,
                    "supports_arabic": bool(best.get("supports_arabic")),
                }
        if n_key in families:
            fam = families[n_key]
            return {
                "family": fam,
                "office_family": fam,
                "ps_name": "",
                "file_path": "",
                "matched_system": matched,
                "supports_arabic": need_arabic,
            }
        return None

    if clean_raw:
        n_full = n_clean_compact
        base = re.split(r"[-,_]", clean_raw)[0].strip()
        n_base = _norm(base)
        stripped_fam = _strip_weight_suffixes(clean_raw)
        n_stripped = _norm(stripped_fam)

        # 1. Exact PostScript Name match
        if n_full in by_ps:
            fc = by_ps[n_full]
            if not need_arabic or fc.get("supports_arabic"):
                return _finish(_from_face(fc, matched=True, exact_face=True))

        # 2. Exact Full Name match
        if n_full in by_full:
            fc = by_full[n_full]
            if not need_arabic or fc.get("supports_arabic"):
                return _finish(_from_face(fc, matched=True, exact_face=True))

        # 3. Exact Family Name match (base, stripped, or full)
        for cand_k in (n_base, n_stripped, n_full):
            if cand_k:
                hit = _from_family_key(cand_k, matched=True)
                if hit:
                    return _finish(hit)

        # 4. Known PDF / macOS / Arabic design font aliases (only accept installed targets)
        for cand_k in (n_base, n_stripped, n_full):
            if cand_k in _KNOWN_ALIASES:
                alias_fam = _KNOWN_ALIASES[cand_k]
                alias_k = _norm(alias_fam)
                hit = _from_family_key(alias_k, matched=True)
                if hit:
                    return _finish(hit)

        # 5. Token-aware closest-length prefix/overlap match (min length 5; prevents 'arial' -> 'arialroundedmtbold')
        for probe_text in (stripped_fam, base):
            probe_norm = _norm(probe_text)
            if len(probe_norm) < 5:
                continue
            p_tokens = _split_tokens(probe_text)
            p_set = set(p_tokens)
            best_key = ""
            best_score: tuple[int, int, float, int, int, int] | None = None

            for k_norm, fam_disp in families.items():
                if len(k_norm) < 5:
                    continue
                if need_arabic and k_norm in by_family and not _family_supports_arabic(by_family[k_norm]):
                    continue
                f_tokens = _split_tokens(fam_disp)
                f_set = set(f_tokens)
                is_prefix = k_norm.startswith(probe_norm) or probe_norm.startswith(k_norm)
                shared = p_set & f_set
                tok_subset = bool(p_set and f_set and (p_set <= f_set or f_set <= p_set))
                if not is_prefix and not (tok_subset and sum(len(t) for t in shared) >= 5):
                    continue

                len_diff = abs(len(k_norm) - len(probe_norm))
                # Guard against matching a short single-token name onto a long distinct variant family
                if k_norm.startswith(probe_norm) and len_diff > max(8, len(probe_norm)) and len(shared) < 2:
                    continue
                tok_boundary = 1 if (
                    (p_tokens and f_tokens and (f_tokens[: len(p_tokens)] == p_tokens or p_tokens[: len(f_tokens)] == f_tokens))
                    or tok_subset
                ) else 0
                if is_prefix and not tok_boundary and len_diff > 4:
                    continue
                jaccard = len(shared) / float(max(1, len(p_set | f_set)))
                score = (
                    1 if k_norm == probe_norm else 0,
                    tok_boundary,
                    jaccard,
                    -len_diff,
                    -abs(len(f_tokens) - len(p_tokens)),
                    1 if k_norm in by_family else 0,
                )
                if best_score is None or score > best_score:
                    best_score = score
                    best_key = k_norm

            if best_key:
                hit = _from_family_key(best_key, matched=True)
                if hit:
                    return _finish(hit)

    # 6. Style-aware fallback to best installed font on THIS PC
    style_hint = _classify_font_style(clean_raw, need_arabic)
    fb_fam = pick_best_fallback_font(is_arabic=need_arabic, style_hint=style_hint)
    hit = _from_family_key(_norm(fb_fam), matched=False)
    if hit:
        return _finish(hit)
    return _finish(
        {
            "family": fb_fam,
            "office_family": fb_fam,
            "ps_name": "",
            "file_path": "",
            "matched_system": False,
            "supports_arabic": need_arabic,
        }
    )


def resolve_font_family(raw_font: str, is_arabic: bool = False) -> str:
    """Resolve PDF/AI font name to exact installed Windows System or Bundled font family name."""
    return resolve_font_spec(raw_font, is_arabic=is_arabic)["family"]
