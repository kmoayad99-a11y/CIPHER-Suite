"""Registry of 55+ supported file formats, icons, and helper utilities."""

from __future__ import annotations

import os
from typing import Optional

FORMAT_GROUPS: dict[str, set[str]] = {
    "pdf": {".pdf"},
    "xps": {".xps", ".oxps"},
    "image": {
        ".jpg", ".jpeg", ".png", ".bmp", ".gif",
        ".tif", ".tiff", ".webp", ".ico", ".emf", ".wmf",
        ".heic", ".heif", ".avif", ".ppm", ".pgm", ".pbm",
    },
    "word": {".docx", ".doc", ".docm", ".dotx", ".rtf", ".odt"},
    "excel": {".xlsx", ".xlsm", ".xls", ".ods"},
    "powerpoint": {".pptx", ".ppt", ".pptm", ".pps", ".ppsx", ".ppsm", ".potx", ".odp"},
    "email": {".eml", ".msg"},
    "web": {".html", ".htm", ".xhtml", ".mht", ".mhtml", ".svg", ".md", ".markdown"},
    "text": {
        ".txt", ".log", ".csv", ".tsv", ".ini", ".cfg",
        ".json", ".xml", ".yaml", ".yml", ".sql",
    },
    "archive": {".zip"},
    "cad": {".dwg", ".dxf", ".vsd", ".vsdx"},
}

ALL_SUPPORTED_EXTENSIONS: set[str] = set().union(*FORMAT_GROUPS.values())


def win_long_path(path: str) -> str:
    """Return Windows extended-length path (\\\\?\\...) when needed so paths >=260 chars never fail."""
    if os.name != "nt" or not path:
        return path
    abs_p = os.path.abspath(path)
    if abs_p.startswith("\\\\?\\") or len(abs_p) < 240:
        return abs_p
    if abs_p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_p[2:]
    return "\\\\?\\" + abs_p


def is_office_lock_file(path: str) -> bool:
    """True for hidden Office owner/lock temp files (~$doc.docx, ~$deck.pptx)."""
    return os.path.basename(str(path or "")).startswith("~$")


def get_extension(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def get_format_group(path: str) -> str:
    ext = get_extension(path)
    for group, exts in FORMAT_GROUPS.items():
        if ext in exts:
            return group
    return "unknown"


def is_supported(path: str) -> bool:
    return get_extension(path) in ALL_SUPPORTED_EXTENSIONS


def get_type_label(path: str) -> str:
    ext = get_extension(path).lstrip(".").upper()
    if ext == "JPEG":
        return "JPG"
    if ext == "TIF":
        return "TIFF"
    if ext == "HTM":
        return "HTML"
    if ext == "MARKDOWN":
        return "MD"
    return ext or "FILE"


def format_file_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB"]
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} B"
            if size >= 100:
                return f"{size:.0f} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def detect_text_encoding(raw: bytes) -> str:
    """Detect text encoding with strong UTF-8 and Arabic (Windows-1256) support."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16"
    for enc in ("utf-8", "cp1256", "cp1252", "latin-1"):
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "latin-1"


def read_text_safely(path: str, max_bytes: Optional[int] = None) -> str:
    with open(path, "rb") as fh:
        raw = fh.read(max_bytes) if max_bytes else fh.read()
    enc = detect_text_encoding(raw)
    return raw.decode(enc, errors="replace")


def build_file_dialog_filters() -> tuple[str, ...]:
    """Return pywebview WinForms-safe file dialog filters (no '&' or ',' in labels)."""
    exts = ";".join(f"*{e}" for e in sorted(ALL_SUPPORTED_EXTENSIONS))
    return (
        f"All Supported Documents ({exts})",
        "PDF and XPS (*.pdf;*.xps;*.oxps)",
        "Office Documents (*.docx;*.doc;*.docm;*.dotx;*.rtf;*.odt;*.xlsx;*.xlsm;*.xls;*.ods;*.pptx;*.ppt;*.pptm;*.pps;*.ppsx;*.ppsm;*.potx;*.odp)",
        "Images (*.jpg;*.jpeg;*.png;*.bmp;*.gif;*.tif;*.tiff;*.webp;*.ico;*.emf;*.wmf)",
        "Web Text and Email (*.html;*.htm;*.md;*.svg;*.txt;*.csv;*.log;*.json;*.xml;*.eml;*.msg)",
        "Archives (*.zip)",
        "All files (*.*)",
    )
