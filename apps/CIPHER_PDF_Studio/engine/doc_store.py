"""Thread-safe multi-document PDF store with virtual page plan, Undo/Redo, Preflight metadata, and LRU render cache."""

from __future__ import annotations

from collections import OrderedDict
import concurrent.futures
from dataclasses import dataclass, field
import os
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple

import pymupdf

from .units import (
    PT_PER_CM,
    PT_PER_MM,
    get_page_visual_boxes,
    parse_range_list,
    resolve_page_indices,
    resolve_single_page_expr,
)

MAX_UNDO_STATES = 25
MAX_CACHE_ENTRIES = 1200
MAX_CACHE_BYTES = 256 * 1024 * 1024
MAX_TEMP_FILES = 30
HANDLE_POOL_SIZE = min(8, max(4, os.cpu_count() or 4))


@dataclass(frozen=True)
class PageSpec:
    key: str
    src_id: str
    src_page: int
    rot_delta: int = 0
    meta: Dict = field(default_factory=dict)


@dataclass
class OpenDocument:
    doc_id: str
    name: str
    pdf_bytes: bytes
    source_path: Optional[str] = None
    dirty: bool = False
    revision: int = 1
    _bytes_rev: int = 1
    page_count: int = 0
    sources: Dict[str, bytes] = field(default_factory=dict)
    _next_src_seq: int = 1
    page_plan: List[PageSpec] = field(default_factory=list)
    page_keys: List[str] = field(default_factory=list)
    _key_index: Dict[str, int] = field(default_factory=dict, repr=False)
    _next_page_key_seq: int = 1
    colorspaces: List[str] = field(default_factory=lambda: ["Vector/RGB"])
    closed: bool = False
    undo_stack: List[Tuple[Dict[str, bytes], List[PageSpec], str, List[str], Optional[bytes]]] = field(default_factory=list)
    redo_stack: List[Tuple[Dict[str, bytes], List[PageSpec], str, List[str], Optional[bytes]]] = field(default_factory=list)
    origin_doc_id: Optional[str] = None
    origin_action_label: str = ""
    origin_group_ids: List[str] = field(default_factory=list)
    origin_source_bytes: Optional[bytes] = None
    origin_source_name: str = ""
    derived_redo_stack: List[Dict] = field(default_factory=list)
    _src_pools: Dict[str, List[pymupdf.Document]] = field(default_factory=dict, repr=False)
    _pool_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)


def _rect_to_list(r: pymupdf.Rect) -> List[float]:
    return [round(float(r.x0), 2), round(float(r.y0), 2), round(float(r.x1), 2), round(float(r.y1), 2)]


def _inspect_single_page(pg: pymupdf.Page, page_num_1based: int = 1) -> Dict:
    vr = pg.rect
    mb = pg.mediabox
    vbox = get_page_visual_boxes(pg)
    return {
        "page": page_num_1based,
        "width_pt": round(float(vr.width), 2),
        "height_pt": round(float(vr.height), 2),
        "width_cm": round(float(vr.width) / PT_PER_CM, 2),
        "height_cm": round(float(vr.height) / PT_PER_CM, 2),
        "width_mm": round(float(vr.width) / PT_PER_MM, 1),
        "height_mm": round(float(vr.height) / PT_PER_MM, 1),
        "rotation": int(pg.rotation) % 360,
        "mediabox": _rect_to_list(mb),
        "cropbox": [round(v, 2) for v in vbox["crop_vis"]],
        "trimbox": [round(v, 2) for v in vbox["trim_vis"]],
        "bleedbox": [round(v, 2) for v in vbox["bleed_vis"]],
        "has_bleed": vbox["has_bleed"],
        "bleed_margins_pt": vbox["bleed_margins_pt"],
    }


def _inspect_opened_doc(doc: pymupdf.Document) -> Dict:
    """Extract per-page sizes, trim/bleed boxes, and document colorspace summary from an open PyMuPDF doc."""
    pages_info: List[Dict] = []
    colorspaces = set()
    page_count = len(doc)
    for idx in range(page_count):
        pg = doc[idx]
        pages_info.append(_inspect_single_page(pg, idx + 1))
        if idx < 8:
            try:
                for img in pg.get_images(full=True):
                    cs_name = str(img[5] or "")
                    if "CMYK" in cs_name:
                        colorspaces.add("CMYK")
                    elif "RGB" in cs_name:
                        colorspaces.add("RGB")
                    elif "Gray" in cs_name:
                        colorspaces.add("Gray")
            except Exception:
                pass
        if idx < 4:
            try:
                cs_key = doc.xref_get_key(pg.xref, "Resources/ColorSpace")
                cs_str = ""
                if cs_key[0] == "xref":
                    cs_xref = int(cs_key[1].split()[0])
                    cs_str = doc.xref_object(cs_xref, compressed=True)
                elif cs_key[0] == "dict":
                    cs_str = cs_key[1] or ""
                if cs_str:
                    if "Separation" in cs_str or "DeviceN" in cs_str:
                        colorspaces.add("Spot/Pantone")
                    elif "CMYK" in cs_str:
                        colorspaces.add("CMYK")
            except Exception:
                pass
            try:
                raw = pg.read_contents()
                if b" k\n" in raw or b" K\n" in raw or b" k " in raw or b" K " in raw:
                    colorspaces.add("CMYK")
                if b" rg\n" in raw or b" RG\n" in raw or b" rg " in raw or b" RG " in raw:
                    colorspaces.add("RGB")
            except Exception:
                pass

    return {
        "page_count": len(pages_info),
        "pages": pages_info,
        "colorspaces": sorted(colorspaces) if colorspaces else ["Vector/RGB"],
        "has_any_bleed": any(p["has_bleed"] for p in pages_info),
    }


def inspect_pdf_preflight(pdf_bytes: bytes, pm_doc: Optional[pymupdf.Document] = None) -> Dict:
    """Extract per-page sizes, trim/bleed boxes, and document colorspace summary without modifying the PDF."""
    if pm_doc is not None:
        return _inspect_opened_doc(pm_doc)
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return _inspect_opened_doc(doc)


def _contiguous_runs(idxs: List[int]) -> List[Tuple[int, int]]:
    if not idxs:
        return []
    runs: List[Tuple[int, int]] = []
    s = e = idxs[0]
    for v in idxs[1:]:
        if v == e + 1:
            e = v
        else:
            runs.append((s, e))
            s = e = v
    runs.append((s, e))
    return runs


def _materialize_plan(sources: Dict[str, bytes], plan: List[PageSpec]) -> bytes:
    """Build a lossless, clean PDF from immutable source buffers and a virtual PageSpec list."""
    if not plan:
        raise ValueError("لا يمكن ترك المستند بدون صفحات.")

    # Fast path: single dominant source with unique page indices preserves shared PDF XObjects cleanly.
    counts: Dict[str, int] = {}
    for sp in plan:
        counts[sp.src_id] = counts.get(sp.src_id, 0) + 1
    base_id = max(counts.items(), key=lambda kv: kv[1])[0]
    base_pages = [sp.src_page for sp in plan if sp.src_id == base_id]
    can_use_base_inplace = len(base_pages) > 0 and len(base_pages) == len(set(base_pages))

    opened: Dict[str, pymupdf.Document] = {}
    try:
        if can_use_base_inplace:
            base_doc = pymupdf.open(stream=sources[base_id], filetype="pdf")
            opened[base_id] = base_doc
            if base_pages != list(range(len(base_doc))):
                base_doc.select(base_pages)

            i = 0
            n_plan = len(plan)
            while i < n_plan:
                if plan[i].src_id == base_id:
                    i += 1
                    continue
                sid = plan[i].src_id
                if sid not in opened:
                    opened[sid] = pymupdf.open(stream=sources[sid], filetype="pdf")
                other_doc = opened[sid]
                r0 = r1 = plan[i].src_page
                pos = i
                i += 1
                while i < n_plan and plan[i].src_id == sid and plan[i].src_page == r1 + 1:
                    r1 = plan[i].src_page
                    i += 1
                base_doc.insert_pdf(other_doc, from_page=r0, to_page=r1, start_at=pos)

            for idx, sp in enumerate(plan):
                rd = sp.rot_delta % 360
                if rd:
                    pg = base_doc[idx]
                    pg.set_rotation((int(pg.rotation) + rd) % 360)
            return base_doc.tobytes(garbage=1)

        out_doc = pymupdf.open()
        try:
            i = 0
            n_plan = len(plan)
            while i < n_plan:
                sid = plan[i].src_id
                if sid not in opened:
                    opened[sid] = pymupdf.open(stream=sources[sid], filetype="pdf")
                r0 = r1 = plan[i].src_page
                i += 1
                while i < n_plan and plan[i].src_id == sid and plan[i].src_page == r1 + 1:
                    r1 = plan[i].src_page
                    i += 1
                out_doc.insert_pdf(opened[sid], from_page=r0, to_page=r1)

            for idx, sp in enumerate(plan):
                rd = sp.rot_delta % 360
                if rd:
                    pg = out_doc[idx]
                    pg.set_rotation((int(pg.rotation) + rd) % 360)
            return out_doc.tobytes(garbage=1)
        finally:
            out_doc.close()
    finally:
        for pm in opened.values():
            try:
                pm.close()
            except Exception:
                pass


def _win_long_path(path: str) -> str:
    """Add Windows extended-length prefix when path nears MAX_PATH so deep Arabic/OneDrive paths always open."""
    if os.name != "nt" or not path:
        return path
    abs_p = os.path.abspath(path)
    if abs_p.startswith("\\\\?\\") or len(abs_p) < 240:
        return abs_p
    if abs_p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_p[2:]
    return "\\\\?\\" + abs_p


def _read_file_bytes_with_retry(path: str, retries: int = 5) -> bytes:
    """Read file bytes with brief retries for transient locks (WhatsApp/Chrome/Defender/OneDrive on double-click)."""
    read_p = _win_long_path(path)
    last_err: Optional[Exception] = None
    for attempt in range(max(1, retries)):
        try:
            with open(read_p, "rb") as f:
                data = f.read()
            if data:
                return data
            last_err = ValueError(f"الملف فارغ (0 بايت): {os.path.basename(path)}")
        except (PermissionError, OSError) as exc:
            last_err = exc
        if attempt + 1 < retries:
            time.sleep(0.12 * (attempt + 1))
    if last_err is not None:
        raise last_err
    raise FileNotFoundError(f"الملف غير موجود: {path}")


def _open_pymupdf_pdf_bytes(raw: bytes) -> Tuple[pymupdf.Document, bytes]:
    """Open PDF bytes with PyMuPDF, tolerating stray leading bytes before %PDF- and empty-password owner locks."""
    try:
        doc = pymupdf.open(stream=raw, filetype="pdf")
    except Exception:
        hdr_idx = raw.find(b"%PDF-", 0, 2048)
        if hdr_idx > 0:
            trimmed = raw[hdr_idx:]
            doc = pymupdf.open(stream=trimmed, filetype="pdf")
            raw = trimmed
        else:
            raise
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise ValueError("ملف PDF محمي بكلمة مرور — يرجى فك الحماية أولاً.")
    return doc, raw


class DocumentStore:
    """In-memory multi-tab PDF manager with virtual page plan, parallel handle pools, Undo/Redo, and byte-bounded cache."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._docs: OrderedDict[str, OpenDocument] = OrderedDict()
        self._recent_paths: List[str] = []
        self._png_cache: OrderedDict[Tuple[str, str, str], bytes] = OrderedDict()
        self._cache_bytes: int = 0
        self._inflight: Dict[Tuple[str, str, str], threading.Event] = {}
        self._temp_files: OrderedDict[str, Tuple[str, bytes]] = OrderedDict()
        self._closed: bool = False
        # Leave CPU cores free for foreground HTTP page/thumb requests
        self._warm_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=min(4, max(2, HANDLE_POOL_SIZE - 2)),
            thread_name_prefix="pdfwarm",
        )

    def shutdown(self) -> None:
        self._closed = True
        try:
            self._warm_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        with self._lock:
            for d in list(self._docs.values()):
                self._close_all_doc_pools(d, mark_closed=True)

    def _close_all_doc_pools(self, d: OpenDocument, mark_closed: bool = False) -> None:
        with d._pool_lock:
            if mark_closed:
                d.closed = True
            for pool in list(d._src_pools.values()):
                while pool:
                    pm = pool.pop()
                    try:
                        pm.close()
                    except Exception:
                        pass
            d._src_pools.clear()

    def _prune_unused_source_pools(self, d: OpenDocument) -> None:
        with d._pool_lock:
            valid = set(d.sources.keys())
            for sid in list(d._src_pools.keys()):
                if sid not in valid:
                    pool = d._src_pools.pop(sid, [])
                    while pool:
                        pm = pool.pop()
                        try:
                            pm.close()
                        except Exception:
                            pass

    def _checkout_src_doc(self, d: OpenDocument, src_id: str) -> pymupdf.Document:
        """Borrow an open PyMuPDF handle for immutable source `src_id` without holding locks during open."""
        with d._pool_lock:
            pool = d._src_pools.get(src_id)
            if pool:
                return pool.pop()
            raw = d.sources.get(src_id)
        if raw is None:
            raise KeyError(f"مصدر PDF غير موجود: {src_id}")
        return pymupdf.open(stream=raw, filetype="pdf")

    def _return_src_doc(self, d: OpenDocument, src_id: str, pm: pymupdf.Document) -> None:
        with d._pool_lock:
            if not d.closed and src_id in d.sources:
                pool = d._src_pools.setdefault(src_id, [])
                if len(pool) < HANDLE_POOL_SIZE:
                    pool.append(pm)
                    return
        try:
            pm.close()
        except Exception:
            pass

    def _alloc_page_keys(self, d: OpenDocument, count: int) -> List[str]:
        start = d._next_page_key_seq
        d._next_page_key_seq = start + max(0, count)
        return [f"k{i}" for i in range(start, start + max(0, count))]

    def _alloc_src_id(self, d: OpenDocument) -> str:
        sid = f"s{d._next_src_seq}"
        d._next_src_seq += 1
        return sid

    def _sync_plan_indices(self, d: OpenDocument) -> None:
        d.page_count = len(d.page_plan)
        d.page_keys = [sp.key for sp in d.page_plan]
        d._key_index = {sp.key: idx for idx, sp in enumerate(d.page_plan)}

    def _push_undo_snapshot(self, d: OpenDocument, label: str) -> None:
        mat_bytes = d.pdf_bytes if d._bytes_rev == d.revision else None
        d.undo_stack.append((dict(d.sources), list(d.page_plan), label, list(d.colorspaces), mat_bytes))
        if len(d.undo_stack) > MAX_UNDO_STATES:
            d.undo_stack.pop(0)
        d.redo_stack.clear()
        d.derived_redo_stack.clear()

    def _build_plan_from_preflight(
        self, d: OpenDocument, src_id: str, pre: Dict, keys: Optional[List[str]] = None
    ) -> List[PageSpec]:
        pages = pre["pages"]
        use_keys = keys if (keys is not None and len(keys) == len(pages)) else self._alloc_page_keys(d, len(pages))
        return [
            PageSpec(key=use_keys[i], src_id=src_id, src_page=i, rot_delta=0, meta=pages[i])
            for i in range(len(pages))
        ]

    def _copy_cached_page_key(self, doc_id: str, src_key: str, dst_key: str) -> None:
        """Share immutable cached image bytes with a duplicated page key in O(1)."""
        to_copy = [
            (tag, data)
            for (did, pk, tag), data in self._png_cache.items()
            if did == doc_id and pk == src_key
        ]
        for tag, data in to_copy:
            self._put_cache((doc_id, dst_key, tag), data)

    def _evict_doc_cache(self, doc_id: str) -> None:
        stale = [k for k in self._png_cache if k[0] == doc_id]
        for k in stale:
            old = self._png_cache.pop(k, None)
            if old is not None:
                self._cache_bytes = max(0, self._cache_bytes - len(old))

    def _put_cache(self, key: Tuple[str, str, str], data: bytes) -> None:
        prev = self._png_cache.get(key)
        if prev is not None:
            self._cache_bytes = max(0, self._cache_bytes - len(prev))
        self._png_cache[key] = data
        self._cache_bytes += len(data)
        self._png_cache.move_to_end(key)
        while len(self._png_cache) > MAX_CACHE_ENTRIES or (
            self._cache_bytes > MAX_CACHE_BYTES and len(self._png_cache) > 1
        ):
            _k, evicted = self._png_cache.popitem(last=False)
            self._cache_bytes = max(0, self._cache_bytes - len(evicted))

    def _schedule_warmup(
        self,
        doc_id: str,
        rev: int,
        pages: List[int],
        scale: float,
        fmt: str,
        thumbs: List[int],
    ) -> None:
        if self._closed or (not pages and not thumbs):
            return
        eff_scale = round(max(0.05, min(4.0, float(scale))) * 20.0) / 20.0
        fmt_norm = "jpg" if str(fmt).lower() in ("jpg", "jpeg") else "png"
        jobs: List[Tuple[int, str, float, bool, str]] = []
        with self._lock:
            d = self._docs.get(doc_id)
            if not d or d.revision != rev:
                return
            pkeys = d.page_keys
            for pno in pages:
                if 1 <= pno <= len(pkeys):
                    pk = pkeys[pno - 1]
                    tag = f"pg_{eff_scale:.2f}_{fmt_norm}"
                    key = (doc_id, pk, tag)
                    if key not in self._png_cache and key not in self._inflight:
                        jobs.append((pno, pk, eff_scale, False, fmt_norm))
            for tp in thumbs:
                if 1 <= tp <= len(pkeys):
                    pk = pkeys[tp - 1]
                    tag = "th_1.00_jpg"
                    key = (doc_id, pk, tag)
                    if key not in self._png_cache and key not in self._inflight:
                        jobs.append((tp, pk, 1.0, True, "jpg"))

        def _warm_one(pno: int, pk: str, sc: float, is_th: bool, fnorm: str) -> None:
            if self._closed:
                return
            try:
                with self._lock:
                    cur = self._docs.get(doc_id)
                    if not cur or pk not in cur._key_index:
                        return
                self.render_page_image(
                    doc_id, pno, scale=sc, is_thumb=is_th, fmt=fnorm, prefetch=False, page_key=pk
                )
            except Exception:
                pass

        for pno, pk, sc, is_th, fnorm in jobs:
            try:
                self._warm_pool.submit(_warm_one, pno, pk, sc, is_th, fnorm)
            except Exception:
                break

    def _add_recent(self, path: Optional[str]) -> None:
        if not path:
            return
        norm = os.path.abspath(path)
        if norm in self._recent_paths:
            self._recent_paths.remove(norm)
        self._recent_paths.insert(0, norm)
        del self._recent_paths[10:]

    def list_recent_files(self) -> List[Dict]:
        with self._lock:
            out = []
            for p in self._recent_paths:
                if os.path.exists(p):
                    out.append({"path": p, "name": os.path.basename(p)})
            return out

    def open_file(self, path: str) -> Dict:
        if not path or not os.path.exists(_win_long_path(path)):
            raise FileNotFoundError(f"الملف غير موجود: {path}")
        raw = _read_file_bytes_with_retry(path)
        abs_p = os.path.abspath(path)
        name = os.path.basename(abs_p)
        from .pdf_ops import image_bytes_to_pdf_bytes, is_image_filename
        if is_image_filename(name):
            pdf_raw, _pc = image_bytes_to_pdf_bytes(raw, name)
            stem = os.path.splitext(name)[0] or "image"
            return self.create_from_bytes(f"{stem}.pdf", pdf_raw, source_path=None, dirty=True)

        test_doc, raw = _open_pymupdf_pdf_bytes(raw)
        pooled = False
        try:
            pc = len(test_doc)
            if pc == 0:
                raise ValueError("ملف PDF فارغ ولا يحتوي على صفحات.")
            pre = inspect_pdf_preflight(raw, pm_doc=test_doc)

            with self._lock:
                for existing in self._docs.values():
                    if existing.source_path and os.path.abspath(existing.source_path) == abs_p and not existing.dirty:
                        self._add_recent(abs_p)
                        return self.get_doc_info(existing.doc_id)
                doc_id = uuid.uuid4().hex[:10]
                new_doc = OpenDocument(
                    doc_id=doc_id,
                    name=name,
                    pdf_bytes=raw,
                    source_path=abs_p,
                    dirty=False,
                    revision=1,
                    _bytes_rev=1,
                    page_count=pc,
                    sources={"s0": raw},
                    _next_src_seq=1,
                    colorspaces=list(pre["colorspaces"]),
                )
                new_doc.page_plan = self._build_plan_from_preflight(new_doc, "s0", pre)
                self._sync_plan_indices(new_doc)
                new_doc._src_pools["s0"] = [test_doc]
                pooled = True
                self._docs[doc_id] = new_doc
                self._add_recent(abs_p)
                info = self.get_doc_info(doc_id)
        finally:
            if not pooled:
                try:
                    test_doc.close()
                except Exception:
                    pass

        self._schedule_warmup(
            doc_id,
            1,
            [p for p in (1, 2) if p <= pc],
            1.45,
            "jpg",
            list(range(1, min(pc, 8) + 1)),
        )
        return info

    def create_from_bytes(
        self,
        name: str,
        pdf_bytes: bytes,
        source_path: Optional[str] = None,
        dirty: bool = True,
        origin_doc_id: Optional[str] = None,
        origin_action_label: str = "",
        origin_source_bytes: Optional[bytes] = None,
        origin_source_name: str = "",
    ) -> Dict:
        if origin_action_label:
            return self.create_derived_batch(
                [(name, pdf_bytes)],
                origin_doc_id=origin_doc_id,
                action_label=origin_action_label,
                origin_source_bytes=origin_source_bytes,
                origin_source_name=origin_source_name,
                dirty=dirty,
            )[0]

        test_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        pooled = False
        try:
            pc = len(test_doc)
            if pc == 0:
                raise ValueError("الملف الناتج لا يحتوي على أي صفحات.")
            pre = inspect_pdf_preflight(pdf_bytes, pm_doc=test_doc)
            clean_name = name or "document.pdf"
            if not clean_name.lower().endswith(".pdf"):
                clean_name += ".pdf"
            with self._lock:
                doc_id = uuid.uuid4().hex[:10]
                new_doc = OpenDocument(
                    doc_id=doc_id,
                    name=clean_name,
                    pdf_bytes=pdf_bytes,
                    source_path=source_path,
                    dirty=dirty,
                    revision=1,
                    _bytes_rev=1,
                    page_count=pc,
                    sources={"s0": pdf_bytes},
                    _next_src_seq=1,
                    colorspaces=list(pre["colorspaces"]),
                )
                new_doc.page_plan = self._build_plan_from_preflight(new_doc, "s0", pre)
                self._sync_plan_indices(new_doc)
                new_doc._src_pools["s0"] = [test_doc]
                pooled = True
                self._docs[doc_id] = new_doc
                info = self.get_doc_info(doc_id)
        finally:
            if not pooled:
                try:
                    test_doc.close()
                except Exception:
                    pass

        self._schedule_warmup(
            doc_id,
            1,
            [p for p in (1, 2) if p <= pc],
            1.45,
            "jpg",
            list(range(1, min(pc, 8) + 1)),
        )
        return info

    def create_derived_batch(
        self,
        items: List[Tuple[str, bytes]],
        origin_doc_id: Optional[str] = None,
        action_label: str = "تعديل",
        origin_source_bytes: Optional[bytes] = None,
        origin_source_name: str = "",
        dirty: bool = True,
        clear_origin_redo: bool = True,
    ) -> List[Dict]:
        """Create one or more tool-generated documents linked as an undoable batch to their origin doc."""
        if not items:
            return []
        prepared: List[Tuple[str, bytes, int, Dict, pymupdf.Document]] = []
        try:
            for raw_name, raw_bytes in items:
                test_doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
                pc = len(test_doc)
                if pc == 0:
                    test_doc.close()
                    raise ValueError("الملف الناتج لا يحتوي على أي صفحات.")
                pre = inspect_pdf_preflight(raw_bytes, pm_doc=test_doc)
                clean_name = raw_name or "document.pdf"
                if not clean_name.lower().endswith(".pdf"):
                    clean_name += ".pdf"
                prepared.append((clean_name, raw_bytes, pc, pre, test_doc))
        except Exception:
            for _n, _b, _p, _pre, td in prepared:
                try:
                    td.close()
                except Exception:
                    pass
            raise

        group_ids = [uuid.uuid4().hex[:10] for _ in prepared]
        infos: List[Dict] = []
        with self._lock:
            if clear_origin_redo and origin_doc_id and origin_doc_id in self._docs:
                self._docs[origin_doc_id].derived_redo_stack.clear()
            for idx, (clean_name, raw_bytes, pc, pre, td) in enumerate(prepared):
                did = group_ids[idx]
                new_doc = OpenDocument(
                    doc_id=did,
                    name=clean_name,
                    pdf_bytes=raw_bytes,
                    source_path=None,
                    dirty=dirty,
                    revision=1,
                    _bytes_rev=1,
                    page_count=pc,
                    sources={"s0": raw_bytes},
                    _next_src_seq=1,
                    colorspaces=list(pre["colorspaces"]),
                    origin_doc_id=origin_doc_id,
                    origin_action_label=action_label,
                    origin_group_ids=list(group_ids),
                    origin_source_bytes=origin_source_bytes if len(prepared) == 1 else (origin_source_bytes if idx == 0 else None),
                    origin_source_name=origin_source_name,
                )
                new_doc.page_plan = self._build_plan_from_preflight(new_doc, "s0", pre)
                self._sync_plan_indices(new_doc)
                new_doc._src_pools["s0"] = [td]
                self._docs[did] = new_doc
            for did in group_ids:
                infos.append(self.get_doc_info(did))
        for did, (_clean_name, _raw_bytes, pc, _pre, _td) in zip(group_ids, prepared):
            self._schedule_warmup(
                did,
                1,
                [p for p in (1, 2) if p <= pc],
                1.45,
                "jpg",
                list(range(1, min(pc, 8) + 1)),
            )
        return infos

    def close_doc(self, doc_id: str) -> bool:
        with self._lock:
            removed = self._docs.pop(doc_id, None)
            if removed is not None:
                self._close_all_doc_pools(removed, mark_closed=True)
            self._evict_doc_cache(doc_id)
            return removed is not None

    def list_docs(self) -> List[Dict]:
        with self._lock:
            out = []
            for d in self._docs.values():
                out.append({
                    "doc_id": d.doc_id,
                    "name": d.name,
                    "source_path": d.source_path,
                    "dirty": d.dirty,
                    "revision": d.revision,
                    "page_count": len(d.page_plan),
                    "can_undo": len(d.undo_stack) > 0 or bool(d.origin_action_label),
                    "can_redo": len(d.redo_stack) > 0 or len(d.derived_redo_stack) > 0,
                    "undo_label": d.undo_stack[-1][2] if d.undo_stack else d.origin_action_label,
                    "redo_label": (
                        d.redo_stack[-1][2]
                        if d.redo_stack
                        else (d.derived_redo_stack[-1]["label"] if d.derived_redo_stack else "")
                    ),
                })
            return out

    def get_bytes(self, doc_id: str) -> bytes:
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            if d._bytes_rev == d.revision and d.pdf_bytes:
                return d.pdf_bytes
            snap_rev = d.revision
            snap_sources = dict(d.sources)
            snap_plan = list(d.page_plan)

        mat_bytes = _materialize_plan(snap_sources, snap_plan)
        with self._lock:
            cur = self._docs.get(doc_id)
            if cur is not None and cur.revision == snap_rev:
                cur.pdf_bytes = mat_bytes
                cur._bytes_rev = snap_rev
        return mat_bytes

    def get_name(self, doc_id: str) -> str:
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            return d.name

    def get_page_rect(self, doc_id: str, page_num_1based: int) -> Tuple[float, float]:
        with self._lock:
            d = self._docs.get(doc_id)
            if not d or not d.page_plan:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            idx = max(0, min(len(d.page_plan) - 1, int(page_num_1based) - 1))
            meta = d.page_plan[idx].meta
            return float(meta.get("width_pt") or 595.0), float(meta.get("height_pt") or 842.0)

    def get_doc_info(self, doc_id: str) -> Dict:
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            pages_out: List[Dict] = []
            has_any_bleed = False
            for idx, sp in enumerate(d.page_plan):
                pg_dict = {**sp.meta, "page": idx + 1, "key": sp.key}
                if pg_dict.get("has_bleed"):
                    has_any_bleed = True
                pages_out.append(pg_dict)
            if d._bytes_rev == d.revision and d.pdf_bytes:
                est_size = len(d.pdf_bytes)
            else:
                est_size = sum(len(b) for b in d.sources.values())
            return {
                "doc_id": d.doc_id,
                "name": d.name,
                "source_path": d.source_path,
                "dirty": d.dirty,
                "revision": d.revision,
                "can_undo": len(d.undo_stack) > 0 or bool(d.origin_action_label),
                "can_redo": len(d.redo_stack) > 0 or len(d.derived_redo_stack) > 0,
                "undo_label": d.undo_stack[-1][2] if d.undo_stack else d.origin_action_label,
                "redo_label": (
                    d.redo_stack[-1][2]
                    if d.redo_stack
                    else (d.derived_redo_stack[-1]["label"] if d.derived_redo_stack else "")
                ),
                "size_bytes": est_size,
                "page_count": len(pages_out),
                "pages": pages_out,
                "colorspaces": list(d.colorspaces),
                "has_any_bleed": has_any_bleed,
            }

    def get_page_trim_dims(self, doc_id: str) -> List[Tuple[float, float]]:
        """Return cached `(trim_width_pt, trim_height_pt)` per page without reopening the PDF."""
        info = self.get_doc_info(doc_id)
        dims: List[Tuple[float, float]] = []
        for p in info.get("pages") or []:
            tb = p.get("trimbox")
            pw = float(tb[2] - tb[0]) if tb and len(tb) >= 4 else 0.0
            ph = float(tb[3] - tb[1]) if tb and len(tb) >= 4 else 0.0
            if pw < 1.0 or ph < 1.0:
                pw = float(p.get("width_pt") or 595.0)
                ph = float(p.get("height_pt") or 842.0)
            dims.append((max(1.0, pw), max(1.0, ph)))
        return dims

    def reorder_docs(self, ordered_ids: List[str]) -> List[Dict]:
        """Reorder open document tabs cleanly without mutating any document."""
        with self._lock:
            new_docs: OrderedDict[str, OpenDocument] = OrderedDict()
            for did in ordered_ids or []:
                if did in self._docs and did not in new_docs:
                    new_docs[did] = self._docs[did]
            for did, d in self._docs.items():
                if did not in new_docs:
                    new_docs[did] = d
            self._docs = new_docs
        return self.list_docs()

    def extract_pages_fast(self, doc_id: str, pages_1based: List[int]) -> bytes:
        """Extract specific 1-based pages directly from the virtual page plan without materializing the whole PDF."""
        with self._lock:
            d = self._docs.get(doc_id)
            if not d or not d.page_plan:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            n = len(d.page_plan)
            valid = [p for p in pages_1based if 1 <= int(p) <= n]
            if not valid:
                raise ValueError("لم يتم تحديد صفحات صالحة للنسخ.")
            sub_plan = [d.page_plan[int(p) - 1] for p in valid]
            snap_sources = {sp.src_id: d.sources[sp.src_id] for sp in sub_plan}
        return _materialize_plan(snap_sources, sub_plan)

    def apply_page_tools_fast(self, doc_id: str, opts: Optional[Dict] = None) -> Tuple[Dict, Dict]:
        """Execute duplicate/move/reorder/copy_to/delete/rotate in O(N) on the virtual page plan (<1ms)."""
        cfg = opts or {}
        action = (cfg.get("action") or "duplicate").strip().lower()
        label_map = {
            "duplicate": "تكرار صفحات",
            "move": "نقل صفحات",
            "delete": "حذف صفحات",
            "rotate": "تدوير صفحات",
            "rotate_content": "تدوير المحتوى داخل الصفحة",
            "reorder": "ترتيب صفحات",
            "copy_to": "نسخ صفحة بالسحب",
        }
        warm_pages: List[int] = []
        warm_thumbs: List[int] = []

        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            old_plan = list(d.page_plan)
            n_pages = len(old_plan)
            if n_pages == 0:
                raise ValueError("المستند فارغ.")

            indices = resolve_page_indices(
                n_pages,
                scope=cfg.get("scope", "all"),
                current_page=int(cfg.get("current_page", 1)),
                start_page=int(cfg.get("start_page", 1)),
                end_page=cfg.get("end_page"),
                subset=cfg.get("subset", "all"),
                custom_expr=cfg.get("custom_expr"),
            )
            if not indices and action not in ("reorder", "copy_to"):
                raise ValueError("لم يتم تحديد أي صفحات مطابقة للعملية.")

            if action == "rotate":
                rot_mode = str(cfg.get("angle") or "90").strip().lower()
                index_set = set(indices)
                new_plan = list(old_plan)
                rotated_indices: List[int] = []
                # Group by source id so we only check out each needed handle once
                for idx in sorted(index_set):
                    sp = old_plan[idx]
                    w_pt = float(sp.meta.get("width_pt") or 595.0)
                    h_pt = float(sp.meta.get("height_pt") or 842.0)
                    delta = 0
                    if rot_mode == "auto_portrait":
                        if w_pt > h_pt:
                            delta = 90
                    elif rot_mode == "auto_landscape":
                        if h_pt > w_pt:
                            delta = 90
                    else:
                        delta = int(float(rot_mode))
                        if delta % 90 != 0:
                            raise ValueError("زاوية التدوير يجب أن تكون من مضاعفات 90°.")
                    eff_delta = delta % 360
                    new_rot_delta = (sp.rot_delta + eff_delta) % 360
                    if eff_delta == 0:
                        continue
                    pm = self._checkout_src_doc(d, sp.src_id)
                    try:
                        pg = pm[sp.src_page]
                        orig_r = int(pg.rotation) % 360
                        pg.set_rotation((orig_r + new_rot_delta) % 360)
                        try:
                            new_meta = _inspect_single_page(pg, idx + 1)
                        finally:
                            pg.set_rotation(orig_r)
                    finally:
                        self._return_src_doc(d, sp.src_id, pm)
                    nk = self._alloc_page_keys(d, 1)[0]
                    new_plan[idx] = PageSpec(
                        key=nk,
                        src_id=sp.src_id,
                        src_page=sp.src_page,
                        rot_delta=new_rot_delta,
                        meta=new_meta,
                    )
                    rotated_indices.append(idx)
                    if len(warm_thumbs) < 8:
                        warm_thumbs.append(idx + 1)
                    if len(warm_pages) < 2:
                        warm_pages.append(idx + 1)

                self._push_undo_snapshot(d, label_map["rotate"])
                d.page_plan = new_plan
                d.dirty = True
                d.revision += 1
                self._sync_plan_indices(d)
                info = self.get_doc_info(doc_id)
                meta_out = {
                    "action": action,
                    "new_page_count": len(new_plan),
                    "affected_count": len(indices),
                    "rotated_indices": rotated_indices,
                }
            elif action == "rotate_content":
                rot_mode = str(cfg.get("angle") or "90").strip().lower()
                delta = int(float(rot_mode))
                if delta % 90 != 0:
                    raise ValueError("زاوية التدوير يجب أن تكون من مضاعفات 90°.")
                eff_delta = delta % 360
                index_set = set(indices)
                new_plan = list(old_plan)
                rotated_indices = []
                if eff_delta != 0:
                    pymupdf_rot = (-eff_delta) % 360
                    out_rot_doc = pymupdf.open()
                    new_metas: List[Tuple[int, Dict]] = []
                    try:
                        for idx in sorted(index_set):
                            sp = old_plan[idx]
                            one_bytes = _materialize_plan({sp.src_id: d.sources[sp.src_id]}, [sp])
                            with pymupdf.open(stream=one_bytes, filetype="pdf") as tmp_src:
                                src_pg = tmp_src[0]
                                vr = src_pg.rect
                                pw, ph = max(1.0, float(vr.width)), max(1.0, float(vr.height))
                                rw, rh = (ph, pw) if eff_delta in (90, 270) else (pw, ph)
                                sc = min(pw / rw, ph / rh)
                                dw, dh = rw * sc, rh * sc
                                dx0, dy0 = (pw - dw) / 2.0, (ph - dh) / 2.0
                                out_pg = out_rot_doc.new_page(width=pw, height=ph)
                                out_pg.show_pdf_page(
                                    pymupdf.Rect(dx0, dy0, dx0 + dw, dy0 + dh),
                                    tmp_src,
                                    0,
                                    clip=vr,
                                    rotate=pymupdf_rot,
                                )
                                new_metas.append((idx, _inspect_single_page(out_pg, idx + 1)))
                        rot_bytes = out_rot_doc.tobytes(garbage=0)
                    finally:
                        out_rot_doc.close()

                    new_sid = self._alloc_src_id(d)
                    d.sources[new_sid] = rot_bytes
                    new_keys = self._alloc_page_keys(d, len(new_metas))
                    for pos_i, (idx, nmeta) in enumerate(new_metas):
                        new_plan[idx] = PageSpec(
                            key=new_keys[pos_i],
                            src_id=new_sid,
                            src_page=pos_i,
                            rot_delta=0,
                            meta=nmeta,
                        )
                        rotated_indices.append(idx)
                        if len(warm_thumbs) < 8:
                            warm_thumbs.append(idx + 1)
                        if len(warm_pages) < 2:
                            warm_pages.append(idx + 1)

                self._push_undo_snapshot(d, label_map["rotate_content"])
                d.page_plan = new_plan
                d.dirty = True
                d.revision += 1
                self._sync_plan_indices(d)
                info = self.get_doc_info(doc_id)
                meta_out = {
                    "action": action,
                    "new_page_count": len(new_plan),
                    "affected_count": len(indices),
                    "rotated_indices": rotated_indices,
                }
            else:
                new_order: List[int] = []
                if action == "duplicate":
                    copies = max(1, min(500, int(cfg.get("copies") or 2)))
                    collate = bool(cfg.get("collate", True))
                    index_set = set(indices)
                    if collate and indices == list(range(n_pages)):
                        new_order = list(range(n_pages)) * copies
                    elif collate:
                        ins_pos = max(indices) + 1
                        new_order = list(range(ins_pos)) + list(indices) * (copies - 1) + list(range(ins_pos, n_pages))
                    else:
                        for idx in range(n_pages):
                            rep = copies if idx in index_set else 1
                            new_order.extend([idx] * rep)
                elif action == "move":
                    move_set = set(indices)
                    pos_mode = (cfg.get("position") or "after").strip().lower()
                    if pos_mode == "start":
                        target_idx = 0
                        pos_mode = "before"
                    elif pos_mode == "end":
                        target_idx = n_pages - 1
                        pos_mode = "after"
                    else:
                        target_p = max(1, min(n_pages, resolve_single_page_expr(cfg.get("target_page") or 1, n_pages)))
                        target_idx = target_p - 1
                    if target_idx in move_set:
                        remaining = [i for i in range(n_pages) if i not in move_set]
                        if not remaining:
                            new_order = list(range(n_pages))
                        else:
                            ins = 0 if pos_mode == "before" else len(remaining)
                            new_order = remaining[:ins] + list(indices) + remaining[ins:]
                    else:
                        for i in range(n_pages):
                            if i in move_set:
                                continue
                            if i == target_idx and pos_mode == "before":
                                new_order.extend(indices)
                            new_order.append(i)
                            if i == target_idx and pos_mode == "after":
                                new_order.extend(indices)
                elif action == "reorder":
                    order = [int(x) - 1 for x in (cfg.get("order") or []) if 1 <= int(x) <= n_pages]
                    if len(order) != n_pages or len(set(order)) != n_pages:
                        raise ValueError("ترتيب الصفحات غير مكتمل أو يحتوي على تكرار.")
                    new_order = order
                elif action == "copy_to":
                    raw_src_pages = cfg.get("src_pages")
                    if isinstance(raw_src_pages, list) and raw_src_pages:
                        src_idxs = [int(p) - 1 for p in raw_src_pages if 1 <= int(p) <= n_pages]
                    else:
                        src_p = max(1, min(n_pages, int(cfg.get("src_page") or cfg.get("current_page") or 1)))
                        src_idxs = [src_p - 1]
                    if not src_idxs:
                        raise ValueError("لم يتم تحديد صفحات صالحة للنسخ.")
                    ins_idx = max(0, min(n_pages, int(cfg.get("insert_index") if cfg.get("insert_index") is not None else (src_idxs[-1] + 1))))
                    new_order = list(range(n_pages))
                    new_order[ins_idx:ins_idx] = src_idxs
                elif action == "delete":
                    del_set = set(indices)
                    new_order = [i for i in range(n_pages) if i not in del_set]
                    if not new_order:
                        raise ValueError("لا يمكن حذف جميع صفحات المستند.")
                else:
                    raise ValueError(f"أمر أدوات الصفحات غير معروف: {action}")

                seen_src = set()
                new_plan = []
                for old_idx in new_order:
                    sp = old_plan[old_idx]
                    if sp.key not in seen_src:
                        seen_src.add(sp.key)
                        new_plan.append(sp)
                    else:
                        dk = self._alloc_page_keys(d, 1)[0]
                        new_plan.append(
                            PageSpec(
                                key=dk,
                                src_id=sp.src_id,
                                src_page=sp.src_page,
                                rot_delta=sp.rot_delta,
                                meta=sp.meta,
                            )
                        )
                        self._copy_cached_page_key(doc_id, sp.key, dk)

                self._push_undo_snapshot(d, label_map.get(action, "تعديل صفحات"))
                d.page_plan = new_plan
                d.dirty = True
                d.revision += 1
                self._sync_plan_indices(d)
                info = self.get_doc_info(doc_id)
                meta_out = {
                    "action": action,
                    "new_page_count": len(new_plan),
                    "affected_count": len(indices),
                    "source_order": list(new_order),
                }

        if warm_pages or warm_thumbs:
            self._schedule_warmup(doc_id, info["revision"], warm_pages, 1.45, "jpg", warm_thumbs)
        return info, meta_out

    def apply_insert_pages_fast(
        self,
        doc_id: str,
        opts: Optional[Dict] = None,
        source_pdf_bytes: Optional[bytes] = None,
        action_label: str = "إدراج صفحات",
    ) -> Tuple[Dict, Dict]:
        """Splice blank pages or external PDF/image pages into the virtual page plan without rewriting the main PDF."""
        cfg = opts or {}
        insert_type = (cfg.get("insert_type") or "blank").strip().lower()
        where = (cfg.get("where") or "after_current").strip().lower()
        if where == "end":
            where = "after_last"
        elif where == "start":
            where = "before_first"
        at_intervals = bool(cfg.get("at_intervals", False))
        interval_every = max(1, int(cfg.get("interval_every") or 1))
        count = max(1, min(500, int(cfg.get("count") or 1)))
        cur_page = max(1, int(cfg.get("current_page") or 1))

        # Inspect only the small inserted source outside the store lock
        src_doc: Optional[pymupdf.Document] = None
        src_bytes_to_add: Optional[bytes] = None
        src_metas: List[Tuple[int, Dict]] = []

        if insert_type == "from_file":
            if not source_pdf_bytes:
                raise ValueError("الرجاء اختيار ملف PDF مصدر لإدراج صفحاته.")
            src_doc = pymupdf.open(stream=source_pdf_bytes, filetype="pdf")
            if len(src_doc) == 0:
                src_doc.close()
                raise ValueError("ملف PDF المصدر لا يحتوي على صفحات.")
            src_range = str(cfg.get("source_range") or "").strip()
            src_indices = parse_range_list(src_range, len(src_doc)) if src_range else list(range(len(src_doc)))
            if not src_indices:
                src_indices = list(range(len(src_doc)))
            reps = count if cfg.get("repeat_source", False) else 1
            meta_by_src: Dict[int, Dict] = {}
            for s_idx in set(src_indices):
                meta_by_src[s_idx] = _inspect_single_page(src_doc[s_idx], 1)
            for _ in range(reps):
                for s_idx in src_indices:
                    src_metas.append((s_idx, meta_by_src[s_idx]))
            src_bytes_to_add = source_pdf_bytes

        warm_pages: List[int] = []
        warm_thumbs: List[int] = []
        pooled_src = False
        try:
            with self._lock:
                d = self._docs.get(doc_id)
                if not d:
                    raise KeyError(f"المستند غير مفتوح: {doc_id}")
                old_plan = list(d.page_plan)
                n_main = len(old_plan)
                if n_main == 0:
                    raise ValueError("المستند فارغ.")
                cur_idx = min(n_main - 1, cur_page - 1)

                if insert_type != "from_file":
                    size_mode = (cfg.get("size_mode") or "same_as_current").strip().lower()
                    if size_mode == "same_as_page":
                        ref_p = max(1, min(n_main, resolve_single_page_expr(cfg.get("ref_page") or 1, n_main)))
                        ref_meta = old_plan[ref_p - 1].meta
                        bw, bh = float(ref_meta["width_pt"]), float(ref_meta["height_pt"])
                    elif size_mode == "custom_sheet":
                        raw_bw = cfg.get("sheet_w_pt")
                        raw_bh = cfg.get("sheet_h_pt")
                        cur_meta = old_plan[cur_idx].meta
                        bw = float(raw_bw if raw_bw is not None else cur_meta["width_pt"])
                        bh = float(raw_bh if raw_bh is not None else cur_meta["height_pt"])
                        if bw < 10.0 or bh < 10.0:
                            raise ValueError("أبعاد الصفحة الفارغة المخصصة يجب أن تكون أكبر من صفر.")
                    else:
                        cur_meta = old_plan[cur_idx].meta
                        bw, bh = float(cur_meta["width_pt"]), float(cur_meta["height_pt"])

                    blank_doc = pymupdf.open()
                    blank_pg = blank_doc.new_page(width=bw, height=bh)
                    blank_meta = _inspect_single_page(blank_pg, 1)
                    src_bytes_to_add = blank_doc.tobytes(garbage=0)
                    blank_doc.close()
                    src_doc = pymupdf.open(stream=src_bytes_to_add, filetype="pdf")
                    src_metas = [(0, blank_meta)] * count

                new_sid = self._alloc_src_id(d)

                def _make_inserted_specs() -> List[PageSpec]:
                    keys = self._alloc_page_keys(d, len(src_metas))
                    return [
                        PageSpec(key=keys[i], src_id=new_sid, src_page=src_metas[i][0], rot_delta=0, meta=src_metas[i][1])
                        for i in range(len(src_metas))
                    ]

                new_plan: List[PageSpec] = []
                source_order: List[Optional[int]] = []
                inserted_total = 0

                if not at_intervals:
                    if where == "before_first":
                        insert_at = 0
                    elif where == "after_last":
                        insert_at = n_main
                    elif where == "before_current":
                        insert_at = cur_idx
                    elif where == "after_current":
                        insert_at = cur_idx + 1
                    elif where == "after_page":
                        target_p = resolve_single_page_expr(cfg.get("after_page_expr") or 1, n_main)
                        insert_at = 0 if target_p <= 0 else min(n_main, target_p)
                    else:
                        insert_at = cur_idx + 1

                    ins_specs = _make_inserted_specs()
                    inserted_total = len(ins_specs)
                    new_plan = old_plan[:insert_at] + ins_specs + old_plan[insert_at:]
                    source_order = list(range(0, insert_at)) + [None] * inserted_total + list(range(insert_at, n_main))
                    for k_i in range(inserted_total):
                        p_num = insert_at + k_i + 1
                        if len(warm_thumbs) < 8:
                            warm_thumbs.append(p_num)
                        if len(warm_pages) < 2:
                            warm_pages.append(p_num)
                else:
                    is_before = where in ("before_current", "before_first")
                    idx = 0
                    while idx < n_main:
                        if is_before and (idx % interval_every == 0):
                            ins_specs = _make_inserted_specs()
                            start_p = len(new_plan) + 1
                            new_plan.extend(ins_specs)
                            source_order.extend([None] * len(ins_specs))
                            inserted_total += len(ins_specs)
                            for k_i in range(len(ins_specs)):
                                if len(warm_thumbs) < 8:
                                    warm_thumbs.append(start_p + k_i)
                                if len(warm_pages) < 2:
                                    warm_pages.append(start_p + k_i)
                        chunk_end = min(n_main - 1, idx + interval_every - 1)
                        new_plan.extend(old_plan[idx : chunk_end + 1])
                        source_order.extend(range(idx, chunk_end + 1))
                        if (not is_before) and ((chunk_end + 1) % interval_every == 0):
                            ins_specs = _make_inserted_specs()
                            start_p = len(new_plan) + 1
                            new_plan.extend(ins_specs)
                            source_order.extend([None] * len(ins_specs))
                            inserted_total += len(ins_specs)
                            for k_i in range(len(ins_specs)):
                                if len(warm_thumbs) < 8:
                                    warm_thumbs.append(start_p + k_i)
                                if len(warm_pages) < 2:
                                    warm_pages.append(start_p + k_i)
                        idx = chunk_end + 1

                self._push_undo_snapshot(d, action_label)
                assert src_bytes_to_add is not None
                d.sources[new_sid] = src_bytes_to_add
                if src_doc is not None:
                    with d._pool_lock:
                        d._src_pools[new_sid] = [src_doc]
                    pooled_src = True
                d.page_plan = new_plan
                d.dirty = True
                d.revision += 1
                self._sync_plan_indices(d)
                info = self.get_doc_info(doc_id)
                meta_out = {
                    "inserted_count": inserted_total,
                    "new_page_count": len(new_plan),
                    "as_new_doc": False,
                    "source_order": source_order,
                }
        finally:
            if src_doc is not None and not pooled_src:
                try:
                    src_doc.close()
                except Exception:
                    pass

        if warm_pages or warm_thumbs:
            self._schedule_warmup(doc_id, info["revision"], warm_pages, 1.45, "jpg", warm_thumbs)
        return info, meta_out

    def commit_mutation(
        self,
        doc_id: str,
        new_bytes: bytes,
        action_label: str = "تعديل",
        source_order: Optional[List[Optional[int]]] = None,
        invalidated_indices: Optional[List[int]] = None,
    ) -> Dict:
        check_doc = pymupdf.open(stream=new_bytes, filetype="pdf")
        pooled = False
        warm_pages: List[int] = []
        warm_thumbs: List[int] = []
        try:
            pc = len(check_doc)
            if pc == 0:
                raise ValueError("لا يمكن ترك المستند بدون صفحات.")
            pre = inspect_pdf_preflight(new_bytes, pm_doc=check_doc)

            with self._lock:
                d = self._docs.get(doc_id)
                if not d:
                    raise KeyError(f"المستند غير مفتوح: {doc_id}")
                old_keys = list(d.page_keys)
                preserved_cache = False

                self._push_undo_snapshot(d, action_label)
                self._close_all_doc_pools(d)

                new_sid = self._alloc_src_id(d)
                d.sources = {new_sid: new_bytes}
                d.pdf_bytes = new_bytes
                d.dirty = True
                d.revision += 1
                d._bytes_rev = d.revision
                d.colorspaces = list(pre["colorspaces"])

                if source_order is not None and len(source_order) == pc:
                    preserved_cache = True
                    seen_src = set()
                    new_keys: List[str] = []
                    for new_idx, old_idx in enumerate(source_order):
                        if old_idx is not None and 0 <= old_idx < len(old_keys):
                            sk = old_keys[old_idx]
                            if sk not in seen_src:
                                seen_src.add(sk)
                                new_keys.append(sk)
                            else:
                                dk = self._alloc_page_keys(d, 1)[0]
                                new_keys.append(dk)
                                self._copy_cached_page_key(doc_id, sk, dk)
                        else:
                            nk = self._alloc_page_keys(d, 1)[0]
                            new_keys.append(nk)
                            if len(warm_thumbs) < 8:
                                warm_thumbs.append(new_idx + 1)
                            if len(warm_pages) < 2:
                                warm_pages.append(new_idx + 1)
                elif invalidated_indices is not None and pc == len(old_keys):
                    preserved_cache = True
                    inv_set = {int(i) for i in invalidated_indices if 0 <= int(i) < pc}
                    new_keys = list(old_keys)
                    for idx in sorted(inv_set):
                        new_keys[idx] = self._alloc_page_keys(d, 1)[0]
                        if len(warm_thumbs) < 8:
                            warm_thumbs.append(idx + 1)
                        if len(warm_pages) < 2:
                            warm_pages.append(idx + 1)
                else:
                    new_keys = self._alloc_page_keys(d, pc)
                    warm_pages = [p for p in (1, 2) if p <= pc]
                    warm_thumbs = list(range(1, min(pc, 8) + 1))

                d.page_plan = self._build_plan_from_preflight(d, new_sid, pre, keys=new_keys)
                self._sync_plan_indices(d)
                with d._pool_lock:
                    d._src_pools[new_sid] = [check_doc]
                pooled = True

                if not preserved_cache:
                    self._evict_doc_cache(doc_id)
                info = self.get_doc_info(doc_id)
        finally:
            if not pooled:
                try:
                    check_doc.close()
                except Exception:
                    pass

        if warm_pages or warm_thumbs:
            self._schedule_warmup(doc_id, info["revision"], warm_pages, 1.45, "jpg", warm_thumbs)
        return info

    def undo(self, doc_id: str) -> Dict:
        warm_args = None
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")

            # 1. Normal in-place mutation undo (O(1) virtual plan swap — preserves open handles & cache!)
            if d.undo_stack:
                prev_sources, prev_plan, label, prev_cs, prev_mat = d.undo_stack.pop()
                cur_mat = d.pdf_bytes if d._bytes_rev == d.revision else None
                d.redo_stack.append((dict(d.sources), list(d.page_plan), label, list(d.colorspaces), cur_mat))
                d.sources = dict(prev_sources)
                d.page_plan = list(prev_plan)
                d.colorspaces = list(prev_cs)
                d.dirty = True
                d.revision += 1
                if prev_mat is not None:
                    d.pdf_bytes = prev_mat
                    d._bytes_rev = d.revision
                else:
                    d._bytes_rev = -1
                self._sync_plan_indices(d)
                self._prune_unused_source_pools(d)
                info = self.get_doc_info(doc_id)
                info["undone_label"] = label

            # 2. Derived tool-created document undo (booklet, slides, resize, n-up, step-repeat, trim-shift, compress, split, merge)
            elif d.origin_action_label:
                label = d.origin_action_label
                origin_id = d.origin_doc_id
                group_ids = [gid for gid in (d.origin_group_ids or [doc_id]) if gid in self._docs]
                if doc_id not in group_ids:
                    group_ids.append(doc_id)

                if origin_id and origin_id in self._docs and origin_id not in group_ids:
                    origin_doc = self._docs[origin_id]
                    snap_docs = []
                    for gid in group_ids:
                        gd = self._docs.get(gid)
                        if gd is not None:
                            snap_docs.append({
                                "name": gd.name,
                                "pdf_bytes": self.get_bytes(gid),
                                "dirty": gd.dirty,
                                "origin_source_bytes": gd.origin_source_bytes,
                                "origin_source_name": gd.origin_source_name,
                            })
                    origin_doc.derived_redo_stack.append({"label": label, "docs": snap_docs})
                    if len(origin_doc.derived_redo_stack) > MAX_UNDO_STATES:
                        origin_doc.derived_redo_stack.pop(0)
                    for gid in group_ids:
                        removed = self._docs.pop(gid, None)
                        if removed is not None:
                            self._close_all_doc_pools(removed, mark_closed=True)
                        self._evict_doc_cache(gid)
                    info = self.get_doc_info(origin_id)
                    info["undone_label"] = label
                    info["closed_doc_ids"] = group_ids
                else:
                    fallback_bytes = d.origin_source_bytes
                    fallback_name = d.origin_source_name
                    if fallback_bytes is None:
                        for gid in group_ids:
                            gd = self._docs.get(gid)
                            if gd is not None and gd.origin_source_bytes is not None:
                                fallback_bytes = gd.origin_source_bytes
                                fallback_name = gd.origin_source_name
                                break
                    if fallback_bytes is not None:
                        extra_closed = []
                        for gid in group_ids:
                            if gid == doc_id:
                                continue
                            removed = self._docs.pop(gid, None)
                            if removed is not None:
                                self._close_all_doc_pools(removed, mark_closed=True)
                            self._evict_doc_cache(gid)
                            extra_closed.append(gid)
                        fb_doc = pymupdf.open(stream=fallback_bytes, filetype="pdf")
                        fb_pre = inspect_pdf_preflight(fallback_bytes, pm_doc=fb_doc)
                        cur_mat = d.pdf_bytes if d._bytes_rev == d.revision else None
                        d.redo_stack.append((dict(d.sources), list(d.page_plan), label, list(d.colorspaces), cur_mat))
                        self._close_all_doc_pools(d)
                        fb_sid = self._alloc_src_id(d)
                        d.sources = {fb_sid: fallback_bytes}
                        d.pdf_bytes = fallback_bytes
                        if fallback_name:
                            d.name = fallback_name
                        d.origin_doc_id = None
                        d.origin_action_label = ""
                        d.origin_group_ids = []
                        d.origin_source_bytes = None
                        d.origin_source_name = ""
                        d.dirty = True
                        d.revision += 1
                        d._bytes_rev = d.revision
                        d.colorspaces = list(fb_pre["colorspaces"])
                        d.page_plan = self._build_plan_from_preflight(d, fb_sid, fb_pre)
                        self._sync_plan_indices(d)
                        with d._pool_lock:
                            d._src_pools[fb_sid] = [fb_doc]
                        self._evict_doc_cache(doc_id)
                        info = self.get_doc_info(doc_id)
                        info["undone_label"] = label
                        if extra_closed:
                            info["closed_doc_ids"] = extra_closed
                        upc = info["page_count"]
                        warm_args = (doc_id, info["revision"], [p for p in (1, 2) if p <= upc], 1.45, "jpg", list(range(1, min(upc, 8) + 1)))
                    else:
                        for gid in group_ids:
                            removed = self._docs.pop(gid, None)
                            if removed is not None:
                                self._close_all_doc_pools(removed, mark_closed=True)
                            self._evict_doc_cache(gid)
                        remaining = list(self._docs.keys())
                        if remaining:
                            info = self.get_doc_info(remaining[-1])
                            info["undone_label"] = label
                            info["closed_doc_ids"] = group_ids
                        else:
                            info = {"doc_id": None, "undone_label": label, "closed_doc_ids": group_ids}
            else:
                raise ValueError("لا توجد خطوة للتراجع عنها.")

        if warm_args is not None:
            self._schedule_warmup(*warm_args)
        return info

    def redo(self, doc_id: str) -> Dict:
        recreate_spec = None
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            if d.redo_stack:
                nxt_sources, nxt_plan, label, nxt_cs, nxt_mat = d.redo_stack.pop()
                cur_mat = d.pdf_bytes if d._bytes_rev == d.revision else None
                d.undo_stack.append((dict(d.sources), list(d.page_plan), label, list(d.colorspaces), cur_mat))
                d.sources = dict(nxt_sources)
                d.page_plan = list(nxt_plan)
                d.colorspaces = list(nxt_cs)
                d.dirty = True
                d.revision += 1
                if nxt_mat is not None:
                    d.pdf_bytes = nxt_mat
                    d._bytes_rev = d.revision
                else:
                    d._bytes_rev = -1
                self._sync_plan_indices(d)
                self._prune_unused_source_pools(d)
                info = self.get_doc_info(doc_id)
                info["redone_label"] = label
            elif d.derived_redo_stack:
                entry = d.derived_redo_stack.pop()
                recreate_spec = (entry, self.get_bytes(doc_id), d.name)
            else:
                raise ValueError("لا توجد خطوة لإعادتها.")

        if recreate_spec is not None:
            entry, cur_src_bytes, cur_src_name = recreate_spec
            docs_spec = entry.get("docs") or []
            if not docs_spec:
                raise ValueError("لا توجد خطوة لإعادتها.")
            first_src_bytes = docs_spec[0].get("origin_source_bytes") or cur_src_bytes
            first_src_name = docs_spec[0].get("origin_source_name") or cur_src_name
            recreated = self.create_derived_batch(
                [(item["name"], item["pdf_bytes"]) for item in docs_spec],
                origin_doc_id=doc_id,
                action_label=entry.get("label") or "تعديل",
                origin_source_bytes=first_src_bytes,
                origin_source_name=first_src_name,
                dirty=bool(docs_spec[0].get("dirty", True)),
                clear_origin_redo=False,
            )
            info = dict(recreated[-1])
            info["redone_label"] = entry.get("label") or ""
            info["created_docs"] = recreated
            return info

        return info

    def save_doc(self, doc_id: str, target_path: Optional[str] = None) -> Dict:
        data_bytes = self.get_bytes(doc_id)
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            out_path = target_path or d.source_path
            if not out_path:
                raise ValueError("حدد مساراً لحفظ الملف.")
            abs_out = os.path.abspath(out_path)
            parent = os.path.dirname(abs_out)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{abs_out}.tmp.{os.getpid()}.{threading.get_ident()}"
            try:
                with open(tmp_path, "wb") as f:
                    f.write(data_bytes)
                    f.flush()
                os.replace(tmp_path, abs_out)
            except Exception:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
                raise
            d.source_path = abs_out
            d.name = os.path.basename(abs_out)
            d.dirty = False
            self._add_recent(abs_out)
            return self.get_doc_info(doc_id)

    def mark_clean(self, doc_id: str, new_name: Optional[str] = None) -> Dict:
        """Clear dirty state after a client-side save (e.g. File System Access API)."""
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            if new_name:
                clean_name = os.path.basename(str(new_name).strip()) or d.name
                if not clean_name.lower().endswith(".pdf"):
                    clean_name += ".pdf"
                d.name = clean_name
            d.dirty = False
            return self.get_doc_info(doc_id)

    def put_temp_file(self, name: str, raw: bytes) -> Dict:
        """Store an uploaded auxiliary PDF buffer (used by Merge / Insert) without opening a tab."""
        if not raw:
            raise ValueError("الملف المرفوع فارغ.")
        test_doc, raw = _open_pymupdf_pdf_bytes(raw)
        try:
            page_count = len(test_doc)
            if page_count == 0:
                raise ValueError("ملف PDF فارغ ولا يحتوي على صفحات.")
        finally:
            test_doc.close()
        clean_name = os.path.basename(str(name or "uploaded.pdf").strip()) or "uploaded.pdf"
        if not clean_name.lower().endswith(".pdf"):
            clean_name += ".pdf"
        with self._lock:
            temp_id = "tmp_" + uuid.uuid4().hex[:10]
            self._temp_files[temp_id] = (clean_name, raw)
            while len(self._temp_files) > MAX_TEMP_FILES:
                self._temp_files.popitem(last=False)
            return {"temp_id": temp_id, "name": clean_name, "page_count": page_count}

    def get_temp_file(self, temp_id: str) -> Tuple[str, bytes]:
        """Retrieve a previously uploaded auxiliary PDF buffer by temp_id."""
        with self._lock:
            item = self._temp_files.get(temp_id)
            if not item:
                raise KeyError(f"الملف المؤقت غير موجود أو انتهت صلاحيته: {temp_id}")
            self._temp_files.move_to_end(temp_id)
            return item

    def render_page_image(
        self,
        doc_id: str,
        page_num_1based: int,
        scale: float = 1.5,
        is_thumb: bool = False,
        fmt: str = "png",
        prefetch: bool = True,
        page_key: Optional[str] = None,
    ) -> bytes:
        fmt_norm = "jpg" if str(fmt).lower() in ("jpg", "jpeg") else "png"
        eff_scale = 1.0 if is_thumb else (round(max(0.05, min(4.0, float(scale))) * 20.0) / 20.0)
        tag = f"{'th' if is_thumb else 'pg'}_{eff_scale:.2f}_{fmt_norm}"

        resolved_pno = max(1, int(page_num_1based))
        while True:
            wait_ev: Optional[threading.Event] = None
            with self._lock:
                d = self._docs.get(doc_id)
                if not d:
                    raise KeyError(f"المستند غير مفتوح: {doc_id}")
                rev = d.revision
                pc = len(d.page_plan)
                if pc == 0:
                    raise ValueError("المستند فارغ.")

                if page_key:
                    pk = str(page_key)
                    cached = self._png_cache.get((doc_id, pk, tag))
                    if cached is not None:
                        self._png_cache.move_to_end((doc_id, pk, tag))
                        img_bytes = cached
                        idx_c = d._key_index.get(pk)
                        if idx_c is not None:
                            resolved_pno = idx_c + 1
                        break
                    idx_lookup = d._key_index.get(pk)
                    if idx_lookup is None:
                        raise KeyError(f"الصفحة غير موجودة: {pk}")
                    spec = d.page_plan[idx_lookup]
                    resolved_pno = idx_lookup + 1
                else:
                    idx_lookup = max(0, min(pc - 1, int(page_num_1based) - 1))
                    spec = d.page_plan[idx_lookup]
                    pk = spec.key
                    resolved_pno = idx_lookup + 1
                    cached = self._png_cache.get((doc_id, pk, tag))
                    if cached is not None:
                        self._png_cache.move_to_end((doc_id, pk, tag))
                        img_bytes = cached
                        break

                key = (doc_id, pk, tag)
                existing_ev = self._inflight.get(key)
                if existing_ev is not None:
                    wait_ev = existing_ev
                else:
                    self._inflight[key] = threading.Event()

            if wait_ev is not None:
                wait_ev.wait(timeout=15.0)
                continue

            try:
                pm = self._checkout_src_doc(d, spec.src_id)
                try:
                    idx = max(0, min(len(pm) - 1, spec.src_page))
                    pg = pm[idx]
                    rd = spec.rot_delta % 360
                    orig_rot = int(pg.rotation) % 360
                    if rd:
                        pg.set_rotation((orig_rot + rd) % 360)
                    try:
                        if is_thumb:
                            vr = pg.rect
                            zoom = min(
                                0.45,
                                170.0 / max(1.0, float(vr.width)),
                                220.0 / max(1.0, float(vr.height)),
                            )
                            mat = pymupdf.Matrix(zoom, zoom)
                        else:
                            mat = pymupdf.Matrix(eff_scale, eff_scale)
                        pix = pg.get_pixmap(matrix=mat, alpha=False)
                        if fmt_norm == "jpg":
                            img_bytes = pix.tobytes("jpeg", jpg_quality=(74 if is_thumb else 86))
                        else:
                            img_bytes = pix.tobytes("png")
                    finally:
                        if rd:
                            pg.set_rotation(orig_rot)
                finally:
                    self._return_src_doc(d, spec.src_id, pm)

                with self._lock:
                    cur = self._docs.get(doc_id)
                    if cur and (pk in cur._key_index):
                        self._put_cache((doc_id, pk, tag), img_bytes)
                break
            finally:
                with self._lock:
                    done_ev = self._inflight.pop(key, None)
                    if done_ev is not None:
                        done_ev.set()

        if prefetch and not is_thumb and not self._closed and pc > 0:
            adj = [
                p
                for p in (
                    resolved_pno + 1,
                    resolved_pno + 2,
                    resolved_pno - 1,
                )
                if 1 <= p <= pc
            ]
            th_end = min(pc, resolved_pno + 6)
            th_pages = list(range(max(1, resolved_pno), th_end + 1))
            self._schedule_warmup(doc_id, rev, adj, eff_scale, fmt_norm, th_pages)

        return img_bytes

    def render_page_png(
        self, doc_id: str, page_num_1based: int, scale: float = 1.5, is_thumb: bool = False
    ) -> bytes:
        return self.render_page_image(
            doc_id, page_num_1based, scale=scale, is_thumb=is_thumb, fmt="png"
        )

    def search_text(self, doc_id: str, query: str) -> Dict:
        q = str(query or "").strip()
        if not q:
            return {"query": q, "total_hits": 0, "matches": []}
        raw_bytes = self.get_bytes(doc_id)
        matches: List[Dict] = []
        total_hits = 0
        with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
            for idx in range(len(doc)):
                pg = doc[idx]
                rects = pg.search_for(q)
                if rects:
                    vr = pg.rect
                    w = max(1.0, float(vr.width))
                    h = max(1.0, float(vr.height))
                    boxes = [
                        [
                            round(float(r.x0) / w, 4),
                            round(float(r.y0) / h, 4),
                            round(float(r.x1) / w, 4),
                            round(float(r.y1) / h, 4),
                        ]
                        for r in rects
                    ]
                    matches.append({"page": idx + 1, "count": len(boxes), "boxes": boxes})
                    total_hits += len(boxes)
        return {"query": q, "total_hits": total_hits, "matches": matches}
