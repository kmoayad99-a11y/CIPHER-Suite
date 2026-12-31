(function (global) {
  "use strict";

  var PT_PER_CM = 72.0 / 2.54;
  var PT_PER_MM = 72.0 / 25.4;

  var state = {
    docs: [],
    activeDocId: null,
    activeDocInfo: null,
    currentPage: 1,
    zoom: 1.0,
    viewMode: "single",
    showBoxes: false,
    unit: "cm",
    theme: (document.documentElement && document.documentElement.getAttribute("data-theme") === "light") ? "light" : "dark",
    presets: [],
    recent: [],
    searchHits: null,
    thumbImgs: {},
    selectedPages: [],
    lastSelectedPage: 1,
    pendingTool: null,
    fileHandles: {},
    clipboard: null,
    printersCache: null
  };

  var toastTimer = null;
  var pendingTempResolve = null;
  var activeDrag = null;
  var activeTabDrag = null;
  var suppressTabClick = false;
  var previewRotateScope = "selected";
  var suppressThumbClick = false;
  var stageZoomResTimer = null;
  var lastWheelPageFlipAt = 0;
  var ignoreScrollSyncUntil = 0;
  var lastExternalOpenSeq = null;
  var docLoadSeq = 0;
  var activeModalCleanup = null;
  var mainRenderSeq = 0;
  var docMutationChain = Promise.resolve();
  var pendingMutationCount = 0;
  var optKeySeq = 0;

  function enqueueDocMutation(fn) {
    pendingMutationCount += 1;
    var p = docMutationChain.then(fn, fn);
    docMutationChain = p.catch(function () {});
    return p.then(
      function (val) {
        pendingMutationCount = Math.max(0, pendingMutationCount - 1);
        return val;
      },
      function (err) {
        pendingMutationCount = Math.max(0, pendingMutationCount - 1);
        throw err;
      }
    );
  }

  function reconcileChildrenLIS(parent, orderedEls, anchorEndEl) {
    var curPos = new Map();
    var ci = 0;
    for (var ch = parent.firstElementChild; ch; ch = ch.nextElementSibling) {
      if (anchorEndEl && ch === anchorEndEl) continue;
      curPos.set(ch, ci++);
    }
    // Patience-sorting LIS finds the largest subset already in relative DOM order
    var n = orderedEls.length;
    var tails = [];
    var tailIdx = [];
    var prev = new Array(n);
    for (var i = 0; i < n; i++) {
      prev[i] = -1;
      var pos = curPos.get(orderedEls[i]);
      if (pos === undefined) continue;
      var lo = 0;
      var hi = tails.length;
      while (lo < hi) {
        var mid = (lo + hi) >> 1;
        if (tails[mid] < pos) lo = mid + 1;
        else hi = mid;
      }
      tails[lo] = pos;
      tailIdx[lo] = i;
      if (lo > 0) prev[i] = tailIdx[lo - 1];
    }
    var inLis = new Uint8Array(n);
    var k = tailIdx.length > 0 ? tailIdx[tailIdx.length - 1] : -1;
    while (k >= 0) {
      inLis[k] = 1;
      k = prev[k];
    }
    for (var j = n - 1; j >= 0; j--) {
      if (inLis[j]) continue;
      var el = orderedEls[j];
      var ref = (j + 1 < n) ? orderedEls[j + 1] : (anchorEndEl || null);
      if (el.parentNode !== parent || el.nextElementSibling !== ref) {
        parent.insertBefore(el, ref);
      }
    }
    if (anchorEndEl && (anchorEndEl.parentNode !== parent || anchorEndEl !== parent.lastElementChild)) {
      parent.appendChild(anchorEndEl);
    }
  }

  function escHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function blurEditableFocus() {
    var ae = document.activeElement;
    if (ae && isEditableTarget(ae) && typeof ae.blur === "function") {
      ae.blur();
    }
  }

  var thumbImgByUrl = new Map();
  var THUMB_IMG_CACHE_MAX = 240;

  function pageKeyFor(doc, pno) {
    var pg = doc && doc.pages && doc.pages[pno - 1];
    return (pg && pg.key) ? String(pg.key) : ("r" + (doc ? doc.revision : 0) + "_p" + pno);
  }

  function thumbUrlFor(doc, pno) {
    var pg = doc && doc.pages && doc.pages[pno - 1];
    if (pg && pg._optUrl) return pg._optUrl;
    if (pg && pg.key) {
      return "/api/docs/" + doc.doc_id + "/thumb/" + encodeURIComponent(pg.key) + ".jpg";
    }
    return "/api/docs/" + doc.doc_id + "/thumb/" + pno + ".jpg?rev=" + doc.revision;
  }

  function pageUrlFor(doc, pno, renderScale) {
    var pg = doc && doc.pages && doc.pages[pno - 1];
    if (pg && pg._optUrl) return pg._optUrl;
    if (pg && pg.key) {
      return "/api/docs/" + doc.doc_id + "/page/" + encodeURIComponent(pg.key) + ".jpg?scale=" + renderScale.toFixed(2);
    }
    return "/api/docs/" + doc.doc_id + "/page/" + pno + ".jpg?scale=" + renderScale.toFixed(2) + "&rev=" + doc.revision;
  }

  function calcThumbBoxSize(pg) {
    var pw = Math.max(1, Number(pg && pg.width_pt) || 595);
    var ph = Math.max(1, Number(pg && pg.height_pt) || 842);
    var sc = Math.min(148 / pw, 150 / ph);
    return {
      w: Math.max(36, Math.round(pw * sc)),
      h: Math.max(36, Math.round(ph * sc))
    };
  }

  function getOrLoadThumbImage(url) {
    var existing = thumbImgByUrl.get(url);
    if (existing) {
      thumbImgByUrl.delete(url);
      thumbImgByUrl.set(url, existing);
      return existing;
    }
    var img = new Image();
    img.decoding = "async";
    img.src = url;
    thumbImgByUrl.set(url, img);
    while (thumbImgByUrl.size > THUMB_IMG_CACHE_MAX) {
      var oldest = thumbImgByUrl.keys().next().value;
      thumbImgByUrl.delete(oldest);
    }
    return img;
  }

  function createLazyThumbMap(doc) {
    var byPno = {};
    return new Proxy(byPno, {
      get: function (target, prop) {
        if (typeof prop === "string" && /^\d+$/.test(prop)) {
          if (!target[prop]) {
            target[prop] = getOrLoadThumbImage(thumbUrlFor(doc, parseInt(prop, 10)));
          }
          return target[prop];
        }
        return target[prop];
      }
    });
  }

  var pageImgCache = new Map();
  var PAGE_IMG_CACHE_MAX = 48;

  function evictClientCachesForDoc(docId) {
    if (!docId) return;
    var prefix = "/api/docs/" + docId + "/";
    pageImgCache.forEach(function (_v, k) {
      if (k.indexOf(prefix) === 0) pageImgCache.delete(k);
    });
    thumbImgByUrl.forEach(function (_v, k) {
      if (k.indexOf(prefix) === 0) thumbImgByUrl.delete(k);
    });
  }

  function calcRenderScale(zoomVal) {
    return Math.round(Math.min(3.5, Math.max(0.1, zoomVal * 1.45)) * 20) / 20;
  }

  function calcPageDisplaySize(pgInfo, zoomVal) {
    var pw = Math.max(1, Number(pgInfo && pgInfo.width_pt) || 595);
    var ph = Math.max(1, Number(pgInfo && pgInfo.height_pt) || 842);
    var z = Math.max(0.03, Number(zoomVal) || 1.0);
    return {
      w: Math.max(24, Math.round(pw * z * 1.15)),
      h: Math.max(24, Math.round(ph * z * 1.15))
    };
  }

  function warmPageUrl(url) {
    if (!url) return null;
    var cached = pageImgCache.get(url);
    if (cached) {
      pageImgCache.delete(url);
      pageImgCache.set(url, cached);
      return cached;
    }
    var im = new Image();
    im.decoding = "async";
    im.src = url;
    if (typeof im.decode === "function") {
      im.decode().catch(function () {});
    }
    pageImgCache.set(url, im);
    while (pageImgCache.size > PAGE_IMG_CACHE_MAX) {
      var firstKey = pageImgCache.keys().next().value;
      pageImgCache.delete(firstKey);
    }
    return im;
  }

  function prefetchAdjacentPages(doc, renderScale) {
    if (!doc || !doc.doc_id || doc.page_count < 2 || state.viewMode === "scroll") return;
    var targets = [];
    [state.currentPage + 1, state.currentPage + 2, state.currentPage - 1].forEach(function (tp) {
      if (tp >= 1 && tp <= doc.page_count && targets.indexOf(tp) < 0) targets.push(tp);
    });
    if (targets.length === 0) return;
    var expectedId = doc.doc_id;
    var expectedRev = doc.revision;
    var urls = targets.map(function (tp) { return pageUrlFor(doc, tp, renderScale); });
    var raf = global.requestAnimationFrame || function (cb) { return setTimeout(cb, 0); };
    raf(function () {
      if (state.activeDocId !== expectedId || !state.activeDocInfo || state.activeDocInfo.revision !== expectedRev) return;
      urls.forEach(function (u) { warmPageUrl(u); });
    });
  }

  function $(id) {
    return document.getElementById(id);
  }

  function setStatus(msg) {
    $("status-msg").textContent = msg;
  }

  function showToast(msg, kind) {
    var el = $("toast-banner");
    var k = kind || "info";
    setStatus(msg);
    if (!el) return;
    el.textContent = msg;
    el.className = "toast-banner toast-" + k;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      el.classList.add("hidden");
    }, k === "err" ? 6000 : 4200);
  }

  function setPresets(newPresets) {
    state.presets = Array.isArray(newPresets) ? newPresets : state.presets;
  }

  function fmtSize(pt) {
    if (state.unit === "mm") return (pt / PT_PER_MM).toFixed(1) + " مم";
    return (pt / PT_PER_CM).toFixed(2) + " سم";
  }

  function api(method, url, bodyObj, extraOpts) {
    var opts = { method: method, headers: {} };
    if (extraOpts && extraOpts.signal) {
      opts.signal = extraOpts.signal;
    }
    if (bodyObj !== undefined && bodyObj !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(bodyObj);
    }
    return fetch(url, opts).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok || !data.ok) {
          throw new Error((data && data.error) || ("خطأ HTTP " + res.status));
        }
        return data;
      });
    });
  }

  function renderTabs() {
    var list = $("doc-tabs-list");
    if (!list) return;
    var existingTabs = list.querySelectorAll(".doc-tab[data-did]");
    var sameOrder = existingTabs.length === state.docs.length;
    if (sameOrder) {
      for (var ti = 0; ti < state.docs.length; ti++) {
        if (existingTabs[ti].getAttribute("data-did") !== state.docs[ti].doc_id) {
          sameOrder = false;
          break;
        }
      }
    }
    if (sameOrder) {
      for (var tj = 0; tj < state.docs.length; tj++) {
        var td = state.docs[tj];
        var tel = existingTabs[tj];
        tel.classList.toggle("active", td.doc_id === state.activeDocId);
        var metaEl = tel.querySelector(".tab-meta");
        var wantMeta = td.page_count + " ص";
        if (metaEl && metaEl.textContent !== wantMeta) metaEl.textContent = wantMeta;
        var titleEl = tel.querySelector(".tab-title");
        if (titleEl && titleEl.textContent !== td.name) titleEl.textContent = td.name;
        var dirtyEl = tel.querySelector(".tab-dirty");
        if (td.dirty && !dirtyEl) {
          var ds = document.createElement("span");
          ds.className = "tab-dirty";
          ds.textContent = "●";
          tel.insertBefore(ds, tel.firstChild);
        } else if (!td.dirty && dirtyEl) {
          dirtyEl.remove();
        }
      }
      return;
    }

    list.innerHTML = state.docs.map(function (d) {
      var act = d.doc_id === state.activeDocId ? " active" : "";
      var dirty = d.dirty ? '<span class="tab-dirty">●</span>' : "";
      return (
        '<div class="doc-tab' + act + '" data-did="' + d.doc_id + '">' +
          dirty +
          '<span class="tab-title" title="' + escHtml(d.source_path || d.name) + '">' + escHtml(d.name) + "</span>" +
          '<span class="tab-meta">' + d.page_count + ' ص</span>' +
          '<button type="button" class="tab-close" data-close="' + d.doc_id + '">×</button>' +
        "</div>"
      );
    }).join("");

    list.querySelectorAll(".doc-tab").forEach(function (el) {
      el.addEventListener("click", function (e) {
        if (suppressTabClick) return;
        if (e.target && e.target.hasAttribute("data-close")) return;
        selectDoc(this.getAttribute("data-did"));
      });
      el.addEventListener("pointerdown", function (e) {
        if (e.button !== 0 || state.docs.length < 2) return;
        if (e.target && e.target.hasAttribute("data-close")) return;
        activeTabDrag = {
          did: this.getAttribute("data-did"),
          el: this,
          startX: e.clientX,
          startY: e.clientY,
          started: false
        };
      });
    });
    list.querySelectorAll("[data-close]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        closeDoc(this.getAttribute("data-close"));
      });
    });
  }

  function clearTabBarDropHighlights() {
    var tb = $("doc-tabbar");
    if (tb) tb.classList.remove("tab-bar-drop-new");
    document.querySelectorAll(".doc-tab.tab-drop-target").forEach(function (el) {
      el.classList.remove("tab-drop-target");
    });
  }

  function detectTabBarTargetAt(clientX, clientY) {
    var tb = $("doc-tabbar");
    if (!tb) return null;
    var r = tb.getBoundingClientRect();
    if (clientY < r.top - 4 || clientY > r.bottom + 8 || clientX < r.left - 4 || clientX > r.right + 4) {
      return null;
    }
    var hit = document.elementFromPoint(clientX, clientY);
    var tabEl = hit && hit.closest ? hit.closest(".doc-tab[data-did]") : null;
    if (!tabEl) {
      var tabs = tb.querySelectorAll(".doc-tab[data-did]");
      for (var i = 0; i < tabs.length; i++) {
        var tr = tabs[i].getBoundingClientRect();
        if (clientX >= tr.left && clientX <= tr.right && clientY >= tr.top - 4 && clientY <= tr.bottom + 8) {
          tabEl = tabs[i];
          break;
        }
      }
    }
    if (tabEl) {
      var titleEl = tabEl.querySelector(".tab-title");
      return {
        kind: "tab",
        docId: tabEl.getAttribute("data-did"),
        tabEl: tabEl,
        name: titleEl ? titleEl.textContent : ""
      };
    }
    return { kind: "new", docId: null, tabEl: null, name: "" };
  }

  function refreshToolbarState() {
    var doc = state.activeDocInfo;
    var has = Boolean(doc);
    ["btn-save", "btn-save-as", "btn-print", "btn-toggle-boxes", "inp-page-num"].forEach(function (id) {
      $(id).disabled = !has;
    });
    $("btn-undo").disabled = !(has && doc.can_undo);
    $("btn-redo").disabled = !(has && doc.can_redo);
    $("btn-undo").title = (has && doc.can_undo && doc.undo_label) ? ("تراجع: " + doc.undo_label + " (Ctrl+Z)") : "تراجع (Ctrl+Z)";
    $("btn-redo").title = (has && doc.can_redo && doc.redo_label) ? ("إعادة: " + doc.redo_label + " (Ctrl+Y)") : "إعادة (Ctrl+Y)";
    $("btn-prev-page").disabled = !(has && state.currentPage > 1);
    $("btn-next-page").disabled = !(has && state.currentPage < doc.page_count);
    $("lbl-zoom").textContent = Math.round(state.zoom * 100) + "%";
    $("btn-toggle-boxes").classList.toggle("active", state.showBoxes);

    if (has) {
      $("inp-page-num").value = String(state.currentPage);
      $("inp-page-num").max = String(doc.page_count);
      $("lbl-page-total").textContent = String(doc.page_count);

      var pg = doc.pages[state.currentPage - 1] || doc.pages[0];
      $("pf-size").textContent = fmtSize(pg.width_pt) + " × " + fmtSize(pg.height_pt);
      var bm = pg.bleed_margins_pt || {};
      var maxBleed = Math.max(bm.top || 0, bm.bottom || 0, bm.left || 0, bm.right || 0);
      $("pf-bleed").textContent = pg.has_bleed
        ? ("مفعّل (" + fmtSize(maxBleed) + ")")
        : "غير معرّف";
      $("pf-bleed").style.color = pg.has_bleed ? "var(--success)" : "var(--text-muted)";
      $("pf-colors").textContent = (doc.colorspaces || []).join(" / ");
      $("pf-rot").textContent = (pg.rotation || 0) + "°";
      $("status-meta").textContent = doc.name + " • " + doc.page_count + " صفحة";
    } else {
      $("inp-page-num").value = "0";
      $("lbl-page-total").textContent = "0";
      $("pf-size").textContent = "—";
      $("pf-bleed").textContent = "—";
      $("pf-colors").textContent = "—";
      $("pf-rot").textContent = "—";
      $("status-meta").textContent = "PrintShop PDF Studio v1.0";
    }

    $("welcome-screen").classList.toggle("hidden", has);
    $("pdf-stage").classList.toggle("hidden", !has);
    var rotWrap = $("preview-rotate-wrap");
    if (rotWrap) {
      rotWrap.classList.toggle("hidden", !has);
      if (!has) closePreviewRotateMenu();
    }
  }

  function buildPageBoxOverlaySvg(pgInfo, searchBoxes) {
    var vw = pgInfo.width_pt || 1;
    var vh = pgInfo.height_pt || 1;
    var parts = [];
    if (state.showBoxes && pgInfo.trimbox && pgInfo.bleedbox) {
      var tb = pgInfo.trimbox;
      var bb = pgInfo.bleedbox;
      parts.push(
        '<rect x="' + (bb[0] / vw * 100).toFixed(3) + '%" y="' + (bb[1] / vh * 100).toFixed(3) + '%" width="' + ((bb[2] - bb[0]) / vw * 100).toFixed(3) + '%" height="' + ((bb[3] - bb[1]) / vh * 100).toFixed(3) + '%" fill="none" stroke="#ef4444" stroke-width="1.6" stroke-dasharray="6,4" />'
      );
      parts.push(
        '<rect x="' + (tb[0] / vw * 100).toFixed(3) + '%" y="' + (tb[1] / vh * 100).toFixed(3) + '%" width="' + ((tb[2] - tb[0]) / vw * 100).toFixed(3) + '%" height="' + ((tb[3] - tb[1]) / vh * 100).toFixed(3) + '%" fill="none" stroke="#10b981" stroke-width="2" stroke-dasharray="6,4" />'
      );
    }
    if (searchBoxes && searchBoxes.length > 0) {
      for (var i = 0; i < searchBoxes.length; i++) {
        var b = searchBoxes[i];
        parts.push(
          '<rect x="' + (b[0] * 100).toFixed(2) + '%" y="' + (b[1] * 100).toFixed(2) + '%" width="' + ((b[2] - b[0]) * 100).toFixed(2) + '%" height="' + ((b[3] - b[1]) * 100).toFixed(2) + '%" fill="rgba(250, 204, 21, 0.35)" stroke="#eab308" stroke-width="1" />'
        );
      }
    }
    return '<svg class="page-overlay-svg" xmlns="http://www.w3.org/2000/svg">' + parts.join("") + "</svg>";
  }

  var scrollPageObserver = null;
  var scrollRenderedDocId = null;

  function disconnectScrollObserver() {
    if (scrollPageObserver) {
      scrollPageObserver.disconnect();
      scrollPageObserver = null;
    }
  }

  function ensureScrollPageObserver(stage) {
    if (scrollPageObserver) return scrollPageObserver;
    if (typeof IntersectionObserver !== "function") return null;
    scrollPageObserver = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        var ent = entries[i];
        if (!ent.isIntersecting) continue;
        var img = ent.target.querySelector("img[data-src]");
        if (!img) continue;
        var u = img.getAttribute("data-src");
        if (u && img.getAttribute("src") !== u) {
          img.src = u;
        }
      }
    }, { root: stage, rootMargin: "550px 0px", threshold: 0 });
    return scrollPageObserver;
  }

  function buildPageSheetEl(doc, pgInfo, dispW, dispH, src, sBoxes, deferLoad) {
    var pno = pgInfo.page;
    var pkey = pageKeyFor(doc, pno);
    var div = document.createElement("div");
    div.className = "page-sheet";
    div.setAttribute("data-pno", String(pno));
    div.setAttribute("data-page-key", pkey);
    div.style.width = dispW + "px";
    div.style.height = dispH + "px";

    var img = document.createElement("img");
    img.draggable = false;
    img.decoding = "async";
    img.style.width = dispW + "px";
    img.style.height = dispH + "px";
    img.alt = "صفحة " + pno;
    if (deferLoad && typeof IntersectionObserver === "function") {
      img.setAttribute("data-src", src);
    } else {
      img.fetchPriority = "high";
      img.src = src;
    }

    var badge = document.createElement("div");
    badge.className = "page-badge";
    badge.textContent = "ص " + pno + " • " + fmtSize(pgInfo.width_pt) + " × " + fmtSize(pgInfo.height_pt);

    div.appendChild(img);
    div.insertAdjacentHTML("beforeend", buildPageBoxOverlaySvg(pgInfo, sBoxes));
    div.appendChild(badge);
    return div;
  }

  function renderMainViewport() {
    clearTimeout(stageZoomResTimer);
    stageZoomResTimer = null;
    var doc = state.activeDocInfo;
    var stage = $("pdf-stage");
    if (!doc) {
      disconnectScrollObserver();
      scrollRenderedDocId = null;
      stage.innerHTML = "";
      return;
    }

    var pageIndices = [];
    stage.classList.toggle("scroll-mode", state.viewMode === "scroll");
    if (state.viewMode === "scroll") {
      for (var i = 1; i <= doc.page_count; i++) pageIndices.push(i);
      stage.classList.remove("facing-row");
    } else if (state.viewMode === "facing") {
      disconnectScrollObserver();
      scrollRenderedDocId = null;
      pageIndices.push(state.currentPage);
      if (state.currentPage + 1 <= doc.page_count) pageIndices.push(state.currentPage + 1);
      stage.classList.add("facing-row");
    } else {
      disconnectScrollObserver();
      scrollRenderedDocId = null;
      pageIndices.push(state.currentPage);
      stage.classList.remove("facing-row");
    }

    var renderScale = calcRenderScale(state.zoom);
    var myRenderSeq = ++mainRenderSeq;
    if (state.viewMode === "single" && pageIndices.length === 1 && stage.children.length === 1) {
      var existingSheet = stage.firstElementChild;
      if (existingSheet && existingSheet.classList.contains("page-sheet")) {
        var spno = pageIndices[0];
        var spg = doc.pages[spno - 1];
        var sDisp = calcPageDisplaySize(spg, state.zoom);
        var sDispW = sDisp.w;
        var sDispH = sDisp.h;
        var sKey = pageKeyFor(doc, spno);
        var sSrc = pageUrlFor(doc, spno, renderScale);
        var sThumb = thumbUrlFor(doc, spno);
        var sMatches = [];
        if (state.searchHits && state.searchHits.matches) {
          var sFound = state.searchHits.matches.find(function (m) { return m.page === spno; });
          if (sFound) sMatches = sFound.boxes;
        }
        existingSheet.setAttribute("data-pno", String(spno));
        existingSheet.setAttribute("data-page-key", sKey);
        if (existingSheet.style.width !== sDispW + "px") existingSheet.style.width = sDispW + "px";
        if (existingSheet.style.height !== sDispH + "px") existingSheet.style.height = sDispH + "px";
        var existingImg = existingSheet.querySelector("img");
        var curImgSrc = (existingImg && existingImg.getAttribute("src")) || "";
        var alreadySame = Boolean(existingImg && curImgSrc === sSrc);
        var cachedPre = pageImgCache.get(sSrc);
        var isBlobSrc = sSrc.indexOf("blob:") === 0;
        if (existingImg) {
          if (existingImg.style.width !== sDispW + "px") existingImg.style.width = sDispW + "px";
          if (existingImg.style.height !== sDispH + "px") existingImg.style.height = sDispH + "px";
          existingImg.alt = "صفحة " + spno;
          existingImg.fetchPriority = "high";
          if (alreadySame) {
            existingImg.style.opacity = "1";
            existingSheet.style.backgroundImage = "";
          } else if (isBlobSrc || (cachedPre && cachedPre.complete && cachedPre.naturalWidth > 0)) {
            existingSheet.style.backgroundImage = "";
            existingImg.style.opacity = "1";
            existingImg.src = sSrc;
          } else {
            // Decode off-screen so previous page never stretches into new dimensions or flashes blank
            var upgradingBlob = curImgSrc.indexOf("blob:") === 0;
            if (!upgradingBlob) {
              var thumbReady = false;
              var thBox = $("thumbs-list");
              if (thBox && typeof thBox.querySelector === "function") {
                var thEl = thBox.querySelector('.thumb-item[data-page-key="' + sKey + '"] img.loaded');
                if (thEl && thEl.getAttribute("src")) thumbReady = true;
              }
              if (thumbReady) {
                existingSheet.style.backgroundImage = 'url("' + sThumb + '")';
                existingSheet.style.backgroundSize = "100% 100%";
                existingSheet.style.backgroundRepeat = "no-repeat";
              } else {
                existingSheet.style.backgroundImage = "";
              }
              existingImg.style.opacity = "0";
            }
            var loaderImg = new Image();
            loaderImg.decoding = "async";
            loaderImg.onload = function () {
              pageImgCache.set(sSrc, loaderImg);
              if (myRenderSeq !== mainRenderSeq || !existingImg.isConnected) return;
              existingImg.src = sSrc;
              existingImg.style.opacity = "1";
              existingSheet.style.backgroundImage = "";
            };
            loaderImg.onerror = function () {
              if (myRenderSeq !== mainRenderSeq || !existingImg.isConnected) return;
              existingImg.src = sSrc;
              existingImg.style.opacity = "1";
            };
            loaderImg.src = sSrc;
          }
          if (!isBlobSrc) warmPageUrl(sSrc);
        }
        var existingSvg = existingSheet.querySelector(".page-overlay-svg");
        if (existingSvg && (state.showBoxes || sMatches.length > 0 || (existingSvg.childElementCount && existingSvg.childElementCount > 0))) {
          existingSvg.outerHTML = buildPageBoxOverlaySvg(spg, sMatches);
        }
        var existingBadge = existingSheet.querySelector(".page-badge");
        var wantBadge = "ص " + spno + " • " + fmtSize(spg.width_pt) + " × " + fmtSize(spg.height_pt);
        if (existingBadge && existingBadge.textContent !== wantBadge) {
          existingBadge.textContent = wantBadge;
        }
        prefetchAdjacentPages(doc, renderScale);
        return;
      }
    }

    if (state.viewMode === "scroll") {
      var canReuseScroll = (scrollRenderedDocId === doc.doc_id) && Boolean(stage.querySelector(".page-sheet[data-page-key]"));
      var prevStageTop = canReuseScroll ? stage.scrollTop : 0;
      var sObs = ensureScrollPageObserver(stage);
      if (canReuseScroll) {
        var byKey = {};
        stage.querySelectorAll(".page-sheet[data-page-key]").forEach(function (el) {
          byKey[el.getAttribute("data-page-key")] = el;
        });
        var keepSKeys = {};
        var orderedSheets = [];
        for (var sk = 0; sk < pageIndices.length; sk++) {
          var kpno = pageIndices[sk];
          var kpg = doc.pages[kpno - 1];
          var kkey = pageKeyFor(doc, kpno);
          var kDisp = calcPageDisplaySize(kpg, state.zoom);
          var kDispW = kDisp.w;
          var kDispH = kDisp.h;
          var kSrc = pageUrlFor(doc, kpno, renderScale);
          var kBoxes = [];
          if (state.searchHits && state.searchHits.matches) {
            var kf = state.searchHits.matches.find(function (m) { return m.page === kpno; });
            if (kf) kBoxes = kf.boxes;
          }
          keepSKeys[kkey] = true;
          var sEl = byKey[kkey];
          if (sEl) {
            var kpnoStr = String(kpno);
            if (sEl.getAttribute("data-pno") !== kpnoStr) sEl.setAttribute("data-pno", kpnoStr);
            if (sEl.style.width !== kDispW + "px") sEl.style.width = kDispW + "px";
            if (sEl.style.height !== kDispH + "px") sEl.style.height = kDispH + "px";
            var sImg = sEl.querySelector("img");
            if (sImg) {
              if (sImg.style.width !== kDispW + "px") sImg.style.width = kDispW + "px";
              if (sImg.style.height !== kDispH + "px") sImg.style.height = kDispH + "px";
              sImg.alt = "صفحة " + kpno;
              if (sImg.getAttribute("data-src") !== kSrc) sImg.setAttribute("data-src", kSrc);
              if (sImg.getAttribute("src") && sImg.getAttribute("src") !== kSrc) {
                sImg.src = kSrc;
              }
            }
            var svgEl = sEl.querySelector(".page-overlay-svg");
            if (svgEl && (state.showBoxes || kBoxes.length > 0 || (svgEl.childElementCount && svgEl.childElementCount > 0))) {
              svgEl.outerHTML = buildPageBoxOverlaySvg(kpg, kBoxes);
            }
            var bdg = sEl.querySelector(".page-badge");
            var wantBdg = "ص " + kpno + " • " + fmtSize(kpg.width_pt) + " × " + fmtSize(kpg.height_pt);
            if (bdg && bdg.textContent !== wantBdg) bdg.textContent = wantBdg;
          } else {
            var deferNew = Math.abs(kpno - state.currentPage) > 1;
            sEl = buildPageSheetEl(doc, kpg, kDispW, kDispH, kSrc, kBoxes, deferNew);
            if (sObs) sObs.observe(sEl);
          }
          orderedSheets.push(sEl);
        }
        Object.keys(byKey).forEach(function (ok) {
          if (!keepSKeys[ok]) {
            if (sObs) sObs.unobserve(byKey[ok]);
            byKey[ok].remove();
          }
        });
        reconcileChildrenLIS(stage, orderedSheets, null);
        stage.scrollTop = prevStageTop;
        return;
      }

      disconnectScrollObserver();
      stage.innerHTML = "";
      sObs = ensureScrollPageObserver(stage);
      var sFrag = document.createDocumentFragment();
      for (var m = 0; m < pageIndices.length; m++) {
        var mpno = pageIndices[m];
        var mpg = doc.pages[mpno - 1];
        var mDisp = calcPageDisplaySize(mpg, state.zoom);
        var mDispW = mDisp.w;
        var mDispH = mDisp.h;
        var mSrc = pageUrlFor(doc, mpno, renderScale);
        var mBoxes = [];
        if (state.searchHits && state.searchHits.matches) {
          var mf = state.searchHits.matches.find(function (x) { return x.page === mpno; });
          if (mf) mBoxes = mf.boxes;
        }
        var deferPage = Math.abs(mpno - state.currentPage) > 1;
        var sheetEl = buildPageSheetEl(doc, mpg, mDispW, mDispH, mSrc, mBoxes, deferPage);
        sFrag.appendChild(sheetEl);
        if (sObs) sObs.observe(sheetEl);
      }
      stage.appendChild(sFrag);
      scrollRenderedDocId = doc.doc_id;
      return;
    }

    if (state.viewMode === "facing" && stage.querySelector(".page-sheet[data-page-key]")) {
      var fByKey = {};
      stage.querySelectorAll(".page-sheet[data-page-key]").forEach(function (el) {
        fByKey[el.getAttribute("data-page-key")] = el;
      });
      var fKeep = {};
      var fOrdered = [];
      for (var fk = 0; fk < pageIndices.length; fk++) {
        var fpno = pageIndices[fk];
        var fpg = doc.pages[fpno - 1];
        var fkey = pageKeyFor(doc, fpno);
        var fDisp = calcPageDisplaySize(fpg, state.zoom);
        var fDispW = fDisp.w;
        var fDispH = fDisp.h;
        var fSrc = pageUrlFor(doc, fpno, renderScale);
        var fBoxes = [];
        if (state.searchHits && state.searchHits.matches) {
          var ff = state.searchHits.matches.find(function (m) { return m.page === fpno; });
          if (ff) fBoxes = ff.boxes;
        }
        fKeep[fkey] = true;
        var fEl = fByKey[fkey];
        if (fEl) {
          fEl.setAttribute("data-pno", String(fpno));
          if (fEl.style.width !== fDispW + "px") fEl.style.width = fDispW + "px";
          if (fEl.style.height !== fDispH + "px") fEl.style.height = fDispH + "px";
          var fImg = fEl.querySelector("img");
          if (fImg) {
            if (fImg.style.width !== fDispW + "px") fImg.style.width = fDispW + "px";
            if (fImg.style.height !== fDispH + "px") fImg.style.height = fDispH + "px";
            if (fImg.getAttribute("src") !== fSrc) fImg.src = fSrc;
          }
          var fSvg = fEl.querySelector(".page-overlay-svg");
          if (fSvg && (state.showBoxes || fBoxes.length > 0 || (fSvg.childElementCount && fSvg.childElementCount > 0))) {
            fSvg.outerHTML = buildPageBoxOverlaySvg(fpg, fBoxes);
          }
          var fBdg = fEl.querySelector(".page-badge");
          var wantFBdg = "ص " + fpno + " • " + fmtSize(fpg.width_pt) + " × " + fmtSize(fpg.height_pt);
          if (fBdg && fBdg.textContent !== wantFBdg) fBdg.textContent = wantFBdg;
        } else {
          fEl = buildPageSheetEl(doc, fpg, fDispW, fDispH, fSrc, fBoxes, false);
        }
        if (fSrc.indexOf("blob:") !== 0) warmPageUrl(fSrc);
        fOrdered.push(fEl);
      }
      Object.keys(fByKey).forEach(function (ok) {
        if (!fKeep[ok]) fByKey[ok].remove();
      });
      reconcileChildrenLIS(stage, fOrdered, null);
      prefetchAdjacentPages(doc, renderScale);
      return;
    }

    stage.innerHTML = "";
    var frag = document.createDocumentFragment();
    for (var k = 0; k < pageIndices.length; k++) {
      var pno = pageIndices[k];
      var pgInfo = doc.pages[pno - 1];
      var disp = calcPageDisplaySize(pgInfo, state.zoom);
      var dispW = disp.w;
      var dispH = disp.h;
      var src = pageUrlFor(doc, pno, renderScale);
      var sBoxes = [];
      if (state.searchHits && state.searchHits.matches) {
        var found = state.searchHits.matches.find(function (m) { return m.page === pno; });
        if (found) sBoxes = found.boxes;
      }
      frag.appendChild(buildPageSheetEl(doc, pgInfo, dispW, dispH, src, sBoxes, false));
      warmPageUrl(src);
    }
    stage.appendChild(frag);
    prefetchAdjacentPages(doc, renderScale);
  }

  /**
   * Resizes visible PDF page sheets cleanly in place at the cursor anchor and
   * debounces high-DPI image re-rendering so zooming never flickers or scales UI chrome.
   */
  function applyStageZoom(targetZoom, anchorClientX, anchorClientY) {
    var doc = state.activeDocInfo;
    var newZoom = Math.max(0.03, Math.min(4.0, +targetZoom.toFixed(3)));
    if (Math.abs(newZoom - state.zoom) < 0.001) return;
    state.zoom = newZoom;
    $("lbl-zoom").textContent = Math.max(1, Math.round(state.zoom * 100)) + "%";
    if (!doc) return;

    var stage = $("pdf-stage");
    if (!stage) return;
    var sheets = stage.querySelectorAll(".page-sheet[data-pno]");
    if (!sheets || sheets.length === 0) {
      renderMainViewport();
      return;
    }

    var sr = stage.getBoundingClientRect();
    var prevScrollW = Math.max(1, stage.scrollWidth);
    var prevScrollH = Math.max(1, stage.scrollHeight);
    var fitsW = prevScrollW <= stage.clientWidth + 2;
    var fitsH = prevScrollH <= stage.clientHeight + 2;
    var vx = fitsW
      ? (stage.clientWidth / 2)
      : ((typeof anchorClientX === "number")
          ? Math.max(0, Math.min(stage.clientWidth, anchorClientX - sr.left))
          : (stage.clientWidth / 2));
    var vy = fitsH
      ? (stage.clientHeight / 2)
      : ((typeof anchorClientY === "number")
          ? Math.max(0, Math.min(stage.clientHeight, anchorClientY - sr.top))
          : (stage.clientHeight / 2));
    var ratioX = fitsW ? 0.5 : ((stage.scrollLeft + vx) / prevScrollW);
    var ratioY = fitsH ? 0.5 : ((stage.scrollTop + vy) / prevScrollH);

    sheets.forEach(function (sheetEl) {
      var pno = parseInt(sheetEl.getAttribute("data-pno"), 10);
      var pgInfo = doc.pages[pno - 1];
      if (!pgInfo) return;
      var disp = calcPageDisplaySize(pgInfo, state.zoom);
      var dispW = disp.w;
      var dispH = disp.h;
      sheetEl.style.width = dispW + "px";
      sheetEl.style.height = dispH + "px";
      var imgEl = sheetEl.querySelector("img");
      if (imgEl) {
        imgEl.style.width = dispW + "px";
        imgEl.style.height = dispH + "px";
      }
    });

    stage.scrollLeft = stage.scrollWidth <= stage.clientWidth + 2 ? 0 : Math.max(0, ratioX * stage.scrollWidth - vx);
    stage.scrollTop = stage.scrollHeight <= stage.clientHeight + 2 ? 0 : Math.max(0, ratioY * stage.scrollHeight - vy);

    clearTimeout(stageZoomResTimer);
    var expectedDocId = doc.doc_id;
    var expectedRev = doc.revision;
    stageZoomResTimer = setTimeout(function () {
      stageZoomResTimer = null;
      if (state.activeDocId !== expectedDocId || !state.activeDocInfo) return;
      var curDoc = state.activeDocInfo;
      var curStage = $("pdf-stage");
      if (!curStage) return;
      var renderScale = calcRenderScale(state.zoom);
      var stageRect = curStage.getBoundingClientRect();
      curStage.querySelectorAll(".page-sheet[data-pno]").forEach(function (sheetEl) {
        var pno = parseInt(sheetEl.getAttribute("data-pno"), 10);
        var imgEl = sheetEl.querySelector("img");
        if (!imgEl || !pno) return;
        var nextSrc = pageUrlFor(curDoc, pno, renderScale);
        if (imgEl.hasAttribute("data-src")) {
          imgEl.setAttribute("data-src", nextSrc);
        }
        if (imgEl.getAttribute("src") === nextSrc) return;
        // In continuous scroll mode, only re-render sheets near the visible viewport
        if (state.viewMode === "scroll") {
          var r = sheetEl.getBoundingClientRect();
          if (r.bottom < stageRect.top - 550 || r.top > stageRect.bottom + 550) {
            if (imgEl.getAttribute("src")) imgEl.removeAttribute("src");
            return;
          }
        }
        var loader = new Image();
        loader.onload = function () {
          if (state.activeDocId === expectedDocId && imgEl.isConnected) {
            imgEl.src = nextSrc;
          }
        };
        loader.src = nextSrc;
      });
    }, 110);
  }

  function fitCurrentPageToStage() {
    var doc = state.activeDocInfo;
    var stage = $("pdf-stage");
    if (!doc || !stage || !doc.pages || doc.pages.length === 0) return;
    var pno = Math.max(1, Math.min(doc.page_count || doc.pages.length, state.currentPage || 1));
    var pg = doc.pages[pno - 1] || doc.pages[0];
    if (!pg) return;
    var cs = (typeof global.getComputedStyle === "function") ? global.getComputedStyle(stage) : null;
    var padX = cs ? ((parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0)) : 40;
    var padY = cs ? ((parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)) : 40;
    var availW = Math.max(100, (stage.clientWidth || 800) - padX - 4);
    var availH = Math.max(100, (stage.clientHeight || 600) - padY - 4);
    var pw = Math.max(1, Number(pg.width_pt) || 595);
    var ph = Math.max(1, Number(pg.height_pt) || 842);
    var fitZ = Math.min(availW / (pw * 1.15), availH / (ph * 1.15));
    var clamped = Math.max(0.03, Math.min(4.0, +fitZ.toFixed(3)));
    applyStageZoom(clamped);
    if (state.viewMode === "scroll") {
      scrollStageToPage(pno);
    } else {
      stage.scrollLeft = 0;
      stage.scrollTop = 0;
    }
  }

  function isEditableTarget(el) {
    if (!el) return false;
    var tag = (el.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
    return Boolean(el.isContentEditable);
  }

  function isModalArrowBlockedTarget(el) {
    if (!el) return false;
    var tag = (el.tagName || "").toUpperCase();
    if (tag === "TEXTAREA" || tag === "SELECT") return true;
    if (tag === "INPUT") {
      var tp = String(el.type || "text").toLowerCase();
      if (tp === "checkbox" || tp === "radio" || tp === "button" || tp === "submit" || tp === "reset") {
        return false;
      }
      return true;
    }
    return Boolean(el.isContentEditable);
  }

  function scrollStageToPage(pno) {
    var stage = $("pdf-stage");
    if (!stage) return false;
    var sheet = stage.querySelector('.page-sheet[data-pno="' + pno + '"]');
    if (!sheet) return false;
    ignoreScrollSyncUntil = Date.now() + 180;
    sheet.scrollIntoView({ block: "start", behavior: "auto" });
    return true;
  }

  function goToPage(pno, opts) {
    if (!state.activeDocInfo) return;
    var o = opts || {};
    var maxP = Math.max(1, state.activeDocInfo.page_count || 1);
    var clamped = Math.max(1, Math.min(maxP, parseInt(pno, 10) || 1));
    if (clamped === state.currentPage && !o.force) {
      if (o.focusThumb) renderThumbnailsActiveOnly(true);
      return;
    }
    state.currentPage = clamped;
    state.activeDocInfo.current_page = clamped;
    if (!o.preserveSelection) {
      state.selectedPages = [clamped];
      state.lastSelectedPage = clamped;
    }
    refreshToolbarState();
    if (state.viewMode === "scroll") {
      if (!scrollStageToPage(clamped)) {
        renderMainViewport();
        scrollStageToPage(clamped);
      }
    } else {
      renderMainViewport();
      if (!o.keepScroll) {
        var st = $("pdf-stage");
        if (st) st.scrollTop = 0;
      }
    }
    renderThumbnailsActiveOnly(Boolean(o.focusThumb));
  }

  function getSelectedOrCurrentPages(anchorPno) {
    var total = (state.activeDocInfo && state.activeDocInfo.page_count) || 1;
    var sel = normalizePageList(state.selectedPages, total);
    if (anchorPno != null) {
      var p = Math.max(1, Math.min(total, parseInt(anchorPno, 10) || 1));
      if (sel.length > 1 && sel.indexOf(p) >= 0) return sel;
      return [p];
    }
    if (sel.length > 0) return sel;
    return [Math.max(1, Math.min(total, state.currentPage || 1))];
  }

  function copyPageToClipboard(pno) {
    if (!state.activeDocId) return Promise.resolve();
    var targets = getSelectedOrCurrentPages(pno);
    return api("POST", "/api/docs/" + state.activeDocId + "/clipboard/copy", { pages: targets }).then(function (res) {
      state.clipboard = res.clipboard;
      var msg = targets.length === 1
        ? ("تم نسخ الصفحة " + targets[0] + " — اضغط Ctrl+V أو كلك يمين للصق.")
        : ("تم نسخ " + targets.length + " صفحات (" + targets.join(", ") + ") — اضغط Ctrl+V للصق.");
      showToast(msg, "ok");
    }).catch(function (e) { showToast("تعذر نسخ الصفحات: " + e.message, "err"); });
  }

  function pasteClipboardAt(pno, where) {
    if (!state.activeDocId || !state.clipboard || !state.clipboard.temp_id) {
      showToast("لا توجد صفحة منسوخة في الحافظة.", "info");
      return Promise.resolve();
    }
    var target = pno || state.currentPage || 1;
    var isBefore = (where === "before");
    var prevPage = state.currentPage;
    var prevSel = Array.isArray(state.selectedPages) ? state.selectedPages.slice() : [];
    var prevLast = state.lastSelectedPage;
    state.currentPage = isBefore ? target : (target + 1);
    return runOp("/api/docs/" + state.activeDocId + "/ops/insert-pages", {
      insert_type: "from_file",
      source_temp_id: state.clipboard.temp_id,
      where: isBefore ? "before_current" : "after_current",
      current_page: target
    }, "تم لصق الصفحة " + (isBefore ? "قبل" : "بعد") + " صفحة " + target + "!").catch(function () {
      state.currentPage = prevPage;
      state.selectedPages = prevSel;
      state.lastSelectedPage = prevLast;
    });
  }

  function duplicatePageNow(pno, copies, collateOpt) {
    if (!state.activeDocId || !state.activeDocInfo) return Promise.resolve();
    var targets = getSelectedOrCurrentPages(pno);
    var repCopies = Math.max(2, Math.min(100, parseInt(copies || "2", 10) || 2));
    var useCollate = (typeof collateOpt === "boolean") ? collateOpt : (targets.length > 1);
    var prevPage = state.currentPage;
    var prevSel = Array.isArray(state.selectedPages) ? state.selectedPages.slice() : [];
    var prevLast = state.lastSelectedPage;
    var nextFocus = useCollate ? (targets[targets.length - 1] + 1) : (targets[0] + 1);
    state.currentPage = nextFocus;
    state.selectedPages = [nextFocus];
    state.lastSelectedPage = nextFocus;
    var msg = targets.length === 1
      ? ("تم تكرار الصفحة " + targets[0] + (repCopies > 2 ? (" (" + repCopies + " نسخ)") : "") + "!")
      : ("تم تكرار " + targets.length + " صفحات (" + targets.join(", ") + ")" + (repCopies > 2 ? (" × " + repCopies) : "") + "!");
    return runOp("/api/docs/" + state.activeDocId + "/ops/page-tools", {
      action: "duplicate",
      scope: "custom",
      custom_expr: targets.join(","),
      current_page: targets[0],
      copies: repCopies,
      collate: useCollate
    }, msg).catch(function () {
      state.currentPage = prevPage;
      state.selectedPages = prevSel;
      state.lastSelectedPage = prevLast;
    });
  }

  function closePreviewRotateMenu() {
    var m = $("preview-rotate-menu");
    var b = $("btn-preview-rotate");
    if (m) {
      m.classList.add("hidden");
      m.innerHTML = "";
    }
    if (b) {
      b.classList.remove("open");
      b.setAttribute("aria-expanded", "false");
    }
  }

  function rotatePagesInPlace(actionKind, angleDeg, scopeMode) {
    if (!state.activeDocId || !state.activeDocInfo) return Promise.resolve();
    var isAll = (scopeMode === "all");
    var targets = getSelectedOrCurrentPages(null);
    var payload = {
      action: actionKind,
      angle: String(angleDeg),
      scope: isAll ? "all" : "custom",
      current_page: state.currentPage || 1
    };
    if (!isAll) payload.custom_expr = targets.join(",");
    var whatTxt = (actionKind === "rotate_content") ? "الشكل داخل الصفحة" : "الورقة";
    var targetTxt = isAll
      ? "جميع الصفحات"
      : (targets.length === 1 ? ("صفحة " + targets[0]) : (targets.length + " صفحات"));
    return runOp(
      "/api/docs/" + state.activeDocId + "/ops/page-tools",
      payload,
      "تم تدوير " + whatTxt + " (" + targetTxt + ") في نفس الملف."
    );
  }

  function openPreviewRotateMenu() {
    var doc = state.activeDocInfo;
    var menu = $("preview-rotate-menu");
    var btn = $("btn-preview-rotate");
    if (!doc || !menu || !btn) return;
    closeAllMenus();
    closeThumbContextMenu();

    var targets = getSelectedOrCurrentPages(null);
    var selLabel = targets.length > 1 ? ("المحددة (" + targets.length + ")") : ("الصفحة " + targets[0]);
    if (doc.page_count <= 1) previewRotateScope = "selected";

    menu.innerHTML =
      '<div class="ctx-header"><span>تدوير في نفس الملف</span><small style="color:var(--text-muted)">حفظ مباشر بدون ملف جديد</small></div>' +
      (doc.page_count > 1 ? (
        '<div class="rot-scope-bar">' +
          '<button type="button" class="rot-scope-btn' + (previewRotateScope !== "all" ? " active" : "") + '" data-rot-scope="selected">' + escHtml(selLabel) + "</button>" +
          '<button type="button" class="rot-scope-btn' + (previewRotateScope === "all" ? " active" : "") + '" data-rot-scope="all">كل الصفحات (' + doc.page_count + ")</button>" +
        "</div>"
      ) : "") +
      '<div class="ctx-section-lbl">تدوير الورقة</div>' +
      '<button type="button" class="ctx-item" data-prot="rotate:90"><span>↻ تدوير 90° يمين</span></button>' +
      '<button type="button" class="ctx-item" data-prot="rotate:-90"><span>↺ تدوير 90° يسار</span></button>' +
      '<button type="button" class="ctx-item" data-prot="rotate:180"><span>⇅ قلب الورقة 180°</span></button>' +
      '<div class="ctx-sep"></div>' +
      '<div class="ctx-section-lbl">تدوير الشكل داخل نفس مقاس الورقة</div>' +
      '<button type="button" class="ctx-item" data-prot="rotate_content:90"><span>⟳ تدوير الشكل 90° يمين</span></button>' +
      '<button type="button" class="ctx-item" data-prot="rotate_content:-90"><span>⟲ تدوير الشكل 90° يسار</span></button>' +
      '<button type="button" class="ctx-item" data-prot="rotate_content:180"><span>↕ قلب الشكل 180°</span></button>';

    menu.classList.remove("hidden");
    btn.classList.add("open");
    btn.setAttribute("aria-expanded", "true");

    menu.querySelectorAll("[data-rot-scope]").forEach(function (sb) {
      sb.addEventListener("click", function (ev) {
        ev.stopPropagation();
        previewRotateScope = this.getAttribute("data-rot-scope");
        menu.querySelectorAll("[data-rot-scope]").forEach(function (b2) {
          b2.classList.toggle("active", b2.getAttribute("data-rot-scope") === previewRotateScope);
        });
      });
    });

    menu.querySelectorAll("[data-prot]").forEach(function (ab) {
      ab.addEventListener("click", function (ev) {
        ev.stopPropagation();
        var parts = String(this.getAttribute("data-prot") || "").split(":");
        closePreviewRotateMenu();
        if (parts.length === 2) {
          rotatePagesInPlace(parts[0], parts[1], previewRotateScope);
        }
      });
    });
  }

  function normalizePageList(pagesList, maxPage) {
    var seen = {};
    var out = [];
    (pagesList || []).forEach(function (p) {
      var n = parseInt(p, 10);
      if (!isNaN(n) && n >= 1 && n <= maxPage && !seen[n]) {
        seen[n] = true;
        out.push(n);
      }
    });
    out.sort(function (a, b) { return a - b; });
    return out;
  }

  function deletePagesNow(pagesList) {
    if (!state.activeDocId || !state.activeDocInfo) return Promise.resolve();
    var total = state.activeDocInfo.page_count || 1;
    if (total <= 1) {
      showToast("لا يمكن حذف الصفحة الوحيدة في المستند.", "info");
      return Promise.resolve();
    }
    var targets = normalizePageList(pagesList, total);
    if (targets.length === 0) targets = [state.currentPage || 1];
    if (targets.length >= total) {
      showToast("لا يمكن حذف جميع صفحات المستند — اترك صفحة واحدة على الأقل.", "err");
      return Promise.resolve();
    }
    var targetSet = {};
    targets.forEach(function (p) { targetSet[p] = true; });
    var cur = state.currentPage || 1;
    var nextCur = cur;
    if (targetSet[cur]) {
      var prevSurv = 0;
      for (var p = cur - 1; p >= 1; p--) {
        if (!targetSet[p]) { prevSurv = p; break; }
      }
      if (prevSurv >= 1) {
        var removedBeforePrev = targets.filter(function (t) { return t < prevSurv; }).length;
        nextCur = Math.max(1, prevSurv - removedBeforePrev);
      } else {
        nextCur = 1;
      }
    } else {
      var removedBeforeCur = targets.filter(function (t) { return t < cur; }).length;
      nextCur = Math.max(1, cur - removedBeforeCur);
    }
    var prevPage = state.currentPage;
    var prevSel = Array.isArray(state.selectedPages) ? state.selectedPages.slice() : [];
    var prevLast = state.lastSelectedPage;
    var activeDid = state.activeDocId;
    var msg = targets.length === 1
      ? ("تم حذف الصفحة رقم " + targets[0] + ".")
      : ("تم حذف " + targets.length + " صفحات (" + targets.join(", ") + ").");

    // Optimistic 0ms DOM removal so Delete feels instantaneous with zero freeze
    var curDoc = state.activeDocInfo;
    if (curDoc && curDoc.doc_id === activeDid && Array.isArray(curDoc.pages)) {
      var nextPages = [];
      for (var dp = 0; dp < curDoc.pages.length; dp++) {
        if (!targetSet[dp + 1]) {
          nextPages.push(Object.assign({}, curDoc.pages[dp], { page: nextPages.length + 1 }));
        }
      }
      curDoc.pages = nextPages;
      curDoc.page_count = nextPages.length;
      curDoc.dirty = true;
      state.docs.forEach(function (d) {
        if (d.doc_id === activeDid) {
          d.page_count = nextPages.length;
          d.dirty = true;
        }
      });
    }
    state.currentPage = nextCur;
    state.selectedPages = [nextCur];
    state.lastSelectedPage = nextCur;
    if (state.activeDocInfo) state.activeDocInfo.current_page = nextCur;
    renderTabs();
    refreshToolbarState();
    renderThumbnails();
    renderMainViewport();

    return enqueueDocMutation(function () {
      return api("POST", "/api/docs/" + activeDid + "/ops/page-tools", {
        action: "delete",
        scope: "custom",
        custom_expr: targets.join(","),
        current_page: targets[0]
      }).then(function (r) {
        if (r && r.updated_doc && pendingMutationCount <= 1) {
          return applyDocUpdate(r.updated_doc, r.all_docs).then(function () {
            showToast(msg, "ok");
          });
        }
        showToast(msg, "ok");
      }).catch(function (err) {
        state.currentPage = prevPage;
        state.selectedPages = prevSel;
        state.lastSelectedPage = prevLast;
        showToast("تعذر الحذف: " + ((err && err.message) || String(err)), "err");
        return loadActiveDocInfo(activeDid);
      });
    });
  }

  function deletePageNow(pno) {
    return deletePagesNow([pno || state.currentPage || 1]);
  }

  function closeThumbContextMenu() {
    var m = $("thumb-context-menu");
    if (m) {
      m.classList.add("hidden");
      m.innerHTML = "";
    }
  }

  function openThumbContextMenu(pno, clientX, clientY) {
    var doc = state.activeDocInfo;
    var menu = $("thumb-context-menu");
    if (!doc || !menu) return;
    closeAllMenus();

    var hasClip = Boolean(state.clipboard && state.clipboard.temp_id);
    var clipHint = hasClip ? ('<small style="color:var(--text-muted)">نسخة ص ' + state.clipboard.pages.join(",") + "</small>") : "";
    var selTargets = getSelectedOrCurrentPages(pno);
    var multiSel = selTargets.length > 1;
    var delTargets = selTargets;
    var delDisabled = doc.page_count <= 1 || delTargets.length >= doc.page_count;
    var headerLabel = multiSel ? (selTargets.length + " صفحات محددة") : ("صفحة " + pno);
    var copyLabel = multiSel ? ("📋 نسخ " + selTargets.length + " صفحات محددة") : "📋 نسخ الصفحة";
    var dup1Label = multiSel ? ("📑 تكرار " + selTargets.length + " صفحات محددة") : "📑 تكرار الصفحة (نسخة إضافية)";
    var dupNLabel = multiSel ? ("📑 تكرار " + selTargets.length + " صفحات بعدد محدد...") : "📑 تكرار بعدد محدد...";
    var delLabel = delTargets.length > 1 ? ("🗑 حذف " + delTargets.length + " صفحات محددة") : "🗑 حذف الصفحة";
    menu.innerHTML =
      '<div class="ctx-header"><span>' + headerLabel + "</span>" + clipHint + "</div>" +
      '<button type="button" class="ctx-item" data-ctx="copy"><span>' + copyLabel + '</span><span class="menu-kbd">Ctrl+C</span></button>' +
      '<button type="button" class="ctx-item" data-ctx="paste-before" ' + (hasClip ? "" : "disabled") + '><span>📥 لصق قبل صفحة ' + pno + "</span></button>" +
      '<button type="button" class="ctx-item" data-ctx="paste-after" ' + (hasClip ? "" : "disabled") + '><span>📥 لصق بعد صفحة ' + pno + '</span><span class="menu-kbd">Ctrl+V</span></button>' +
      '<div class="ctx-sep"></div>' +
      '<button type="button" class="ctx-item" data-ctx="dup-1"><span>' + dup1Label + '</span><span class="menu-kbd">Ctrl+D</span></button>' +
      '<button type="button" class="ctx-item" data-ctx="dup-n"><span>' + dupNLabel + "</span></button>" +
      '<div class="ctx-sep"></div>' +
      '<button type="button" class="ctx-item" data-ctx="rot-90"><span>↻ تدوير 90° يمين</span></button>' +
      '<button type="button" class="ctx-item" data-ctx="rot-m90"><span>↺ تدوير 90° يسار</span></button>' +
      '<button type="button" class="ctx-item" data-ctx="rot-180"><span>⇅ قلب 180°</span></button>' +
      '<button type="button" class="ctx-item" data-ctx="ins-blank"><span>➕ إدراج صفحة فارغة بعدها</span></button>' +
      '<div class="ctx-sep"></div>' +
      '<button type="button" class="ctx-item danger" data-ctx="delete" ' + (delDisabled ? "disabled" : "") + '><span>' + delLabel + '</span><span class="menu-kbd">Del</span></button>';

    menu.classList.remove("hidden");
    var r = menu.getBoundingClientRect();
    var left = Math.max(8, Math.min(window.innerWidth - r.width - 8, clientX));
    var top = Math.max(8, Math.min(window.innerHeight - r.height - 8, clientY));
    menu.style.left = Math.round(left) + "px";
    menu.style.top = Math.round(top) + "px";

    menu.querySelectorAll("[data-ctx]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var act = this.getAttribute("data-ctx");
        closeThumbContextMenu();
        if (!state.activeDocId) return;
        var did = state.activeDocId;

        if (act === "copy") {
          copyPageToClipboard(pno);
        } else if (act === "paste-before") {
          pasteClipboardAt(pno, "before");
        } else if (act === "paste-after") {
          pasteClipboardAt(pno, "after");
        } else if (act === "dup-1") {
          duplicatePageNow(pno, 2);
        } else if (act === "dup-n") {
          openModal(
            "📑",
            multiSel ? ("تكرار " + selTargets.length + " صفحات محددة") : ("تكرار الصفحة رقم " + pno),
            '<div class="wiz-controls"><div class="wiz-section">' +
              '<div class="field-row"><label>إجمالي عدد النسخ المطلوب (يشمل الأصل):</label>' +
              '<input id="dup-total-copies" type="number" min="2" max="100" value="3" /></div>' +
              (multiSel ? '<label class="check-row"><input id="dup-collate" type="checkbox" checked /> ترتيب النسخ كمجموعة متسلسلة (مثال: 1، 2 ثم 1، 2)</label>' : "") +
            '</div></div>',
            '<span style="flex:1"></span><button type="button" id="dup-cancel-btn" class="btn-secondary">إلغاء</button>' +
            '<button type="button" id="dup-confirm-btn" class="btn-primary">تنفيذ التكرار</button>',
            "compact"
          );
          $("dup-cancel-btn").addEventListener("click", closeModal);
          $("dup-confirm-btn").addEventListener("click", function () {
            var n = Math.max(2, Math.min(100, parseInt($("dup-total-copies").value || "2", 10) || 2));
            var colEl = $("dup-collate");
            var colVal = colEl ? colEl.checked : false;
            duplicatePageNow(pno, n, colVal);
          });
        } else if (act === "rot-90" || act === "rot-m90" || act === "rot-180") {
          var ang = act === "rot-90" ? "90" : (act === "rot-m90" ? "-90" : "180");
          runOp("/api/docs/" + did + "/ops/page-tools", {
            action: "rotate",
            scope: "custom",
            custom_expr: selTargets.join(","),
            current_page: selTargets[0],
            angle: ang
          }, multiSel ? ("تم تدوير " + selTargets.length + " صفحات.") : ("تم تدوير الصفحة " + pno + "."));
        } else if (act === "ins-blank") {
          var prevInsPage = state.currentPage;
          var prevInsSel = Array.isArray(state.selectedPages) ? state.selectedPages.slice() : [];
          var prevInsLast = state.lastSelectedPage;
          state.currentPage = pno + 1;
          runOp("/api/docs/" + did + "/ops/insert-pages", {
            insert_type: "blank",
            count: 1,
            where: "after_current",
            current_page: pno,
            size_mode: "same_as_current"
          }, "تم إدراج صفحة فارغة بعد صفحة " + pno + ".").catch(function () {
            state.currentPage = prevInsPage;
            state.selectedPages = prevInsSel;
            state.lastSelectedPage = prevInsLast;
          });
        } else if (act === "delete") {
          deletePagesNow(delTargets);
        }
      });
    });
  }

  function updateThumbDragDropIndicator(clientX, clientY) {
    if (!activeDrag) return;
    var box = $("thumbs-list");
    var dropLine = $("thumb-drop-line");
    var ghost = $("thumb-drag-ghost");
    if (!box || !dropLine) return;

    if (ghost) {
      ghost.classList.remove("hidden");
      ghost.style.left = Math.round(clientX) + "px";
      ghost.style.top = Math.round(clientY) + "px";
    }

    clearTabBarDropHighlights();
    var tbHit = detectTabBarTargetAt(clientX, clientY);
    if (tbHit && tbHit.kind === "tab" && tbHit.docId && tbHit.docId !== state.activeDocId) {
      activeDrag.targetTabId = tbHit.docId;
      activeDrag.targetTabName = tbHit.name || "";
      activeDrag.targetNewTab = false;
      tbHit.tabEl.classList.add("tab-drop-target");
      dropLine.classList.add("hidden");
      syncThumbDragCopyUi();
      return;
    }
    if (tbHit && tbHit.kind === "new") {
      activeDrag.targetTabId = null;
      activeDrag.targetTabName = "";
      activeDrag.targetNewTab = true;
      var tb = $("doc-tabbar");
      if (tb) tb.classList.add("tab-bar-drop-new");
      dropLine.classList.add("hidden");
      syncThumbDragCopyUi();
      return;
    }
    activeDrag.targetTabId = null;
    activeDrag.targetTabName = "";
    activeDrag.targetNewTab = false;

    if (!activeDrag.copyMode && activeDrag.pageCount < 2) {
      dropLine.classList.add("hidden");
      syncThumbDragCopyUi();
      return;
    }

    var boxRect = box.getBoundingClientRect();
    // Smooth auto-scroll near top/bottom edge of thumbnail strip
    if (clientY < boxRect.top + 32) box.scrollTop -= 12;
    else if (clientY > boxRect.bottom - 32) box.scrollTop += 12;

    var items = box.querySelectorAll(".thumb-item");
    var nItems = items.length;
    if (nItems === 0) return;

    // Binary search vertically sorted thumbnails (~9 rect checks on 500 pages instead of 500)
    var lo = 0;
    var hi = nItems;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      var mr = items[mid].getBoundingClientRect();
      if (clientY < (mr.top + mr.bottom) * 0.5) hi = mid;
      else lo = mid + 1;
    }
    var insertIdx = lo;

    var lineViewportY;
    if (insertIdx === 0) {
      lineViewportY = items[0].getBoundingClientRect().top - 4;
    } else if (insertIdx >= nItems) {
      lineViewportY = items[nItems - 1].getBoundingClientRect().bottom + 4;
    } else {
      var prevBot = items[insertIdx - 1].getBoundingClientRect().bottom;
      var nextTop = items[insertIdx].getBoundingClientRect().top;
      lineViewportY = (prevBot + nextTop) * 0.5;
    }
    var relTop = lineViewportY - boxRect.top + box.scrollTop;
    dropLine.style.top = Math.round(relTop) + "px";
    dropLine.classList.remove("hidden");
    activeDrag.insertIdx = insertIdx;
    syncThumbDragCopyUi();
  }

  function syncThumbDragCopyUi() {
    if (!activeDrag || !activeDrag.started) return;
    var dragCount = (activeDrag.dragPages && activeDrag.dragPages.length) ? activeDrag.dragPages.length : 1;
    var toOtherTab = Boolean(activeDrag.targetTabId || activeDrag.targetNewTab);
    var isCopy = toOtherTab || Boolean(activeDrag.copyMode);
    if (activeDrag.el) {
      activeDrag.el.classList.toggle("is-dragging", !isCopy);
      activeDrag.el.classList.toggle("is-copy-source", isCopy);
    }
    var dropLine = $("thumb-drop-line");
    if (dropLine) dropLine.classList.toggle("copy-mode", isCopy);
    var ghost = $("thumb-drag-ghost");
    if (ghost) {
      ghost.classList.toggle("copy-mode", isCopy);
      var cap = ghost.querySelector("span");
      if (cap) {
        var unitTxt = dragCount > 1 ? (dragCount + " صفحات") : ("ص " + activeDrag.srcPno);
        if (activeDrag.targetTabId) {
          cap.textContent = "+ إضافة " + unitTxt + " ← " + (activeDrag.targetTabName || "تبويب");
        } else if (activeDrag.targetNewTab) {
          cap.textContent = "+ فتح " + unitTxt + " في ملف جديد";
        } else if (isCopy) {
          cap.textContent = "+ نسخ " + unitTxt;
        } else if (activeDrag.pageCount < 2) {
          cap.textContent = "اسحب " + unitTxt + " إلى ملف آخر بالأعلى";
        } else {
          cap.textContent = "نقل " + unitTxt;
        }
      }
    }
    document.body.style.cursor = isCopy ? "copy" : "";
  }

  function finishThumbDrag(e) {
    if (!activeDrag) return;
    if (activeDrag.started && e && typeof e.clientX === "number" && typeof e.clientY === "number") {
      updateThumbDragDropIndicator(e.clientX, e.clientY);
    }
    var drag = activeDrag;
    activeDrag = null;
    document.body.style.cursor = "";
    clearTabBarDropHighlights();
    var dropLine = $("thumb-drop-line");
    var ghost = $("thumb-drag-ghost");
    if (dropLine) {
      dropLine.classList.add("hidden");
      dropLine.classList.remove("copy-mode");
    }
    if (ghost) {
      ghost.classList.add("hidden");
      ghost.classList.remove("copy-mode");
    }
    if (drag.el) drag.el.classList.remove("is-dragging", "is-copy-source");

    var isCopy = drag.copyMode || Boolean(e && (e.ctrlKey || e.metaKey));
    if (drag.started) {
      suppressThumbClick = true;
      setTimeout(function () { suppressThumbClick = false; }, 100);
      var dragPages = (drag.dragPages && drag.dragPages.length) ? drag.dragPages.slice() : [drag.srcPno];

      // 1. Dropped onto another open tab in the top bar -> transfer page(s) into that file!
      if (drag.targetTabId && state.activeDocId) {
        var srcDid = state.activeDocId;
        var dstDid = drag.targetTabId;
        var dstName = drag.targetTabName || "الملف الهدف";
        enqueueDocMutation(function () {
          return api("POST", "/api/docs/" + srcDid + "/ops/transfer-pages", {
            target_doc_id: dstDid,
            pages: dragPages
          }).then(function (r) {
            if (r && r.updated_doc) {
              return applyDocUpdate(r.updated_doc, r.all_docs).then(function () {
                if (r.inserted_page && r.inserted_page <= r.updated_doc.page_count) {
                  goToPage(r.inserted_page, { force: true });
                }
                var cnt = r.added_count || dragPages.length;
                showToast(
                  cnt === 1
                    ? ("تمت إضافة الصفحة إلى «" + dstName + "»!")
                    : ("تمت إضافة " + cnt + " صفحات إلى «" + dstName + "»!"),
                  "ok"
                );
              });
            }
          }).catch(function (err) {
            showToast("تعذر نقل الصفحة إلى التبويب: " + ((err && err.message) || String(err)), "err");
          });
        });
        return;
      }

      // 2. Dropped onto empty top tab bar / "+" -> open dragged page(s) in a brand-new tab!
      if (drag.targetNewTab && state.activeDocId) {
        var extractDid = state.activeDocId;
        enqueueDocMutation(function () {
          return api("POST", "/api/docs/" + extractDid + "/ops/transfer-pages", {
            create_new: true,
            pages: dragPages
          }).then(function (r) {
            if (r && r.created_docs && r.created_docs.length > 0) {
              return applyDocUpdate(r.created_docs[r.created_docs.length - 1], r.all_docs).then(function () {
                showToast(
                  dragPages.length === 1
                    ? "تم فتح الصفحة في ملف جديد مستقل!"
                    : ("تم فتح " + dragPages.length + " صفحات في ملف جديد مستقل!"),
                  "ok"
                );
              });
            }
          }).catch(function (err) {
            showToast("تعذر فتح الصفحات في ملف جديد: " + ((err && err.message) || String(err)), "err");
          });
        });
        return;
      }

      var fromIdx = drag.srcPno - 1;
      var insertIdx = typeof drag.insertIdx === "number" ? drag.insertIdx : fromIdx;
      var prevDragPage = state.currentPage;
      var prevDragSel = Array.isArray(state.selectedPages) ? state.selectedPages.slice() : [];
      var prevDragLast = state.lastSelectedPage;
      if (isCopy && state.activeDocId) {
        var copyDid = state.activeDocId;
        var insIdx = Math.max(0, Math.min(drag.pageCount, insertIdx));
        state.currentPage = Math.max(1, Math.min(drag.pageCount + dragPages.length, insIdx + 1));
        state.selectedPages = [state.currentPage];
        state.lastSelectedPage = state.currentPage;
        runOp(
          "/api/docs/" + copyDid + "/ops/page-tools",
          { action: "copy_to", src_page: drag.srcPno, src_pages: dragPages, insert_index: insIdx },
          dragPages.length === 1
            ? ("تم نسخ الصفحة " + drag.srcPno + " إلى الموضع " + (insIdx + 1) + "!")
            : ("تم نسخ " + dragPages.length + " صفحات إلى الموضع " + (insIdx + 1) + "!")
        ).catch(function () {
          state.currentPage = prevDragPage;
          state.selectedPages = prevDragSel;
          state.lastSelectedPage = prevDragLast;
        });
      } else if (dragPages.length > 1 && drag.pageCount >= 2 && state.activeDocId) {
        var moveMultiDid = state.activeDocId;
        var movingSet = {};
        dragPages.forEach(function (p) { movingSet[p] = true; });
        var rem = [];
        var beforeCount = 0;
        for (var mi = 1; mi <= drag.pageCount; mi++) {
          if (!movingSet[mi]) {
            rem.push(mi);
            if (mi - 1 < insertIdx) beforeCount++;
          }
        }
        var mOrder = rem.slice(0, beforeCount).concat(dragPages, rem.slice(beforeCount));
        var changed = mOrder.some(function (v, idx) { return v !== idx + 1; });
        if (changed) {
          var nextMultiSel = [];
          for (var ms = 0; ms < dragPages.length; ms++) nextMultiSel.push(beforeCount + ms + 1);
          state.currentPage = nextMultiSel[0];
          state.selectedPages = nextMultiSel;
          state.lastSelectedPage = nextMultiSel[0];
          runOp(
            "/api/docs/" + moveMultiDid + "/ops/page-tools",
            { action: "reorder", order: mOrder },
            "تم نقل " + dragPages.length + " صفحات!"
          ).catch(function () {
            state.currentPage = prevDragPage;
            state.selectedPages = prevDragSel;
            state.lastSelectedPage = prevDragLast;
          });
        }
      } else {
        var dstIdx = insertIdx > fromIdx ? (insertIdx - 1) : insertIdx;
        if (dstIdx >= 0 && dstIdx < drag.pageCount && dstIdx !== fromIdx && state.activeDocId) {
          var moveDid = state.activeDocId;
          var order = [];
          for (var i = 1; i <= drag.pageCount; i++) order.push(i);
          order.splice(fromIdx, 1);
          order.splice(dstIdx, 0, drag.srcPno);

          // Optimistic 0ms reorder so dragged thumbnail lands immediately with zero snap-back
          var curDoc = state.activeDocInfo;
          if (curDoc && curDoc.doc_id === moveDid && Array.isArray(curDoc.pages) && curDoc.pages.length === drag.pageCount) {
            var movedPg = curDoc.pages.splice(fromIdx, 1)[0];
            curDoc.pages.splice(dstIdx, 0, movedPg);
            for (var rp = 0; rp < curDoc.pages.length; rp++) {
              curDoc.pages[rp] = Object.assign({}, curDoc.pages[rp], { page: rp + 1 });
            }
            curDoc.dirty = true;
            state.docs.forEach(function (d) {
              if (d.doc_id === moveDid) d.dirty = true;
            });
          }
          state.currentPage = dstIdx + 1;
          state.selectedPages = [dstIdx + 1];
          state.lastSelectedPage = dstIdx + 1;
          if (state.activeDocInfo) state.activeDocInfo.current_page = dstIdx + 1;
          renderTabs();
          refreshToolbarState();
          renderThumbnails();
          renderMainViewport();

          var moveMsg = "تم نقل الصفحة " + drag.srcPno + " إلى الموضع " + (dstIdx + 1) + "!";
          enqueueDocMutation(function () {
            return api("POST", "/api/docs/" + moveDid + "/ops/page-tools", {
              action: "reorder",
              order: order
            }).then(function (r) {
              if (r && r.updated_doc && pendingMutationCount <= 1) {
                return applyDocUpdate(r.updated_doc, r.all_docs).then(function () {
                  showToast(moveMsg, "ok");
                });
              }
              showToast(moveMsg, "ok");
            }).catch(function (err) {
              state.currentPage = prevDragPage;
              state.selectedPages = prevDragSel;
              state.lastSelectedPage = prevDragLast;
              showToast("تعذر الترتيب: " + ((err && err.message) || String(err)), "err");
              return loadActiveDocInfo(moveDid);
            });
          });
        }
      }
    }
  }

  var thumbObserver = null;
  var thumbRenderedDocId = null;
  var thumbVisibleImgs = new Set();
  var thumbLoadQueue = [];
  var thumbInFlight = 0;
  var THUMB_MAX_CONCURRENCY = 4;

  function resetThumbLoader() {
    if (thumbObserver) {
      thumbObserver.disconnect();
      thumbObserver = null;
    }
    thumbVisibleImgs.clear();
    thumbLoadQueue = [];
    thumbInFlight = 0;
  }

  function pumpThumbQueue() {
    while (thumbInFlight < THUMB_MAX_CONCURRENCY && thumbLoadQueue.length > 0) {
      var img = thumbLoadQueue.shift();
      if (!img || !img.isConnected) continue;
      var url = img.getAttribute("data-src");
      if (!url || img.getAttribute("src") === url) continue;
      if (!thumbVisibleImgs.has(img)) continue;
      thumbInFlight += 1;
      (function (el, targetUrl) {
        var settled = false;
        function done(ok) {
          if (settled) return;
          settled = true;
          thumbInFlight = Math.max(0, thumbInFlight - 1);
          if (ok) el.classList.add("loaded");
          pumpThumbQueue();
        }
        el.addEventListener("load", function () { done(true); }, { once: true });
        el.addEventListener("error", function () { done(false); }, { once: true });
        el.src = targetUrl;
        if (el.complete && el.naturalWidth > 0) {
          done(true);
        }
      })(img, url);
    }
  }

  function ensureThumbObserver(box) {
    if (thumbObserver) return thumbObserver;
    if (typeof IntersectionObserver !== "function") return null;
    thumbObserver = new IntersectionObserver(function (entries) {
      var queuedAny = false;
      for (var i = 0; i < entries.length; i++) {
        var ent = entries[i];
        var img = ent.target.querySelector("img[data-src]");
        if (!img) continue;
        if (ent.isIntersecting) {
          thumbVisibleImgs.add(img);
          var url = img.getAttribute("data-src");
          if (url && img.getAttribute("src") !== url) {
            thumbLoadQueue.push(img);
            queuedAny = true;
          }
        } else {
          thumbVisibleImgs.delete(img);
        }
      }
      if (queuedAny) pumpThumbQueue();
    }, { root: box, rootMargin: "220px 0px", threshold: 0 });
    return thumbObserver;
  }

  function enqueueVisibleUnloadedThumbs(box) {
    if (!box || typeof box.getBoundingClientRect !== "function") return;
    var items = box.querySelectorAll(".thumb-item");
    var n = items.length;
    if (n === 0) return;
    var br = box.getBoundingClientRect();
    if (!br || (br.height <= 0 && br.bottom <= 0)) return;
    var minY = br.top - 240;
    var maxY = br.bottom + 240;

    // Binary search for the first thumbnail whose bottom >= minY
    var lo = 0;
    var hi = n;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (items[mid].getBoundingClientRect().bottom < minY) lo = mid + 1;
      else hi = mid;
    }
    var queuedAny = false;
    for (var i = lo; i < n; i++) {
      var r = items[i].getBoundingClientRect();
      if (r.top > maxY) break;
      var im = items[i].querySelector("img[data-src]");
      if (!im) continue;
      thumbVisibleImgs.add(im);
      var url = im.getAttribute("data-src");
      if (url && im.getAttribute("src") !== url) {
        thumbLoadQueue.push(im);
        queuedAny = true;
      }
    }
    if (queuedAny) pumpThumbQueue();
  }

  function handoffOptimisticThumbKey(box, optKey, realKey, realThumbUrl) {
    if (!box || !optKey || !realKey) return;
    var el = box.querySelector('.thumb-item[data-page-key="' + optKey + '"]');
    if (!el) return;
    el.setAttribute("data-page-key", realKey);
    var im = el.querySelector("img");
    if (!im) return;
    var oldBlob = im.getAttribute("src") || "";
    im.setAttribute("data-src", realThumbUrl);
    if (oldBlob.indexOf("blob:") === 0) {
      // Keep crisp local blob visible while server thumbnail decodes off-screen
      var pre = new Image();
      pre.decoding = "async";
      pre.onload = function () {
        if (im.isConnected && im.getAttribute("data-src") === realThumbUrl) {
          im.src = realThumbUrl;
          im.classList.add("loaded");
        }
        if (typeof URL !== "undefined" && URL.revokeObjectURL) {
          try { URL.revokeObjectURL(oldBlob); } catch (_e) {}
        }
      };
      pre.onerror = function () {
        if (typeof URL !== "undefined" && URL.revokeObjectURL) {
          try { URL.revokeObjectURL(oldBlob); } catch (_e) {}
        }
      };
      pre.src = realThumbUrl;
    }
  }

  function buildThumbItemEl(doc, pg, isActive, isSelected) {
    var pno = pg.page;
    var pkey = pageKeyFor(doc, pno);
    var src = thumbUrlFor(doc, pno);
    var sz = calcThumbBoxSize(pg);

    var div = document.createElement("div");
    div.className = "thumb-item" + (isActive ? " active" : "") + (isSelected ? " selected" : "");
    div.setAttribute("data-th-pno", String(pno));
    div.setAttribute("data-page-key", pkey);
    div.tabIndex = 0;

    var img = document.createElement("img");
    img.draggable = false;
    img.decoding = "async";
    img.alt = "مصغرة " + pno;
    img.style.width = sz.w + "px";
    img.style.height = sz.h + "px";
    img.setAttribute("data-src", src);
    if (src.indexOf("blob:") === 0 || typeof IntersectionObserver !== "function") {
      img.src = src;
      img.classList.add("loaded");
    }

    var cap = document.createElement("span");
    cap.className = "thumb-cap";
    cap.textContent = pno + " • " + fmtSize(pg.width_pt);

    div.appendChild(img);
    div.appendChild(cap);
    return div;
  }

  function renderThumbnails() {
    var doc = state.activeDocInfo;
    var box = $("thumbs-list");
    closeThumbContextMenu();
    if (!doc) {
      resetThumbLoader();
      thumbRenderedDocId = null;
      box.innerHTML = "";
      state.thumbImgs = {};
      return;
    }

    var selSet = {};
    (state.selectedPages && state.selectedPages.length ? state.selectedPages : [state.currentPage]).forEach(function (p) {
      selSet[p] = true;
    });

    var canReuse = (thumbRenderedDocId === doc.doc_id) && Boolean(box.querySelector(".thumb-item[data-page-key]"));
    if (canReuse) {
      var prevScrollTop = box.scrollTop;
      var obs = ensureThumbObserver(box);
      var existingByKey = {};
      box.querySelectorAll(".thumb-item[data-page-key]").forEach(function (el) {
        existingByKey[el.getAttribute("data-page-key")] = el;
      });
      var dropLine = $("thumb-drop-line");
      if (!dropLine) {
        dropLine = document.createElement("div");
        dropLine.id = "thumb-drop-line";
        dropLine.className = "thumb-drop-line hidden";
      }

      var keepKeys = {};
      var orderedEls = [];
      for (var i = 0; i < doc.pages.length; i++) {
        var pg = doc.pages[i];
        var pno = pg.page;
        var pnoStr = String(pno);
        var pkey = pageKeyFor(doc, pno);
        keepKeys[pkey] = true;
        var el = existingByKey[pkey];
        if (el) {
          if (el.getAttribute("data-th-pno") !== pnoStr) el.setAttribute("data-th-pno", pnoStr);
          el.classList.toggle("active", pno === state.currentPage);
          el.classList.toggle("selected", Boolean(selSet[pno]));
          var cap = el.querySelector(".thumb-cap");
          var wantCap = pno + " • " + fmtSize(pg.width_pt);
          if (cap && cap.textContent !== wantCap) cap.textContent = wantCap;
          var im = el.querySelector("img");
          if (im) {
            var wantAlt = "مصغرة " + pno;
            if (im.alt !== wantAlt) im.alt = wantAlt;
            var sz = calcThumbBoxSize(pg);
            if (im.style.width !== sz.w + "px") im.style.width = sz.w + "px";
            if (im.style.height !== sz.h + "px") im.style.height = sz.h + "px";
          }
        } else {
          el = buildThumbItemEl(doc, pg, pno === state.currentPage, Boolean(selSet[pno]));
          if (obs) obs.observe(el);
        }
        orderedEls.push(el);
      }

      Object.keys(existingByKey).forEach(function (ok) {
        if (!keepKeys[ok]) {
          var oldEl = existingByKey[ok];
          if (obs) obs.unobserve(oldEl);
          var oldIm = oldEl.querySelector("img");
          if (oldIm) {
            thumbVisibleImgs.delete(oldIm);
            var oldSrc = oldIm.getAttribute("src") || "";
            if (oldSrc.indexOf("blob:") === 0 && typeof URL !== "undefined" && URL.revokeObjectURL) {
              try { URL.revokeObjectURL(oldSrc); } catch (_e) {}
            }
          }
          oldEl.remove();
        }
      });

      reconcileChildrenLIS(box, orderedEls, dropLine);
      if (box.scrollTop !== prevScrollTop) box.scrollTop = prevScrollTop;
      enqueueVisibleUnloadedThumbs(box);
      state.thumbImgs = createLazyThumbMap(doc);
      return;
    }

    resetThumbLoader();
    box.innerHTML = "";
    var newObs = ensureThumbObserver(box);
    var frag = document.createDocumentFragment();
    for (var j = 0; j < doc.pages.length; j++) {
      var pgNew = doc.pages[j];
      var itemEl = buildThumbItemEl(doc, pgNew, pgNew.page === state.currentPage, Boolean(selSet[pgNew.page]));
      frag.appendChild(itemEl);
      if (newObs) newObs.observe(itemEl);
    }
    var dl = document.createElement("div");
    dl.id = "thumb-drop-line";
    dl.className = "thumb-drop-line hidden";
    frag.appendChild(dl);
    box.appendChild(frag);
    thumbRenderedDocId = doc.doc_id;
    state.thumbImgs = createLazyThumbMap(doc);
  }

  function renderThumbnailsActiveOnly(shouldFocus) {
    var box = $("thumbs-list");
    if (!box) return;
    var selList = (state.selectedPages && state.selectedPages.length) ? state.selectedPages : [state.currentPage];
    var selSet = {};
    selList.forEach(function (p) { selSet[p] = true; });

    // Single O(N) pass when selecting many pages (e.g. Ctrl+A on 500-page PDFs)
    if (selList.length > 12) {
      box.querySelectorAll(".thumb-item[data-th-pno]").forEach(function (el) {
        var pno = parseInt(el.getAttribute("data-th-pno"), 10);
        el.classList.toggle("active", pno === state.currentPage);
        el.classList.toggle("selected", Boolean(selSet[pno]));
      });
    } else {
      box.querySelectorAll(".thumb-item.active, .thumb-item.selected").forEach(function (el) {
        var pno = parseInt(el.getAttribute("data-th-pno"), 10);
        if (pno !== state.currentPage) el.classList.remove("active");
        if (!selSet[pno]) el.classList.remove("selected");
      });
      selList.forEach(function (p) {
        var selEl = box.querySelector('.thumb-item[data-th-pno="' + p + '"]');
        if (selEl) selEl.classList.add("selected");
      });
    }
    var actEl = box.querySelector('.thumb-item[data-th-pno="' + state.currentPage + '"]');
    if (actEl) {
      actEl.classList.add("active");
      if (typeof actEl.getBoundingClientRect === "function" && typeof box.getBoundingClientRect === "function") {
        var br = box.getBoundingClientRect();
        var er = actEl.getBoundingClientRect();
        if (br.height > 0 && (er.top < br.top || er.bottom > br.bottom) && typeof actEl.scrollIntoView === "function") {
          actEl.scrollIntoView({ block: "nearest" });
        }
      } else if (typeof actEl.scrollIntoView === "function") {
        actEl.scrollIntoView({ block: "nearest" });
      }
      if (shouldFocus && typeof actEl.focus === "function") {
        try { actEl.focus({ preventScroll: true }); } catch (_err) { actEl.focus(); }
      }
    }
  }

  function renderRecentFiles() {
    var wrap = $("recent-files-wrap");
    var list = $("recent-files-list");
    if (!state.recent || state.recent.length === 0) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    list.innerHTML = state.recent.map(function (r) {
      return '<button type="button" class="recent-item" data-rpath="' + escHtml(r.path) + '">' +
        '<span>' + escHtml(r.name) + "</span>" +
        '<span class="hint-mini">فتح</span>' +
      "</button>";
    }).join("");
    list.querySelectorAll("[data-rpath]").forEach(function (b) {
      b.addEventListener("click", function () {
        openPaths([this.getAttribute("data-rpath")]);
      });
    });
  }

  function applyDocUpdate(docInfo, allDocsList) {
    if (!docInfo || !docInfo.doc_id) {
      return syncDocsList(state.activeDocId);
    }
    var switchedDoc = (docInfo.doc_id !== state.activeDocId);
    if (Array.isArray(allDocsList)) {
      state.docs = allDocsList;
    } else {
      var replaced = false;
      state.docs = (state.docs || []).map(function (d) {
        if (d.doc_id === docInfo.doc_id) {
          replaced = true;
          return docInfo;
        }
        return d;
      });
      if (!replaced) state.docs.push(docInfo);
    }
    state.activeDocId = docInfo.doc_id;
    state.activeDocInfo = docInfo;
    if (switchedDoc) {
      state.currentPage = 1;
      state.selectedPages = [1];
      state.lastSelectedPage = 1;
      state.searchHits = null;
      if ($("search-banner")) $("search-banner").classList.add("hidden");
    } else {
      if (state.currentPage > docInfo.page_count) state.currentPage = docInfo.page_count;
      if (state.currentPage < 1) state.currentPage = 1;
      var validSel = normalizePageList(state.selectedPages, docInfo.page_count);
      if (validSel.length === 0) validSel = [state.currentPage];
      state.selectedPages = validSel;
      if (state.lastSelectedPage > docInfo.page_count || state.lastSelectedPage < 1) {
        state.lastSelectedPage = state.currentPage;
      }
    }
    docInfo.current_page = state.currentPage;
    renderTabs();
    refreshToolbarState();
    renderMainViewport();
    renderThumbnails();
    return Promise.resolve();
  }

  function applyTheme(themeName, persist) {
    var norm = (String(themeName || "").toLowerCase() === "light") ? "light" : "dark";
    state.theme = norm;
    document.documentElement.setAttribute("data-theme", norm);
    var btn = $("btn-theme-toggle");
    if (btn) btn.textContent = norm === "dark" ? "☀️" : "🌙";
    if (persist) {
      api("POST", "/api/prefs/ui", { theme: norm }).catch(function () {});
    }
  }

  function showStartupWarnings(warnings) {
    if (!Array.isArray(warnings) || warnings.length === 0) return;
    showToast(warnings.join(" • "), "err");
  }

  function syncDocsList(selectId) {
    var prevActiveId = state.activeDocId;
    return api("GET", "/api/docs").then(function (r) {
      state.docs = r.docs || [];
      state.recent = r.recent || [];
      if (r.warnings && r.warnings.length > 0) showStartupWarnings(r.warnings);
      renderRecentFiles();
      if (selectId) state.activeDocId = selectId;
      else if (state.activeDocId && !state.docs.some(function (d) { return d.doc_id === state.activeDocId; })) {
        state.activeDocId = state.docs.length > 0 ? state.docs[0].doc_id : null;
      } else if (!state.activeDocId && state.docs.length > 0) {
        state.activeDocId = state.docs[0].doc_id;
      }
      if (selectId && selectId !== prevActiveId) {
        state.currentPage = 1;
        state.selectedPages = [1];
        state.lastSelectedPage = 1;
      }
      if (state.activeDocId) {
        return loadActiveDocInfo(state.activeDocId).then(function () {
          renderTabs();
        });
      }
      state.activeDocInfo = null;
      renderTabs();
      refreshToolbarState();
      renderMainViewport();
      renderThumbnails();
    });
  }

  function selectDoc(docId) {
    state.activeDocId = docId;
    state.currentPage = 1;
    state.selectedPages = [1];
    state.lastSelectedPage = 1;
    state.searchHits = null;
    $("search-banner").classList.add("hidden");
    renderTabs();
    return loadActiveDocInfo(docId);
  }

  function loadActiveDocInfo(docId) {
    var mySeq = ++docLoadSeq;
    return api("GET", "/api/docs/" + docId + "/info").then(function (r) {
      if (mySeq !== docLoadSeq || state.activeDocId !== docId) return;
      state.activeDocInfo = r.doc;
      if (state.currentPage > state.activeDocInfo.page_count) state.currentPage = state.activeDocInfo.page_count;
      if (state.currentPage < 1) state.currentPage = 1;
      state.activeDocInfo.current_page = state.currentPage;
      var validSel = normalizePageList(state.selectedPages, state.activeDocInfo.page_count);
      if (validSel.length === 0) validSel = [state.currentPage];
      state.selectedPages = validSel;
      if (state.lastSelectedPage > state.activeDocInfo.page_count || state.lastSelectedPage < 1) {
        state.lastSelectedPage = state.currentPage;
      }
      refreshToolbarState();
      renderMainViewport();
      renderThumbnails();
    });
  }

  function closeDoc(docId) {
    api("DELETE", "/api/docs/" + docId).then(function (r) {
      delete state.fileHandles[docId];
      evictClientCachesForDoc(docId);
      if (r && r.printer_reset) {
        state.printersCache = null;
      }
      if (state.activeDocId === docId) state.activeDocId = null;
      return syncDocsList();
    }).catch(function (e) { showToast("خطأ عند إغلاق التبويب: " + e.message, "err"); });
  }

  var openDialogBusy = false;

  function runPendingToolIfAny() {
    if (!state.pendingTool) return;
    var nextTool = state.pendingTool;
    state.pendingTool = null;
    if (nextTool === "__print__") printCurrentDoc();
    else openTool(nextTool);
  }

  function triggerBrowserFilePicker() {
    var inp = $("file-open-input");
    if (!inp) return;
    inp.value = "";
    inp.click();
  }

  function triggerOpenFilePicker() {
    if (openDialogBusy) return;
    openDialogBusy = true;
    setStatus("جاري فتح نافذة اختيار الملفات...");
    api("POST", "/api/dialog/open", { title: "اختر ملف PDF أو صورة", auto_open: true })
      .then(function (r) {
        openDialogBusy = false;
        if (r && r.unsupported) {
          triggerBrowserFilePicker();
          return;
        }
        if (!r || r.cancelled || !r.docs || r.docs.length === 0) {
          state.pendingTool = null;
          setStatus("جاهز");
          return;
        }
        var lastDoc = r.docs[r.docs.length - 1];
        return applyDocUpdate(lastDoc, r.all_docs).then(function () {
          showToast("تم فتح: " + lastDoc.name, "ok");
          runPendingToolIfAny();
        });
      })
      .catch(function (err) {
        openDialogBusy = false;
        showToast("تعذر فتح نافذة الملفات: " + ((err && err.message) || "حاول مجدداً"), "err");
      });
  }

  function pickTempPdfs(multiple) {
    if (openDialogBusy) return Promise.resolve([]);
    openDialogBusy = true;
    setStatus("جاري فتح نافذة اختيار الملفات...");
    return api("POST", "/api/dialog/open", {
      title: multiple ? "اختر ملفات PDF أو صور للإضافة" : "اختر ملف PDF أو صورة للإدراج",
      auto_open: false,
      load_as_temp: true
    }).then(function (r) {
      openDialogBusy = false;
      if (r && !r.cancelled && Array.isArray(r.temps) && r.temps.length > 0) {
        setStatus("تم تجهيز " + r.temps.length + " ملف.");
        return multiple ? r.temps : [r.temps[0]];
      }
      setStatus("جاهز");
      return [];
    }).catch(function (err) {
      openDialogBusy = false;
      showToast("تعذر فتح نافذة الملفات: " + ((err && err.message) || "حاول مجدداً"), "err");
      return [];
    });
  }

  function openPaths(paths) {
    return api("POST", "/api/docs/open-path", { paths: paths }).then(function (r) {
      if (r.docs && r.docs.length > 0) {
        var lastDoc = r.docs[r.docs.length - 1];
        return applyDocUpdate(lastDoc, r.all_docs).then(function () {
          showToast("تم فتح: " + lastDoc.name, "ok");
          runPendingToolIfAny();
        });
      }
    }).catch(function (e) {
      state.pendingTool = null;
      showToast("خطأ: " + e.message, "err");
    });
  }

  function isImageFileObj(f) {
    if (!f) return false;
    var n = String(f.name || "").toLowerCase();
    if (/\.(png|jpe?g|webp|bmp|tiff?|gif)$/.test(n)) return true;
    var t = String(f.type || "").toLowerCase();
    return t.indexOf("image/") === 0;
  }

  function fileToBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var res = String(reader.result || "");
        var comma = res.indexOf(",");
        resolve(comma >= 0 ? res.slice(comma + 1) : res);
      };
      reader.onerror = function () { reject(new Error("تعذر قراءة الملف: " + (file && file.name ? file.name : ""))); };
      reader.readAsDataURL(file);
    });
  }

  function uploadFileList(files, dropTargetPage, dropOpts) {
    if (!files || files.length === 0) return;
    var dOpts = dropOpts || {};
    var forceNewDoc = Boolean(dOpts.forceNewDoc);
    var explicitTargetDocId = dOpts.targetDocId ? String(dOpts.targetDocId) : null;
    var pdfFiles = [];
    var imgFiles = [];
    for (var i = 0; i < files.length; i++) {
      var fObj = files[i];
      var lname = String(fObj.name || "").toLowerCase();
      if (lname.endsWith(".pdf")) pdfFiles.push(fObj);
      else if (isImageFileObj(fObj)) imgFiles.push(fObj);
    }
    if (pdfFiles.length === 0 && imgFiles.length === 0) {
      showToast("يرجى اختيار ملفات PDF أو صور صالحة (.pdf, .png, .jpg, .webp)", "err");
      state.pendingTool = null;
      return;
    }

    var chain = Promise.resolve();
    var lastDoc = null;
    var lastAllDocs = null;
    var firstInsertedPage = null;
    var totalAddedImages = 0;
    var addedIntoExisting = false;
    var optInsertedKeys = [];

    // 1. Open any dropped PDF files in tabs (existing behavior)
    pdfFiles.forEach(function (f) {
      chain = chain.then(function () {
        setStatus("جاري فتح: " + f.name + "...");
        return fetch("/api/docs/upload", {
          method: "POST",
          headers: { "X-Filename": encodeURIComponent(f.name) },
          body: f
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (!d.ok) throw new Error(d.error || "فشل فتح الملف");
          lastDoc = d.doc;
          lastAllDocs = d.all_docs;
        });
      });
    });

    // 2. Handle dropped images:
    //    - If forceNewDoc is true (dropped on top tab bar / "+"), always open as a brand-new standalone PDF tab!
    //    - If explicitTargetDocId is set (dropped onto a specific tab), append images into THAT tab!
    //    - Otherwise if a PDF is open, insert images into the active open PDF (or open new if none is open).
    if (imgFiles.length > 0) {
      var isTargetingActive = !forceNewDoc && (!explicitTargetDocId || explicitTargetDocId === state.activeDocId);
      var canOptimisticDrop = (
        isTargetingActive &&
        pdfFiles.length === 0 &&
        Boolean(state.activeDocId) &&
        Boolean(state.activeDocInfo) &&
        Array.isArray(state.activeDocInfo.pages)
      );
      var optimisticAnchor = dropTargetPage || state.currentPage || 1;
      if (canOptimisticDrop) {
        var curOpen = state.activeDocInfo;
        var refPg = curOpen.pages[Math.max(0, Math.min(curOpen.pages.length - 1, optimisticAnchor - 1))] || curOpen.pages[0];
        var stubs = imgFiles.map(function (imgF) {
          var ok = "opt_" + (++optKeySeq);
          optInsertedKeys.push(ok);
          var blobUrl = (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") ? URL.createObjectURL(imgF) : "";
          return Object.assign({}, refPg, { key: ok, _optUrl: blobUrl });
        });
        var insPos = Math.max(0, Math.min(curOpen.pages.length, optimisticAnchor));
        curOpen.pages.splice.apply(curOpen.pages, [insPos, 0].concat(stubs));
        for (var sp = 0; sp < curOpen.pages.length; sp++) {
          curOpen.pages[sp] = Object.assign({}, curOpen.pages[sp], { page: sp + 1 });
        }
        curOpen.page_count = curOpen.pages.length;
        curOpen.dirty = true;
        state.docs.forEach(function (d) {
          if (d.doc_id === curOpen.doc_id) {
            d.page_count = curOpen.page_count;
            d.dirty = true;
          }
        });
        var targetPageOpt = insPos + 1;
        state.currentPage = targetPageOpt;
        state.selectedPages = [targetPageOpt];
        state.lastSelectedPage = targetPageOpt;
        curOpen.current_page = targetPageOpt;
        renderTabs();
        refreshToolbarState();
        renderThumbnails();
        renderMainViewport();
      }

      chain = chain.then(function () {
        var targetDocId = forceNewDoc
          ? (lastDoc ? lastDoc.doc_id : null)
          : (explicitTargetDocId || (lastDoc ? lastDoc.doc_id : state.activeDocId));
        var hasOpenDoc = Boolean(targetDocId);
        addedIntoExisting = hasOpenDoc;

        if (!hasOpenDoc) {
          var firstImg = imgFiles[0];
          var firstName = firstImg.name || "image.png";
          setStatus("جاري تحويل الصورة إلى PDF: " + firstName + "...");
          return fetch("/api/docs/upload", {
            method: "POST",
            headers: { "X-Filename": encodeURIComponent(firstName) },
            body: firstImg
          }).then(function (r) { return r.json(); }).then(function (d) {
            if (!d.ok) throw new Error(d.error || "فشل تحويل الصورة");
            lastDoc = d.doc;
            lastAllDocs = d.all_docs;
            totalAddedImages += 1;
            var newId = d.doc.doc_id;
            if (imgFiles.length <= 1) return;
            return Promise.all(imgFiles.slice(1).map(function (extraImg) {
              return fileToBase64(extraImg).then(function (b64) {
                return { name: extraImg.name || "image.png", data_base64: b64 };
              });
            })).then(function (encoded) {
              setStatus("جاري إضافة " + encoded.length + " صور...");
              return api("POST", "/api/docs/" + newId + "/ops/insert-images", {
                images: encoded,
                where: "end",
                current_page: 1,
                match_page_size: false
              }).then(function (d2) {
                lastDoc = d2.updated_doc;
                lastAllDocs = d2.all_docs;
                totalAddedImages += (d2.added_count || encoded.length);
              });
            });
          });
        }

        var insertWhere = (explicitTargetDocId && explicitTargetDocId !== state.activeDocId) ? "after_last" : "after_current";
        var insertAnchor = canOptimisticDrop
          ? optimisticAnchor
          : (dropTargetPage || (lastDoc ? lastDoc.page_count : state.currentPage) || 1);

        return enqueueDocMutation(function () {
          if (imgFiles.length === 1) {
            var oneImg = imgFiles[0];
            var iName = oneImg.name || "image.png";
            setStatus("جاري إضافة الصورة إلى الـ PDF: " + iName + "...");
            var url = "/api/docs/" + targetDocId + "/ops/insert-image?where=" + encodeURIComponent(insertWhere) +
              "&current_page=" + encodeURIComponent(String(insertAnchor)) + "&match_page_size=1";
            return fetch(url, {
              method: "POST",
              headers: { "X-Filename": encodeURIComponent(iName) },
              body: oneImg
            }).then(function (r2) { return r2.json(); }).then(function (d2) {
              if (!d2.ok) throw new Error(d2.error || "فشل إضافة الصورة");
              lastDoc = d2.updated_doc;
              lastAllDocs = d2.all_docs;
              firstInsertedPage = d2.inserted_page || (insertAnchor + 1);
              totalAddedImages += (d2.added_count || 1);
            });
          }
          setStatus("جاري إضافة " + imgFiles.length + " صور إلى الـ PDF...");
          return Promise.all(imgFiles.map(function (imgF) {
            return fileToBase64(imgF).then(function (b64) {
              return { name: imgF.name || "image.png", data_base64: b64 };
            });
          })).then(function (encoded) {
            return api("POST", "/api/docs/" + targetDocId + "/ops/insert-images", {
              images: encoded,
              where: insertWhere,
              current_page: insertAnchor,
              match_page_size: true
            }).then(function (d2) {
              lastDoc = d2.updated_doc;
              lastAllDocs = d2.all_docs;
              firstInsertedPage = d2.inserted_page || (insertAnchor + 1);
              totalAddedImages += (d2.added_count || encoded.length);
            });
          });
        });
      });
    }

    chain.then(function () {
      if (lastDoc) {
        // Hand off optimistic thumbnail elements seamlessly to real server page keys (zero flash!)
        if (optInsertedKeys.length > 0 && firstInsertedPage !== null && Array.isArray(lastDoc.pages)) {
          var thBox = $("thumbs-list");
          for (var hk = 0; hk < optInsertedKeys.length; hk++) {
            var realIdx = (firstInsertedPage - 1) + hk;
            var realPg = lastDoc.pages[realIdx];
            if (realPg && realPg.key) {
              handoffOptimisticThumbKey(thBox, optInsertedKeys[hk], realPg.key, thumbUrlFor(lastDoc, realIdx + 1));
            }
          }
        }
        // Set target page BEFORE applyDocUpdate so there is ZERO double render or scroll jump
        if (firstInsertedPage !== null && firstInsertedPage >= 1 && firstInsertedPage <= lastDoc.page_count) {
          state.currentPage = firstInsertedPage;
          state.selectedPages = [firstInsertedPage];
          state.lastSelectedPage = firstInsertedPage;
        }
        var shouldApply = (pendingMutationCount <= 0 || !addedIntoExisting || (explicitTargetDocId && explicitTargetDocId !== state.activeDocId));
        var doneStep = shouldApply ? applyDocUpdate(lastDoc, lastAllDocs) : Promise.resolve();
        return doneStep.then(function () {
          if (firstInsertedPage !== null && firstInsertedPage >= 1 && firstInsertedPage <= lastDoc.page_count && explicitTargetDocId && explicitTargetDocId !== state.activeDocId) {
            goToPage(firstInsertedPage, { force: true });
          }
          if (totalAddedImages > 0 && pdfFiles.length === 0) {
            if (addedIntoExisting) {
              showToast(
                totalAddedImages === 1
                  ? ("تمت إضافة الصورة إلى الملف (صفحة " + (firstInsertedPage || state.currentPage) + ").")
                  : ("تمت إضافة " + totalAddedImages + " صور إلى الملف بنجاح."),
                "ok"
              );
            } else {
              showToast(
                totalAddedImages === 1
                  ? "تم تحويل الصورة وفتحها كملف PDF."
                  : ("تم تحويل " + totalAddedImages + " صور وفتحها كملف PDF."),
                "ok"
              );
            }
          } else {
            showToast("تم فتح الملف بنجاح.", "ok");
          }
          if (state.pendingTool) {
            var nextTool = state.pendingTool;
            state.pendingTool = null;
            if (nextTool === "__print__") printCurrentDoc();
            else openTool(nextTool);
          }
        });
      }
    }).catch(function (e) {
      state.pendingTool = null;
      showToast("خطأ: " + e.message, "err");
      if (optInsertedKeys.length > 0 && state.activeDocId) {
        loadActiveDocInfo(state.activeDocId);
      }
    });
  }

  function triggerBlobDownload(blob, filename) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename || "document.pdf";
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }, 1000);
  }

  function base64ToUint8(b64) {
    var bin = atob(b64);
    var arr = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return arr;
  }

  function downloadDocPdf(doc) {
    fetch("/api/docs/" + doc.doc_id + "/pdf")
      .then(function (r) { return r.blob(); })
      .then(function (blob) {
        triggerBlobDownload(blob, doc.name || "document.pdf");
        showToast("تم تحميل الملف: " + (doc.name || "document.pdf"), "ok");
      })
      .catch(function (e) { showToast("خطأ بالتحميل: " + e.message, "err"); });
  }

  function writePdfToHandle(docId, handle) {
    setStatus("جاري حفظ الملف...");
    return fetch("/api/docs/" + docId + "/pdf")
      .then(function (res) {
        if (!res.ok) throw new Error("تعذر قراءة بيانات الملف للحفظ");
        return res.blob();
      })
      .then(function (blob) {
        return handle.createWritable().then(function (writable) {
          return writable.write(blob).then(function () { return writable.close(); });
        });
      })
      .then(function () {
        state.fileHandles[docId] = handle;
        return api("POST", "/api/docs/" + docId + "/mark-clean", { name: handle.name || undefined });
      })
      .then(function (r) {
        return syncDocsList(docId).then(function () {
          showToast("تم حفظ الملف بنجاح: " + (r.doc && r.doc.name ? r.doc.name : (handle.name || "")), "ok");
        });
      });
  }

  function saveCurrentDoc(forceAs) {
    var doc = state.activeDocInfo;
    if (!doc) return;
    if (!forceAs && doc.source_path) {
      api("POST", "/api/docs/" + doc.doc_id + "/save", {}).then(function () {
        showToast("تم حفظ التعديلات في: " + doc.source_path, "ok");
        return syncDocsList(doc.doc_id);
      }).catch(function (e) { showToast("خطأ بالحفظ: " + e.message, "err"); });
      return;
    }
    if (!forceAs && state.fileHandles[doc.doc_id]) {
      writePdfToHandle(doc.doc_id, state.fileHandles[doc.doc_id]).catch(function () {
        delete state.fileHandles[doc.doc_id];
        saveCurrentDoc(true);
      });
      return;
    }
    if (typeof window.showSaveFilePicker === "function") {
      window.showSaveFilePicker({
        suggestedName: doc.name || "document.pdf",
        types: [{ description: "PDF Document", accept: { "application/pdf": [".pdf"] } }]
      }).then(function (handle) {
        return writePdfToHandle(doc.doc_id, handle);
      }).catch(function (err) {
        if (err && err.name === "AbortError") {
          setStatus("تم إلغاء الحفظ.");
          return;
        }
        downloadDocPdf(doc);
      });
      return;
    }
    downloadDocPdf(doc);
  }

  function saveDirectorySplit(docId, payload, okMsg) {
    if (typeof window.showDirectoryPicker === "function") {
      return window.showDirectoryPicker({ mode: "readwrite" }).then(function (dirHandle) {
        setStatus("جاري تقسيم وحفظ الملفات في المجلد...");
        return api("POST", "/api/docs/" + docId + "/ops/split", Object.assign({}, payload, { output_mode: "buffers" }))
          .then(function (res) {
            var files = res.files || [];
            var chain = Promise.resolve();
            files.forEach(function (f) {
              chain = chain.then(function () {
                return dirHandle.getFileHandle(f.name, { create: true }).then(function (fh) {
                  return fh.createWritable().then(function (w) {
                    return w.write(base64ToUint8(f.data_base64)).then(function () { return w.close(); });
                  });
                });
              });
            });
            return chain.then(function () {
              closeModal();
              showToast((okMsg || "تم الفصل بنجاح!") + " (" + files.length + " ملف محفوظ في المجلد)", "ok");
            });
          });
      }).catch(function (err) {
        if (err && err.name === "AbortError") {
          setStatus("تم إلغاء اختيار المجلد.");
          return;
        }
        // Fallback to ZIP download if folder API denied/unsupported
        return api("POST", "/api/docs/" + docId + "/ops/split", Object.assign({}, payload, { output_mode: "zip" }))
          .then(function (res) {
            var blob = new Blob([base64ToUint8(res.zip_base64)], { type: "application/zip" });
            triggerBlobDownload(blob, res.zip_name || "split_pdfs.zip");
            closeModal();
            showToast("تم تنزيل الأجزاء المضغوطة (" + (res.count || 0) + " ملف).", "ok");
          });
      });
    }
    return api("POST", "/api/docs/" + docId + "/ops/split", Object.assign({}, payload, { output_mode: "zip" }))
      .then(function (res) {
        var blob = new Blob([base64ToUint8(res.zip_base64)], { type: "application/zip" });
        triggerBlobDownload(blob, res.zip_name || "split_pdfs.zip");
        closeModal();
        showToast("تم تنزيل الأجزاء المضغوطة (" + (res.count || 0) + " ملف).", "ok");
      });
  }

  function buildToolContext() {
    var curSheetImg = null;
    if (state.activeDocInfo) {
      curSheetImg = state.thumbImgs[state.currentPage] || null;
      state.activeDocInfo.current_page = state.currentPage;
    }
    var ctx = {
      doc: state.activeDocInfo,
      allDocs: state.docs,
      presets: state.presets,
      unit: state.unit,
      thumbMap: state.thumbImgs,
      pageImg: curSheetImg,
      api: api,
      setPresets: setPresets,
      setPrintersCache: function (c) { state.printersCache = c; },
      pickTempPdfs: pickTempPdfs,
      saveDirectorySplit: saveDirectorySplit,
      showToast: showToast,
      openModal: openModal,
      closeModal: closeModal,
      setModalCleanup: function (fn) { activeModalCleanup = typeof fn === "function" ? fn : null; },
      syncDocs: syncDocsList,
      runOp: runOp
    };
    Object.defineProperty(ctx, "printersCache", {
      get: function () { return state.printersCache; },
      set: function (c) { state.printersCache = c; },
      enumerable: true
    });
    return ctx;
  }

  function printCurrentDoc() {
    if (!state.activeDocInfo) {
      state.pendingTool = "__print__";
      showToast("اختر ملف PDF أولاً للطباعة", "info");
      triggerOpenFilePicker();
      return;
    }
    try {
      var wiz = global.StudioWizards;
      if (!wiz || typeof wiz.openPrintDialog !== "function") {
        throw new Error("لم يتم تحميل نافذة الطباعة (openPrintDialog).");
      }
      wiz.openPrintDialog(buildToolContext());
    } catch (err) {
      console.error(err);
      showToast("تعذر فتح نافذة الطباعة: " + ((err && err.message) || String(err)), "err");
    }
  }

  var undoRedoBusy = false;

  function doUndo() {
    if (!state.activeDocId || undoRedoBusy) return;
    undoRedoBusy = true;
    var undoDid = state.activeDocId;
    enqueueDocMutation(function () {
      return api("POST", "/api/docs/" + undoDid + "/undo", {}).then(function (r) {
        state.selectedPages = [];
        if (Array.isArray(r.closed_doc_ids)) {
          r.closed_doc_ids.forEach(function (cid) { delete state.fileHandles[cid]; });
        }
        var lbl = r.undone_label ? ("تم التراجع عن: " + r.undone_label) : "تم التراجع عن آخر تعديل.";
        showToast(lbl, "info");
        if (r.doc && r.doc.doc_id) {
          return applyDocUpdate(r.doc, r.all_docs);
        }
        state.activeDocId = null;
        return syncDocsList();
      });
    }).catch(function (e) { showToast(e.message, "err"); }).finally(function () {
      undoRedoBusy = false;
    });
  }

  function doRedo() {
    if (!state.activeDocId || undoRedoBusy) return;
    undoRedoBusy = true;
    var redoDid = state.activeDocId;
    enqueueDocMutation(function () {
      return api("POST", "/api/docs/" + redoDid + "/redo", {}).then(function (r) {
        state.selectedPages = [];
        var lbl = r.redone_label ? ("تمت إعادة: " + r.redone_label) : "تمت الإعادة.";
        showToast(lbl, "info");
        return applyDocUpdate(r.doc, r.all_docs);
      });
    }).catch(function (e) { showToast(e.message, "err"); }).finally(function () {
      undoRedoBusy = false;
    });
  }

  function runSearch() {
    var q = ($("inp-search").value || "").trim();
    if (!q || !state.activeDocId) return;
    api("POST", "/api/docs/" + state.activeDocId + "/search", { query: q }).then(function (res) {
      state.searchHits = res;
      var ban = $("search-banner");
      ban.classList.remove("hidden");
      $("search-summary").textContent = "نتائج «" + q + "»: " + res.total_hits + " تطابق في " + res.matches.length + " صفحة";
      $("search-pills").innerHTML = res.matches.map(function (m) {
        return '<button type="button" class="search-pill" data-sp="' + m.page + '">ص ' + m.page + " (" + m.count + ")</button>";
      }).join("");
      $("search-pills").querySelectorAll("[data-sp]").forEach(function (b) {
        b.addEventListener("click", function () {
          state.currentPage = parseInt(this.getAttribute("data-sp"), 10);
          refreshToolbarState();
          renderMainViewport();
          renderThumbnailsActiveOnly();
        });
      });
      if (res.matches.length > 0) {
        state.currentPage = res.matches[0].page;
        refreshToolbarState();
      }
      renderMainViewport();
    }).catch(function (e) { showToast("خطأ بالبحث: " + e.message, "err"); });
  }

  // Modal management & Wizard bridge
  function runModalCleanup() {
    var fn = activeModalCleanup;
    activeModalCleanup = null;
    if (typeof fn === "function") {
      try { fn(); } catch (_e) {}
    }
  }

  function openModal(ico, title, bodyHtml, footHtml, modeOrCompact) {
    runModalCleanup();
    blurEditableFocus();
    $("modal-ico").textContent = ico;
    $("modal-title").textContent = title;
    $("modal-body").innerHTML = bodyHtml;
    $("modal-foot").innerHTML = footHtml || "";
    var shell = $("modal-shell");
    shell.classList.toggle("compact", modeOrCompact === true || modeOrCompact === "compact");
    shell.classList.toggle("print-modal", modeOrCompact === "print");
    $("modal-backdrop").classList.remove("hidden");
    var prevPane = $("modal-body").querySelector(".wiz-preview-pane");
    if (prevPane) {
      prevPane.addEventListener("mousedown", function (ev) {
        if (!isEditableTarget(ev.target)) {
          blurEditableFocus();
        }
      });
    }
  }

  function closeModal() {
    runModalCleanup();
    $("modal-backdrop").classList.add("hidden");
    $("modal-shell").classList.remove("compact", "print-modal");
    $("modal-body").innerHTML = "";
    $("modal-foot").innerHTML = "";
    blurEditableFocus();
  }

  function runOp(endpoint, payload, okMsg) {
    setStatus("جاري التنفيذ...");
    return enqueueDocMutation(function () {
      return api("POST", endpoint, payload).then(function (r) {
        var targetDoc = null;
        if (r.created_docs && r.created_docs.length > 0) {
          targetDoc = r.created_docs[0];
        } else if (r.updated_doc) {
          targetDoc = r.updated_doc;
        } else if (r.doc) {
          targetDoc = r.doc;
        }
        var shouldApply = (pendingMutationCount <= 1 || Boolean(r.created_docs && r.created_docs.length > 0));
        var nextStep = shouldApply
          ? (targetDoc ? applyDocUpdate(targetDoc, r.all_docs) : syncDocsList(state.activeDocId))
          : Promise.resolve();
        return nextStep.then(function () {
          closeModal();
          var msgTxt = typeof okMsg === "function" ? okMsg(r) : okMsg;
          if (r.saved_files && r.saved_files.length > 0) {
            showToast(msgTxt + " (" + r.saved_files.length + " ملف محفوظ)", "ok");
          } else {
            showToast(msgTxt, "ok");
          }
        });
      }).catch(function (err) {
        var msg = (err && err.message) ? err.message : String(err);
        showToast("تعذر التنفيذ: " + msg, "err");
        throw err;
      });
    });
  }

  function openTool(toolName) {
    if (toolName !== "merge_split" && toolName !== "sheets_mgr" && !state.activeDocInfo) {
      state.pendingTool = toolName;
      showToast("اختر ملف PDF أولاً — ستفتح الأداة تلقائياً بعد الفتح", "info");
      triggerOpenFilePicker();
      return;
    }
    var ctx = buildToolContext();
    try {
      var wiz = global.StudioWizards;
      if (!wiz) throw new Error("لم يتم تحميل وحدة أدوات المونتاج (StudioWizards).");
      if (toolName === "resize_place") wiz.openResizePlaceWizard(ctx);
      else if (toolName === "compress") wiz.openCompressWizard(ctx);
      else if (toolName === "booklet") wiz.openBookletWizard(ctx);
      else if (toolName === "step_repeat") wiz.openGridWizard(ctx, "step_repeat");
      else if (toolName === "n_up") wiz.openGridWizard(ctx, "n_up");
      else if (toolName === "slides") wiz.openSlidesWizard(ctx);
      else if (toolName === "trim_shift") wiz.openTrimShiftWizard(ctx);
      else if (toolName === "insert_pages") wiz.openInsertWizard(ctx);
      else if (toolName === "bleed") wiz.openBleedWizard(ctx);
      else if (toolName === "page_tools") wiz.openPageToolsWizard(ctx);
      else if (toolName === "split_pdf") wiz.openSplitPartsWizard(ctx);
      else if (toolName === "merge_split") wiz.openMergeSplitWizard(ctx);
      else if (toolName === "sheets_mgr") wiz.openSheetManagerWizard(ctx);
    } catch (err) {
      console.error(err);
      showToast("خطأ بفتح الأداة: " + ((err && err.message) || String(err)), "err");
    }
  }

  function toggleThumbsPane() {
    var ws = $("workspace-grid");
    var dock = $("dock-left");
    var btn = $("btn-toggle-thumbs");
    if (!ws || !dock) return;
    var hiddenNow = dock.classList.toggle("hidden");
    ws.classList.toggle("thumbs-hidden", hiddenNow);
    if (btn) btn.classList.toggle("active", !hiddenNow);
  }

  function closeAllMenus() {
    document.querySelectorAll(".menu-group.open").forEach(function (g) { g.classList.remove("open"); });
    document.querySelectorAll(".menu-dropdown").forEach(function (d) { d.classList.add("hidden"); });
    closePreviewRotateMenu();
  }

  function selectAllPages() {
    if (!state.activeDocInfo || !state.activeDocInfo.page_count) return;
    var total = state.activeDocInfo.page_count;
    var all = [];
    for (var i = 1; i <= total; i++) all.push(i);
    state.selectedPages = all;
    state.lastSelectedPage = state.currentPage || 1;
    renderThumbnailsActiveOnly(false);
    setStatus("تم تحديد جميع الصفحات (" + total + (total === 1 ? " صفحة)" : " صفحة)"));
  }

  function runMenuAction(action) {
    if (action === "open") triggerOpenFilePicker();
    else if (action === "save") saveCurrentDoc(false);
    else if (action === "save-as") saveCurrentDoc(true);
    else if (action === "print") printCurrentDoc();
    else if (action === "set-default-pdf") {
      api("POST", "/api/system/set-default-pdf", { open_settings: true }).then(function (res) {
        if (res && res.is_default) {
          showToast("التطبيق معيّن بالفعل كقارئ افتراضي لملفات PDF.", "ok");
        } else {
          showToast("تم تسجيل التطبيق وفتح إعدادات التطبيقات الافتراضية — اختر PrintShop PDF Studio واضغط «تعيين كافتراضي / Set default» لملفات PDF.", "ok");
        }
      }).catch(function (e) {
        showToast("تعذر فتح إعدادات التطبيقات الافتراضية: " + e.message, "err");
      });
    }
    else if (action === "close-doc") { if (state.activeDocId) closeDoc(state.activeDocId); }
    else if (action === "undo") doUndo();
    else if (action === "redo") doRedo();
    else if (action === "copy-page") { if (state.activeDocInfo) copyPageToClipboard(null); }
    else if (action === "paste-page") { if (state.activeDocInfo) pasteClipboardAt(state.currentPage, "after"); }
    else if (action === "dup-page") { if (state.activeDocInfo) duplicatePageNow(null); }
    else if (action === "select-all-pages") { selectAllPages(); }
    else if (action === "search") { var sEl = $("inp-search"); if (sEl) { sEl.focus(); sEl.select(); } }
    else if (action === "zoom-in") applyStageZoom(state.zoom * 1.15);
    else if (action === "zoom-out") applyStageZoom(state.zoom / 1.15);
    else if (action === "zoom-fit") fitCurrentPageToStage();
    else if (action === "zoom-reset") applyStageZoom(1.0);
    else if (action === "toggle-boxes") $("btn-toggle-boxes").click();
    else if (action === "toggle-thumbs") toggleThumbsPane();
    else if (action === "toggle-unit") $("btn-unit-toggle").click();
    else if (action === "toggle-theme") $("btn-theme-toggle").click();
  }

  var heartbeatFailures = 0;
  var heartbeatSyncInFlight = false;
  var heartbeatPendingResync = false;

  function sendHeartbeat() {
    fetch("/api/heartbeat", { method: "POST" })
      .then(function (resp) { return resp.ok ? resp.json() : null; })
      .then(function (r) {
        if (!r || typeof r.external_open_seq !== "number") return;
        heartbeatFailures = 0;
        if (r.warnings && r.warnings.length > 0) showStartupWarnings(r.warnings);
        var srvIds = Array.isArray(r.doc_ids) ? r.doc_ids : [];
        var missingFromUi = (pendingMutationCount === 0) && srvIds.some(function (id) {
          return !state.docs.some(function (d) { return d.doc_id === id; });
        });
        if (lastExternalOpenSeq === null) {
          lastExternalOpenSeq = r.external_open_seq;
          if (missingFromUi && srvIds.length > 0 && !heartbeatSyncInFlight) {
            heartbeatSyncInFlight = true;
            syncDocsList(r.external_open_doc_id || srvIds[srvIds.length - 1]).finally(function () {
              heartbeatSyncInFlight = false;
              if (heartbeatPendingResync) {
                heartbeatPendingResync = false;
                sendHeartbeat();
              }
            });
          }
          return;
        }
        var needsSync = (r.external_open_seq > lastExternalOpenSeq || (missingFromUi && srvIds.length > 0));
        if (needsSync && heartbeatSyncInFlight) {
          heartbeatPendingResync = true;
          return;
        }
        if (needsSync && !heartbeatSyncInFlight) {
          var nextSeq = r.external_open_seq;
          heartbeatSyncInFlight = true;
          syncDocsList(r.external_open_doc_id || (srvIds.length > 0 ? srvIds[srvIds.length - 1] : null))
            .then(function () { lastExternalOpenSeq = nextSeq; })
            .finally(function () {
              heartbeatSyncInFlight = false;
              if (heartbeatPendingResync) {
                heartbeatPendingResync = false;
                sendHeartbeat();
              }
            });
        }
      })
      .catch(function () {
        heartbeatFailures += 1;
        if (heartbeatFailures === 3) {
          showToast("انقطع الاتصال بالمحرك المحلي — أعد فتح CIPHER PDF Studio", "err");
        }
      });
  }

  function initBindings() {
    $("btn-open").addEventListener("click", triggerOpenFilePicker);
    $("btn-tab-add").addEventListener("click", triggerOpenFilePicker);
    $("btn-welcome-open").addEventListener("click", triggerOpenFilePicker);
    $("btn-welcome-merge").addEventListener("click", function () { openTool("merge_split"); });

    $("file-open-input").addEventListener("change", function () {
      if (this.files && this.files.length > 0) uploadFileList(this.files);
      else state.pendingTool = null;
    });

    $("file-temp-input").addEventListener("change", function () {
      var resolve = pendingTempResolve;
      pendingTempResolve = null;
      var files = this.files;
      if (!resolve) return;
      if (!files || files.length === 0) { resolve([]); return; }
      var results = [];
      var chain = Promise.resolve();
      for (var i = 0; i < files.length; i++) {
        (function (f) {
          if (!f.name.toLowerCase().endsWith(".pdf")) return;
          chain = chain.then(function () {
            setStatus("جاري تحميل: " + f.name + "...");
            return fetch("/api/temp-upload", {
              method: "POST",
              headers: { "X-Filename": encodeURIComponent(f.name) },
              body: f
            }).then(function (r) { return r.json(); }).then(function (d) {
              if (!d.ok) throw new Error(d.error || "فشل تحميل الملف");
              results.push(d.temp);
            });
          });
        })(files[i]);
      }
      chain.then(function () {
        setStatus(results.length > 0 ? ("تم تجهيز " + results.length + " ملف.") : "لم يتم اختيار ملفات PDF صالحة.");
        resolve(results);
      }).catch(function (err) {
        showToast("تعذر تحميل الملف: " + err.message, "err");
        resolve(results);
      });
    });

    $("btn-save").addEventListener("click", function () { saveCurrentDoc(false); });
    $("btn-save-as").addEventListener("click", function () { saveCurrentDoc(true); });
    $("btn-print").addEventListener("click", printCurrentDoc);
    $("btn-undo").addEventListener("click", doUndo);
    $("btn-redo").addEventListener("click", doRedo);
    $("btn-sheets-mgr").addEventListener("click", function () { openTool("sheets_mgr"); });
    $("btn-toggle-thumbs").addEventListener("click", toggleThumbsPane);

    // Top Menubar Dropdowns
    document.querySelectorAll(".menu-trigger[data-menu]").forEach(function (trig) {
      trig.addEventListener("click", function (e) {
        e.stopPropagation();
        var group = this.closest(".menu-group");
        var wasOpen = group.classList.contains("open");
        closeAllMenus();
        if (!wasOpen) {
          group.classList.add("open");
          var dd = group.querySelector(".menu-dropdown");
          if (dd) dd.classList.remove("hidden");
        }
      });
      trig.addEventListener("mouseenter", function () {
        if (!document.querySelector(".menu-group.open")) return;
        var group = this.closest(".menu-group");
        closeAllMenus();
        group.classList.add("open");
        var dd = group.querySelector(".menu-dropdown");
        if (dd) dd.classList.remove("hidden");
      });
    });

    document.addEventListener("click", function (e) {
      if (!e.target || !e.target.closest("#studio-menubar")) {
        document.querySelectorAll(".menu-group.open").forEach(function (g) { g.classList.remove("open"); });
        document.querySelectorAll(".menu-dropdown").forEach(function (d) { d.classList.add("hidden"); });
      }
      if (!e.target || !e.target.closest("#preview-rotate-wrap")) {
        closePreviewRotateMenu();
      }
    });

    if ($("btn-preview-rotate")) {
      $("btn-preview-rotate").addEventListener("click", function (e) {
        e.stopPropagation();
        var pm = $("preview-rotate-menu");
        if (pm && !pm.classList.contains("hidden")) closePreviewRotateMenu();
        else openPreviewRotateMenu();
      });
    }

    document.querySelectorAll(".menu-item[data-action]").forEach(function (item) {
      item.addEventListener("click", function () {
        closeAllMenus();
        runMenuAction(this.getAttribute("data-action"));
      });
    });

    document.querySelectorAll(".menu-item[data-view]").forEach(function (item) {
      item.addEventListener("click", function () {
        closeAllMenus();
        var vm = this.getAttribute("data-view");
        $("sel-view-mode").value = vm;
        state.viewMode = vm;
        renderMainViewport();
      });
    });

    $("btn-prev-page").addEventListener("click", function () {
      if (state.activeDocInfo && state.currentPage > 1) {
        goToPage(state.currentPage - 1);
      }
    });
    $("btn-next-page").addEventListener("click", function () {
      if (state.activeDocInfo && state.currentPage < state.activeDocInfo.page_count) {
        goToPage(state.currentPage + 1);
      }
    });
    $("inp-page-num").addEventListener("change", function () {
      if (!state.activeDocInfo) return;
      goToPage(this.value || "1");
    });
    $("pdf-stage").addEventListener("mousedown", blurEditableFocus);
    var stageEl = $("pdf-stage");
    var stagePan = { active: false, pointerId: null, startX: 0, startY: 0, origLeft: 0, origTop: 0 };
    stageEl.addEventListener("pointerdown", function (e) {
      if ((e.button !== 0 && e.button !== 1) || !state.activeDocInfo) return;
      if (!$("modal-backdrop").classList.contains("hidden")) return;
      var sr = stageEl.getBoundingClientRect();
      if (e.clientX < sr.left || e.clientY < sr.top ||
          e.clientX >= sr.left + stageEl.clientWidth ||
          e.clientY >= sr.top + stageEl.clientHeight) {
        return;
      }
      blurEditableFocus();
      closeAllMenus();
      closeThumbContextMenu();
      e.preventDefault();
      stagePan.active = true;
      stagePan.pointerId = e.pointerId;
      stagePan.startX = e.clientX;
      stagePan.startY = e.clientY;
      stagePan.origLeft = stageEl.scrollLeft;
      stagePan.origTop = stageEl.scrollTop;
      stageEl.classList.add("is-panning");
      if (stageEl.setPointerCapture) {
        try { stageEl.setPointerCapture(e.pointerId); } catch (_err) {}
      }
    });
    stageEl.addEventListener("pointermove", function (e) {
      if (!stagePan.active) return;
      stageEl.scrollLeft = stagePan.origLeft - (e.clientX - stagePan.startX);
      stageEl.scrollTop = stagePan.origTop - (e.clientY - stagePan.startY);
    });
    function stopStagePan() {
      if (!stagePan.active) return;
      if (stagePan.pointerId !== null && stageEl.releasePointerCapture) {
        try {
          if (!stageEl.hasPointerCapture || stageEl.hasPointerCapture(stagePan.pointerId)) {
            stageEl.releasePointerCapture(stagePan.pointerId);
          }
        } catch (_err) {}
      }
      stagePan.active = false;
      stagePan.pointerId = null;
      stageEl.classList.remove("is-panning");
    }
    stageEl.addEventListener("pointerup", stopStagePan);
    stageEl.addEventListener("pointercancel", stopStagePan);
    stageEl.addEventListener("lostpointercapture", stopStagePan);

    $("btn-zoom-out").addEventListener("click", function () {
      applyStageZoom(state.zoom - 0.15);
    });
    $("btn-zoom-in").addEventListener("click", function () {
      applyStageZoom(state.zoom + 0.15);
    });
    $("lbl-zoom").title = "انقر لإعادة التكبير إلى 100% — أو اضغط Ctrl+0 لملاءمة الصفحة في العرض";
    $("lbl-zoom").addEventListener("click", function () {
      applyStageZoom(1.0);
    });
    if ($("btn-zoom-reset")) {
      $("btn-zoom-reset").addEventListener("click", function () {
        applyStageZoom(1.0);
      });
    }
    $("sel-view-mode").addEventListener("change", function () {
      state.viewMode = this.value;
      renderMainViewport();
    });
    $("btn-toggle-boxes").addEventListener("click", function () {
      state.showBoxes = !state.showBoxes;
      refreshToolbarState();
      renderMainViewport();
    });

    $("btn-unit-toggle").addEventListener("click", function () {
      state.unit = state.unit === "cm" ? "mm" : "cm";
      this.textContent = "الوحدة: " + (state.unit === "mm" ? "مم" : "سم");
      refreshToolbarState();
      renderMainViewport();
      renderThumbnails();
    });

    $("btn-theme-toggle").addEventListener("click", function () {
      applyTheme(state.theme === "dark" ? "light" : "dark", true);
    });

    $("btn-search-go").addEventListener("click", runSearch);
    $("inp-search").addEventListener("keydown", function (e) { if (e.key === "Enter") runSearch(); });
    $("btn-search-close").addEventListener("click", function () {
      state.searchHits = null;
      $("search-banner").classList.add("hidden");
      renderMainViewport();
    });

    document.querySelectorAll("[data-tool]").forEach(function (el) {
      el.addEventListener("click", function () {
        closeAllMenus();
        openTool(this.getAttribute("data-tool"));
      });
    });

    $("btn-modal-close").addEventListener("click", closeModal);

    // Global drag-and-drop PDF & Image opening / inserting (with top tab-bar standalone-file & per-tab targeting)
    window.addEventListener("dragover", function (e) {
      if (e.dataTransfer && Array.prototype.some.call(e.dataTransfer.types || [], function (t) { return t === "Files"; })) {
        e.preventDefault();
        clearTabBarDropHighlights();
        var tbHit = detectTabBarTargetAt(e.clientX, e.clientY);
        var lbl = $("drop-box-label");
        if (tbHit && tbHit.kind === "tab" && tbHit.tabEl) {
          tbHit.tabEl.classList.add("tab-drop-target");
          if (lbl) lbl.textContent = "📥 أفلت لإضافة الصورة/الملف داخل «" + (tbHit.name || "التبويب") + "»";
        } else if (tbHit && tbHit.kind === "new") {
          var tbEl = $("doc-tabbar");
          if (tbEl) tbEl.classList.add("tab-bar-drop-new");
          if (lbl) lbl.textContent = "➕ أفلت في الشريط العلوي لفتح الصورة في ملف جديد مستقل";
        } else if (lbl) {
          lbl.textContent = state.activeDocId
            ? "أفلت الصور هنا لإضافتها كصفحات في الملف المفتوح — أو اسحبها للشريط العلوي لفتحها كملف جديد"
            : "أفلت ملفات PDF أو صور هنا لفتحها فوراً";
        }
        $("drop-overlay").classList.remove("hidden");
      }
    });
    window.addEventListener("dragleave", function (e) {
      if (e.clientX <= 0 || e.clientY <= 0 || e.clientX >= window.innerWidth || e.clientY >= window.innerHeight) {
        $("drop-overlay").classList.add("hidden");
        clearTabBarDropHighlights();
      }
    });
    window.addEventListener("drop", function (e) {
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        e.preventDefault();
        $("drop-overlay").classList.add("hidden");
        clearTabBarDropHighlights();
        var tbHit = detectTabBarTargetAt(e.clientX, e.clientY);
        if (tbHit && tbHit.kind === "tab" && tbHit.docId) {
          uploadFileList(e.dataTransfer.files, null, { targetDocId: tbHit.docId });
          return;
        }
        if (tbHit && tbHit.kind === "new") {
          uploadFileList(e.dataTransfer.files, null, { forceNewDoc: true });
          return;
        }
        var thumbItem = e.target && e.target.closest ? e.target.closest(".thumb-item[data-th-pno]") : null;
        var targetPage = thumbItem ? (parseInt(thumbItem.getAttribute("data-th-pno") || "0", 10) || null) : null;
        uploadFileList(e.dataTransfer.files, targetPage);
      }
    });

    // Global Ctrl+V clipboard image paste (adds to open PDF or opens as a new PDF)
    window.addEventListener("paste", function (e) {
      var ae = document.activeElement;
      if (ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" || ae.isContentEditable)) return;
      if (!$("modal-backdrop").classList.contains("hidden")) return;
      var cd = e.clipboardData;
      if (!cd || !cd.items) return;
      var pastedImgs = [];
      for (var i = 0; i < cd.items.length; i++) {
        var it = cd.items[i];
        if (it.kind === "file" && it.type && it.type.indexOf("image/") === 0) {
          var f = it.getAsFile();
          if (f) pastedImgs.push(f);
        }
      }
      if (pastedImgs.length > 0) {
        e.preventDefault();
        uploadFileList(pastedImgs);
      }
    });

    // Global browser-zoom lock & independent PDF stage wheel zoom/scroll/page-navigation
    window.addEventListener("wheel", function (e) {
      var dy = e.deltaMode === 1 ? e.deltaY * 32 : (e.deltaMode === 2 ? e.deltaY * 240 : e.deltaY);
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        if (
          $("modal-backdrop").classList.contains("hidden") &&
          state.activeDocInfo &&
          e.target &&
          e.target.closest("#viewport-wrap")
        ) {
          var step = Math.max(-0.22, Math.min(0.22, -dy * 0.0018));
          applyStageZoom(state.zoom * Math.exp(step), e.clientX, e.clientY);
        }
      } else if (e.shiftKey && !e.ctrlKey && !e.metaKey) {
        if (e.target && e.target.closest("#pdf-stage")) {
          if (e.deltaX === 0 && dy !== 0) {
            e.preventDefault();
            $("pdf-stage").scrollLeft += dy;
          }
        }
      } else if (
        $("modal-backdrop").classList.contains("hidden") &&
        state.activeDocInfo &&
        e.target &&
        e.target.closest("#pdf-stage") &&
        state.viewMode !== "scroll"
      ) {
        var stage = $("pdf-stage");
        var pageStep = state.viewMode === "facing" ? 2 : 1;
        if (dy > 0 && stage.scrollTop + stage.clientHeight >= stage.scrollHeight - 2) {
          if (state.currentPage < state.activeDocInfo.page_count) {
            e.preventDefault();
            if (Date.now() - lastWheelPageFlipAt >= 65) {
              lastWheelPageFlipAt = Date.now();
              goToPage(Math.min(state.activeDocInfo.page_count, state.currentPage + pageStep));
              stage.scrollTop = 0;
            }
          }
        } else if (dy < 0 && stage.scrollTop <= 2) {
          if (state.currentPage > 1) {
            e.preventDefault();
            if (Date.now() - lastWheelPageFlipAt >= 65) {
              lastWheelPageFlipAt = Date.now();
              goToPage(Math.max(1, state.currentPage - pageStep), { keepScroll: true });
              stage.scrollTop = stage.scrollHeight > stage.clientHeight + 2
                ? (stage.scrollHeight - stage.clientHeight)
                : 0;
            }
          }
        }
      }
    }, { passive: false });

    // Sync active page indicator & thumbnail highlight while scrolling in continuous mode (rAF + binary search)
    var stageScrollRaf = 0;
    $("pdf-stage").addEventListener("scroll", function () {
      if (state.viewMode !== "scroll" || !state.activeDocInfo || Date.now() < ignoreScrollSyncUntil) return;
      if (stageScrollRaf) return;
      var raf = global.requestAnimationFrame || function (cb) { return setTimeout(cb, 16); };
      stageScrollRaf = raf(function () {
        stageScrollRaf = 0;
        if (state.viewMode !== "scroll" || !state.activeDocInfo || Date.now() < ignoreScrollSyncUntil) return;
        var stage = $("pdf-stage");
        var sheets = stage.querySelectorAll(".page-sheet[data-pno]");
        var nSheets = sheets.length;
        if (nSheets === 0) return;
        var sr = stage.getBoundingClientRect();
        var midY = sr.top + sr.height * 0.5;
        var lo = 0;
        var hi = nSheets - 1;
        while (lo < hi) {
          var mid = (lo + hi) >> 1;
          var mr = sheets[mid].getBoundingClientRect();
          if ((mr.top + mr.bottom) * 0.5 < midY) lo = mid + 1;
          else hi = mid;
        }
        var bestIdx = lo;
        var bestDist = Math.abs((sheets[lo].getBoundingClientRect().top + sheets[lo].getBoundingClientRect().bottom) * 0.5 - midY);
        if (lo > 0) {
          var pr = sheets[lo - 1].getBoundingClientRect();
          var pDist = Math.abs((pr.top + pr.bottom) * 0.5 - midY);
          if (pDist < bestDist) bestIdx = lo - 1;
        }
        var bestPno = parseInt(sheets[bestIdx].getAttribute("data-pno"), 10) || state.currentPage;
        if (bestPno !== state.currentPage) {
          state.currentPage = bestPno;
          refreshToolbarState();
          renderThumbnailsActiveOnly();
        }
      });
    });

    // Universal layout-independent keyboard shortcuts (capture phase so browser & Arabic IME never steal Ctrl+P, etc.)
    window.addEventListener("keydown", function (e) {
      var code = e.code || "";
      var keyLow = (e.key || "").toLowerCase();
      var mod = (e.ctrlKey || e.metaKey) && !e.altKey;
      var modalOpen = !$("modal-backdrop").classList.contains("hidden");

      if (e.key === "Escape") {
        var ctxMenu = $("thumb-context-menu");
        var rotMenu = $("preview-rotate-menu");
        if (rotMenu && !rotMenu.classList.contains("hidden")) {
          e.preventDefault();
          closePreviewRotateMenu();
        } else if (ctxMenu && !ctxMenu.classList.contains("hidden")) {
          e.preventDefault();
          closeThumbContextMenu();
        } else if (document.querySelector(".menu-group.open")) {
          e.preventDefault();
          closeAllMenus();
        } else if (modalOpen) {
          e.preventDefault();
          closeModal();
        } else if ($("search-banner") && !$("search-banner").classList.contains("hidden")) {
          e.preventDefault();
          state.searchHits = null;
          $("search-banner").classList.add("hidden");
          renderMainViewport();
        }
        return;
      }

      if (mod && (code === "KeyP" || keyLow === "p")) {
        e.preventDefault();
        e.stopPropagation();
        if (e.repeat) return;
        if (!document.getElementById("pr-printer")) printCurrentDoc();
        return;
      }

      if (mod && (e.key === "+" || e.key === "=" || code === "Equal" || code === "NumpadAdd")) {
        e.preventDefault();
        if (!modalOpen && state.activeDocInfo) applyStageZoom(state.zoom * 1.15);
        return;
      }
      if (mod && (e.key === "-" || e.key === "_" || code === "Minus" || code === "NumpadSubtract")) {
        e.preventDefault();
        if (!modalOpen && state.activeDocInfo) applyStageZoom(state.zoom / 1.15);
        return;
      }
      if (mod && (e.key === "0" || e.key === "٠" || code === "Digit0" || code === "Numpad0")) {
        e.preventDefault();
        e.stopPropagation();
        if (!modalOpen && state.activeDocInfo) fitCurrentPageToStage();
        return;
      }

      if (modalOpen) {
        if (mod && !e.shiftKey && (code === "KeyA" || keyLow === "a" || keyLow === "ش") && !isEditableTarget(e.target)) {
          e.preventDefault();
          return;
        }
        if (!e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey && !isModalArrowBlockedTarget(e.target)) {
          var navAction = null;
          if (e.key === "ArrowLeft" || e.key === "ArrowDown" || e.key === "PageDown") {
            navAction = "inc";
          } else if (e.key === "ArrowRight" || e.key === "ArrowUp" || e.key === "PageUp") {
            navAction = "dec";
          }
          if (navAction) {
            var navBtn = document.querySelector('#modal-body [data-prev-nav="' + navAction + '"]');
            if (navBtn && !navBtn.disabled) {
              e.preventDefault();
              e.stopPropagation();
              navBtn.click();
            }
          }
        }
        return;
      }

      if (mod && (code === "KeyO" || keyLow === "o")) {
        e.preventDefault();
        e.stopPropagation();
        triggerOpenFilePicker();
        return;
      }
      if (mod && (code === "KeyS" || keyLow === "s")) {
        e.preventDefault();
        e.stopPropagation();
        if (state.activeDocId) saveCurrentDoc(e.shiftKey);
        return;
      }
      if (mod && (code === "KeyF" || keyLow === "f")) {
        e.preventDefault();
        e.stopPropagation();
        var sInp = $("inp-search");
        if (sInp) { sInp.focus(); sInp.select(); }
        return;
      }
      if (mod && (code === "KeyW" || keyLow === "w")) {
        e.preventDefault();
        e.stopPropagation();
        if (state.activeDocId) closeDoc(state.activeDocId);
        return;
      }
      if (mod && code === "Tab") {
        if (state.docs.length > 1) {
          e.preventDefault();
          e.stopPropagation();
          var curIdx = state.docs.findIndex(function (d) { return d.doc_id === state.activeDocId; });
          var nextIdx = (curIdx + (e.shiftKey ? -1 : 1) + state.docs.length) % state.docs.length;
          selectDoc(state.docs[nextIdx].doc_id);
        }
        return;
      }

      if (isEditableTarget(e.target)) return;

      if (mod && !e.shiftKey && (code === "KeyA" || keyLow === "a" || keyLow === "ش")) {
        e.preventDefault();
        e.stopPropagation();
        if (state.activeDocInfo && state.activeDocInfo.page_count > 0) {
          selectAllPages();
        }
        return;
      }

      if (mod && !e.shiftKey && (code === "KeyZ" || keyLow === "z")) {
        e.preventDefault();
        doUndo();
      } else if (mod && ((code === "KeyY" || keyLow === "y") || (e.shiftKey && (code === "KeyZ" || keyLow === "z")))) {
        e.preventDefault();
        doRedo();
      } else if (mod && !e.shiftKey && (code === "KeyC" || keyLow === "c")) {
        var selTxt = global.getSelection ? String(global.getSelection()) : "";
        if (!selTxt && state.activeDocInfo) {
          e.preventDefault();
          copyPageToClipboard(null);
        }
      } else if (mod && !e.shiftKey && (code === "KeyV" || keyLow === "v")) {
        if (state.activeDocInfo && state.clipboard && state.clipboard.temp_id) {
          e.preventDefault();
          pasteClipboardAt(state.currentPage, "after");
        }
      } else if (mod && !e.shiftKey && (code === "KeyD" || keyLow === "d")) {
        if (state.activeDocInfo) {
          e.preventDefault();
          duplicatePageNow(null);
        }
      } else if (!e.ctrlKey && !e.metaKey && !e.altKey) {
        var inLeftDock = Boolean(e.target && e.target.closest && e.target.closest("#dock-left"));
        var menuOpen = Boolean(document.querySelector(".menu-group.open") || ($("thumb-context-menu") && !$("thumb-context-menu").classList.contains("hidden")));
        if (e.key === "Delete" || code === "Delete" || ((e.key === "Backspace" || code === "Backspace") && inLeftDock)) {
          if (state.activeDocInfo && state.activeDocInfo.page_count > 1) {
            e.preventDefault();
            var toDel = (state.selectedPages && state.selectedPages.length > 0)
              ? state.selectedPages
              : [state.currentPage];
            deletePagesNow(toDel);
          }
        } else if (!menuOpen && state.activeDocInfo) {
          var maxP = Math.max(1, state.activeDocInfo.page_count || 1);
          var navStep = (!inLeftDock && state.viewMode === "facing") ? 2 : 1;
          if (e.shiftKey && inLeftDock && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            var nextP = Math.max(1, Math.min(maxP, state.currentPage + (e.key === "ArrowDown" ? 1 : -1)));
            var anchorP = Math.max(1, Math.min(maxP, state.lastSelectedPage || state.currentPage));
            var loP = Math.min(anchorP, nextP);
            var hiP = Math.max(anchorP, nextP);
            var rng = [];
            for (var sp = loP; sp <= hiP; sp++) rng.push(sp);
            state.selectedPages = rng;
            goToPage(nextP, { preserveSelection: true, focusThumb: true });
          } else if (!e.shiftKey) {
            if (e.key === "ArrowDown" || e.key === "PageDown") {
              e.preventDefault();
              goToPage(state.currentPage + navStep, { focusThumb: inLeftDock });
            } else if (e.key === "ArrowUp" || e.key === "PageUp") {
              e.preventDefault();
              goToPage(state.currentPage - navStep, { focusThumb: inLeftDock });
            } else if (e.key === "Home") {
              e.preventDefault();
              goToPage(1, { focusThumb: inLeftDock });
            } else if (e.key === "End") {
              e.preventDefault();
              goToPage(maxP, { focusThumb: inLeftDock });
            } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
              var stEl = $("pdf-stage");
              if (!inLeftDock && stEl && stEl.scrollWidth > stEl.clientWidth + 2) {
                e.preventDefault();
                stEl.scrollLeft += (e.key === "ArrowRight" ? 120 : -120);
              } else {
                e.preventDefault();
                goToPage(state.currentPage + (e.key === "ArrowLeft" ? navStep : -navStep), { focusThumb: inLeftDock });
              }
            }
          }
        }
      }
    }, true);

    // Global pointer tracking for thumbnail drag-and-drop (reorder, Ctrl+Drag copy, cross-tab transfer) & tab reordering
    window.addEventListener("pointermove", function (e) {
      if (activeTabDrag) {
        if (!activeTabDrag.started) {
          if (Math.hypot(e.clientX - activeTabDrag.startX, e.clientY - activeTabDrag.startY) < 8) return;
          activeTabDrag.started = true;
          if (activeTabDrag.el) activeTabDrag.el.classList.add("tab-dragging");
        }
        e.preventDefault();
        var hitTab = detectTabBarTargetAt(e.clientX, e.clientY);
        if (hitTab && hitTab.kind === "tab" && hitTab.docId && hitTab.docId !== activeTabDrag.did) {
          var fromTi = state.docs.findIndex(function (d) { return d.doc_id === activeTabDrag.did; });
          var toTi = state.docs.findIndex(function (d) { return d.doc_id === hitTab.docId; });
          if (fromTi >= 0 && toTi >= 0 && fromTi !== toTi) {
            var moved = state.docs.splice(fromTi, 1)[0];
            state.docs.splice(toTi, 0, moved);
            activeTabDrag.reordered = true;
            renderTabs();
            var reEl = document.querySelector('.doc-tab[data-did="' + activeTabDrag.did + '"]');
            if (reEl) {
              reEl.classList.add("tab-dragging");
              activeTabDrag.el = reEl;
            }
          }
        }
        return;
      }
      if (!activeDrag) return;
      activeDrag.copyMode = Boolean(e.ctrlKey || e.metaKey);
      if (!activeDrag.started) {
        if (Math.hypot(e.clientX - activeDrag.startX, e.clientY - activeDrag.startY) < 5) return;
        activeDrag.started = true;
        var ghost = $("thumb-drag-ghost");
        if (ghost) {
          var thImg = state.thumbImgs[activeDrag.srcPno];
          ghost.innerHTML = (thImg ? '<img src="' + thImg.src + '" alt="" />' : "") + "<span></span>";
        }
      }
      e.preventDefault();
      syncThumbDragCopyUi();
      updateThumbDragDropIndicator(e.clientX, e.clientY);
    });
    window.addEventListener("keydown", function (e) {
      if (activeDrag && activeDrag.started && (e.key === "Control" || e.key === "Meta")) {
        activeDrag.copyMode = true;
        syncThumbDragCopyUi();
      }
    }, true);
    window.addEventListener("keyup", function (e) {
      if (activeDrag && activeDrag.started && (e.key === "Control" || e.key === "Meta")) {
        activeDrag.copyMode = Boolean(e.ctrlKey || e.metaKey);
        syncThumbDragCopyUi();
      }
    }, true);
    function finishAllPointerDrags(e) {
      if (activeTabDrag) {
        var td = activeTabDrag;
        activeTabDrag = null;
        document.querySelectorAll(".doc-tab.tab-dragging").forEach(function (el) {
          el.classList.remove("tab-dragging");
        });
        if (td.started) {
          suppressTabClick = true;
          setTimeout(function () { suppressTabClick = false; }, 120);
          if (td.reordered) {
            api("POST", "/api/docs/reorder", { order: state.docs.map(function (d) { return d.doc_id; }) }).catch(function () {});
          }
        }
      }
      finishThumbDrag(e);
    }
    window.addEventListener("pointerup", finishAllPointerDrags);
    window.addEventListener("pointercancel", finishAllPointerDrags);
    document.addEventListener("mousedown", function (e) {
      var m = $("thumb-context-menu");
      if (m && !m.classList.contains("hidden") && (!e.target || !e.target.closest("#thumb-context-menu"))) {
        closeThumbContextMenu();
      }
    });
    var thumbsBox = $("thumbs-list");
    thumbsBox.addEventListener("scroll", closeThumbContextMenu);
    thumbsBox.addEventListener("click", function (e) {
      if (suppressThumbClick || !state.activeDocInfo) return;
      var el = e.target && e.target.closest ? e.target.closest(".thumb-item[data-th-pno]") : null;
      if (!el) return;
      blurEditableFocus();
      var doc = state.activeDocInfo;
      var pno = parseInt(el.getAttribute("data-th-pno"), 10);
      if (e.shiftKey && doc.page_count > 1) {
        var anchor = Math.max(1, Math.min(doc.page_count, state.lastSelectedPage || state.currentPage || pno));
        var lo = Math.min(anchor, pno);
        var hi = Math.max(anchor, pno);
        var range = [];
        for (var i = lo; i <= hi; i++) range.push(i);
        state.selectedPages = range;
      } else if (e.ctrlKey || e.metaKey) {
        var sel = Array.isArray(state.selectedPages) && state.selectedPages.length
          ? state.selectedPages.slice()
          : [state.currentPage || pno];
        var idx = sel.indexOf(pno);
        if (idx >= 0) {
          if (sel.length > 1) sel.splice(idx, 1);
        } else {
          sel.push(pno);
        }
        sel.sort(function (a, b) { return a - b; });
        state.selectedPages = sel;
        state.lastSelectedPage = pno;
      } else {
        state.selectedPages = [pno];
        state.lastSelectedPage = pno;
      }
      state.currentPage = pno;
      doc.current_page = pno;
      if (typeof el.focus === "function") {
        try { el.focus({ preventScroll: true }); } catch (_err) { el.focus(); }
      }
      refreshToolbarState();
      if (state.viewMode === "scroll") {
        if (!scrollStageToPage(pno)) {
          renderMainViewport();
          scrollStageToPage(pno);
        }
      } else {
        renderMainViewport();
        var stClick = $("pdf-stage");
        if (stClick) stClick.scrollTop = 0;
      }
      renderThumbnailsActiveOnly();
    });

    thumbsBox.addEventListener("contextmenu", function (e) {
      if (!state.activeDocInfo) return;
      var el = e.target && e.target.closest ? e.target.closest(".thumb-item[data-th-pno]") : null;
      if (!el) return;
      e.preventDefault();
      e.stopPropagation();
      blurEditableFocus();
      var pno = parseInt(el.getAttribute("data-th-pno"), 10);
      if (!state.selectedPages || state.selectedPages.indexOf(pno) < 0) {
        state.selectedPages = [pno];
        state.lastSelectedPage = pno;
      }
      state.currentPage = pno;
      state.activeDocInfo.current_page = pno;
      refreshToolbarState();
      renderMainViewport();
      renderThumbnailsActiveOnly();
      openThumbContextMenu(pno, e.clientX, e.clientY);
    });

    thumbsBox.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || !state.activeDocInfo || state.activeDocInfo.page_count < 1) return;
      var el = e.target && e.target.closest ? e.target.closest(".thumb-item[data-th-pno]") : null;
      if (!el) return;
      closeThumbContextMenu();
      var pno = parseInt(el.getAttribute("data-th-pno"), 10);
      var dragPages = getSelectedOrCurrentPages(pno);
      activeDrag = {
        srcPno: pno,
        dragPages: dragPages,
        pageCount: state.activeDocInfo.page_count,
        el: el,
        startX: e.clientX,
        startY: e.clientY,
        started: false,
        copyMode: Boolean(e.ctrlKey || e.metaKey),
        insertIdx: pno - 1,
        targetTabId: null,
        targetTabName: "",
        targetNewTab: false
      };
    });

    // Keep server alive cleanly while window is open (never shutdown on F5 reload)
    setInterval(sendHeartbeat, 1500);
    window.addEventListener("focus", sendHeartbeat);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) sendHeartbeat();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initBindings();
    applyTheme(state.theme, false);
    Promise.all([
      api("GET", "/api/prefs/ui").then(function (r) {
        if (r && r.prefs && r.prefs.theme) applyTheme(r.prefs.theme, false);
      }).catch(function () {}),
      api("GET", "/api/presets/sheets").then(function (r) { state.presets = r.presets || []; }),
      syncDocsList().catch(function () {
        return new Promise(function (resolve) { setTimeout(resolve, 400); }).then(function () { return syncDocsList(); });
      })
    ]).catch(function (e) { showToast("خطأ بالتهيئة: " + e.message, "err"); });
    sendHeartbeat();
    setTimeout(function () {
      api("GET", "/api/printers").then(function (r) {
        if (r && r.ok) state.printersCache = r;
      }).catch(function () {});
    }, 350);
  });
})(window);
