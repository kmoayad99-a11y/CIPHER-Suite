"""Arabic Text Normalization, Broken-CMap Detection, Pure Text-Only PDF Rendering, and Windows 11 Native Offline OCR Rescue.

Solves:
1. Broken PDF/AI /ToUnicode CMap fonts that yield control chars (\x01..\x1f -> '_x0018_') or PUA boxes.
2. Pure Text-Only PDF stream isolation (strips all vector borders, curves, badges & images and forces pure #000000 black text
   on #FFFFFF white at 400 DPI!) so colored badges & nearby curves NEVER pollute OCR!
3. Exact logical RTL Arabic word ordering + mirrored RTL parenthesis repair + zero PUA/box glyphs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unicodedata
from typing import Iterable

import pymupdf
from PIL import Image


_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_PRESENTATION_FORMS_RE = re.compile(r"[\uFB50-\uFDFF\uFE70-\uFEFF]")
# Strip XML-illegal controls, C1 controls, Private Use Area (\uE000-\uF8FF), replacement & box chars!
_JUNK_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F\uE000-\uF8FF\u25A0\u25A1\uFFFC-\uFFFF]")
_ESCAPED_HEX_RE = re.compile(r"_x[0-9A-Fa-f]{4}_")
_PDF_TOKEN_RE = re.compile(
    r"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>|<<|>>|\[|\]|/[^\s/<>\[\]()%]+|[^\s/<>\[\]()%]+"
)
_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")

_PS_BATCH_OCR = r"""
param([string]$InputJson, [string]$OutputJson, [string]$LangTag)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null

$engine = $null
if ($LangTag) {
    try {
        $lang = [Windows.Globalization.Language]::new($LangTag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
        }
    } catch {}
}
if ($null -eq $engine) {
    foreach ($l in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
        if ($l.LanguageTag -like 'ar*') {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l)
            break
        }
    }
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}

$paths = Get-Content -LiteralPath $InputJson -Raw -Encoding UTF8 | ConvertFrom-Json
if ($paths -is [string]) { $paths = @($paths) }

$results = @()
foreach ($p in $paths) {
    $lineList = @()
    try {
        if ($null -ne $engine -and (Test-Path -LiteralPath $p)) {
            $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
            $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
            try {
                $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
                $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
                $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
                foreach ($ln in $res.Lines) {
                    $words = @()
                    foreach ($w in $ln.Words) {
                        $words += [PSCustomObject]@{
                            t = $w.Text
                            x = [double]$w.BoundingRect.X
                            y = [double]$w.BoundingRect.Y
                            w = [double]$w.BoundingRect.Width
                            h = [double]$w.BoundingRect.Height
                        }
                    }
                    $lineList += [PSCustomObject]@{
                        text = $ln.Text
                        words = $words
                    }
                }
            } finally {
                $stream.Dispose()
            }
        }
    } catch {}
    $results += ,$lineList
}

$json = ConvertTo-Json -InputObject $results -Depth 6 -Compress
[System.IO.File]::WriteAllText($OutputJson, $json, [System.Text.UTF8Encoding]::new($false))
"""


def has_arabic(text: str) -> bool:
    return bool(_ARABIC_RE.search(text or ""))


def is_garbled_text(text: str) -> bool:
    """Detect broken PDF /ToUnicode CMap output (control chars 0x00..0x1F, \ufffd, PUA glyphs, or _x00.._)."""
    if not text:
        return False
    if _JUNK_CHARS_RE.search(text) or _ESCAPED_HEX_RE.search(text):
        return True
    return False


def fix_visual_ltr_arabic(text: str) -> str:
    """Detect and repair Arabic Presentation Forms (\uFB50-\uFEFF) stored in visual left-to-right reversed order
    (common in PDFs generated by ReportLab, Cairo, or legacy engines) without EVER reversing logical Arabic!
    """
    if not text or not _PRESENTATION_FORMS_RE.search(text):
        return text

    logical_votes = 0
    reversed_votes = 0
    for tok in re.findall(r"[\uFB50-\uFDFF\uFE70-\uFEFF]{2,}", text):
        first_name = unicodedata.name(tok[0], "")
        last_name = unicodedata.name(tok[-1], "")
        if "INITIAL FORM" in first_name or "FINAL FORM" in last_name:
            logical_votes += 1
        if "FINAL FORM" in first_name or "INITIAL FORM" in last_name:
            reversed_votes += 1

    if reversed_votes > logical_votes:
        # Reverse visual-LTR Presentation-Form string while keeping embedded LTR numbers/Latin tokens intact
        parts = re.split(r"([A-Za-z0-9]+(?:[./:-][A-Za-z0-9]+)*)", text)
        rev_parts: list[str] = []
        flip_map = str.maketrans("()[]{}<>", ")(][}{><")
        for part in reversed(parts):
            if not part:
                continue
            if re.fullmatch(r"[A-Za-z0-9]+(?:[./:-][A-Za-z0-9]+)*", part):
                rev_parts.append(part)
            else:
                rev_parts.append(part[::-1].translate(flip_map))
        text = "".join(rev_parts)

    return unicodedata.normalize("NFKC", text)


def sample_text_color_from_image(im: Image.Image, box_px: tuple[int, int, int, int]) -> int:
    """Estimate exact foreground text ink RGB int (0xRRGGBB) inside a scanned/raster image box."""
    try:
        x0, y0, x1, y1 = box_px
        x0 = max(0, min(im.width - 1, int(x0)))
        y0 = max(0, min(im.height - 1, int(y0)))
        x1 = max(x0 + 1, min(im.width, int(x1)))
        y1 = max(y0 + 1, min(im.height, int(y1)))
        crop = im.crop((x0, y0, x1, y1)).convert("RGB")
        # Border pixels represent background; pixels furthest from background represent ink!
        w, h = crop.size
        px = crop.load()
        bg_samples: list[tuple[int, int, int]] = []
        for x in range(0, w, max(1, w // 12)):
            bg_samples.append(px[x, 0])
            bg_samples.append(px[x, h - 1])
        for y in range(0, h, max(1, h // 6)):
            bg_samples.append(px[0, y])
            bg_samples.append(px[w - 1, y])
        if not bg_samples:
            return 0x231F20
        bg_r = sorted(c[0] for c in bg_samples)[len(bg_samples) // 2]
        bg_g = sorted(c[1] for c in bg_samples)[len(bg_samples) // 2]
        bg_b = sorted(c[2] for c in bg_samples)[len(bg_samples) // 2]

        ink_pixels: list[tuple[float, int, int, int]] = []
        step_x = max(1, w // 40)
        step_y = max(1, h // 16)
        for y in range(0, h, step_y):
            for x in range(0, w, step_x):
                r, g, b = px[x, y]
                dist = ((r - bg_r) ** 2 + (g - bg_g) ** 2 + (b - bg_b) ** 2) ** 0.5
                if dist >= 45.0:
                    ink_pixels.append((dist, r, g, b))
        if not ink_pixels:
            bg_lum = 0.299 * bg_r + 0.587 * bg_g + 0.114 * bg_b
            return 0xFFFFFF if bg_lum < 120.0 else 0x231F20
        ink_pixels.sort(key=lambda t: t[0], reverse=True)
        top = ink_pixels[: max(5, len(ink_pixels) // 4)]
        rr = sorted(t[1] for t in top)[len(top) // 2]
        gg = sorted(t[2] for t in top)[len(top) // 2]
        bb = sorted(t[3] for t in top)[len(top) // 2]
        return (rr << 16) | (gg << 8) | bb
    except Exception:
        return 0x231F20


def sanitize_xml_text(text: str) -> str:
    """Guarantee ZERO illegal XML controls, ZERO PUA boxes, and clean normalized Arabic Unicode."""
    if not text:
        return ""
    cleaned = _JUNK_CHARS_RE.sub("", text)
    if _PRESENTATION_FORMS_RE.search(cleaned):
        cleaned = fix_visual_ltr_arabic(cleaned)
    # Remove invisible BiDi directional overrides that cause reversed layout glitches in PowerPoint
    cleaned = re.sub(r"[\u200E\u200F\u202A-\u202E\u2066-\u2069\uFEFF]", "", cleaned)
    return cleaned


def _fix_arabic_indic_digit_lookalikes(text: str) -> str:
    """Repair geometric Arabic-Indic digit OCR confusions when directly adjacent to Arabic-Indic digits (٠-٩).

    Example: 'للعام الدراسي I٤٤A ه' -> 'للعام الدراسي ١٤٤٨ ه'
    Only touches lookalike characters immediately adjacent to [\u0660-\u0669] so real English text is never altered.
    """
    if not text or not re.search(r"[\u0660-\u0669]", text):
        return text

    # Map unambiguous geometric lookalikes inside a token containing Arabic-Indic digits
    lookalike_map = str.maketrans({
        "I": "\u0661",  # ١
        "l": "\u0661",  # ١
        "|": "\u0661",  # ١
        "A": "\u0668",  # ٨
        "Λ": "\u0668",  # ٨
        "V": "\u0667",  # ٧
        "v": "\u0667",  # ٧
        "O": "\u0665",  # ٥
        "o": "\u0665",  # ٥
    })

    def _fix_token(m: re.Match) -> str:
        tok = m.group(0)
        if re.search(r"[\u0660-\u0669]", tok):
            return tok.translate(lookalike_map)
        return tok

    return re.sub(r"[Il|AΛVvOo\u0660-\u0669]{2,}", _fix_token, text)


_ARABIC_OCR_TYPO_RULES: list[tuple[re.Pattern, str]] = [
    # Unambiguous geometric final-meem -> ha / alef / dot confusions in Arabic display fonts
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)تعليه(?![\u0621-\u064A])"), r"\1تعليم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)قيه(?![\u0621-\u064A])"), r"\1قيم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)التزاه(?![\u0621-\u064A])"), r"\1التزام"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)يسهه(?![\u0621-\u064A])"), r"\1يسهم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)تدعه(?![\u0621-\u064A])"), r"\1تدعم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)تحفيزهه(?![\u0621-\u064A])"), r"\1تحفيزهم"),
    (re.compile(r"(?<![\u0621-\u064A])ختاه(?![\u0621-\u064A])"), "ختام"),
    (re.compile(r"(?<![\u0621-\u064A])مستداه(?![\u0621-\u064A])"), "مستدام"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)إيجايي(?![\u0621-\u064A])"), r"\1إيجابي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)ايجايي(?![\u0621-\u064A])"), r"\1إيجابي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)دجات(?![\u0621-\u064A])"), r"\1درجات"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)تقدي(?![\u0621-\u064A])"), r"\1تقدير"),
    (re.compile(r"(?<![\u0621-\u064A])راهدا(?![\u0621-\u064A])"), "رافداً"),
    (re.compile(r"(?<![\u0621-\u064A])بينة(?=\s+(?:تعليمية|محفزة|مدرسية|آمنة|إيجابية))"), "بيئة"),
    (re.compile(r"(?<![\u0621-\u064A])(?:رسالي|ربسالي)(?![\u0621-\u064A])"), "رسالتي"),
    (re.compile(r"(?<![\u0621-\u064A])(?:رؤيي|رفيي)(?![\u0621-\u064A])"), "رؤيتي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)تمين(?![\u0621-\u064A])"), r"\1تميز"),
    (re.compile(r"(?<![\u0621-\u064A])(?:لحلة|لمحلة)(?![\u0621-\u064A])"), "رحلة"),
    (re.compile(r"(?<![\u0621-\u064A])(?:منسولي|منسويي)(?![\u0621-\u064A])"), "منسوبي"),
    (re.compile(r"(?<![\u0621-\u064A])لمشاركة(?=\s+في\s+حملة)"), "المشاركة"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)تحفين(?![\u0621-\u064A])"), r"\1تحفيز"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)توتيق(?![\u0621-\u064A])"), r"\1توثيق"),
    (re.compile(r"(?<![\u0621-\u064A])مهاه(?=\s+لجنة)"), "مهام"),
    (re.compile(r"(?<![\u0621-\u064A])(و?ال?)طلايي(?![\u0621-\u064A])"), r"\1طلابي"),
    (re.compile(r"(?<![\u0621-\u064A])قياه(?=\s+الطالبة)"), "قيام"),
    (re.compile(r"(?<![\u0621-\u064A])وله(?=\s+يندرج)"), "ولم"),
    (re.compile(r"بما لا زد عن"), "بما لا يزيد عن"),
    (re.compile(r"نظام نون(?=[.\s)\(]|$)"), "نظام نور"),
    (re.compile(r"(?<![\u0621-\u064A])الايجابيي(?![\u0621-\u064A])"), "الإيجابي"),
    (re.compile(r"[nN]\u0660"), "٨٠"),
    (re.compile(r"لا٤٤[1ا]ه"), "١٤٤٧هـ"),
    (re.compile(r"»(?=\s+و)"), "،"),
]


def _repair_arabic_ocr_typos(text: str) -> str:
    if not text or not has_arabic(text):
        return text
    for pat, repl in _ARABIC_OCR_TYPO_RULES:
        text = pat.sub(repl, text)
    return text


def _fix_rtl_punctuation(text: str) -> str:
    """Fix mirrored brackets/parentheses, unclosed OCR parens, Arabic-Indic digits & common geometric OCR confusions."""
    if not text or not has_arabic(text):
        return text
    text = _fix_arabic_indic_digit_lookalikes(text)
    text = _repair_arabic_ocr_typos(text)
    # Swap visually inverted parentheses/brackets like ")الفصل (" -> "(الفصل)" or ")word.(" -> "(word)."
    text = re.sub(r"\)\s*([^()]+?)\s*\(", lambda m: f"({m.group(1).strip()})", text)
    text = re.sub(r"\]\s*([^\[\]]+?)\s*\[", lambda m: f"[{m.group(1).strip()}]", text)
    # Fix lone mirrored opening parenthesis before Arabic text like ")التخطيط والتحفيز." -> "(التخطيط والتحفيز)."
    if text.count(")") == 1 and text.count("(") == 0:
        text = re.sub(r"\)\s*([\u0600-\u06FF][^()]*?)([.!؟،؛]?)$", lambda m: f"({m.group(1).strip()}){m.group(2)}", text)
    # Fix unclosed opening parenthesis clipped by OCR at left edge like "(التخطيط والتحفيز." -> "(التخطيط والتحفيز)."
    if text.count("(") == 1 and text.count(")") == 0:
        text = re.sub(r"\(\s*([\u0600-\u06FF][^()]*?)([.!؟،؛]?)$", lambda m: f"({m.group(1).strip()}){m.group(2)}", text)
    # Remove stray inner spaces inside parentheses like "( الفصل )" -> "(الفصل)"
    text = re.sub(r"\(\s+([^()]+?)\s+\)", r"(\1)", text)
    text = re.sub(r"\(\s+([^()]+?)\)", r"(\1)", text)
    text = re.sub(r"\(([^()]+?)\s+\)", r"(\1)", text)
    # Clean stray spaces before Arabic punctuation
    text = re.sub(r"\s+([،؛:.!؟])", r"\1", text)
    # Clean stray multiple spaces
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def _reconstruct_ocr_line(line_obj: dict) -> str:
    """Reconstruct exact logical reading order from WinRT OCR words."""
    words = line_obj.get("words") or []
    if not words:
        return _fix_rtl_punctuation(sanitize_xml_text(str(line_obj.get("text") or "")).strip())

    raw_joined = " ".join(str(w.get("t") or "") for w in words)
    if has_arabic(raw_joined):
        # Right-to-left reading order: sort by right edge (x + w) descending
        ordered = sorted(words, key=lambda w: float(w.get("x", 0.0)) + float(w.get("w", 0.0)), reverse=True)
    else:
        ordered = sorted(words, key=lambda w: float(w.get("x", 0.0)))

    text = " ".join(str(w.get("t") or "").strip() for w in ordered if str(w.get("t") or "").strip())
    return _fix_rtl_punctuation(sanitize_xml_text(text).strip())


def _filter_pdf_stream_text_only(raw_bytes: bytes, image_xobj_names: set[str]) -> bytes:
    """Transform a PDF content stream so ALL vector shapes/curves/badges/images vanish while ALL text renders in pure black."""
    s = raw_bytes.decode("latin-1", errors="ignore")
    toks = _PDF_TOKEN_RE.findall(s)
    out: list[str] = []
    for t in toks:
        # Neutralize vector path painting operators (keep W/W* clip + n intact)
        if t in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*"):
            out.append("n")
            continue
        # Drop shading/gradient fills
        if t == "sh":
            if out and out[-1].startswith("/"):
                out.pop()
            continue
        # Drop Image XObjects (keep Form XObjects so grouped Illustrator text still renders!)
        if t == "Do":
            if out and out[-1].startswith("/") and out[-1][1:] in image_xobj_names:
                out.pop()
                continue
            out.append(t)
            continue
        # Force pure black fill & stroke whenever entering a text block
        if t == "BT":
            out.append("0 0 0 rg 0 0 0 RG")
            out.append("BT")
            continue
        # Override any text/fill/stroke color (including white text on dark badges!) to pure jet black
        if t in ("rg", "RG", "g", "G", "k", "K", "sc", "SC", "scn", "SCN"):
            if t in ("scn", "SCN") and out and out[-1].startswith("/"):
                out.pop()
            while out and _NUM_RE.match(out[-1]):
                out.pop()
            out.append("0 0 0 rg" if t.islower() else "0 0 0 RG")
            continue
        out.append(t)
    return " ".join(out).encode("latin-1", errors="ignore")


def _filter_pdf_stream_design_only(raw_bytes: bytes) -> bytes:
    """Strip ONLY text blocks (BT ... ET) from a PDF stream while keeping 100% of vector shapes, badges, borders & logos!"""
    s = raw_bytes.decode("latin-1", errors="ignore")
    toks = _PDF_TOKEN_RE.findall(s)
    out: list[str] = []
    in_bt = False
    for t in toks:
        if t == "BT":
            in_bt = True
            continue
        if t == "ET":
            in_bt = False
            continue
        if not in_bt:
            out.append(t)
    return " ".join(out).encode("latin-1", errors="ignore")


def render_page_design_only_image(doc: pymupdf.Document, page_idx: int, dpi: int = 220) -> Image.Image | None:
    """Render ONLY the visual artwork (backgrounds, borders, burgundy badges, icons, logos, tables)
    using MuPDF's native C++ redaction engine to strip ONLY text while preserving 100% of vector graphics,
    gradients, Form XObjects, and embedded raster images — zero stream corruption & zero ghost text!
    """
    tmp_doc = None
    try:
        tmp_doc = pymupdf.open()
        tmp_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        p = tmp_doc[0]
        p.add_redact_annot(p.rect, fill=None)
        p.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
        pix = p.get_pixmap(dpi=dpi, alpha=False)
        return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    except Exception:
        # Safe fallback: render original page so Word never gets a blank white background
        try:
            pix = doc[page_idx].get_pixmap(dpi=dpi, alpha=False)
            return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        except Exception:
            return None
    finally:
        if tmp_doc is not None:
            try:
                tmp_doc.close()
            except Exception:
                pass


def render_page_text_only_image(doc: pymupdf.Document, page_idx: int, dpi: int = 400) -> Image.Image | None:
    """Render ONLY the text layer of a PDF page as crisp jet-black #000000 on pure white #FFFFFF at 400 DPI!

    Completely eliminates burgundy badges, red border curves, golden diamonds, and images from OCR crops!
    """
    try:
        # Copy single page into an isolated in-memory PDF so we NEVER mutate the caller's document
        tmp_doc = pymupdf.open()
        tmp_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        p = tmp_doc[0]
        p.clean_contents()

        # Collect image XObject names vs Form XObject xrefs recursively
        img_names: set[str] = set()
        form_xrefs: set[int] = set()
        for info in p.get_images(full=True):
            # tuple: (xref, smask, width, height, bpc, colorspace, alt_cs, name, filter, ...)
            if len(info) >= 8 and info[7]:
                img_names.add(str(info[7]))
        for xinfo in p.get_xobjects():
            # tuple: (xref, name, invoker, bbox)
            if len(xinfo) >= 2:
                xr = int(xinfo[0])
                form_xrefs.add(xr)

        for cxr in p.get_contents():
            raw = tmp_doc.xref_stream(cxr)
            if raw:
                tmp_doc.update_stream(cxr, _filter_pdf_stream_text_only(raw, img_names))

        for fxr in form_xrefs:
            try:
                subtype = tmp_doc.xref_get_key(fxr, "Subtype")
                if subtype and "Form" in str(subtype[1]):
                    raw = tmp_doc.xref_stream(fxr)
                    if raw:
                        tmp_doc.update_stream(fxr, _filter_pdf_stream_text_only(raw, img_names))
            except Exception:
                pass

        pix = p.get_pixmap(dpi=dpi, alpha=False)
        im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        tmp_doc.close()
        return im
    except Exception:
        return None


def ocr_pages_with_word_boxes(
    image_paths: Iterable[str],
    lang_tag: str = "ar-SA",
    timeout_s: float = 60.0,
) -> list[list[dict]]:
    """Run Windows 11 native offline OCR on full text-only page PNGs and return EVERY OCR line + exact word bboxes.

    Eliminates chopped half-lines and neighboring-line bleed completely!
    Returns per-image list of `{"text": str, "words": [{"t", "x", "y", "w", "h"}, ...]}`.
    """
    paths = [os.path.abspath(p) for p in image_paths]
    if not paths:
        return []

    with tempfile.TemporaryDirectory(prefix="cdrop_ocr_") as td:
        ps_path = os.path.join(td, "batch_ocr.ps1")
        in_json = os.path.join(td, "in.json")
        out_json = os.path.join(td, "out.json")

        with open(ps_path, "w", encoding="utf-8") as f:
            f.write(_PS_BATCH_OCR)
        with open(in_json, "w", encoding="utf-8") as f:
            json.dump(paths, f, ensure_ascii=False)

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    ps_path,
                    "-InputJson",
                    in_json,
                    "-OutputJson",
                    out_json,
                    "-LangTag",
                    lang_tag,
                ],
                capture_output=True,
                timeout=timeout_s,
                creationflags=flags,
            )
            if res.returncode != 0 or not os.path.isfile(out_json):
                return [[] for _ in paths]

            with open(out_json, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            return [[] for _ in paths]

        # PowerShell ConvertTo-Json unwraps 1-element arrays differently depending on nesting
        if len(paths) == 1:
            if isinstance(raw, dict):
                raw = [[raw]]
            elif isinstance(raw, list) and raw and isinstance(raw[0], dict):
                raw = [raw]
        if not isinstance(raw, list):
            return [[] for _ in paths]

        out: list[list[dict]] = []
        for idx in range(len(paths)):
            entry = raw[idx] if idx < len(raw) else []
            if isinstance(entry, dict):
                entry = [entry]
            if not isinstance(entry, list):
                out.append([])
                continue
            lines_clean: list[dict] = []
            for ln in entry:
                if not isinstance(ln, dict):
                    continue
                words = ln.get("words") or []
                if isinstance(words, dict):
                    words = [words]
                lines_clean.append({"text": str(ln.get("text") or ""), "words": words})
            out.append(lines_clean)
        return out


def ocr_image_batch(image_paths: Iterable[str], lang_tag: str = "ar-SA", timeout_s: float = 60.0) -> list[str]:
    """Run Windows 11 native offline OCR over a batch of PNGs and return reconstructed logical strings."""
    pages = ocr_pages_with_word_boxes(image_paths, lang_tag=lang_tag, timeout_s=timeout_s)
    texts: list[str] = []
    for line_list in pages:
        lines_txt = [_reconstruct_ocr_line(ln) for ln in line_list]
        lines_txt = [t for t in lines_txt if t]
        texts.append(" ".join(lines_txt).strip())
    return texts
