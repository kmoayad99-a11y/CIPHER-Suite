(function (global) {
  "use strict";

  var PT_PER_CM = 72.0 / 2.54;
  var PT_PER_MM = 72.0 / 25.4;

  function fmtDim(pt, unit) {
    if (unit === "mm") return (pt / PT_PER_MM).toFixed(1) + " مم";
    return (pt / PT_PER_CM).toFixed(2) + " سم";
  }

  /**
   * Attaches independent mouse-wheel zoom, drag-to-pan, double-click reset,
   * and a floating reset badge to a wizard/print preview canvas without zooming UI chrome.
   */
  function attachPreviewZoomPan(canvas) {
    if (!canvas || canvas._pzAttached) return;
    var wrap = canvas.parentElement;
    if (!wrap) return;

    canvas._pzAttached = true;
    var pz = {
      scale: 1,
      tx: 0,
      ty: 0,
      timer: null,
      dragging: false,
      startX: 0,
      startY: 0,
      origTx: 0,
      origTy: 0
    };
    canvas._pz = pz;
    wrap.title = "عجلة الماوس للتكبير/التصغير • اسحب للتحريك • نقر مزدوج لإعادة الضبط";

    var badge = wrap.querySelector(".prev-zoom-badge");
    if (!badge) {
      badge = document.createElement("button");
      badge.type = "button";
      badge.className = "prev-zoom-badge hidden";
      badge.title = "انقر لإعادة معاينة الشيت إلى 100%";
      wrap.appendChild(badge);
    }

    function applyPzTransform(scheduleHiRes) {
      pz.scale = Math.max(1.0, Math.min(4.5, pz.scale));
      if (pz.scale <= 1.01) {
        pz.scale = 1;
        pz.tx = 0;
        pz.ty = 0;
      } else {
        var cw = parseFloat(canvas.style.width) || wrap.clientWidth || 440;
        var ch = parseFloat(canvas.style.height) || wrap.clientHeight || 330;
        var maxTx = Math.max(0, (cw * pz.scale - wrap.clientWidth) / 2) + 32;
        var maxTy = Math.max(0, (ch * pz.scale - wrap.clientHeight) / 2) + 32;
        pz.tx = Math.max(-maxTx, Math.min(maxTx, pz.tx));
        pz.ty = Math.max(-maxTy, Math.min(maxTy, pz.ty));
      }

      canvas.style.transform = pz.scale === 1
        ? ""
        : ("translate(" + pz.tx.toFixed(1) + "px, " + pz.ty.toFixed(1) + "px) scale(" + pz.scale.toFixed(3) + ")");
      wrap.classList.toggle("is-zoomed", pz.scale > 1);
      badge.textContent = Math.round(pz.scale * 100) + "% ↺";
      badge.classList.toggle("hidden", pz.scale === 1);

      if (scheduleHiRes) {
        clearTimeout(pz.timer);
        pz.timer = setTimeout(function () {
          pz.timer = null;
          if (canvas.isConnected && typeof canvas._latestRedraw === "function") {
            canvas._latestRedraw();
          }
        }, 140);
      }
    }

    badge.addEventListener("click", function (e) {
      e.stopPropagation();
      pz.scale = 1;
      pz.tx = 0;
      pz.ty = 0;
      applyPzTransform(true);
    });

    wrap.addEventListener("wheel", function (e) {
      e.preventDefault();
      e.stopPropagation();
      var dy = e.deltaMode === 1 ? e.deltaY * 32 : (e.deltaMode === 2 ? e.deltaY * 240 : e.deltaY);
      var wr = wrap.getBoundingClientRect();
      var ox = e.clientX - (wr.left + wr.width / 2);
      var oy = e.clientY - (wr.top + wr.height / 2);
      var step = Math.max(-0.24, Math.min(0.24, -dy * 0.002));
      var newScale = Math.max(1.0, Math.min(4.5, pz.scale * Math.exp(step)));
      if (newScale <= 1.01) {
        pz.scale = 1;
        pz.tx = 0;
        pz.ty = 0;
      } else {
        var r = newScale / pz.scale;
        pz.tx = ox - (ox - pz.tx) * r;
        pz.ty = oy - (oy - pz.ty) * r;
        pz.scale = newScale;
      }
      applyPzTransform(true);
    }, { passive: false });

    wrap.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || pz.scale <= 1) return;
      if (e.target && e.target.closest(".prev-zoom-badge")) return;
      pz.dragging = true;
      pz.startX = e.clientX;
      pz.startY = e.clientY;
      pz.origTx = pz.tx;
      pz.origTy = pz.ty;
      wrap.classList.add("is-panning");
      if (wrap.setPointerCapture) {
        try { wrap.setPointerCapture(e.pointerId); } catch (_) {}
      }
    });

    wrap.addEventListener("pointermove", function (e) {
      if (!pz.dragging) return;
      pz.tx = pz.origTx + (e.clientX - pz.startX);
      pz.ty = pz.origTy + (e.clientY - pz.startY);
      applyPzTransform(false);
    });

    function stopPan() {
      if (!pz.dragging) return;
      pz.dragging = false;
      wrap.classList.remove("is-panning");
    }

    wrap.addEventListener("pointerup", stopPan);
    wrap.addEventListener("pointercancel", stopPan);

    wrap.addEventListener("dblclick", function (e) {
      if (e.target && e.target.closest(".prev-zoom-badge")) return;
      pz.scale = 1;
      pz.tx = 0;
      pz.ty = 0;
      applyPzTransform(true);
    });
  }

  function setupHiDpiCanvas(canvas) {
    attachPreviewZoomPan(canvas);
    var baseDpr = Math.min(2, global.devicePixelRatio || 1);
    var pzScale = (canvas._pz && canvas._pz.scale) ? canvas._pz.scale : 1;
    var dpr = Math.min(4, baseDpr * Math.min(2.2, Math.max(1, pzScale)));
    var parent = canvas.parentElement;
    var parentW = parent ? parent.clientWidth : 0;
    var parentH = parent ? parent.clientHeight : 0;
    var rect = (!parentW || !parentH) ? canvas.getBoundingClientRect() : { width: parentW, height: parentH };
    var rawW = parentW || rect.width || 440;
    var rawH = parentH || rect.height || 330;
    var cssW = Math.max(320, Math.min(520, Math.round(rawW)));
    var cssH = Math.max(260, Math.min(360, Math.round(rawH)));
    canvas.style.width = cssW + "px";
    canvas.style.height = cssH + "px";
    var bw = Math.round(cssW * dpr);
    var bh = Math.round(cssH * dpr);
    if (canvas.width !== bw || canvas.height !== bh) {
      canvas.width = bw;
      canvas.height = bh;
    }
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    return { ctx: ctx, cw: cssW, ch: cssH };
  }

  function watchThumb(canvas, img) {
    if (!img || img.complete) return;
    if (typeof Set !== "function") return;
    if (!img._redrawCanvases) img._redrawCanvases = new Set();
    if (img._redrawCanvases.has(canvas)) return;
    img._redrawCanvases.add(canvas);
    img.addEventListener("load", function () {
      img._redrawCanvases.delete(canvas);
      if (canvas.isConnected && typeof canvas._latestRedraw === "function") {
        canvas._latestRedraw();
      }
    }, { once: true });
  }

  function drawSheetBackground(ctx, x, y, w, h, label) {
    ctx.save();
    ctx.shadowColor = "rgba(0,0,0,0.45)";
    ctx.shadowBlur = 16;
    ctx.shadowOffsetY = 5;
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(x, y, w, h);
    ctx.restore();

    ctx.strokeStyle = "#64748b";
    ctx.lineWidth = 1.2;
    ctx.strokeRect(x, y, w, h);

    if (label) {
      ctx.fillStyle = "#cbd5e1";
      ctx.font = "11px Cairo, Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(label, x + w / 2, y + h + 16);
    }
  }

  function drawGridPreview(canvas, layout, thumbMap, opts) {
    if (!canvas || !layout) return;
    canvas._latestRedraw = function () { drawGridPreview(canvas, layout, thumbMap, opts); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var sw = layout.sheet_w_pt || 1;
    var sh = layout.sheet_h_pt || 1;

    var pad = 34;
    var sc = Math.min((cw - 2 * pad) / sw, (ch - 2 * pad - 10) / sh);
    var drawW = sw * sc;
    var drawH = sh * sc;
    var sx0 = (cw - drawW) / 2;
    var sy0 = (ch - 14 - drawH) / 2;

    var unit = (opts && opts.unit) || "cm";
    drawSheetBackground(ctx, sx0, sy0, drawW, drawH, fmtDim(sw, unit) + " × " + fmtDim(sh, unit));

    // Printable inner margin boundary
    var m = layout.margins_pt || { top: 0, bottom: 0, left: 0, right: 0 };
    if (m.top > 0 || m.left > 0 || m.right > 0 || m.bottom > 0) {
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "rgba(2, 132, 199, 0.55)";
      ctx.lineWidth = 1;
      ctx.strokeRect(
        sx0 + m.left * sc,
        sy0 + m.top * sc,
        Math.max(0, (sw - m.left - m.right) * sc),
        Math.max(0, (sh - m.top - m.bottom) * sc)
      );
      ctx.restore();
    }

    var sheets = layout.sheets || [];
    var sIdx = Math.max(0, Math.min(sheets.length - 1, (opts && opts.sheetIndex) || 0));
    var curSheet = sheets[sIdx];
    if (!curSheet) return;

    var itemRot = ((layout.item_rotate != null ? layout.item_rotate : (layout.rotate_item_90 ? 90 : 0)) % 360 + 360) % 360;
    var cells = curSheet.cells || [];
    var cellRects = [];
    for (var i = 0; i < cells.length; i++) {
      var cell = cells[i];
      var r = cell.rect;
      var rx = sx0 + r[0] * sc;
      var ry = sy0 + r[1] * sc;
      var rw = (r[2] - r[0]) * sc;
      var rh = (r[3] - r[1]) * sc;
      cellRects.push([rx, ry, rx + rw, ry + rh]);

      var img = thumbMap ? thumbMap[cell.src_page] : null;
      watchThumb(canvas, img);
      ctx.save();
      ctx.beginPath();
      ctx.rect(rx, ry, rw, rh);
      ctx.clip();
      if (img && img.complete && img.naturalWidth > 0) {
        if (itemRot === 90 || itemRot === 180 || itemRot === 270) {
          ctx.translate(rx + rw / 2, ry + rh / 2);
          ctx.rotate((itemRot * Math.PI) / 180);
          if (itemRot === 90 || itemRot === 270) {
            ctx.drawImage(img, -rh / 2, -rw / 2, rh, rw);
          } else {
            ctx.drawImage(img, -rw / 2, -rh / 2, rw, rh);
          }
        } else {
          ctx.drawImage(img, rx, ry, rw, rh);
        }
      } else {
        ctx.fillStyle = "#e2e8f0";
        ctx.fillRect(rx, ry, rw, rh);
      }
      ctx.restore();

      // Page number tag when multi-page N-up or Step & Repeat
      if (rw > 18 && rh > 16) {
        ctx.fillStyle = "rgba(15, 23, 42, 0.72)";
        ctx.fillRect(rx + 2, ry + 2, 18, 13);
        ctx.fillStyle = "#ffffff";
        ctx.font = "bold 9px Cairo, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(cell.src_page), rx + 11, ry + 8.5);
      }

      if (opts && opts.add_frames) {
        ctx.strokeStyle = "#334155";
        ctx.lineWidth = 0.9;
        ctx.strokeRect(rx, ry, rw, rh);
      } else {
        ctx.strokeStyle = "rgba(56, 189, 248, 0.45)";
        ctx.lineWidth = 0.6;
        ctx.strokeRect(rx, ry, rw, rh);
      }
    }

    // Guillotine crop marks visualization (shared helper)
    if (opts && opts.add_crop_marks && cellRects.length > 0) {
      drawCropMarksCanvas(
        ctx,
        cellRects,
        { x0: sx0, y0: sy0, x1: sx0 + drawW, y1: sy0 + drawH },
        sc,
        opts
      );
    }
  }

  function drawCropMarksCanvas(ctx, cellRects, sheetBox, sc, opts) {
    if (!cellRects || cellRects.length === 0) return;
    var L = Math.max(7, Math.min(22, (opts.crop_length_pt || 22.68) * sc));
    var O = Math.max(1.5, Math.min(8, (opts.crop_offset_pt || 4.25) * sc));
    var style = (opts.crop_style || "manual_extended").toLowerCase();
    var bx0 = sheetBox.x0 + 1.5, by0 = sheetBox.y0 + 1.5;
    var bx1 = sheetBox.x1 - 1.5, by1 = sheetBox.y1 - 1.5;

    ctx.save();
    ctx.strokeStyle = "#dc2626";
    ctx.lineWidth = 0.85;
    ctx.beginPath();

    function addClampedV(x, y0, y1) {
      var a = Math.max(by0, Math.min(y0, y1)), b = Math.min(by1, Math.max(y0, y1));
      if (b - a >= 1.5) { ctx.moveTo(x, a); ctx.lineTo(x, b); }
    }
    function addClampedH(x0, x1, y) {
      var a = Math.max(bx0, Math.min(x0, x1)), b = Math.min(bx1, Math.max(x0, x1));
      if (b - a >= 1.5) { ctx.moveTo(a, y); ctx.lineTo(b, y); }
    }

    if (style === "outer_only" || style === "manual_extended") {
      var xMap = {}, yMap = {};
      var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (var ci = 0; ci < cellRects.length; ci++) {
        var cr = cellRects[ci];
        xMap[cr[0].toFixed(1)] = cr[0]; xMap[cr[2].toFixed(1)] = cr[2];
        yMap[cr[1].toFixed(1)] = cr[1]; yMap[cr[3].toFixed(1)] = cr[3];
        minX = Math.min(minX, cr[0]); maxX = Math.max(maxX, cr[2]);
        minY = Math.min(minY, cr[1]); maxY = Math.max(maxY, cr[3]);
      }
      var xs = Object.keys(xMap).map(function (k) { return xMap[k]; }).sort(function (a, b) { return a - b; });
      var ys = Object.keys(yMap).map(function (k) { return yMap[k]; }).sort(function (a, b) { return a - b; });
      xs.forEach(function (x) {
        addClampedV(x, minY - O - L, minY - O);
        addClampedV(x, maxY + O, maxY + O + L);
      });
      ys.forEach(function (y) {
        addClampedH(minX - O - L, minX - O, y);
        addClampedH(maxX + O, maxX + O + L, y);
      });

      if (style === "manual_extended") {
        for (var i = 0; i < xs.length - 1; i++) {
          var gx0 = xs[i], gx1 = xs[i + 1], gap = gx1 - gx0;
          if (gap <= 2 * O + 3) continue;
          var midX = (gx0 + gx1) * 0.5;
          var spans = cellRects.some(function (r) { return r[0] + 1 < midX && midX < r[2] - 1; });
          if (!spans) {
            var tk = Math.min(L, gap * 0.5 - O - 0.5);
            if (tk >= 2) {
              ys.forEach(function (y) {
                addClampedH(gx0 + O, gx0 + O + tk, y);
                addClampedH(gx1 - O - tk, gx1 - O, y);
              });
            }
          }
        }
        for (var j = 0; j < ys.length - 1; j++) {
          var gy0 = ys[j], gy1 = ys[j + 1], gapY = gy1 - gy0;
          if (gapY <= 2 * O + 3) continue;
          var midY = (gy0 + gy1) * 0.5;
          var spansY = cellRects.some(function (r) { return r[1] + 1 < midY && midY < r[3] - 1; });
          if (!spansY) {
            var tkY = Math.min(L, gapY * 0.5 - O - 0.5);
            if (tkY >= 2) {
              xs.forEach(function (x) {
                addClampedV(x, gy0 + O, gy0 + O + tkY);
                addClampedV(x, gy1 - O - tkY, gy1 - O);
              });
            }
          }
        }
      }
    } else {
      for (var k = 0; k < cellRects.length; k++) {
        var c = cellRects[k];
        var x0 = c[0], y0 = c[1], x1 = c[2], y1 = c[3];
        addClampedV(x0, y0 - O - L, y0 - O);
        addClampedV(x1, y0 - O - L, y0 - O);
        addClampedV(x0, y1 + O, y1 + O + L);
        addClampedV(x1, y1 + O, y1 + O + L);
        addClampedH(x0 - O - L, x0 - O, y0);
        addClampedH(x0 - O - L, x0 - O, y1);
        addClampedH(x1 + O, x1 + O + L, y0);
        addClampedH(x1 + O, x1 + O + L, y1);
      }
    }
    ctx.stroke();
    ctx.restore();
  }

  function drawBookletPreview(canvas, meta, thumbMap, opts) {
    if (!canvas || !meta) return;
    canvas._latestRedraw = function () { drawBookletPreview(canvas, meta, thumbMap, opts); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var sw = meta.sheet_w_pt || 1;
    var sh = meta.sheet_h_pt || 1;
    var pad = 34;
    var sc = Math.min((cw - 2 * pad) / sw, (ch - 2 * pad - 18) / sh);
    var dw = sw * sc, dh = sh * sc;
    var sx0 = (cw - dw) / 2;
    var sy0 = (ch - 18 - dh) / 2;

    var unit = (opts && opts.unit) || "cm";
    var sideIdx = (opts && opts.sheetIndex) || 0;
    var showBack = Boolean(opts && opts.showBack);
    var sheets = meta.sheets || [];
    var sObj = sheets[Math.max(0, Math.min(sheets.length - 1, sideIdx))] || { front: [1, meta.original_pages], back: [null, null] };
    var pair = showBack ? sObj.back : sObj.front;
    var copies = meta.copies_per_sheet || 1;

    drawSheetBackground(
      ctx,
      sx0,
      sy0,
      dw,
      dh,
      (showBack ? "قفا الورقة " : "وجه الورقة ") + (sObj.sheet || 1) + (copies > 1 ? (" (" + copies + " كتيب/شيت)") : "") + " • " + fmtDim(sw, unit) + " × " + fmtDim(sh, unit)
    );

    var scale = (meta.scale_pct || 100) / 100.0;
    var pw = (meta.largest_w_cm || 10) * PT_PER_CM * scale * sc;
    var ph = (meta.largest_h_cm || 14) * PT_PER_CM * scale * sc;
    var pullSpine = meta.align_mode === "pull_to_spine";
    var slots = (meta.slots && meta.slots.length > 0) ? meta.slots : [[0, 0, sw, sh]];
    var slotCanvasRects = [];

    for (var sIdx = 0; sIdx < slots.length; sIdx++) {
      var sl = slots[sIdx];
      var slx0 = sx0 + sl[0] * sc;
      var sly0 = sy0 + sl[1] * sc;
      var slW = (sl[2] - sl[0]) * sc;
      var slH = (sl[3] - sl[1]) * sc;
      var midX = slx0 + slW / 2;
      var halfW = slW / 2;
      var hPw = Math.min(pw, halfW);
      var hPh = Math.min(ph, slH);
      slotCanvasRects.push([slx0, sly0, slx0 + slW, sly0 + slH]);

      function drawHalf(pno, isLeft) {
        var hx = pullSpine ? (isLeft ? (midX - hPw) : midX) : ((isLeft ? slx0 : midX) + (halfW - hPw) / 2);
        var hy = sly0 + (slH - hPh) / 2;
        ctx.fillStyle = pno ? "#f1f5f9" : "#e2e8f0";
        ctx.fillRect(hx, hy, hPw, hPh);
        var img = (pno && thumbMap) ? thumbMap[pno] : null;
        watchThumb(canvas, img);
        if (img && img.complete && img.naturalWidth > 0) {
          ctx.drawImage(img, hx, hy, hPw, hPh);
        }
        ctx.strokeStyle = "#334155";
        ctx.lineWidth = 0.85;
        ctx.strokeRect(hx, hy, hPw, hPh);

        if (hPw > 22 && hPh > 18) {
          var tagW = Math.min(40, hPw - 4);
          var tagH = Math.min(22, hPh - 4);
          ctx.fillStyle = "rgba(15, 23, 42, 0.82)";
          ctx.fillRect(hx + hPw / 2 - tagW / 2, hy + hPh / 2 - tagH / 2, tagW, tagH);
          ctx.fillStyle = "#ffffff";
          ctx.font = "bold 11px Cairo, sans-serif";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(pno ? ("ص " + pno) : "فارغة", hx + hPw / 2, hy + hPh / 2);
        }
      }

      drawHalf(pair[0], true);
      drawHalf(pair[1], false);

      // Center fold spine line for this booklet slot
      ctx.save();
      ctx.setLineDash([5, 3]);
      ctx.strokeStyle = "#0284c7";
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(midX, sly0 - 3);
      ctx.lineTo(midX, sly0 + slH + 3);
      ctx.stroke();
      ctx.restore();
    }

    if (meta.add_crop_marks && slotCanvasRects.length > 0) {
      drawCropMarksCanvas(
        ctx,
        slotCanvasRects,
        { x0: sx0, y0: sy0, x1: sx0 + dw, y1: sy0 + dh },
        sc,
        {
          add_crop_marks: true,
          crop_length_pt: meta.crop_length_pt,
          crop_offset_pt: meta.crop_offset_pt,
          crop_style: meta.crop_style || "manual_extended"
        }
      );
    }

    ctx.fillStyle = "#38bdf8";
    ctx.font = "bold 11px Cairo, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(meta.reading_dir === "rtl" ? "التجليد والطي عربي (يمين ← يسار)" : "English Booklet (LTR)", cw / 2, sy0 - 12);
  }

  function drawTrimShiftPreview(canvas, meta, pageImg, opts) {
    if (!canvas || !meta) return;
    canvas._latestRedraw = function () { drawTrimShiftPreview(canvas, meta, pageImg, opts); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var unit = (opts && opts.unit) || "cm";

    var ow = meta.orig_w_pt || 1;
    var oh = meta.orig_h_pt || 1;
    var dl = meta.d_left_pt || 0, dr = meta.d_right_pt || 0, dt = meta.d_top_pt || 0, db = meta.d_bottom_pt || 0;
    var nw = Math.max(8, ow + dl + dr);
    var nh = Math.max(8, oh + dt + db);

    var unionW = Math.max(ow, nw) + Math.abs(dl) + Math.abs(dr);
    var unionH = Math.max(oh, nh) + Math.abs(dt) + Math.abs(db);
    var pad = 34;
    var sc = Math.min((cw - 2 * pad) / Math.max(1, unionW), (ch - 2 * pad - 18) / Math.max(1, unionH));

    // Anchor original page centered in union space
    var cx = cw / 2;
    var cy = (ch - 14) / 2;
    var ox = cx - (ow * sc) / 2;
    var oy = cy - (oh * sc) / 2;
    var sx = (meta.shift_dx_pt || 0) * sc;
    var sy = -(meta.shift_dy_pt || 0) * sc;

    // New sheet bounds relative to original
    var nx = ox - dl * sc;
    var ny = oy - dt * sc;
    var nWpx = nw * sc;
    var nHpx = nh * sc;

    // Draw background new page
    drawSheetBackground(ctx, nx, ny, nWpx, nHpx, "المقاس الجديد: " + fmtDim(nw, unit) + " × " + fmtDim(nh, unit));

    // Draw page content shifted inside new clip
    ctx.save();
    ctx.beginPath();
    ctx.rect(nx, ny, nWpx, nHpx);
    ctx.clip();
    watchThumb(canvas, pageImg);
    if (pageImg && pageImg.complete && pageImg.naturalWidth > 0) {
      ctx.drawImage(pageImg, ox + sx, oy + sy, ow * sc, oh * sc);
    } else {
      ctx.fillStyle = "#e2e8f0";
      ctx.fillRect(ox + sx, oy + sy, ow * sc, oh * sc);
    }
    ctx.restore();

    // Draw original cropped areas (outside new page) in translucent red
    ctx.save();
    ctx.fillStyle = "rgba(239, 68, 68, 0.36)";
    ctx.strokeStyle = "#ef4444";
    ctx.setLineDash([4, 3]);
    if (dt < 0) ctx.fillRect(ox, oy, ow * sc, -dt * sc);
    if (db < 0) ctx.fillRect(ox, oy + oh * sc + db * sc, ow * sc, -db * sc);
    if (dl < 0) ctx.fillRect(ox, oy, -dl * sc, oh * sc);
    if (dr < 0) ctx.fillRect(ox + ow * sc + dr * sc, oy, -dr * sc, oh * sc);
    ctx.strokeRect(ox, oy, ow * sc, oh * sc);
    ctx.restore();

    // Highlight added empty space in cyan
    ctx.save();
    ctx.fillStyle = "rgba(56, 189, 248, 0.24)";
    if (dt > 0) ctx.fillRect(nx, ny, nWpx, dt * sc);
    if (db > 0) ctx.fillRect(nx, oy + oh * sc, nWpx, db * sc);
    if (dl > 0) ctx.fillRect(nx, ny, dl * sc, nHpx);
    if (dr > 0) ctx.fillRect(ox + ow * sc, ny, dr * sc, nHpx);
    ctx.restore();

    // Strong green border for final cut edge
    ctx.strokeStyle = "#10b981";
    ctx.lineWidth = 2;
    ctx.strokeRect(nx, ny, nWpx, nHpx);
  }

  function drawBleedPreview(canvas, opts, pageInfo, pageImg) {
    if (!canvas || !pageInfo) return;
    canvas._latestRedraw = function () { drawBleedPreview(canvas, opts, pageInfo, pageImg); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var unit = (opts && opts.unit) || "cm";

    var vw = pageInfo.width_pt || 595;
    var vh = pageInfo.height_pt || 842;
    var mode = (opts && opts.bleed_mode) || "fixed_all";
    var outside = Boolean(opts && opts.bleed_outside_visible);
    var foldSide = (opts && opts.fold_side) || "right";
    var pno = (pageInfo.page || 1);
    var isOdd = (pno % 2 === 1);

    var bt = 0, bb = 0, bl = 0, br = 0;
    if (mode === "fixed_all") {
      bt = bb = bl = br = Math.max(0, opts.bleed_pt || 0);
    } else if (mode === "three_except_fold") {
      bt = bb = bl = br = Math.max(0, opts.bleed_pt || 0);
      if (foldSide === "right") { if (isOdd) br = 0; else bl = 0; }
      else { if (isOdd) bl = 0; else br = 0; }
    } else if (mode === "four_separate") {
      bt = Math.max(0, opts.top_pt || 0);
      bb = Math.max(0, opts.bottom_pt || 0);
      bl = Math.max(0, opts.left_pt || 0);
      br = Math.max(0, opts.right_pt || 0);
    } else if (mode === "from_crop_and_media") {
      var bm = pageInfo.bleed_margins_pt || {};
      bt = bm.top || 8.5; bb = bm.bottom || 8.5; bl = bm.left || 8.5; br = bm.right || 8.5;
    }

    var totalW = outside ? (vw + bl + br) : vw;
    var totalH = outside ? (vh + bt + bb) : vh;
    var pad = 40;
    var sc = Math.min((cw - 2 * pad) / Math.max(1, totalW), (ch - 2 * pad - 18) / Math.max(1, totalH));

    var bx = (cw - totalW * sc) / 2;
    var by = (ch - 18 - totalH * sc) / 2;
    var bwPx = totalW * sc, bhPx = totalH * sc;

    drawSheetBackground(
      ctx,
      bx,
      by,
      bwPx,
      bhPx,
      outside
        ? ("منطقة القص: " + fmtDim(vw, unit) + " × " + fmtDim(vh, unit) + " • مع البليد: " + fmtDim(totalW, unit) + " × " + fmtDim(totalH, unit))
        : ("الورقة: " + fmtDim(vw, unit) + " × " + fmtDim(vh, unit) + " • الصافي: " + fmtDim(Math.max(1, vw - bl - br), unit) + " × " + fmtDim(Math.max(1, vh - bt - bb), unit))
    );

    // Page artwork rectangle
    var artX = outside ? (bx + bl * sc) : bx;
    var artY = outside ? (by + bt * sc) : by;
    var artW = vw * sc;
    var artH = vh * sc;
    watchThumb(canvas, pageImg);
    if (pageImg && pageImg.complete && pageImg.naturalWidth > 0) {
      ctx.drawImage(pageImg, artX, artY, artW, artH);
    }

    // Trim rectangle
    var tx = outside ? artX : (bx + bl * sc);
    var ty = outside ? artY : (by + bt * sc);
    var tw = outside ? artW : Math.max(4, (vw - bl - br) * sc);
    var th = outside ? artH : Math.max(4, (vh - bt - bb) * sc);

    // Shade bleed strip outside TrimBox using even-odd fill
    if (mode !== "remove" && (bt > 0 || bb > 0 || bl > 0 || br > 0)) {
      ctx.save();
      ctx.fillStyle = "rgba(239, 68, 68, 0.28)";
      ctx.beginPath();
      ctx.rect(bx, by, bwPx, bhPx);
      ctx.rect(tx, ty, tw, th);
      ctx.fill("evenodd");
      ctx.restore();
    }

    // BleedBox dashed red outline
    ctx.save();
    ctx.setLineDash([5, 3]);
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = 1.8;
    ctx.strokeRect(bx, by, bwPx, bhPx);

    // TrimBox dashed green outline
    ctx.strokeStyle = "#10b981";
    ctx.lineWidth = 2;
    ctx.strokeRect(tx, ty, tw, th);
    ctx.restore();

    // Fold spine highlight when 3-edges mode
    if (mode === "three_except_fold") {
      var foldRight = (foldSide === "right") ? isOdd : !isOdd;
      var fx = foldRight ? (tx + tw) : tx;
      ctx.save();
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.moveTo(fx, ty);
      ctx.lineTo(fx, ty + th);
      ctx.stroke();
      ctx.restore();
    }

    // Legend at top of canvas
    ctx.font = "bold 11px Cairo, sans-serif";
    ctx.textAlign = "center";
    ctx.fillStyle = "#ef4444";
    ctx.fillText("━━ حد البليد الخارجي (BleedBox)", cw * 0.28, 16);
    ctx.fillStyle = "#10b981";
    ctx.fillText("━━ حد القص النهائي (TrimBox)", cw * 0.72, 16);
  }

  function drawPrintPreview(canvas, meta, thumbMap, opts) {
    if (!canvas || !meta) return;
    canvas._latestRedraw = function () { drawPrintPreview(canvas, meta, thumbMap, opts); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var unit = (opts && opts.unit) || "cm";
    var sheets = meta.sheets || [];
    var sIdx = Math.max(0, Math.min(sheets.length - 1, (opts && opts.sheetIndex) || 0));
    var sObj = sheets[sIdx];
    if (!sObj) return;

    var sw = sObj.w_pt || 595;
    var sh = sObj.h_pt || 842;
    var pad = 34;
    var sc = Math.min((cw - 2 * pad) / sw, (ch - 2 * pad - 18) / sh);
    var dw = sw * sc, dh = sh * sc;
    var sx0 = (cw - dw) / 2;
    var sy0 = (ch - 14 - dh) / 2;

    drawSheetBackground(ctx, sx0, sy0, dw, dh, fmtDim(sw, unit) + " × " + fmtDim(sh, unit) + " • " + sObj.scale_pct + "%");

    var cells = sObj.cells || [];
    for (var i = 0; i < cells.length; i++) {
      var cell = cells[i];
      var r = cell.rect;
      var rx = sx0 + r[0] * sc;
      var ry = sy0 + r[1] * sc;
      var rw = (r[2] - r[0]) * sc;
      var rh = (r[3] - r[1]) * sc;
      var img = (cell.src_page && thumbMap) ? thumbMap[cell.src_page] : null;
      watchThumb(canvas, img);

      ctx.save();
      ctx.beginPath();
      ctx.rect(sx0, sy0, dw, dh);
      ctx.clip();
      ctx.beginPath();
      ctx.rect(rx, ry, rw, rh);
      ctx.clip();
      if (meta.grayscale) {
        ctx.filter = "grayscale(100%)";
      }
      if (img && img.complete && img.naturalWidth > 0) {
        if (sObj.src_crop_norm) {
          var cn = sObj.src_crop_norm;
          var ix = cn[0] * img.naturalWidth;
          var iy = cn[1] * img.naturalHeight;
          var iw = Math.max(1, (cn[2] - cn[0]) * img.naturalWidth);
          var ih = Math.max(1, (cn[3] - cn[1]) * img.naturalHeight);
          ctx.drawImage(img, ix, iy, iw, ih, rx, ry, rw, rh);
        } else if (cell.rotate === 90) {
          ctx.translate(rx + rw / 2, ry + rh / 2);
          ctx.rotate(Math.PI / 2);
          ctx.drawImage(img, -rh / 2, -rw / 2, rh, rw);
        } else {
          ctx.drawImage(img, rx, ry, rw, rh);
        }
      } else {
        ctx.fillStyle = cell.src_page ? "#f1f5f9" : "#e2e8f0";
        ctx.fillRect(rx, ry, rw, rh);
      }
      ctx.restore();

      ctx.strokeStyle = (opts && opts.add_frames) ? "#334155" : "rgba(100, 116, 139, 0.45)";
      ctx.lineWidth = (opts && opts.add_frames) ? 0.9 : 0.6;
      ctx.strokeRect(rx, ry, rw, rh);
    }

    if (meta.handling_mode === "poster" && sObj.poster_tile) {
      var pt = sObj.poster_tile;
      ctx.fillStyle = "#38bdf8";
      ctx.font = "bold 11px Cairo, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("لوحة بوستر (" + pt[0] + "," + pt[1] + ") من " + pt[2] + "×" + pt[3], cw / 2, sy0 - 10);
    }
  }

  function drawSlidesPreview(canvas, layout, thumbMap, opts) {
    if (!canvas || !layout) return;
    canvas._latestRedraw = function () { drawSlidesPreview(canvas, layout, thumbMap, opts); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var sw = layout.sheet_w_pt || 1;
    var sh = layout.sheet_h_pt || 1;
    var pad = 34;
    var sc = Math.min((cw - 2 * pad) / sw, (ch - 2 * pad - 18) / sh);
    var dw = sw * sc, dh = sh * sc;
    var sx0 = (cw - dw) / 2;
    var sy0 = (ch - 16 - dh) / 2;
    var unit = (opts && opts.unit) || "cm";

    drawSheetBackground(
      ctx,
      sx0,
      sy0,
      dw,
      dh,
      layout.slides_per_sheet + " سلايدات بالورقة • " + fmtDim(sw, unit) + " × " + fmtDim(sh, unit)
    );

    var sheets = layout.sheets || [];
    var sIdx = Math.max(0, Math.min(sheets.length - 1, (opts && opts.sheetIndex) || 0));
    var curSheet = sheets[sIdx];
    if (!curSheet) return;

    var cells = curSheet.cells || [];
    var cellRects = [];
    for (var i = 0; i < cells.length; i++) {
      var c = cells[i];
      var r = c.rect;
      var rx = sx0 + r[0] * sc;
      var ry = sy0 + r[1] * sc;
      var rw = (r[2] - r[0]) * sc;
      var rh = (r[3] - r[1]) * sc;
      cellRects.push([rx, ry, rx + rw, ry + rh]);

      var img = (c.src_page && thumbMap) ? thumbMap[c.src_page] : null;
      watchThumb(canvas, img);
      ctx.save();
      ctx.beginPath();
      ctx.rect(rx, ry, rw, rh);
      ctx.clip();
      if (img && img.complete && img.naturalWidth > 0) {
        ctx.drawImage(img, rx, ry, rw, rh);
      } else {
        ctx.fillStyle = "#f1f5f9";
        ctx.fillRect(rx, ry, rw, rh);
      }
      ctx.restore();

      if (rw > 18 && rh > 14) {
        ctx.fillStyle = "rgba(15, 23, 42, 0.78)";
        ctx.fillRect(rx + 2, ry + 2, 19, 13);
        ctx.fillStyle = "#ffffff";
        ctx.font = "bold 9px Cairo, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(c.src_page), rx + 11.5, ry + 8.5);
      }

      if (layout.add_frames) {
        ctx.strokeStyle = "#475569";
        ctx.lineWidth = 0.9;
        ctx.strokeRect(rx, ry, rw, rh);
      } else {
        ctx.strokeStyle = "rgba(56, 189, 248, 0.4)";
        ctx.lineWidth = 0.55;
        ctx.strokeRect(rx, ry, rw, rh);
      }

      if (layout.notes_lines && c.notes_rect) {
        var nr = c.notes_rect;
        var nx0 = sx0 + nr[0] * sc, ny0 = sy0 + nr[1] * sc;
        var nx1 = sx0 + nr[2] * sc, ny1 = sy0 + nr[3] * sc;
        var lineCnt = Math.max(3, Math.min(7, Math.floor((ny1 - ny0) / 8)));
        var step = (ny1 - ny0) / (lineCnt + 0.5);
        ctx.save();
        ctx.strokeStyle = "#94a3b8";
        ctx.lineWidth = 0.7;
        ctx.beginPath();
        for (var li = 1; li <= lineCnt; li++) {
          var ly = ny0 + li * step;
          if (ly <= ny1 - 1) { ctx.moveTo(nx0, ly); ctx.lineTo(nx1, ly); }
        }
        ctx.stroke();
        ctx.restore();
      }
    }

    if (layout.add_page_numbers) {
      ctx.fillStyle = "#475569";
      ctx.font = "10px Cairo, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText((sIdx + 1) + " / " + Math.max(1, sheets.length), sx0 + dw / 2, sy0 + dh - 3);
    }

    if (layout.add_crop_marks && cellRects.length > 0) {
      drawCropMarksCanvas(
        ctx,
        cellRects,
        { x0: sx0, y0: sy0, x1: sx0 + dw, y1: sy0 + dh },
        sc,
        { add_crop_marks: true, crop_length_pt: 22.68, crop_offset_pt: 4.25, crop_style: "manual_extended" }
      );
    }
  }

  /**
   * Renders live preview of resized artwork placed inside the target page with TrimBox & crop marks.
   */
  function drawResizePlacePreview(canvas, layout, thumbMap, opts) {
    if (!canvas || !layout) return;
    canvas._latestRedraw = function () { drawResizePlacePreview(canvas, layout, thumbMap, opts); };
    var env = setupHiDpiCanvas(canvas);
    var ctx = env.ctx, cw = env.cw, ch = env.ch;
    var pages = layout.pages || [];
    var pIdx = Math.max(0, Math.min(pages.length - 1, (opts && opts.pageIndex) || 0));
    var pg = pages[pIdx];
    if (!pg) return;

    var pw = pg.page_w_pt || 1;
    var ph = pg.page_h_pt || 1;
    var pad = 34;
    var sc = Math.min((cw - 2 * pad) / pw, (ch - 2 * pad - 18) / ph);
    var dw = pw * sc, dh = ph * sc;
    var sx0 = (cw - dw) / 2;
    var sy0 = (ch - 16 - dh) / 2;
    var unit = (opts && opts.unit) || "cm";

    drawSheetBackground(
      ctx,
      sx0,
      sy0,
      dw,
      dh,
      "الصفحة: " + fmtDim(pw, unit) + " × " + fmtDim(ph, unit)
    );

    var dr = pg.design_rect;
    var rx0 = sx0 + dr[0] * sc;
    var ry0 = sy0 + dr[1] * sc;
    var rx1 = sx0 + dr[2] * sc;
    var ry1 = sy0 + dr[3] * sc;
    var rw = rx1 - rx0, rh = ry1 - ry0;

    var ar = pg.art_rect || dr;
    var ax = sx0 + ar[0] * sc;
    var ay = sy0 + ar[1] * sc;
    var aw = (ar[2] - ar[0]) * sc;
    var ah = (ar[3] - ar[1]) * sc;

    var img = (pg.src_page && thumbMap) ? thumbMap[pg.src_page] : null;
    watchThumb(canvas, img);

    ctx.save();
    ctx.beginPath();
    ctx.rect(sx0, sy0, dw, dh);
    ctx.clip();
    ctx.beginPath();
    ctx.rect(rx0, ry0, rw, rh);
    ctx.clip();

    if (img && img.complete && img.naturalWidth > 0) {
      var cn = pg.src_clip_norm || [0, 0, 1, 1];
      var ix = cn[0] * img.naturalWidth;
      var iy = cn[1] * img.naturalHeight;
      var iw = Math.max(1, (cn[2] - cn[0]) * img.naturalWidth);
      var ih = Math.max(1, (cn[3] - cn[1]) * img.naturalHeight);
      var rot = parseInt(layout.design_rotate || 0, 10) || 0;
      if (rot === 90 || rot === 180 || rot === 270) {
        ctx.translate(ax + aw / 2, ay + ah / 2);
        ctx.rotate(rot * Math.PI / 180);
        if (rot === 90 || rot === 270) {
          ctx.drawImage(img, ix, iy, iw, ih, -ah / 2, -aw / 2, ah, aw);
        } else {
          ctx.drawImage(img, ix, iy, iw, ih, -aw / 2, -ah / 2, aw, ah);
        }
      } else {
        ctx.drawImage(img, ix, iy, iw, ih, ax, ay, aw, ah);
      }
    } else {
      ctx.fillStyle = "#e2e8f0";
      ctx.fillRect(ax, ay, aw, ah);
    }
    ctx.restore();

    if ((layout.bleed_pt || 0) > 0) {
      var bPx = layout.bleed_pt * sc;
      ctx.save();
      ctx.strokeStyle = "#ef4444";
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.strokeRect(rx0 - bPx, ry0 - bPx, rw + 2 * bPx, rh + 2 * bPx);
      ctx.restore();
    }

    if (layout.add_frame) {
      ctx.strokeStyle = "#334155";
      ctx.lineWidth = 1;
      ctx.strokeRect(rx0, ry0, rw, rh);
    }

    // Dashed TrimBox outline (red warning if overflowing page)
    ctx.save();
    ctx.strokeStyle = pg.overflows ? "#ef4444" : "#0ea5e9";
    ctx.lineWidth = 1.4;
    ctx.setLineDash([5, 3]);
    ctx.strokeRect(rx0, ry0, rw, rh);
    ctx.restore();

    // Design size pill label
    var dLbl = "التصميم: " + fmtDim(pg.design_w_pt, unit) + " × " + fmtDim(pg.design_h_pt, unit);
    ctx.save();
    ctx.font = "600 10px Cairo, Segoe UI, sans-serif";
    var tw = Math.min(cw - 24, ctx.measureText(dLbl).width + 14);
    var lx = Math.max(8, Math.min(cw - tw - 8, rx0 + (rw - tw) / 2));
    var ly = ry0 >= sy0 + 22 ? (ry0 - 20) : Math.max(sy0 + 4, ry0 + 4);
    ctx.fillStyle = pg.overflows ? "rgba(185, 28, 28, 0.88)" : "rgba(15, 23, 42, 0.84)";
    ctx.fillRect(lx, ly, tw, 16);
    ctx.fillStyle = "#f8fafc";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(dLbl, lx + tw / 2, ly + 8.5);
    ctx.restore();

    if (layout.add_crop_marks) {
      drawCropMarksCanvas(
        ctx,
        [[rx0, ry0, rx1, ry1]],
        { x0: sx0, y0: sy0, x1: sx0 + dw, y1: sy0 + dh },
        sc,
        {
          add_crop_marks: true,
          crop_length_pt: layout.crop_length_pt || 22.68,
          crop_offset_pt: Math.max(layout.crop_offset_pt || 4.25, layout.bleed_pt || 0),
          crop_style: layout.crop_style || "manual_extended"
        }
      );
    }
  }

  global.StudioPreviews = {
    drawGridPreview: drawGridPreview,
    drawBookletPreview: drawBookletPreview,
    drawTrimShiftPreview: drawTrimShiftPreview,
    drawBleedPreview: drawBleedPreview,
    drawPrintPreview: drawPrintPreview,
    drawSlidesPreview: drawSlidesPreview,
    drawResizePlacePreview: drawResizePlacePreview,
    fmtDim: fmtDim
  };
})(window);
