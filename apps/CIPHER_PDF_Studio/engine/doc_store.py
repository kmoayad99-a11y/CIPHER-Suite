"""Thread-safe multi-document PDF store with Undo/Redo, Preflight metadata, and LRU render cache."""

from __future__ import annotations

from collections import OrderedDict
import concurrent.futures
from dataclasses import dataclass, field
import os
import threading
import uuid
from typing import Dict, List, Optional, Tuple

import pymupdf

from .units import PT_PER_CM, PT_PER_MM, get_page_visual_boxes

MAX_UNDO_STATES = 25
MAX_CACHE_ENTRIES = 1200
MAX_CACHE_BYTES = 256 * 1024 * 1024
MAX_TEMP_FILES = 30
HANDLE_POOL_SIZE = min(8, max(4, os.cpu_count() or 4))


@dataclass
class OpenDocument:
    doc_id: str
    name: str
    pdf_bytes: bytes
    source_path: Optional[str] = None
    dirty: bool = False
    revision: int = 1
    page_count: int = 0
    page_keys: List[str] = field(default_factory=list)
    _next_page_key_seq: int = 1
    closed: bool = False
    undo_stack: List[Tuple[bytes, str, Optional[List[str]]]] = field(default_factory=list)
    redo_stack: List[Tuple[bytes, str, Optional[List[str]]]] = field(default_factory=list)
    origin_doc_id: Optional[str] = None
    origin_action_label: str = ""
    origin_group_ids: List[str] = field(default_factory=list)
    origin_source_bytes: Optional[bytes] = None
    origin_source_name: str = ""
    derived_redo_stack: List[Dict] = field(default_factory=list)
    preflight_cache: Optional[Dict] = None
    preflight_rev: int = -1
    _pm_pool: List[Tuple[pymupdf.Document, int]] = field(default_factory=list, repr=False)
    _pool_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)


def _rect_to_list(r: pymupdf.Rect) -> List[float]:
    return [round(float(r.x0), 2), round(float(r.y0), 2), round(float(r.x1), 2), round(float(r.y1), 2)]


def _inspect_opened_doc(doc: pymupdf.Document) -> Dict:
    """Extract per-page sizes, trim/bleed boxes, and document colorspace summary from an open PyMuPDF doc."""
    pages_info: List[Dict] = []
    colorspaces = set()
    page_count = len(doc)
    for idx in range(page_count):
        pg = doc[idx]
        vr = pg.rect
        mb = pg.mediabox
        vbox = get_page_visual_boxes(pg)
        pages_info.append({
            "page": idx + 1,
            "width_pt": round(float(vr.width), 2),
            "height_pt": round(float(vr.height), 2),
            "width_cm": round(float(vr.width) / PT_PER_CM, 2),
            "height_cm": round(float(vr.height) / PT_PER_CM, 2),
            "width_mm": round(float(vr.width) / PT_PER_MM, 1),
            "height_mm": round(float(vr.height) / PT_PER_MM, 1),
            "rotation": int(pg.rotation),
            "mediabox": _rect_to_list(mb),
            "cropbox": [round(v, 2) for v in vbox["crop_vis"]],
            "trimbox": [round(v, 2) for v in vbox["trim_vis"]],
            "bleedbox": [round(v, 2) for v in vbox["bleed_vis"]],
            "has_bleed": vbox["has_bleed"],
            "bleed_margins_pt": vbox["bleed_margins_pt"],
        })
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


class DocumentStore:
    """In-memory multi-tab PDF manager with parallel handle pool, Undo/Redo stacks, and byte-bounded cache."""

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
                self._invalidate_doc_runtime(d, mark_closed=True)

    def _invalidate_doc_runtime(self, d: OpenDocument, mark_closed: bool = False) -> None:
        with d._pool_lock:
            if mark_closed:
                d.closed = True
            while d._pm_pool:
                pm, _rev = d._pm_pool.pop()
                try:
                    pm.close()
                except Exception:
                    pass
            d.preflight_cache = None
            d.preflight_rev = -1

    def _checkout_pm_doc(self, d: OpenDocument) -> Tuple[pymupdf.Document, int]:
        """Borrow a PyMuPDF document handle for `d.revision`, opening outside locks for multi-core parallelism."""
        with d._pool_lock:
            rev = d.revision
            raw = d.pdf_bytes
            while d._pm_pool:
                pm, pm_rev = d._pm_pool.pop()
                if pm_rev == rev:
                    return pm, rev
                try:
                    pm.close()
                except Exception:
                    pass
        pm = pymupdf.open(stream=raw, filetype="pdf")
        return pm, rev

    def _return_pm_doc(self, d: OpenDocument, pm: pymupdf.Document, rev: int) -> None:
        with d._pool_lock:
            if rev == d.revision and not d.closed and len(d._pm_pool) < HANDLE_POOL_SIZE:
                d._pm_pool.append((pm, rev))
                return
        try:
            pm.close()
        except Exception:
            pass

    def _alloc_page_keys(self, d: OpenDocument, count: int) -> List[str]:
        start = d._next_page_key_seq
        d._next_page_key_seq = start + max(0, count)
        return [f"k{i}" for i in range(start, start + max(0, count))]

    def _ensure_page_keys(self, d: OpenDocument, count: int) -> List[str]:
        if len(d.page_keys) != count:
            d.page_keys = self._alloc_page_keys(d, count)
        return d.page_keys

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
        eff_scale = round(max(0.25, min(4.0, float(scale))) * 20.0) / 20.0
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
                    if not cur or cur.revision != rev:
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
        if not path or not os.path.exists(path):
            raise FileNotFoundError(f"الملف غير موجود: {path}")
        with open(path, "rb") as f:
            raw = f.read()
        abs_p = os.path.abspath(path)
        name = os.path.basename(abs_p)
        from .pdf_ops import image_bytes_to_pdf_bytes, is_image_filename
        if is_image_filename(name):
            pdf_raw, _pc = image_bytes_to_pdf_bytes(raw, name)
            stem = os.path.splitext(name)[0] or "image"
            return self.create_from_bytes(f"{stem}.pdf", pdf_raw, source_path=None, dirty=True)
        with pymupdf.open(stream=raw, filetype="pdf") as test_doc:
            if test_doc.is_encrypted:
                raise ValueError("ملف PDF محمي بكلمة مرور — يرجى فك الحماية أولاً.")
            pc = len(test_doc)
            if pc == 0:
                raise ValueError("ملف PDF فارغ ولا يحتوي على صفحات.")
            pre = inspect_pdf_preflight(raw, pm_doc=test_doc)
        abs_p = os.path.abspath(path)
        name = os.path.basename(abs_p)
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
                page_count=pc,
                preflight_cache=pre,
                preflight_rev=1,
            )
            self._ensure_page_keys(new_doc, pc)
            self._docs[doc_id] = new_doc
            self._add_recent(abs_p)
            info = self.get_doc_info(doc_id)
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
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as test_doc:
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
                page_count=pc,
                preflight_cache=pre,
                preflight_rev=1,
            )
            self._ensure_page_keys(new_doc, pc)
            self._docs[doc_id] = new_doc
            info = self.get_doc_info(doc_id)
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
        prepared: List[Tuple[str, bytes, int, Dict]] = []
        for raw_name, raw_bytes in items:
            with pymupdf.open(stream=raw_bytes, filetype="pdf") as test_doc:
                pc = len(test_doc)
                if pc == 0:
                    raise ValueError("الملف الناتج لا يحتوي على أي صفحات.")
                pre = inspect_pdf_preflight(raw_bytes, pm_doc=test_doc)
            clean_name = raw_name or "document.pdf"
            if not clean_name.lower().endswith(".pdf"):
                clean_name += ".pdf"
            prepared.append((clean_name, raw_bytes, pc, pre))

        group_ids = [uuid.uuid4().hex[:10] for _ in prepared]
        infos: List[Dict] = []
        with self._lock:
            if clear_origin_redo and origin_doc_id and origin_doc_id in self._docs:
                self._docs[origin_doc_id].derived_redo_stack.clear()
            for idx, (clean_name, raw_bytes, pc, pre) in enumerate(prepared):
                did = group_ids[idx]
                new_doc = OpenDocument(
                    doc_id=did,
                    name=clean_name,
                    pdf_bytes=raw_bytes,
                    source_path=None,
                    dirty=dirty,
                    page_count=pc,
                    origin_doc_id=origin_doc_id,
                    origin_action_label=action_label,
                    origin_group_ids=list(group_ids),
                    origin_source_bytes=origin_source_bytes if len(prepared) == 1 else (origin_source_bytes if idx == 0 else None),
                    origin_source_name=origin_source_name,
                    preflight_cache=pre,
                    preflight_rev=1,
                )
                self._ensure_page_keys(new_doc, pc)
                self._docs[did] = new_doc
            for did in group_ids:
                infos.append(self.get_doc_info(did))
        for did, (_clean_name, _raw_bytes, pc, _pre) in zip(group_ids, prepared):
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
                self._invalidate_doc_runtime(removed, mark_closed=True)
            self._evict_doc_cache(doc_id)
            return removed is not None

    def list_docs(self) -> List[Dict]:
        with self._lock:
            out = []
            for d in self._docs.values():
                pc = d.page_count
                if pc <= 0:
                    pm, rev = self._checkout_pm_doc(d)
                    try:
                        pc = len(pm)
                        d.page_count = pc
                    finally:
                        self._return_pm_doc(d, pm, rev)
                out.append({
                    "doc_id": d.doc_id,
                    "name": d.name,
                    "source_path": d.source_path,
                    "dirty": d.dirty,
                    "revision": d.revision,
                    "page_count": pc,
                    "can_undo": len(d.undo_stack) > 0 or bool(d.origin_action_label),
                    "can_redo": len(d.redo_stack) > 0 or len(d.derived_redo_stack) > 0,
                    "undo_label": d.undo_stack[-1][1] if d.undo_stack else d.origin_action_label,
                    "redo_label": (
                        d.redo_stack[-1][1]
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
            return d.pdf_bytes

    def get_name(self, doc_id: str) -> str:
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            return d.name

    def get_doc_info(self, doc_id: str) -> Dict:
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            if d.preflight_cache is not None and d.preflight_rev == d.revision:
                pre = d.preflight_cache
            else:
                pm, rev = self._checkout_pm_doc(d)
                try:
                    pre = inspect_pdf_preflight(d.pdf_bytes, pm_doc=pm)
                finally:
                    self._return_pm_doc(d, pm, rev)
                d.preflight_cache = pre
                d.preflight_rev = rev
                d.page_count = pre["page_count"]
            pkeys = self._ensure_page_keys(d, int(pre["page_count"]))
            pages_with_keys = [
                {**p, "key": pkeys[i]}
                for i, p in enumerate(pre["pages"])
            ]
            pre_out = {**pre, "pages": pages_with_keys}
            return {
                "doc_id": d.doc_id,
                "name": d.name,
                "source_path": d.source_path,
                "dirty": d.dirty,
                "revision": d.revision,
                "can_undo": len(d.undo_stack) > 0 or bool(d.origin_action_label),
                "can_redo": len(d.redo_stack) > 0 or len(d.derived_redo_stack) > 0,
                "undo_label": d.undo_stack[-1][1] if d.undo_stack else d.origin_action_label,
                "redo_label": (
                    d.redo_stack[-1][1]
                    if d.redo_stack
                    else (d.derived_redo_stack[-1]["label"] if d.derived_redo_stack else "")
                ),
                "size_bytes": len(d.pdf_bytes),
                **pre_out,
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

    def commit_mutation(
        self,
        doc_id: str,
        new_bytes: bytes,
        action_label: str = "تعديل",
        source_order: Optional[List[Optional[int]]] = None,
        invalidated_indices: Optional[List[int]] = None,
    ) -> Dict:
        with pymupdf.open(stream=new_bytes, filetype="pdf") as check_doc:
            pc = len(check_doc)
            if pc == 0:
                raise ValueError("لا يمكن ترك المستند بدون صفحات.")
            pre = inspect_pdf_preflight(new_bytes, pm_doc=check_doc)
        warm_pages: List[int] = []
        warm_thumbs: List[int] = []
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            old_keys = list(self._ensure_page_keys(d, max(d.page_count, len(d.page_keys))))
            preserved_cache = False
            with d._pool_lock:
                self._invalidate_doc_runtime(d)
                d.undo_stack.append((d.pdf_bytes, action_label, list(old_keys)))
                if len(d.undo_stack) > MAX_UNDO_STATES:
                    d.undo_stack.pop(0)
                d.redo_stack.clear()
                d.derived_redo_stack.clear()
                d.pdf_bytes = new_bytes
                d.dirty = True
                d.revision += 1
                d.page_count = pc
                d.preflight_cache = pre
                d.preflight_rev = d.revision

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
                    d.page_keys = new_keys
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
                    d.page_keys = new_keys
                else:
                    d.page_keys = self._alloc_page_keys(d, pc)
                    warm_pages = [p for p in (1, 2) if p <= pc]
                    warm_thumbs = list(range(1, min(pc, 8) + 1))

            if not preserved_cache:
                self._evict_doc_cache(doc_id)
            info = self.get_doc_info(doc_id)
        if warm_pages or warm_thumbs:
            self._schedule_warmup(doc_id, info["revision"], warm_pages, 1.45, "jpg", warm_thumbs)
        return info

    def undo(self, doc_id: str) -> Dict:
        warm_args = None
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")

            # 1. Normal in-place mutation undo
            if d.undo_stack:
                with d._pool_lock:
                    self._invalidate_doc_runtime(d)
                    snap = d.undo_stack.pop()
                    prev_bytes, label = snap[0], snap[1]
                    prev_keys = snap[2] if len(snap) > 2 else None
                    d.redo_stack.append((d.pdf_bytes, label, list(d.page_keys)))
                    d.pdf_bytes = prev_bytes
                    d.dirty = True
                    d.revision += 1
                    d.page_count = 0
                    if prev_keys is not None:
                        d.page_keys = list(prev_keys)
                    else:
                        d.page_keys = []
                if prev_keys is None:
                    self._evict_doc_cache(doc_id)
                info = self.get_doc_info(doc_id)
                info["undone_label"] = label
                upc = info["page_count"]
                if prev_keys is None:
                    warm_args = (doc_id, info["revision"], [p for p in (1, 2) if p <= upc], 1.45, "jpg", list(range(1, min(upc, 8) + 1)))

            # 2. Derived tool-created document undo (booklet, slides, resize, n-up, step-repeat, trim-shift, compress, split, merge)
            elif d.origin_action_label:
                label = d.origin_action_label
                origin_id = d.origin_doc_id
                group_ids = [gid for gid in (d.origin_group_ids or [doc_id]) if gid in self._docs]
                if doc_id not in group_ids:
                    group_ids.append(doc_id)

                if origin_id and origin_id in self._docs and origin_id not in group_ids:
                    # Origin tab is still open: snapshot created tab(s) for Ctrl+Y Redo, close them, and return to origin
                    origin_doc = self._docs[origin_id]
                    snap_docs = []
                    for gid in group_ids:
                        gd = self._docs.get(gid)
                        if gd is not None:
                            snap_docs.append({
                                "name": gd.name,
                                "pdf_bytes": gd.pdf_bytes,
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
                            self._invalidate_doc_runtime(removed, mark_closed=True)
                        self._evict_doc_cache(gid)
                    info = self.get_doc_info(origin_id)
                    info["undone_label"] = label
                    info["closed_doc_ids"] = group_ids
                else:
                    # Origin tab was closed or absent: revert in-place if source bytes snapshot exists, else close group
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
                                self._invalidate_doc_runtime(removed, mark_closed=True)
                            self._evict_doc_cache(gid)
                            extra_closed.append(gid)
                        with d._pool_lock:
                            self._invalidate_doc_runtime(d)
                            d.redo_stack.append((d.pdf_bytes, label, list(d.page_keys)))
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
                            d.page_count = 0
                            d.page_keys = []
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
                                self._invalidate_doc_runtime(removed, mark_closed=True)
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
        warm_args = None
        recreate_spec = None
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
            if d.redo_stack:
                with d._pool_lock:
                    self._invalidate_doc_runtime(d)
                    snap = d.redo_stack.pop()
                    nxt_bytes, label = snap[0], snap[1]
                    nxt_keys = snap[2] if len(snap) > 2 else None
                    d.undo_stack.append((d.pdf_bytes, label, list(d.page_keys)))
                    d.pdf_bytes = nxt_bytes
                    d.dirty = True
                    d.revision += 1
                    d.page_count = 0
                    if nxt_keys is not None:
                        d.page_keys = list(nxt_keys)
                    else:
                        d.page_keys = []
                if nxt_keys is None:
                    self._evict_doc_cache(doc_id)
                info = self.get_doc_info(doc_id)
                info["redone_label"] = label
                rpc = info["page_count"]
                if nxt_keys is None:
                    warm_args = (doc_id, info["revision"], [p for p in (1, 2) if p <= rpc], 1.45, "jpg", list(range(1, min(rpc, 8) + 1)))
            elif d.derived_redo_stack:
                entry = d.derived_redo_stack.pop()
                recreate_spec = (entry, d.pdf_bytes, d.name)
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

        if warm_args is not None:
            self._schedule_warmup(*warm_args)
        return info

    def save_doc(self, doc_id: str, target_path: Optional[str] = None) -> Dict:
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
                    f.write(d.pdf_bytes)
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
        with pymupdf.open(stream=raw, filetype="pdf") as test_doc:
            if test_doc.is_encrypted:
                raise ValueError("ملف PDF محمي بكلمة مرور — يرجى فك الحماية أولاً.")
            page_count = len(test_doc)
            if page_count == 0:
                raise ValueError("ملف PDF فارغ ولا يحتوي على صفحات.")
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
        eff_scale = 1.0 if is_thumb else (round(max(0.25, min(4.0, float(scale))) * 20.0) / 20.0)
        tag = f"{'th' if is_thumb else 'pg'}_{eff_scale:.2f}_{fmt_norm}"

        resolved_pno = max(1, int(page_num_1based))
        while True:
            wait_ev: Optional[threading.Event] = None
            with self._lock:
                d = self._docs.get(doc_id)
                if not d:
                    raise KeyError(f"المستند غير مفتوح: {doc_id}")
                rev = d.revision
                pc = d.page_count
                if pc > 0:
                    pkeys = self._ensure_page_keys(d, pc)
                else:
                    pkeys = d.page_keys

                if page_key:
                    pk = str(page_key)
                    cached = self._png_cache.get((doc_id, pk, tag))
                    if cached is not None:
                        self._png_cache.move_to_end((doc_id, pk, tag))
                        img_bytes = cached
                        if pk in pkeys:
                            resolved_pno = pkeys.index(pk) + 1
                        break
                    try:
                        idx_lookup = pkeys.index(pk)
                    except ValueError as exc:
                        raise KeyError(f"الصفحة غير موجودة: {pk}") from exc
                    resolved_pno = idx_lookup + 1
                else:
                    idx_lookup = max(0, min(max(0, len(pkeys) - 1), int(page_num_1based) - 1))
                    pk = pkeys[idx_lookup] if pkeys else f"p{page_num_1based}"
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
                pm, pm_rev = self._checkout_pm_doc(d)
                if pm_rev != rev:
                    self._return_pm_doc(d, pm, pm_rev)
                    continue
                try:
                    if pc <= 0:
                        pc = len(pm)
                    idx = max(0, min(len(pm) - 1, resolved_pno - 1))
                    pg = pm[idx]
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
                    self._return_pm_doc(d, pm, pm_rev)

                with self._lock:
                    cur = self._docs.get(doc_id)
                    if cur and cur.revision == pm_rev:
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
        with self._lock:
            d = self._docs.get(doc_id)
            if not d:
                raise KeyError(f"المستند غير مفتوح: {doc_id}")
        matches: List[Dict] = []
        total_hits = 0
        doc, rev = self._checkout_pm_doc(d)
        try:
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
        finally:
            self._return_pm_doc(d, doc, rev)
        return {"query": q, "total_hits": total_hits, "matches": matches}
