"""Arabic Text Normalization, Broken-CMap Detection, Pure Text-Only PDF Rendering, and Windows 11 Native Offline OCR Rescue.

Solves:
1. Broken PDF/AI /ToUnicode CMap fonts that yield control chars (\x01..\x1f -> '_x0018_') or PUA boxes.
2. Pure Text-Only PDF stream isolation (strips all vector borders, curves, badges & images and forces pure #000000 black text
   on #FFFFFF white at 400 DPI!) so colored badges & nearby curves NEVER pollute OCR!
3. Exact logical RTL Arabic word ordering (preserving embedded LTR multi-word English/number runs!) + balanced RTL punctuation repair.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unicodedata
from typing import Any, Iterable

import numpy as np
import pymupdf
from PIL import Image


_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_PRESENTATION_FORMS_RE = re.compile(r"[\uFB50-\uFDFF\uFE70-\uFEFF]")
# Strip XML-illegal controls, C1 controls, Private Use Area (\uE000-\uF8FF), replacement & nonchars (keep \u25A0/\u25A1 checkboxes intact!)
_JUNK_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F\uE000-\uF8FF\uFFFC-\uFFFF]")
_ESCAPED_HEX_RE = re.compile(r"_x[0-9A-Fa-f]{4}_")
_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")
_LTR_TOKEN_RE = re.compile(r"[A-Za-z0-9\u0660-\u0669]")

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
[Windows.Graphics.Imaging.BitmapTransform, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapInterpolationMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.ExifOrientationMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.ColorManagementMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null

$engine = $null
$usedLang = ""
if ($LangTag) {
    try {
        $lang = [Windows.Globalization.Language]::new($LangTag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($null -ne $engine) { $usedLang = $lang.LanguageTag }
        }
    } catch {}
}
if ($null -eq $engine) {
    foreach ($l in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
        if ($l.LanguageTag -like 'ar*') {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l)
            if ($null -ne $engine) { $usedLang = $l.LanguageTag; break }
        }
    }
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -ne $engine) { $usedLang = $engine.RecognizerLanguage.LanguageTag }
}

$maxDim = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
if ($maxDim -le 0 -or $maxDim -gt 2400) { $maxDim = 2400 }

$paths = Get-Content -LiteralPath $InputJson -Raw -Encoding UTF8 | ConvertFrom-Json
if ($paths -is [string]) { $paths = @($paths) }

$results = @()
foreach ($p in $paths) {
    $lineList = @()
    try {
        if ($null -ne $engine -and (Test-Path -LiteralPath $p)) {
            $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
            $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
            $bmp = $null
            try {
                $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
                $origW = [double]$decoder.PixelWidth
                $origH = [double]$decoder.PixelHeight
                $scaleBackX = 1.0
                $scaleBackY = 1.0
                if ($origW -gt $maxDim -or $origH -gt $maxDim) {
                    $ratio = [Math]::Min($maxDim / $origW, $maxDim / $origH)
                    $tw = [uint32][Math]::Max(1, [Math]::Round($origW * $ratio))
                    $th = [uint32][Math]::Max(1, [Math]::Round($origH * $ratio))
                    $tr = [Windows.Graphics.Imaging.BitmapTransform]::new()
                    $tr.ScaledWidth = $tw
                    $tr.ScaledHeight = $th
                    $tr.InterpolationMode = [Windows.Graphics.Imaging.BitmapInterpolationMode]::Fant
                    $bmp = Await ($decoder.GetSoftwareBitmapAsync(
                        $decoder.BitmapPixelFormat,
                        $decoder.BitmapAlphaMode,
                        $tr,
                        [Windows.Graphics.Imaging.ExifOrientationMode]::IgnoreExifOrientation,
                        [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage
                    )) ([Windows.Graphics.Imaging.SoftwareBitmap])
                    $scaleBackX = $origW / [double]$tw
                    $scaleBackY = $origH / [double]$th
                } else {
                    $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
                }
                $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
                foreach ($ln in $res.Lines) {
                    $words = @()
                    foreach ($w in $ln.Words) {
                        $words += [PSCustomObject]@{
                            t = $w.Text
                            x = [double]$w.BoundingRect.X * $scaleBackX
                            y = [double]$w.BoundingRect.Y * $scaleBackY
                            w = [double]$w.BoundingRect.Width * $scaleBackX
                            h = [double]$w.BoundingRect.Height * $scaleBackY
                        }
                    }
                    $lineList += [PSCustomObject]@{
                        text = $ln.Text
                        words = $words
                    }
                }
            } finally {
                if ($null -ne $bmp) { $bmp.Dispose() }
                $stream.Dispose()
            }
        }
    } catch {}
    $results += [PSCustomObject]@{ lines = $lineList }
}

$payload = [PSCustomObject]@{
    lang = $usedLang
    results = $results
}
$json = ConvertTo-Json -InputObject $payload -Depth 7 -Compress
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
        # Reverse visual-LTR Presentation-Form string while keeping Latin & Arabic-Indic numbers intact
        ltr_pat = r"([A-Za-z0-9\u0660-\u0669]+(?:[./:-][A-Za-z0-9\u0660-\u0669]+)*)"
        parts = re.split(ltr_pat, text)
        rev_parts: list[str] = []
        flip_map = str.maketrans("()[]{}<>", ")(][}{><")
        for part in reversed(parts):
            if not part:
                continue
            if re.fullmatch(r"[A-Za-z0-9\u0660-\u0669]+(?:[./:-][A-Za-z0-9\u0660-\u0669]+)*", part):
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
    cleaned = re.sub(r"[\u200E\u200F\u202A-\u202E\u2066-\u2069\uFEFF]", "", cleaned)
    return cleaned


def _fix_arabic_indic_digit_lookalikes(text: str) -> str:
    """Repair geometric Arabic-Indic digit OCR confusions when directly adjacent to Arabic-Indic digits (٠-٩)."""
    if not text or not re.search(r"[\u0660-\u0669]", text):
        return text

    lookalike_map = str.maketrans({
        "I": "\u0661",
        "l": "\u0661",
        "|": "\u0661",
        "A": "\u0668",
        "Λ": "\u0668",
        "V": "\u0667",
        "v": "\u0667",
        "O": "\u0665",
        "o": "\u0665",
    })

    def _fix_token(m: re.Match) -> str:
        tok = m.group(0)
        if re.search(r"[\u0660-\u0669]", tok):
            return tok.translate(lookalike_map)
        return tok

    return re.sub(r"[Il|AΛVvOo\u0660-\u0669]{2,}", _fix_token, text)


# Only unambiguous geometric OCR confusions (never applied to clean digital PDFs!)
_ARABIC_OCR_TYPO_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)تعليه(?![\u0621-\u064A])"), r"\1تعليم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)التزاه(?![\u0621-\u064A])"), r"\1التزام"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)يسهه(?![\u0621-\u064A])"), r"\1يسهم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)تدعه(?![\u0621-\u064A])"), r"\1تدعم"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)تحفيزهه(?![\u0621-\u064A])"), r"\1تحفيزهم"),
    (re.compile(r"(?<![\u0621-\u064A])ختاه(?![\u0621-\u064A])"), "ختام"),
    (re.compile(r"(?<![\u0621-\u064A])مستداه(?![\u0621-\u064A])"), "مستدام"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)إيجايي(?![\u0621-\u064A])"), r"\1إيجابي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)ايجايي(?![\u0621-\u064A])"), r"\1إيجابي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)دجات(?![\u0621-\u064A])"), r"\1درجات"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)تقدي(?![\u0621-\u064A])"), r"\1تقدير"),
    (re.compile(r"(?<![\u0621-\u064A])راهدا(?![\u0621-\u064A])"), "رافداً"),
    (re.compile(r"(?<![\u0621-\u064A])بينة(?=\s+(?:تعليمية|محفزة|مدرسية|آمنة|إيجابية))"), "بيئة"),
    (re.compile(r"(?<![\u0621-\u064A])ربسالي(?![\u0621-\u064A])"), "رسالتي"),
    (re.compile(r"(?<![\u0621-\u064A])(?:رؤيي|رفيي)(?![\u0621-\u064A])"), "رؤيتي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)تمين(?![\u0621-\u064A])"), r"\1تميز"),
    (re.compile(r"(?<![\u0621-\u064A])(?:منسولي|منسويي)(?![\u0621-\u064A])"), "منسوبي"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)تحفين(?![\u0621-\u064A])"), r"\1تحفيز"),
    (re.compile(r"(?<![\u0621-\u064A])(و?)توتيق(?![\u0621-\u064A])"), r"\1توثيق"),
    (re.compile(r"(?<![\u0621-\u064A])مهاه(?=\s+لجنة)"), "مهام"),
    (re.compile(r"(?<![\u0621-\u064A])(و?(?:ال)?)طلايي(?![\u0621-\u064A])"), r"\1طلابي"),
    (re.compile(r"(?<![\u0621-\u064A])قياه(?=\s+الطالبة)"), "قيام"),
    (re.compile(r"(?<![\u0621-\u064A])الايجابيي(?![\u0621-\u064A])"), "الإيجابي"),
    (re.compile(r"»(?=\s+و)"), "،"),
]


def _repair_arabic_ocr_typos(text: str) -> str:
    if not text or not has_arabic(text):
        return text
    for pat, repl in _ARABIC_OCR_TYPO_RULES:
        text = pat.sub(repl, text)
    return text


def _swap_inverted_pairs_balanced(text: str, open_ch: str, close_ch: str) -> str:
    """Fix ONLY truly inverted bracket pairs `)text(` where close_ch appears at nesting depth 0 before open_ch.
    Valid balanced pairs like `المادة (الأولى) والمادة (الثانية)` are NEVER touched!
    """
    if open_ch not in text or close_ch not in text:
        return text
    chars = list(text)
    depth = 0
    unmatched_close_idx: int | None = None
    for i, ch in enumerate(chars):
        if ch == open_ch:
            if depth == 0 and unmatched_close_idx is not None:
                # We saw a stray close_ch at depth 0, followed by open_ch -> swap that inverted pair!
                chars[unmatched_close_idx] = open_ch
                chars[i] = close_ch
                unmatched_close_idx = None
            else:
                depth += 1
        elif ch == close_ch:
            if depth > 0:
                depth -= 1
            elif unmatched_close_idx is None:
                unmatched_close_idx = i
    return "".join(chars)


# Word 2024 PDF exporter reverses specific Arabic ligatures in its ToUnicode CMap (zero false positives)
_WORD_PDF_LIGATURE_FIXES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?<![\u0621-\u064A])([وبفك]?)هللا(?![\u0621-\u064A])"), r"\1الله"),
    (re.compile(r"األ"), "الأ"),
    (re.compile(r"اإل"), "الإ"),
    (re.compile(r"اآل"), "الآ"),
    (re.compile(r"(?<![\u0621-\u064A])([وبفكل]?)اال(?=[\u0621-\u064A])"), r"\1الا"),
    # Alef Maksura (ى) is strictly word-final in Arabic, so ىل at word end is always reversed لى
    (re.compile(r"(?<=[\u0621-\u064A\u064B-\u065F])ىل(?![\u0621-\u064A])"), "لى"),
    # Standalone 'ال' (never a standalone word in Arabic) is Word's reversed 'لا', and 'ف ي' is split 'في'
    (re.compile(r"(?<![\u0621-\u064A])ال(?=\s+[\u0621-\u064A])"), "لا"),
    (re.compile(r"(?<![\u0621-\u064A])ف\s+ي(?![\u0621-\u064A])"), "في"),
]
_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_WORD_LEAD_RTL_PUNCT_RE = re.compile(r"^((?:\d+\.\s*)?)([.:،؛!؟])(?!\.)\s*(?=[\u0600-\u06FF])")


def _fix_word_pdf_arabic_artifacts(text: str) -> str:
    if not text or not has_arabic(text):
        return text
    for pat, repl in _WORD_PDF_LIGATURE_FIXES:
        text = pat.sub(repl, text)
    # Fix Word PDF visual-left leading punctuation after list numbers ('1. .النص' -> '1. النص.') or line start (':العنوان' -> 'العنوان:')
    s = text.strip()
    m = _WORD_LEAD_RTL_PUNCT_RE.match(s)
    if m:
        prefix, punct = m.group(1), m.group(2)
        rest = s[m.end() :].rstrip()
        if rest and rest[-1] not in ".:،؛!؟":
            s = f"{prefix}{rest}{punct}"
        elif rest:
            s = f"{prefix}{rest}"
    # Also clean stray '1..النص' (merged '1.' + '.النص')
    s = re.sub(r"^(\d+\.)\s*\.(?!\.)\s*(?=[\u0600-\u06FF])", r"\1 ", s)
    # Clean stray mid-line Word-split period directly before Arabic letter ('التنظيم.والانضباط' -> 'التنظيم والانضباط')
    s = re.sub(r"(?<=[\u0621-\u064A\u064B-\u065F])\.(?=[\u0621-\u064A])", " ", s)
    return s


def build_docx_arabic_fix_map(docx_path: str) -> dict[str, str]:
    """Build {word_pdf_corrupted_token: exact_ground_truth_docx_word} for Word's Lam-Alef PDF CMap flips."""
    fix_map: dict[str, str] = {}
    if not docx_path or not os.path.isfile(docx_path):
        return fix_map
    try:
        from docx import Document as DocxDocument

        doc = DocxDocument(docx_path)
        all_texts: list[str] = []
        for p in doc.paragraphs:
            if p.text:
                all_texts.append(p.text)
        for tbl in doc.tables:
            for row in tbl.rows:
                for cell in row.cells:
                    if cell.text:
                        all_texts.append(cell.text)

        real_words: set[str] = set()
        candidates: list[tuple[str, str]] = []
        pairs = (("لا", "ال"), ("لأ", "أل"), ("لإ", "إل"), ("لآ", "آل"), ("لى", "ىل"))
        for chunk in all_texts:
            if not has_arabic(chunk):
                continue
            for w in re.findall(r"[\u0621-\u064A\u064B-\u065F\u0670]{3,}", chunk):
                plain = _ARABIC_DIACRITICS_RE.sub("", w)
                if len(plain) < 3:
                    continue
                real_words.add(plain)
                # Generate BOTH individual-ligature flips AND combined flip (handles words like الأخلاقي -> الأخالقي!)
                variants: set[str] = set()
                full_sw = plain
                for a, b in pairs:
                    if a in plain:
                        variants.add(plain.replace(a, b))
                        full_sw = full_sw.replace(a, b)
                if full_sw != plain:
                    variants.add(full_sw)
                for bad in variants:
                    if bad != plain:
                        candidates.append((bad, plain))

        for bad, good in candidates:
            if bad not in real_words and bad not in fix_map:
                fix_map[bad] = good
    except Exception:
        pass
    return fix_map


def apply_docx_arabic_fix_map(text: str, fix_map: dict[str, str] | None) -> str:
    if not text or not fix_map or not has_arabic(text):
        return text

    def _repl(m: re.Match) -> str:
        raw = m.group(0)
        plain = _ARABIC_DIACRITICS_RE.sub("", raw)
        fixed = fix_map.get(plain)
        return fixed if fixed else raw

    return re.sub(r"[\u0621-\u064A\u064B-\u065F\u0670]{3,}", _repl, text)


def clean_digital_arabic_text(text: str) -> str:
    """Clean digital PDF/Office Arabic text without applying destructive OCR typo substitutions."""
    if not text:
        return ""
    text = sanitize_xml_text(text)
    if not has_arabic(text):
        return re.sub(r"\s{2,}", " ", text).strip()
    text = _fix_word_pdf_arabic_artifacts(text)
    text = _swap_inverted_pairs_balanced(text, "(", ")")
    text = _swap_inverted_pairs_balanced(text, "[", "]")
    text = re.sub(r"\(\s+([^()]+?)\s+\)", r"(\1)", text)
    text = re.sub(r"\(\s+([^()]+?)\)", r"(\1)", text)
    text = re.sub(r"\(([^()]+?)\s+\)", r"(\1)", text)
    text = re.sub(r"\s+([،؛:.!؟])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def _fix_rtl_punctuation(text: str, is_ocr: bool = True) -> str:
    """Fix mirrored brackets/parentheses, Arabic-Indic digit lookalikes & OCR confusions safely."""
    if not text or not has_arabic(text):
        return text
    if is_ocr:
        text = _fix_arabic_indic_digit_lookalikes(text)
        text = _repair_arabic_ocr_typos(text)
    # Stack-balanced swap ONLY repairs truly inverted `)word(` pairs; never corrupts `(a) و (b)`!
    text = _swap_inverted_pairs_balanced(text, "(", ")")
    text = _swap_inverted_pairs_balanced(text, "[", "]")
    # Clean stray inner spaces inside parentheses
    text = re.sub(r"\(\s+([^()]+?)\s+\)", r"(\1)", text)
    text = re.sub(r"\(\s+([^()]+?)\)", r"(\1)", text)
    text = re.sub(r"\(([^()]+?)\s+\)", r"(\1)", text)
    text = re.sub(r"\s+([،؛:.!؟])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def _word_x0(w: dict) -> float:
    if "x0" in w:
        return float(w["x0"])
    return float(w.get("x", 0.0))


def _word_x1(w: dict) -> float:
    if "x1" in w:
        return float(w["x1"])
    return float(w.get("x", 0.0)) + float(w.get("w", 0.0))


def _word_text(w: dict) -> str:
    return str(w.get("t") if "t" in w else w.get("text", "")).strip()


def _is_pure_ltr_word(txt: str) -> bool:
    if not txt or has_arabic(txt):
        return False
    return bool(_LTR_TOKEN_RE.search(txt))


def order_bidi_words(words: list[dict], line_is_rtl: bool | None = None) -> list[dict]:
    """Order visually-positioned words/spans into true Unicode logical reading order.

    On RTL (Arabic) lines: orders visual segments right-to-left overall, while preserving any contiguous
    run of pure LTR words (Latin phrases/numbers like `CIPHER PRO STUDIO`) in left-to-right order!
    """
    if not words or len(words) <= 1:
        return list(words or [])

    if line_is_rtl is None:
        joined = " ".join(_word_text(w) for w in words)
        line_is_rtl = has_arabic(joined)

    if not line_is_rtl:
        return sorted(words, key=_word_x0)

    # Sort visually right-to-left first, then reverse contiguous pure-LTR runs (and neutral punctuation between LTR words)
    rtl_sorted = sorted(words, key=_word_x1, reverse=True)
    out: list[dict] = []
    i = 0
    n = len(rtl_sorted)
    while i < n:
        txt = _word_text(rtl_sorted[i])
        if _is_pure_ltr_word(txt):
            j = i + 1
            while j < n:
                nxt = _word_text(rtl_sorted[j])
                if _is_pure_ltr_word(nxt):
                    j += 1
                elif (
                    not has_arabic(nxt)
                    and j + 1 < n
                    and _is_pure_ltr_word(_word_text(rtl_sorted[j + 1]))
                ):
                    # Keep neutral separator ('-', '/', '&', ':') bound inside the LTR phrase
                    j += 1
                else:
                    break
            # Re-order that LTR phrase strictly left-to-right!
            ltr_run = sorted(rtl_sorted[i:j], key=_word_x0)
            out.extend(ltr_run)
            i = j
        else:
            out.append(rtl_sorted[i])
            i += 1
    return out


def _reconstruct_ocr_line(line_obj: dict) -> str:
    """Reconstruct exact logical reading order from WinRT OCR words (preserving embedded English phrases!)."""
    words = line_obj.get("words") or []
    if not words:
        return _fix_rtl_punctuation(sanitize_xml_text(str(line_obj.get("text") or "")).strip(), is_ocr=True)

    ordered = order_bidi_words(words)
    text = " ".join(_word_text(w) for w in ordered if _word_text(w))
    return _fix_rtl_punctuation(sanitize_xml_text(text).strip(), is_ocr=True)


def _tokenize_pdf_stream(s: str) -> list[str]:
    """Tokenizer that safely skips `%` comments, preserves nested `(a (b))` strings, and skips inline `BI..ID..EI` images."""
    toks: list[str] = []
    n = len(s)
    i = 0
    while i < n:
        c = s[i]
        if c in " \t\r\n\x0c\x00":
            i += 1
            continue
        if c == "%":
            nl = s.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if c == "(":
            start = i
            i += 1
            depth = 1
            while i < n and depth > 0:
                ch = s[i]
                if ch == "\\":
                    i += 2
                    continue
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                i += 1
            toks.append(s[start:i])
            continue
        if c == "<":
            if i + 1 < n and s[i + 1] == "<":
                toks.append("<<")
                i += 2
            else:
                end = s.find(">", i + 1)
                if end < 0:
                    toks.append(s[i:])
                    break
                toks.append(s[i : end + 1])
                i = end + 1
            continue
        if c == ">":
            if i + 1 < n and s[i + 1] == ">":
                toks.append(">>")
                i += 2
            else:
                i += 1
            continue
        if c in "[]":
            toks.append(c)
            i += 1
            continue
        if c == "/":
            start = i
            i += 1
            while i < n and s[i] not in " \t\r\n\x0c\x00/<>[]()%":
                i += 1
            toks.append(s[start:i])
            continue
        start = i
        while i < n and s[i] not in " \t\r\n\x0c\x00/<>[]()%":
            i += 1
        tok = s[start:i]
        if tok == "BI":
            # Skip binary inline image cleanly until `EI` surrounded by whitespace
            ei_m = re.search(r"[\s\x00]EI(?:[\s\x00]|$)", s[i:])
            if ei_m:
                i += ei_m.end()
            else:
                break
            continue
        toks.append(tok)
    return toks


def _filter_pdf_stream_text_only(raw_bytes: bytes, image_xobj_names: set[str]) -> bytes:
    """Transform a PDF content stream so ALL vector shapes/curves/badges/images vanish while ALL text renders in pure black."""
    s = raw_bytes.decode("latin-1", errors="ignore")
    toks = _tokenize_pdf_stream(s)
    out: list[str] = []
    for t in toks:
        if t in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*"):
            out.append("n")
            continue
        if t == "sh":
            if out and out[-1].startswith("/"):
                out.pop()
            continue
        if t == "Do":
            if out and out[-1].startswith("/") and out[-1][1:] in image_xobj_names:
                out.pop()
                continue
            out.append(t)
            continue
        if t == "Tr":
            # Skip invisible OCR text (3 Tr) by keeping 3 Tr; convert stroked/fill-clipped text to fill (0 Tr)
            if out and _NUM_RE.match(out[-1]) and out[-1] in ("1", "2", "4", "5", "6"):
                out[-1] = "0"
            out.append(t)
            continue
        if t == "BT":
            out.append("0 0 0 rg 0 0 0 RG")
            out.append("BT")
            continue
        if t in ("rg", "RG", "g", "G", "k", "K", "sc", "SC", "scn", "SCN"):
            if t in ("scn", "SCN") and out and out[-1].startswith("/"):
                out.pop()
            while out and _NUM_RE.match(out[-1]):
                out.pop()
            out.append("0 0 0 rg" if t.islower() else "0 0 0 RG")
            continue
        out.append(t)
    return " ".join(out).encode("latin-1", errors="ignore")


def render_page_design_only_image(doc: pymupdf.Document, page_idx: int, dpi: int = 220) -> Image.Image | None:
    """Render ONLY the visual artwork (backgrounds, borders, badges, icons, logos, tables)
    using MuPDF's native C++ redaction engine to strip ONLY text while preserving 100% of vector graphics,
    gradients, Form XObjects, and embedded raster images.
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


def _collect_nested_xobjects(tmp_doc: pymupdf.Document, page: pymupdf.Page) -> tuple[set[str], set[int]]:
    """Recursively collect ALL image XObject names and nested Form XObject xrefs reachable from `page`."""
    img_names: set[str] = set()
    form_xrefs: set[int] = set()
    for info in page.get_images(full=True) or []:
        if len(info) >= 8 and info[7]:
            img_names.add(str(info[7]))
    queue: list[int] = []
    for xinfo in page.get_xobjects() or []:
        if len(xinfo) >= 2:
            xr = int(xinfo[0])
            if xr > 0 and xr not in form_xrefs:
                form_xrefs.add(xr)
                queue.append(xr)

    visited = set(form_xrefs)
    while queue:
        fxr = queue.pop()
        try:
            res_key = tmp_doc.xref_get_key(fxr, "Resources/XObject")
            if res_key[0] == "xref":
                xdict_str = tmp_doc.xref_object(int(res_key[1].split()[0]), compressed=False)
            elif res_key[0] == "dict":
                xdict_str = res_key[1] or ""
            else:
                continue
            for m in re.finditer(r"/([^\s/<>\[\]()]+)\s+(\d+)\s+0\s+R", xdict_str):
                xname, child_xr = m.group(1), int(m.group(2))
                st = tmp_doc.xref_get_key(child_xr, "Subtype")
                st_val = str(st[1] if st else "")
                if "Image" in st_val:
                    img_names.add(xname)
                elif "Form" in st_val and child_xr not in visited:
                    visited.add(child_xr)
                    form_xrefs.add(child_xr)
                    queue.append(child_xr)
        except Exception:
            continue
    return img_names, form_xrefs


def render_page_text_only_image(doc: pymupdf.Document, page_idx: int, dpi: int = 400) -> Image.Image | None:
    """Render ONLY the text layer of a PDF page as crisp jet-black #000000 on pure white #FFFFFF at 400 DPI!"""
    tmp_doc = None
    try:
        tmp_doc = pymupdf.open()
        tmp_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        p = tmp_doc[0]
        p.clean_contents()

        img_names, form_xrefs = _collect_nested_xobjects(tmp_doc, p)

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
        return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    except Exception:
        return None
    finally:
        if tmp_doc is not None:
            try:
                tmp_doc.close()
            except Exception:
                pass


def ocr_pages_with_word_boxes(
    image_paths: Iterable[str],
    lang_tag: str = "ar-SA",
    timeout_s: float | None = None,
) -> list[list[dict]]:
    """Run Windows 11 native offline OCR on PNGs and return EVERY OCR line + exact word bboxes.

    Handles WinRT MaxImageDimension automatically (both width and height), wraps JSON cleanly,
    and scales subprocess timeout dynamically with batch size.
    """
    paths = [os.path.abspath(p) for p in image_paths]
    if not paths:
        return []

    eff_timeout = float(timeout_s) if timeout_s is not None else max(60.0, 25.0 + 2.0 * len(paths))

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
                timeout=eff_timeout,
                creationflags=flags,
            )
            if res.returncode != 0 or not os.path.isfile(out_json):
                return [[] for _ in paths]

            with open(out_json, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except Exception:
            return [[] for _ in paths]

        raw = payload.get("results") if isinstance(payload, dict) else payload
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            return [[] for _ in paths]

        out: list[list[dict]] = []
        for idx in range(len(paths)):
            entry = raw[idx] if idx < len(raw) else []
            if isinstance(entry, dict) and "lines" in entry:
                entry = entry["lines"]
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


def ocr_image_batch(
    image_paths: Iterable[str],
    lang_tag: str = "ar-SA",
    timeout_s: float | None = None,
    line_sep: str = "\n",
) -> list[str]:
    """Run Windows 11 native offline OCR over a batch of PNGs and return reconstructed logical strings."""
    pages = ocr_pages_with_word_boxes(image_paths, lang_tag=lang_tag, timeout_s=timeout_s)
    texts: list[str] = []
    for line_list in pages:
        lines_txt = [_reconstruct_ocr_line(ln) for ln in line_list]
        lines_txt = [t for t in lines_txt if t]
        texts.append(line_sep.join(lines_txt).strip())
    return texts


def _find_safe_slice_cuts(im_rgb: Image.Image, max_strip_h: int = 1800) -> list[tuple[int, int]]:
    """Split a tall image into strips `<= max_strip_h` strictly along quiet horizontal rows so NO text line is cut in half."""
    h = im_rgb.height
    if h <= max_strip_h:
        return [(0, h)]
    gray = np.array(im_rgb.convert("L"), dtype=np.float32)
    # Row variance / horizontal edge energy: quiet uniform rows have minimal row gradient
    row_energy = np.mean(np.abs(np.diff(gray, axis=1)), axis=1)
    cuts: list[tuple[int, int]] = []
    y0 = 0
    while y0 < h:
        if h - y0 <= max_strip_h:
            cuts.append((y0, h))
            break
        search_lo = y0 + int(max_strip_h * 0.68)
        search_hi = min(h - 1, y0 + max_strip_h)
        best_y = search_lo + int(np.argmin(row_energy[search_lo:search_hi]))
        if best_y <= y0 + 200:
            best_y = search_hi
        cuts.append((y0, best_y))
        y0 = best_y
    return cuts


def ocr_image_bilingual_lines(
    im_or_path: str | Image.Image,
    max_strip_h: int = 1800,
) -> list[dict[str, Any]]:
    """Gap-sliced bilingual (Arabic + English) WinRT OCR returning exact word boxes and logical BiDi lines."""
    if isinstance(im_or_path, str):
        with Image.open(im_or_path) as raw_im:
            im_rgb = raw_im.convert("RGB")
    else:
        im_rgb = im_or_path.convert("RGB")

    strips = _find_safe_slice_cuts(im_rgb, max_strip_h=max_strip_h)
    with tempfile.TemporaryDirectory(prefix="cdrop_biocr_") as td:
        strip_paths: list[str] = []
        for idx, (y0, y1) in enumerate(strips):
            sp = os.path.join(td, f"s_{idx}.png")
            im_rgb.crop((0, y0, im_rgb.width, y1)).save(sp, format="PNG")
            strip_paths.append(sp)

        ar_res = ocr_pages_with_word_boxes(strip_paths, lang_tag="ar-SA")
        # Check whether an English pass is also needed (low Arabic ratio overall)
        all_ar_txt = " ".join(
            str(ln.get("text") or "") for lines in ar_res for ln in lines
        )
        ar_chars = sum(1 for ch in all_ar_txt if "\u0600" <= ch <= "\u06FF")
        alpha_chars = sum(1 for ch in all_ar_txt if ch.isalpha())
        need_en = (alpha_chars == 0) or (ar_chars / max(1, alpha_chars) < 0.25)
        en_res = ocr_pages_with_word_boxes(strip_paths, lang_tag="en-US") if need_en else None

        chosen_per_strip = ar_res
        if en_res is not None:
            chosen_per_strip = []
            for ar_lns, en_lns in zip(ar_res, en_res):
                ar_t = " ".join(str(x.get("text") or "") for x in ar_lns)
                en_t = " ".join(str(x.get("text") or "") for x in en_lns)
                n_ar = sum(1 for ch in ar_t if "\u0600" <= ch <= "\u06FF")
                n_en = sum(1 for ch in en_t if "a" <= ch.lower() <= "z")
                chosen_per_strip.append(en_lns if (n_ar < 3 and n_en > n_ar) else ar_lns)

        out_lines: list[dict[str, Any]] = []
        for (y0, _y1), line_list in zip(strips, chosen_per_strip):
            for ln in line_list:
                raw_words = ln.get("words") or []
                shifted_words: list[dict[str, Any]] = []
                for w in raw_words:
                    wt = sanitize_xml_text(str(w.get("t") or "")).strip()
                    if not wt:
                        continue
                    shifted_words.append({
                        "t": wt,
                        "x": float(w.get("x", 0.0)),
                        "y": float(w.get("y", 0.0)) + float(y0),
                        "w": float(w.get("w", 0.0)),
                        "h": float(w.get("h", 0.0)),
                    })
                if not shifted_words:
                    continue
                ordered = order_bidi_words(shifted_words)
                txt = " ".join(w["t"] for w in ordered)
                is_rtl = has_arabic(txt)
                txt = _fix_rtl_punctuation(txt, is_ocr=True) if is_rtl else re.sub(r"\s{2,}", " ", txt).strip()
                if not txt:
                    continue
                bx0 = min(w["x"] for w in shifted_words)
                by0 = min(w["y"] for w in shifted_words)
                bx1 = max(w["x"] + w["w"] for w in shifted_words)
                by1 = max(w["y"] + w["h"] for w in shifted_words)
                out_lines.append({
                    "text": txt,
                    "words": ordered,
                    "bbox_px": (bx0, by0, bx1, by1),
                    "is_rtl": is_rtl,
                })
        return out_lines
