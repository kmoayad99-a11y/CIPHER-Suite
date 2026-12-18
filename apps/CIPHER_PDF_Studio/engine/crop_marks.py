"""Vector crop marks, manual extended cut guides, fold marks, and frame borders drawn via PyMuPDF."""

from __future__ import annotations

from typing import Iterable, List, Set, Tuple

import pymupdf


def _round_coord(val: float) -> float:
    return round(float(val), 2)


def _clipped_h_seg(x0: float, x1: float, y: float, min_x: float, max_x: float) -> Tuple[float, float, float, float] | None:
    ax, bx = min(x0, x1), max(x0, x1)
    c0, c1 = max(min_x, ax), min(max_x, bx)
    if c1 - c0 >= 1.0:
        return (_round_coord(c0), _round_coord(y), _round_coord(c1), _round_coord(y))
    return None


def _clipped_v_seg(x: float, y0: float, y1: float, min_y: float, max_y: float) -> Tuple[float, float, float, float] | None:
    ay, by = min(y0, y1), max(y0, y1)
    c0, c1 = max(min_y, ay), min(max_y, by)
    if c1 - c0 >= 1.0:
        return (_round_coord(x), _round_coord(c0), _round_coord(x), _round_coord(c1))
    return None


def draw_crop_marks(
    page: pymupdf.Page,
    cell_rects: Iterable[Tuple[float, float, float, float]],
    length_pt: float = 22.68,
    offset_pt: float = 4.25,
    line_width_pt: float = 0.1,
    style: str = "manual_extended",
    color: Tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> int:
    """Draw vector guillotine crop marks around placed cells on a PDF page.

    `cell_rects` items are `(x0, y0, x1, y1)` in PyMuPDF page coordinates (y-down).
    Styles: `"manual_extended"` (default long outer marks + inner gap ticks), `"outer_only"`, `"all"`.
    """
    rects = [tuple(float(v) for v in r) for r in cell_rects if (r[2] - r[0] > 0.5 and r[3] - r[1] > 0.5)]
    if not rects or length_pt <= 0:
        return 0

    st = (style or "manual_extended").strip().lower()
    segments: Set[Tuple[float, float, float, float]] = set()
    L = max(2.0, float(length_pt))
    off = max(0.0, float(offset_pt))
    pr = page.rect
    px0, py0 = float(pr.x0) + 1.5, float(pr.y0) + 1.5
    px1, py1 = float(pr.x1) - 1.5, float(pr.y1) - 1.5

    if st in ("outer_only", "manual_extended"):
        xs = sorted({_round_coord(r[0]) for r in rects} | {_round_coord(r[2]) for r in rects})
        ys = sorted({_round_coord(r[1]) for r in rects} | {_round_coord(r[3]) for r in rects})
        min_x, max_x = xs[0], xs[-1]
        min_y, max_y = ys[0], ys[-1]
        for x in xs:
            for seg in (
                _clipped_v_seg(x, min_y - off - L, min_y - off, py0, py1),
                _clipped_v_seg(x, max_y + off, max_y + off + L, py0, py1),
            ):
                if seg:
                    segments.add(seg)
        for y in ys:
            for seg in (
                _clipped_h_seg(min_x - off - L, min_x - off, y, px0, px1),
                _clipped_h_seg(max_x + off, max_x + off + L, y, px0, px1),
            ):
                if seg:
                    segments.add(seg)

        if st == "manual_extended":
            # Draw inner guillotine ticks across open horizontal/vertical gutters when gap allows
            for i in range(len(xs) - 1):
                gx0, gx1 = xs[i], xs[i + 1]
                gap = gx1 - gx0
                if gap <= 2.0 * off + 2.0:
                    continue
                if not any(r[0] + 0.5 < (gx0 + gx1) * 0.5 < r[2] - 0.5 for r in rects):
                    tick = min(L, gap * 0.5 - off - 0.5)
                    if tick >= 1.5:
                        for y in ys:
                            if py0 <= y <= py1:
                                for seg in (
                                    _clipped_h_seg(gx0 + off, gx0 + off + tick, y, px0, px1),
                                    _clipped_h_seg(gx1 - off - tick, gx1 - off, y, px0, px1),
                                ):
                                    if seg:
                                        segments.add(seg)
            for j in range(len(ys) - 1):
                gy0, gy1 = ys[j], ys[j + 1]
                gap = gy1 - gy0
                if gap <= 2.0 * off + 2.0:
                    continue
                if not any(r[1] + 0.5 < (gy0 + gy1) * 0.5 < r[3] - 0.5 for r in rects):
                    tick = min(L, gap * 0.5 - off - 0.5)
                    if tick >= 1.5:
                        for x in xs:
                            if px0 <= x <= px1:
                                for seg in (
                                    _clipped_v_seg(x, gy0 + off, gy0 + off + tick, py0, py1),
                                    _clipped_v_seg(x, gy1 - off - tick, gy1 - off, py0, py1),
                                ):
                                    if seg:
                                        segments.add(seg)
    else:
        # "all" (deduplicated corner ticks around every cell)
        for (x0, y0, x1, y1) in rects:
            rx0, ry0, rx1, ry1 = _round_coord(x0), _round_coord(y0), _round_coord(x1), _round_coord(y1)
            for vx in (rx0, rx1):
                for seg in (
                    _clipped_v_seg(vx, ry0 - off - L, ry0 - off, py0, py1),
                    _clipped_v_seg(vx, ry1 + off, ry1 + off + L, py0, py1),
                ):
                    if seg:
                        segments.add(seg)
            for vy in (ry0, ry1):
                for seg in (
                    _clipped_h_seg(rx0 - off - L, rx0 - off, vy, px0, px1),
                    _clipped_h_seg(rx1 + off, rx1 + off + L, vy, px0, px1),
                ):
                    if seg:
                        segments.add(seg)

    shape = page.new_shape()
    drawn = 0
    for (ax, ay, bx, by) in sorted(segments):
        if max(ax, bx) < pr.x0 or min(ax, bx) > pr.x1:
            continue
        if max(ay, by) < pr.y0 or min(ay, by) > pr.y1:
            continue
        shape.draw_line(pymupdf.Point(ax, ay), pymupdf.Point(bx, by))
        drawn += 1

    if drawn > 0:
        shape.finish(color=color, width=max(0.05, float(line_width_pt)))
        shape.commit(overlay=True)
    return drawn


def draw_fold_marks(
    page: pymupdf.Page,
    spread_rects: Iterable[Tuple[float, float, float, float]],
    length_pt: float = 14.0,
    offset_pt: float = 4.25,
    line_width_pt: float = 0.1,
    color: Tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> int:
    """Draw dashed spine-fold ticks at the top and bottom center of each booklet spread."""
    rects = [tuple(float(v) for v in r) for r in spread_rects if (r[2] - r[0] > 1.0 and r[3] - r[1] > 1.0)]
    if not rects or length_pt <= 0:
        return 0
    pr = page.rect
    py0, py1 = float(pr.y0) + 1.5, float(pr.y1) - 1.5
    L = max(2.0, float(length_pt))
    off = max(0.0, float(offset_pt))
    shape = page.new_shape()
    drawn = 0
    for (x0, y0, x1, y1) in rects:
        cx = _round_coord((x0 + x1) * 0.5)
        for seg in (
            _clipped_v_seg(cx, y0 - off - L, y0 - off, py0, py1),
            _clipped_v_seg(cx, y1 + off, y1 + off + L, py0, py1),
        ):
            if seg:
                shape.draw_line(pymupdf.Point(seg[0], seg[1]), pymupdf.Point(seg[2], seg[3]))
                drawn += 1
    if drawn > 0:
        shape.finish(color=color, width=max(0.05, float(line_width_pt)), dashes="[3 2]")
        shape.commit(overlay=True)
    return drawn


def draw_page_frames(
    page: pymupdf.Page,
    cell_rects: Iterable[Tuple[float, float, float, float]],
    line_width_pt: float = 0.15,
    color: Tuple[float, float, float] = (0.35, 0.35, 0.35),
) -> int:
    """Draw vector hairline rectangular frames around every placed cell."""
    rects = [tuple(float(v) for v in r) for r in cell_rects if (r[2] - r[0] > 0.5 and r[3] - r[1] > 0.5)]
    if not rects:
        return 0
    shape = page.new_shape()
    for (x0, y0, x1, y1) in rects:
        shape.draw_rect(pymupdf.Rect(x0, y0, x1, y1))
    shape.finish(color=color, fill=None, width=max(0.05, float(line_width_pt)))
    shape.commit(overlay=True)
    return len(rects)
