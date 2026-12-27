/* BatchPrint Frontend Controller — Ultra-Fast DOM Patching, Per-File Printer & Staple,
   Ctrl/Shift/Desktop-Marquee Multi-Select, and Microsoft-Style Live Print Preview */

(() => {
  const STAPLE_KEYS = ["none", "top_left", "top_right", "dual_left", "dual_right", "dual_top", "saddle"];

  const state = {
    settings: {},
    printers: [],
    queue: [],
    totals: { total_files: 0, checked_files: 0, pages: 0, sheets: 0, color: 0, bw: 0, estimated: false },
    printing: false,
    paused: false,
    sortCol: null,
    sortAsc: true,
    selectedIds: new Set(),
    lastAnchorId: null,
    ctxItemId: null,
    docModalIds: [],
    lang: "en",
    // Live Microsoft-style Preview state
    pv: {
      open: false,
      itemId: null,
      fileIds: [],
      fromSelection: false,
      applyToAll: true,
      pageIndex: 0,
      totalPages: 1,
      zoom: "fit", // "fit" or number (e.g. 100)
      reqSeq: 0,
      selectMode: true,
      cropMode: false,
      cropRect: { x0: 0.05, y0: 0.05, x1: 0.95, y1: 0.95 },
      cropContentBox: { x0: 0, y0: 0, x1: 1, y1: 1 },
      cropDragUndo: [],
      undoStack: [],
      redoStack: [],
      selectRect: { x0: 0, y0: 0, x1: 1, y1: 1 },
      paperWcm: 21.0,
      paperHcm: 29.7,
      contentWcm: 21.0,
      contentHcm: 29.7,
      usableCenterCm: [10.5, 14.85],
      lockAspect: true,
    },
    // Single-Page Multi-Image / ID Card Composer state
    cmp: {
      open: false,
      paperSize: "a4",
      orientation: "portrait",
      paperWcm: 21.0,
      paperHcm: 29.7,
      showGrid: true,
      items: [], // { uid, source_id, path, name, image, page_index, total_pages, aspect, x_cm, y_cm, w_cm, h_cm, rotation, z }
      selectedUid: null,
      sourceIds: [],
      lockAspect: true,
      nextUid: 1,
      maxZ: 1,
    },
    // Inline Sidebar Mini-Preview state
    spv: {
      itemId: null,
      pageIndex: 0,
      totalPages: 1,
      reqSeq: 0,
      timer: null,
    },
  };

  const $ = (id) => document.getElementById(id);

  function t(key, vars = {}) {
    const dict = (window.I18N && window.I18N[state.lang]) || window.I18N.en;
    let str = dict[key] || window.I18N.en[key] || key;
    for (const [k, v] of Object.entries(vars)) {
      str = str.replace(new RegExp(`\\{${k}\\}`, "g"), String(v));
    }
    return str;
  }

  function stapleLabel(key) {
    if (!key) return t("inherit_tray");
    return t("staple_" + key);
  }

  function applyLanguage(lang) {
    state.lang = window.I18N[lang] ? lang : "en";
    const dict = window.I18N[state.lang];
    document.documentElement.lang = state.lang;
    document.documentElement.dir = dict.dir || "ltr";
    $("btnLangQuick").textContent = state.lang === "ar" ? "EN" : "ع";

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });

    renderPrinters();
    renderTotals();
    renderBulkBar();
    renderQueue();
  }

  function showToast(msg, ms = 3000) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function getPrinterObj(name) {
    const target = name || state.settings.printer || $("printerSelect").value;
    return state.printers.find((p) => p.name === target) || state.printers[0] || null;
  }

  function getStapleOptionsForPrinter(printerName) {
    const pObj = getPrinterObj(printerName);
    if (pObj && pObj.staple_supported && Array.isArray(pObj.staple_options) && pObj.staple_options.length > 1) {
      return pObj.staple_options;
    }
    return STAPLE_KEYS;
  }

  function shortPrinterName(name) {
    if (!name) return "";
    return name.length > 24 ? name.slice(0, 22) + "…" : name;
  }

  function badgeInfo(item) {
    const g = item.group || "unknown";
    const ext = (item.type || "").slice(0, 4);
    const map = {
      pdf: ["badge-pdf", "PDF"],
      xps: ["badge-pdf", "XPS"],
      word: ["badge-word", "W"],
      excel: ["badge-excel", "X"],
      powerpoint: ["badge-powerpoint", "P"],
      image: ["badge-image", "IMG"],
      web: ["badge-web", "WEB"],
      email: ["badge-email", "MAIL"],
      text: ["badge-text", ext || "TXT"],
      archive: ["badge-archive", "ZIP"],
    };
    return map[g] || ["badge-default", ext || "FILE"];
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function escapeAttr(s) {
    return escapeHtml(s).replace(/'/g, "&#39;");
  }

  function fillStapleSelect(el, printerName, selectedVal, extraFirstOpts = []) {
    el.innerHTML = "";
    extraFirstOpts.forEach(([val, lbl]) => {
      const o = document.createElement("option");
      o.value = val;
      o.textContent = lbl;
      el.appendChild(o);
    });
    const opts = getStapleOptionsForPrinter(printerName);
    opts.forEach((k) => {
      const o = document.createElement("option");
      o.value = k;
      o.textContent = stapleLabel(k);
      el.appendChild(o);
    });
    el.value = selectedVal ?? "";
  }

  function fillTraySelect(el, printerName, defaultLabel, selectedVal, extraKeepOpt = false) {
    const pObj = getPrinterObj(printerName);
    const bins = (pObj && pObj.bins) || [];
    el.innerHTML = "";
    if (extraKeepOpt) {
      const ko = document.createElement("option");
      ko.value = "__KEEP__";
      ko.textContent = t("keep_individual");
      el.appendChild(ko);
    }
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = defaultLabel;
    el.appendChild(defOpt);
    bins.forEach((b) => {
      const o = document.createElement("option");
      o.value = b.name;
      o.textContent = b.name;
      el.appendChild(o);
    });
    el.value = selectedVal ?? "";
  }

  function fillPrinterSelect(el, selectedVal, extraFirstOpts = []) {
    el.innerHTML = "";
    extraFirstOpts.forEach(([val, lbl]) => {
      const o = document.createElement("option");
      o.value = val;
      o.textContent = lbl;
      el.appendChild(o);
    });
    state.printers.forEach((p) => {
      const o = document.createElement("option");
      o.value = p.name;
      o.textContent = p.name;
      el.appendChild(o);
    });
    el.value = selectedVal ?? "";
  }

  function renderPrinters() {
    const sel = $("printerSelect");
    const current = state.settings.printer;
    fillPrinterSelect(sel, current);

    const pObj = getPrinterObj(current);
    const stEl = $("printerStatus");
    if (pObj) {
      stEl.textContent = pObj.status || "Ready";
      stEl.className = "printer-status " + (pObj.status_level || "ready");
      $("duplexHint").textContent = pObj.duplex_supported ? t("help_has_duplex") : t("help_no_duplex");
      $("stapleHint").textContent = pObj.staple_supported ? t("help_has_staple") : t("help_no_staple");
      // Update Settings Printer Sync Banner
      const nameEl = $("setPrinterName");
      const badgesEl = $("setPrinterBadges");
      if (nameEl) nameEl.textContent = pObj.name;
      if (badgesEl) {
        const b = [];
        b.push(`<span class="hw-badge ${pObj.duplex_supported ? "ok" : ""}">${escapeHtml(pObj.duplex_supported ? t("hw_duplex_ok") : t("hw_duplex_no"))}</span>`);
        if (pObj.staple_supported) b.push(`<span class="hw-badge ok">${escapeHtml(t("hw_staple_ok"))}</span>`);
        b.push(`<span class="hw-badge">${escapeHtml(pObj.color_supported ? t("hw_color_ok") : t("hw_mono_ok"))}</span>`);
        if (pObj.has_custom_devmode) b.push(`<span class="hw-badge accent">${escapeHtml(t("hw_synced_custom"))}</span>`);
        badgesEl.innerHTML = b.join("");
      }
    } else {
      stEl.textContent = "No printer";
      stEl.className = "printer-status error";
    }

    fillTraySelect($("set_tray"), current, t("default_tray"), state.settings.tray || "");
    fillStapleSelect($("set_staple"), current, state.settings.staple || "none");
    syncVisualPrintControls();

    // Populate Bulk Bar printer & staple selectors
    fillPrinterSelect($("bulkPrinter"), "__NOOP__", [
      ["__NOOP__", t("bulk_printer_ph")],
      ["", t("inherit_batch")],
    ]);
    fillStapleSelect($("bulkStaple"), current, "__NOOP__", [
      ["__NOOP__", t("bulk_staple_ph")],
      ["", t("inherit_batch")],
    ]);
  }

  function renderTotals() {
    const tot = state.totals || {};
    const prefix = tot.estimated && tot.sheets > 0 ? "≈ " : "";
    $("sheetsHeadline").textContent = t("sheets_label", { prefix, count: tot.sheets || 0 });

    const sub =
      (tot.color || 0) > 0 || (tot.bw || 0) > 0
        ? t("pages_summary_color", {
            pages: tot.pages || 0,
            files: tot.checked_files || 0,
            color: tot.color || 0,
            bw: tot.bw || 0,
          })
        : t("pages_summary", { pages: tot.pages || 0, files: tot.checked_files || 0 });
    $("sheetsSubline").textContent = sub;

    const hasItems = (tot.total_files || 0) > 0;
    const hasChecked = (tot.checked_files || 0) > 0;

    $("toPrintLabel").classList.toggle("hidden", !hasItems);
    $("headerDivider").classList.toggle("hidden", !hasItems);
    $("btnHeaderPreview").classList.toggle("hidden", !hasItems);
    $("btnHeaderCompose").classList.toggle("hidden", !hasItems);
    $("btnHeaderMerge").classList.toggle("hidden", (tot.total_files || 0) < 2);
    $("toPrintLabel").textContent = t("to_print", {
      checked: tot.checked_files || 0,
      total: tot.total_files || 0,
    });

    $("btnSaveList").disabled = !hasItems;
    $("btnClearList").disabled = !hasItems || state.printing;
    $("btnPrint").disabled = !hasChecked || state.printing || state.printers.length === 0;
    $("printBtnLabel").textContent = state.printing ? t("printing") : t("print");
  }

  // ── Multi-Select Helpers (Click, Ctrl+Click, Shift+Click, Desktop Marquee) ─
  function pruneSelection() {
    const valid = new Set(state.queue.map((x) => x.id));
    for (const id of Array.from(state.selectedIds)) {
      if (!valid.has(id)) state.selectedIds.delete(id);
    }
  }

  function updateRowSelectionClasses() {
    document.querySelectorAll("#docTableBody tr").forEach((tr) => {
      tr.classList.toggle("row-selected", state.selectedIds.has(tr.dataset.id));
    });
    renderBulkBar();
    scheduleSidebarPreview(false);
  }

  function getOrderedSelectedIds() {
    if (!state.selectedIds.size) return [];
    return state.queue.filter((x) => state.selectedIds.has(x.id)).map((x) => x.id);
  }

  function renderBulkBar() {
    const n = state.selectedIds.size;
    const bar = $("bulkBar");
    bar.classList.toggle("hidden", n === 0 || state.queue.length === 0);
    if (n > 0) {
      $("bulkCount").textContent = t("selected_count", { count: n });
      $("bulkPrinter").value = "__NOOP__";
      $("bulkStaple").value = "__NOOP__";
      $("bulkDuplex").value = "__NOOP__";
      $("bulkCopies").value = "";
      $("btnBulkMerge").classList.toggle("hidden", n < 2);
      $("btnBulkCompose").classList.remove("hidden");
    }
  }

  function selectRowClick(itemId, e) {
    if (e.ctrlKey || e.metaKey) {
      if (state.selectedIds.has(itemId)) state.selectedIds.delete(itemId);
      else state.selectedIds.add(itemId);
      state.lastAnchorId = itemId;
    } else if (e.shiftKey && state.lastAnchorId) {
      const idxA = state.queue.findIndex((x) => x.id === state.lastAnchorId);
      const idxB = state.queue.findIndex((x) => x.id === itemId);
      if (idxA >= 0 && idxB >= 0) {
        const [lo, hi] = idxA < idxB ? [idxA, idxB] : [idxB, idxA];
        state.selectedIds.clear();
        for (let i = lo; i <= hi; i++) state.selectedIds.add(state.queue[i].id);
      }
    } else {
      state.selectedIds.clear();
      state.selectedIds.add(itemId);
      state.lastAnchorId = itemId;
    }
    updateRowSelectionClasses();
  }

  function setupDesktopMarqueeSelection() {
    const wrap = $("tableWrap");
    const box = $("selectionMarquee");
    let active = false;
    let dragged = false;
    let startX = 0;
    let startY = 0;
    let baseSelection = new Set();

    wrap.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest("input, select, button, thead")) return;
      active = true;
      dragged = false;
      startX = e.clientX;
      startY = e.clientY;
      baseSelection = (e.ctrlKey || e.metaKey) ? new Set(state.selectedIds) : new Set();
    });

    window.addEventListener("mousemove", (e) => {
      if (!active) return;
      const dx = Math.abs(e.clientX - startX);
      const dy = Math.abs(e.clientY - startY);
      if (!dragged && dx < 6 && dy < 6) return;
      dragged = true;

      const left = Math.min(startX, e.clientX);
      const top = Math.min(startY, e.clientY);
      const width = Math.abs(e.clientX - startX);
      const height = Math.abs(e.clientY - startY);

      box.classList.remove("hidden");
      box.style.left = `${left}px`;
      box.style.top = `${top}px`;
      box.style.width = `${width}px`;
      box.style.height = `${height}px`;

      const right = left + width;
      const bottom = top + height;

      state.selectedIds = new Set(baseSelection);
      document.querySelectorAll("#docTableBody tr").forEach((tr) => {
        const r = tr.getBoundingClientRect();
        const overlaps = !(r.right < left || r.left > right || r.bottom < top || r.top > bottom);
        if (overlaps) state.selectedIds.add(tr.dataset.id);
      });
      updateRowSelectionClasses();
    });

    window.addEventListener("mouseup", () => {
      if (!active) return;
      active = false;
      if (dragged) {
        box.classList.add("hidden");
        // Suppress immediate row click handler right after drag release
        state._justDraggedUntil = Date.now() + 80;
      }
    });
  }

  // ── Fast Queue Rendering & In-Place Cell Patching ─────────────────────────
  function buildRowStatusHtml(item) {
    let statusCls = "status-queued";
    let statusLabel = "";
    if (item.error && item.status === "queued") {
      statusCls = "status-error";
      statusLabel = item.error;
    } else if (item.status === "printing") {
      statusCls = "status-printing";
      statusLabel = item.status_detail || "Printing...";
    } else if (item.status === "printed") {
      statusCls = "status-printed";
      statusLabel = item.status_detail || "Printed";
    } else if (item.status === "skipped") {
      statusCls = "status-skipped";
      statusLabel = item.status_detail || "Skipped";
    }
    return statusLabel
      ? `<span class="status-pill ${statusCls}" title="${escapeAttr(statusLabel)}">${escapeHtml(statusLabel)}</span>`
      : "";
  }

  function patchRowInPlace(item) {
    const tr = document.querySelector(`#docTableBody tr[data-id="${item.id}"]`);
    if (!tr) return;
    tr.classList.toggle("row-error", Boolean(item.error));
    tr.classList.toggle("row-printing", item.status === "printing");

    const pagesTxt = item.error ? "" : item.estimated ? "" : (item.pages ?? (item.analyzing ? "…" : ""));
    const colorTxt = item.analyzing ? "…" : item.error ? "-" : (item.color_pages ?? "-");
    const bwTxt = item.analyzing ? "…" : item.error ? "-" : (item.bw_pages ?? "-");

    const cPages = tr.querySelector(".col-pages");
    const cColor = tr.querySelector(".col-color");
    const cBw = tr.querySelector(".col-bw");
    const cSize = tr.querySelector(".col-size");
    const cStatus = tr.querySelector(".col-status");

    if (cPages) cPages.textContent = pagesTxt;
    if (cColor) cColor.textContent = colorTxt;
    if (cBw) cBw.textContent = bwTxt;
    if (cSize && item.size_str) cSize.textContent = item.size_str;
    if (cStatus) cStatus.innerHTML = buildRowStatusHtml(item);
  }

  function renderQueue() {
    pruneSelection();
    const q = state.queue || [];
    const isEmpty = q.length === 0;
    $("emptyState").classList.toggle("hidden", !isEmpty);
    $("tableWrap").classList.toggle("hidden", isEmpty);

    const allChecked = !isEmpty && q.every((it) => it.checked);
    const someChecked = q.some((it) => it.checked);
    $("chkAll").checked = allChecked;
    $("chkAll").indeterminate = someChecked && !allChecked;

    const tbody = $("docTableBody");
    const frag = document.createDocumentFragment();

    // Pre-build shared printer dropdown HTML once for speed (show actual default printer name clearly!)
    const defPrinterLbl = state.settings.printer
      ? t("default_printer_prefix", { printer: shortPrinterName(state.settings.printer) })
      : t("inherit_tray");
    const printerBaseOpts =
      `<option value="">${escapeHtml(defPrinterLbl)}</option>` +
      state.printers.map((p) => `<option value="${escapeAttr(p.name)}">${escapeHtml(shortPrinterName(p.name))}</option>`).join("");

    // When multiple rows are selected, changing an inline cell on any selected row applies to ALL selected rows!
    const applyRowCellOverride = async (rowItemId, patch) => {
      const multiTargets =
        state.selectedIds.has(rowItemId) && state.selectedIds.size > 1
          ? getOrderedSelectedIds()
          : [rowItemId];
      const res = await api().update_items_overrides_bulk(multiTargets, patch);
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        if (multiTargets.length > 1) {
          showToast(t("toast_applied_multi", { count: multiTargets.length }), 2400);
        }
      }
    };

    q.forEach((item, idx) => {
      const tr = document.createElement("tr");
      tr.dataset.id = item.id;
      if (!item.checked) tr.classList.add("row-unchecked");
      if (state.selectedIds.has(item.id)) tr.classList.add("row-selected");
      if (item.status === "printing") tr.classList.add("row-printing");
      if (item.error) tr.classList.add("row-error");

      const ov = item.overrides || {};
      const dp = item.driver_profile || null;
      const hasAnyOverride = Object.keys(ov).length > 0 || Boolean(dp);
      const [badgeCls, badgeTxt] = badgeInfo(item);
      const effPrinter = ov.printer || state.settings.printer;
      const pObj = getPrinterObj(effPrinter);
      const bins = (pObj && pObj.bins) || [];
      const stapleOpts = getStapleOptionsForPrinter(effPrinter);
      const driverPillHtml = dp
        ? `<button type="button" class="driver-pill" title="${escapeAttr((dp.printer || effPrinter || "") + (dp.label ? " · " + dp.label : ""))}">🖨 ${escapeHtml(dp.label || "Custom")}</button>`
        : "";

      const pagesTxt = item.error ? "" : item.estimated ? "" : (item.pages ?? (item.analyzing ? "…" : ""));
      const colorTxt = item.analyzing ? "…" : item.error ? "-" : (item.color_pages ?? "-");
      const bwTxt = item.analyzing ? "…" : item.error ? "-" : (item.bw_pages ?? "-");

      const duplexHtml = `
        <option value="">${escapeHtml(t("inherit_tray"))}</option>
        <option value="one_sided"${ov.two_sided === "one_sided" ? " selected" : ""}>${escapeHtml(t("opt_one_sided"))}</option>
        <option value="long_edge"${ov.two_sided === "long_edge" ? " selected" : ""}>${escapeHtml(t("opt_long_edge_short"))}</option>
        <option value="short_edge"${ov.two_sided === "short_edge" ? " selected" : ""}>${escapeHtml(t("opt_short_edge_short"))}</option>
      `;

      const globalStaple = state.settings.staple || "none";
      const inheritStapleLabel = globalStaple !== "none" ? ("★ " + stapleLabel(globalStaple)) : t("inherit_tray");
      const stapleHtml =
        `<option value="">${escapeHtml(inheritStapleLabel)}</option>` +
        stapleOpts.map((k) => `<option value="${k}"${ov.staple === k ? " selected" : ""}>${escapeHtml(stapleLabel(k))}</option>`).join("");

      const trayHtml =
        `<option value="">${escapeHtml(t("inherit_tray"))}</option>` +
        bins.map((b) => `<option value="${escapeAttr(b.name)}"${ov.tray === b.name ? " selected" : ""}>${escapeHtml(b.name)}</option>`).join("");

      tr.innerHTML = `
        <td class="col-num">${idx + 1}</td>
        <td class="col-chk"><input type="checkbox" class="bp-check row-check" ${item.checked ? "checked" : ""} /></td>
        <td class="col-prev">
          <button class="row-preview-btn" title="${escapeAttr(t("preview"))}">
            <svg viewBox="0 0 20 20" fill="none">
              <path d="M2.5 10s3-5 7.5-5 7.5 5 7.5 5-3 5-7.5 5-7.5-5-7.5-5Z" stroke="currentColor" stroke-width="1.5"/>
              <circle cx="10" cy="10" r="2.2" stroke="currentColor" stroke-width="1.5"/>
            </svg>
          </button>
        </td>
        <td class="col-file file-cell" title="${escapeAttr(item.path)}${item.error ? "\n⚠ " + escapeAttr(item.error) : ""}">
          <div class="file-cell-inner">
            <span class="file-badge ${badgeCls}">${badgeTxt}</span>
            <span class="file-name">${escapeHtml(item.name)}</span>
            ${driverPillHtml}
            ${hasAnyOverride && !dp ? '<span class="override-dot" title="Custom document settings"></span>' : ""}
          </div>
        </td>
        <td class="col-type">${escapeHtml(item.type || "")}</td>
        <td class="col-pages num">${pagesTxt}</td>
        <td class="col-color num">${colorTxt}</td>
        <td class="col-bw num">${bwTxt}</td>
        <td class="col-printer">
          <select class="cell-select cell-printer ${ov.printer ? "has-override" : ""}" title="${escapeAttr(effPrinter || "")}">${printerBaseOpts}</select>
        </td>
        <td class="col-duplex">
          <select class="cell-select cell-duplex ${ov.two_sided ? "has-override" : ""}">${duplexHtml}</select>
        </td>
        <td class="col-staple">
          <select class="cell-select cell-staple ${(ov.staple || globalStaple !== "none") ? "has-override" : ""}">${stapleHtml}</select>
        </td>
        <td class="col-copies">
          <input type="number" min="1" max="999" class="cell-input cell-copies ${ov.copies ? "has-override" : ""}"
                 placeholder="${state.settings.copies || 1}" value="${ov.copies || ""}" />
        </td>
        <td class="col-range">
          <input type="text" class="cell-input cell-range ${ov.page_range ? "has-override" : ""}"
                 placeholder="${escapeAttr(state.settings.page_range || "All")}" value="${escapeAttr(ov.page_range || "")}" />
        </td>
        <td class="col-tray">
          <select class="cell-select cell-tray ${ov.tray ? "has-override" : ""}">${trayHtml}</select>
        </td>
        <td class="col-size num">${escapeHtml(item.size_str || "")}</td>
        <td class="col-mod">${escapeHtml(item.modified_str || "")}</td>
        <td class="col-status">${buildRowStatusHtml(item)}</td>
      `;

      const pSel = tr.querySelector(".cell-printer");
      pSel.value = ov.printer || "";

      // Row Selection (Click / Ctrl+Click / Shift+Click)
      tr.addEventListener("click", (e) => {
        if (Date.now() < (state._justDraggedUntil || 0)) return;
        if (e.target.closest("input, select, button")) return;
        selectRowClick(item.id, e);
      });

      tr.querySelector(".row-preview-btn").addEventListener("click", (e) => {
        e.stopPropagation();
        openPreviewModal(item.id);
      });

      const dpBtn = tr.querySelector(".driver-pill");
      if (dpBtn) {
        dpBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          openItemPrinterProps([item.id]);
        });
      }

      tr.querySelector(".row-check").addEventListener("change", async (e) => {
        item.checked = e.target.checked;
        tr.classList.toggle("row-unchecked", !item.checked);
        const res = await api().toggle_item(item.id, item.checked);
        if (res && res.totals) {
          state.totals = res.totals;
          renderTotals();
        }
      });

      pSel.addEventListener("change", (e) => applyRowCellOverride(item.id, { printer: e.target.value }));
      tr.querySelector(".cell-duplex").addEventListener("change", (e) => applyRowCellOverride(item.id, { two_sided: e.target.value }));
      tr.querySelector(".cell-staple").addEventListener("change", (e) => applyRowCellOverride(item.id, { staple: e.target.value }));
      tr.querySelector(".cell-copies").addEventListener("change", (e) => {
        const raw = e.target.value.trim();
        const val = raw ? Math.max(1, parseInt(raw, 10) || 1) : "";
        applyRowCellOverride(item.id, { copies: val });
      });
      tr.querySelector(".cell-range").addEventListener("change", (e) => applyRowCellOverride(item.id, { page_range: e.target.value.trim() }));
      tr.querySelector(".cell-tray").addEventListener("change", (e) => applyRowCellOverride(item.id, { tray: e.target.value }));

      tr.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        if (!state.selectedIds.has(item.id)) {
          state.selectedIds.clear();
          state.selectedIds.add(item.id);
          state.lastAnchorId = item.id;
          updateRowSelectionClasses();
        }
        openContextMenu(e.clientX, e.clientY, item.id);
      });

      tr.addEventListener("dblclick", (e) => {
        if (e.target.closest("input, select, button")) return;
        openPreviewModal(item.id);
      });

      frag.appendChild(tr);
    });

    tbody.innerHTML = "";
    tbody.appendChild(frag);
    renderBulkBar();
    scheduleSidebarPreview(true);
  }

  // ── Context Menu (Single or Multi-File!) ──────────────────────────────────
  function openContextMenu(x, y, itemId) {
    state.ctxItemId = itemId;
    const count = state.selectedIds.size;
    $("ctxDocSettingsBtn").textContent =
      count > 1 ? t("ctx_doc_settings_multi", { count }) : t("ctx_doc_settings");
    $("ctxRemoveBtn").textContent =
      count > 1 ? t("ctx_remove_multi", { count }) : t("ctx_remove");
    $("ctxMergeBtn").classList.toggle("hidden", count < 2);
    $("ctxMergeSaveBtn").classList.toggle("hidden", count < 2);
    if (count >= 2) {
      $("ctxMergeBtn").textContent = t("ctx_merge_files_multi", { count });
      $("ctxMergeSaveBtn").textContent = t("ctx_merge_files_save", { count });
      $("ctxComposeBtn").textContent = t("ctx_compose_page_multi", { count });
    } else {
      $("ctxComposeBtn").textContent = t("ctx_compose_page");
    }

    const menu = $("rowContextMenu");
    menu.classList.remove("hidden");
    const mw = menu.offsetWidth;
    const mh = menu.offsetHeight;
    menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - mw - 8))}px`;
    menu.style.top = `${Math.max(44, Math.min(y, window.innerHeight - mh - 8))}px`;
  }

  function closeContextMenu() {
    $("rowContextMenu").classList.add("hidden");
    state.ctxItemId = null;
  }

  // ── Microsoft-Style Live Print Preview + Inline Sidebar Preview ───────────
  function renderStapleOverlayInto(ov, stapleKey) {
    if (!ov) return;
    ov.innerHTML = "";
    if (!stapleKey || stapleKey === "none") return;
    const addPin = (cls) => {
      const d = document.createElement("div");
      d.className = "staple-pin " + cls;
      ov.appendChild(d);
    };
    if (stapleKey === "top_left") addPin("tl");
    else if (stapleKey === "top_right") addPin("tr");
    else if (stapleKey === "dual_left") { addPin("dl1"); addPin("dl2"); }
    else if (stapleKey === "dual_right") { addPin("dr1"); addPin("dr2"); }
    else if (stapleKey === "dual_top") { addPin("dt1"); addPin("dt2"); }
    else if (stapleKey === "saddle") {
      const fold = document.createElement("div");
      fold.className = "staple-fold";
      ov.appendChild(fold);
      addPin("sd1");
      addPin("sd2");
    }
  }

  function renderStapleOverlay(stapleKey) {
    renderStapleOverlayInto($("pvStapleOverlay"), stapleKey);
  }

  function getSidebarPreviewTargetId() {
    if (state.lastAnchorId && state.selectedIds.has(state.lastAnchorId)) return state.lastAnchorId;
    if (state.selectedIds.size > 0) return Array.from(state.selectedIds)[0];
    if (state.queue.length > 0) return state.queue[0].id;
    return null;
  }

  function getSidebarPreviewSig(item, pageIdx) {
    if (!item) return "";
    const ov = item.overrides || {};
    const s = state.settings || {};
    return JSON.stringify([
      item.id,
      pageIdx,
      ov.staple ?? s.staple,
      ov.two_sided ?? s.two_sided,
      ov.paper_size ?? s.paper_size,
      ov.orientation ?? s.orientation,
      ov.color_mode ?? s.color_mode,
      ov.scaling ?? s.scaling,
      ov.page_scale_pct ?? s.page_scale_pct,
      ov.binding_edge ?? s.binding_edge,
      ov.gutter_mm ?? s.gutter_mm,
      ov.pages_per_sheet ?? s.pages_per_sheet,
      ov.page_range ?? s.page_range,
      ov.crop_box || null,
      ov.rotation || 0,
      ov.target_width_cm || null,
      ov.target_height_cm || null,
      ov.offset_x_cm || 0,
      ov.offset_y_cm || 0,
      s.watermark_enabled,
      s.watermark_text,
      s.header_footer_enabled,
    ]);
  }

  function scheduleSidebarPreview(forceRefresh = false) {
    clearTimeout(state.spv.timer);
    const targetId = getSidebarPreviewTargetId();
    if (!targetId) {
      state.spv.itemId = null;
      state.spv.pageIndex = 0;
      state.spv.lastSig = "";
      $("spvTitle").textContent = t("preview");
      $("btnSpvExpand").classList.add("hidden");
      $("spvSheet").classList.add("hidden");
      $("spvFooter").classList.add("hidden");
      $("spvLoading").classList.add("hidden");
      $("spvEmpty").textContent = t("spv_empty");
      $("spvEmpty").classList.remove("hidden");
      return;
    }

    const changedFile = targetId !== state.spv.itemId;
    if (changedFile) {
      state.spv.itemId = targetId;
      state.spv.pageIndex = 0;
    }
    const item = state.queue.find((x) => x.id === targetId);
    const sig = getSidebarPreviewSig(item, state.spv.pageIndex);
    if (!changedFile && sig === state.spv.lastSig) return;
    if (!changedFile && !forceRefresh && sig === state.spv.lastSig) return;

    state.spv.timer = setTimeout(() => refreshSidebarPreview(), 60);
  }

  async function refreshSidebarPreview() {
    const item = state.queue.find((x) => x.id === state.spv.itemId);
    if (!item) return;

    const sig = getSidebarPreviewSig(item, state.spv.pageIndex);
    state.spv.lastSig = sig;
    $("spvTitle").textContent = item.name;
    $("btnSpvExpand").classList.remove("hidden");
    $("spvEmpty").classList.add("hidden");
    $("spvLoading").classList.remove("hidden");

    const mySeq = ++state.spv.reqSeq;
    const res = await api().render_preview_page(item.id, state.spv.pageIndex, null);
    if (mySeq !== state.spv.reqSeq) return;
    $("spvLoading").classList.add("hidden");

    if (!res || !res.ok) {
      state.spv.lastSig = "";
      $("spvSheet").classList.add("hidden");
      $("spvFooter").classList.add("hidden");
      $("spvEmpty").textContent = (res && res.error) || "Cannot preview";
      $("spvEmpty").classList.remove("hidden");
      return;
    }

    state.spv.pageIndex = res.page_index;
    state.spv.totalPages = res.total_pages;
    state.spv.lastSig = getSidebarPreviewSig(item, res.page_index);

    const img = $("spvImage");
    const stage = $("spvStage");
    img.src = res.image;
    img.style.maxHeight = `${Math.max(84, stage.clientHeight - 16)}px`;
    img.style.maxWidth = `${Math.max(84, stage.clientWidth - 16)}px`;

    renderStapleOverlayInto($("spvStapleOverlay"), res.staple);
    $("spvSheet").classList.remove("hidden");
    $("spvFooter").classList.remove("hidden");
    $("spvPageLabel").textContent = `${res.page_index + 1} / ${res.total_pages}`;
    $("btnSpvPrev").disabled = res.page_index <= 0;
    $("btnSpvNext").disabled = res.page_index >= res.total_pages - 1;
  }

  function applyPreviewZoom() {
    const img = $("pvImage");
    const scroll = $("pvPaperScroll");
    if (state.pv.zoom === "fit") {
      const maxH = Math.max(260, scroll.clientHeight - 96);
      const maxW = Math.max(260, scroll.clientWidth - 64);
      img.style.maxHeight = `${maxH}px`;
      img.style.maxWidth = `${maxW}px`;
      img.style.width = "auto";
      $("pvZoomLabel").textContent = "Fit";
    } else {
      img.style.maxHeight = "none";
      img.style.maxWidth = "none";
      const baseW = state.pv.naturalW || 620;
      img.style.width = `${Math.round((baseW * state.pv.zoom) / 100)}px`;
      $("pvZoomLabel").textContent = `${state.pv.zoom}%`;
    }
  }

  function syncPreviewControls(item) {
    const ov = item.overrides || {};
    const effPrinter = ov.printer || state.settings.printer;
    $("pvFilename").textContent = item.name;

    const ids = state.pv.fileIds && state.pv.fileIds.length ? state.pv.fileIds : state.queue.map((x) => x.id);
    const idx = ids.indexOf(item.id);
    $("btnPvPrevFile").disabled = idx <= 0;
    $("btnPvNextFile").disabled = idx < 0 || idx >= ids.length - 1;

    fillPrinterSelect($("pv_printer"), ov.printer || "", [["", `${t("inherit_batch")} (${shortPrinterName(state.settings.printer)})`]]);
    fillStapleSelect($("pv_staple"), effPrinter, ov.staple || "", [["", t("inherit_batch")]]);
    fillTraySelect($("pv_tray"), effPrinter, t("inherit_batch"), ov.tray || "");
    const noteEl = $("pvTargetPrinterNote");
    if (noteEl) {
      noteEl.textContent = "🖨 " + t("pv_will_print_on", { printer: effPrinter || "-" });
      noteEl.title = effPrinter || "";
    }
    const dpRow = $("pvDriverStatusRow");
    const dpBadge = $("pvDriverBadge");
    if (dpRow && dpBadge) {
      const dp = item.driver_profile || null;
      if (dp) {
        dpBadge.textContent = `✓ 🖨 ${dp.label || "Custom"}`;
        dpBadge.title = (dp.printer || effPrinter || "") + (dp.label ? " · " + dp.label : "");
        dpRow.classList.remove("hidden");
      } else {
        dpRow.classList.add("hidden");
      }
    }

    $("pv_copies").value = ov.copies || "";
    $("pv_copies").placeholder = String(state.settings.copies || 1);
    $("pv_page_range").value = ov.page_range || "";
    $("pv_orientation").value = ov.orientation || "";
    const curRot = (((Number(ov.rotation) || 0) % 360) + 360) % 360;
    if ($("pvRotBadge")) $("pvRotBadge").textContent = `${curRot}°`;
    if ($("btnPvRotReset")) $("btnPvRotReset").disabled = curRot === 0;
    $("pv_two_sided").value = ov.two_sided || "";
    $("pv_color_mode").value = ov.color_mode || "";
    $("pv_pages_per_sheet").value = ov.pages_per_sheet || "";
    $("pv_paper_size").value = ov.paper_size || "";
    $("pv_scaling").value = ov.scaling || "";

    const effScale = Number(ov.page_scale_pct ?? state.settings.page_scale_pct ?? 100);
    $("pv_page_scale_pct").value = effScale;
    $("pvScalePctLabel").textContent = `${effScale}%`;
    document.querySelectorAll("#pvScalePresets .qpill").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.val) === effScale);
    });

    $("pv_binding_edge").value = ov.binding_edge || "";
    $("pv_gutter_mm").value = ov.gutter_mm ?? "";
    $("pv_gutter_mm").placeholder = String(state.settings.gutter_mm || 0) + " mm";

    const hasCrop = Boolean(ov.crop_box);
    $("btnPvResetCrop").classList.toggle("hidden", !hasCrop);
    $("btnPvToggleCrop").classList.toggle("active", state.pv.cropMode);
    $("btnPvBarCrop").classList.toggle("active", state.pv.cropMode);
    $("btnPvToggleSelect").classList.toggle("active", state.pv.selectMode && !state.pv.cropMode);
    $("btnPvBarSelect").classList.toggle("active", state.pv.selectMode && !state.pv.cropMode);

    state.pv.lockAspect = ov.lock_aspect !== undefined ? Boolean(ov.lock_aspect) : true;
    $("btnPvLockAspect").classList.toggle("active", state.pv.lockAspect);
    $("pv_offset_x_cm").value = ov.offset_x_cm !== undefined ? Number(ov.offset_x_cm).toFixed(1) : "0";
    $("pv_offset_y_cm").value = ov.offset_y_cm !== undefined ? Number(ov.offset_y_cm).toFixed(1) : "0";
    if (ov.target_width_cm) $("pv_width_cm").value = Number(ov.target_width_cm).toFixed(1);
    if (ov.target_height_cm) $("pv_height_cm").value = Number(ov.target_height_cm).toFixed(1);
  }

  function updateSelectBoxVisual() {
    const layer = $("pvSelectLayer");
    const box = $("pvSelectBox");
    if (!layer || !box) return;
    const show = state.pv.selectMode && !state.pv.cropMode;
    layer.classList.toggle("hidden", !show);
    if (!show) return;

    const r = state.pv.selectRect;
    box.style.left = `${(r.x0 * 100).toFixed(2)}%`;
    box.style.top = `${(r.y0 * 100).toFixed(2)}%`;
    box.style.width = `${((r.x1 - r.x0) * 100).toFixed(2)}%`;
    box.style.height = `${((r.y1 - r.y0) * 100).toFixed(2)}%`;

    const wCm = Math.max(0.5, (r.x1 - r.x0) * state.pv.paperWcm);
    const hCm = Math.max(0.5, (r.y1 - r.y0) * state.pv.paperHcm);
    $("pvSelectDimBadge").textContent = `${wCm.toFixed(1)} × ${hCm.toFixed(1)} cm`;
  }

  function setSelectToolActive(enabled) {
    state.pv.selectMode = Boolean(enabled);
    if (state.pv.selectMode && state.pv.cropMode) {
      exitCropMode(true);
    }
    $("btnPvToggleSelect").classList.toggle("active", state.pv.selectMode && !state.pv.cropMode);
    $("btnPvBarSelect").classList.toggle("active", state.pv.selectMode && !state.pv.cropMode);
    updateSelectBoxVisual();
  }

  function setupInteractiveSelectTransform() {
    const box = $("pvSelectBox");
    const layer = $("pvSelectLayer");
    if (!box || !layer) return;

    let mode = null; // "move" or handle ("nw","n","ne","e","se","s","sw","w")
    let startX = 0;
    let startY = 0;
    let orig = null;
    let moved = false;

    box.addEventListener("mousedown", (e) => {
      if (!state.pv.selectMode || state.pv.cropMode || e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      const h = e.target.closest(".sel-handle");
      mode = h ? h.dataset.handle : "move";
      startX = e.clientX;
      startY = e.clientY;
      orig = Object.assign({}, state.pv.selectRect);
      moved = false;
      box.classList.add("dragging");
    });

    window.addEventListener("mousemove", (e) => {
      if (!mode || !orig) return;
      const lr = layer.getBoundingClientRect();
      if (lr.width < 10 || lr.height < 10) return;
      const dx = (e.clientX - startX) / lr.width;
      const dy = (e.clientY - startY) / lr.height;
      if (!moved && Math.abs(e.clientX - startX) < 3 && Math.abs(e.clientY - startY) < 3) return;
      moved = true;

      const minNormW = 1.5 / Math.max(state.pv.paperWcm, 1);
      const minNormH = 1.5 / Math.max(state.pv.paperHcm, 1);
      let { x0, y0, x1, y1 } = orig;
      const origW = orig.x1 - orig.x0;
      const origH = orig.y1 - orig.y0;
      const origAspectCm = (origW * state.pv.paperWcm) / Math.max(origH * state.pv.paperHcm, 0.1);

      let snapV = false;
      let snapH = false;

      if (mode === "move") {
        x0 = orig.x0 + dx;
        y0 = orig.y0 + dy;
        x1 = x0 + origW;
        y1 = y0 + origH;

        // Gentle center snap guides (within 0.3 cm of usable center!)
        const cxCm = ((x0 + x1) / 2) * state.pv.paperWcm;
        const cyCm = ((y0 + y1) / 2) * state.pv.paperHcm;
        const [ucx, ucy] = state.pv.usableCenterCm;
        if (Math.abs(cxCm - ucx) < 0.35) {
          const shift = (ucx - cxCm) / state.pv.paperWcm;
          x0 += shift; x1 += shift;
          snapV = true;
        }
        if (Math.abs(cyCm - ucy) < 0.35) {
          const shift = (ucy - cyCm) / state.pv.paperHcm;
          y0 += shift; y1 += shift;
          snapH = true;
        }
      } else {
        const isCorner = mode.length === 2;
        if (mode.includes("w")) x0 = Math.min(x1 - minNormW, orig.x0 + dx);
        if (mode.includes("e")) x1 = Math.max(x0 + minNormW, orig.x1 + dx);
        if (mode.includes("n")) y0 = Math.min(y1 - minNormH, orig.y0 + dy);
        if (mode.includes("s")) y1 = Math.max(y0 + minNormH, orig.y1 + dy);

        // Maintain exact physical cm aspect ratio when dragging corners with Lock Aspect enabled
        if (isCorner && state.pv.lockAspect) {
          const newWcm = Math.max(1.5, (x1 - x0) * state.pv.paperWcm);
          const lockedHcm = newWcm / Math.max(origAspectCm, 0.05);
          const lockedNormH = lockedHcm / Math.max(state.pv.paperHcm, 1);
          if (mode.includes("n")) y0 = y1 - lockedNormH;
          else y1 = y0 + lockedNormH;
        }
      }

      $("pvSnapV").classList.toggle("hidden", !snapV);
      $("pvSnapH").classList.toggle("hidden", !snapH);
      state.pv.selectRect = { x0, y0, x1, y1 };
      updateSelectBoxVisual();

      // Update live sidebar W/H/X/Y cm inputs as user drags!
      const liveW = Math.max(1.0, (x1 - x0) * state.pv.paperWcm);
      const liveH = Math.max(1.0, (y1 - y0) * state.pv.paperHcm);
      const liveOx = ((x0 + x1) / 2) * state.pv.paperWcm - state.pv.usableCenterCm[0];
      const liveOy = ((y0 + y1) / 2) * state.pv.paperHcm - state.pv.usableCenterCm[1];
      $("pv_width_cm").value = liveW.toFixed(1);
      $("pv_height_cm").value = liveH.toFixed(1);
      $("pv_offset_x_cm").value = liveOx.toFixed(1);
      $("pv_offset_y_cm").value = liveOy.toFixed(1);
    });

    window.addEventListener("mouseup", async () => {
      if (!mode) return;
      const wasMode = mode;
      const didMove = moved;
      mode = null;
      orig = null;
      moved = false;
      box.classList.remove("dragging");
      $("pvSnapV").classList.add("hidden");
      $("pvSnapH").classList.add("hidden");

      if (!didMove || !state.pv.itemId) return;

      const r = state.pv.selectRect;
      const newW = Number(Math.max(1.0, (r.x1 - r.x0) * state.pv.paperWcm).toFixed(2));
      const newH = Number(Math.max(1.0, (r.y1 - r.y0) * state.pv.paperHcm).toFixed(2));
      const newOx = Number((((r.x0 + r.x1) / 2) * state.pv.paperWcm - state.pv.usableCenterCm[0]).toFixed(2));
      const newOy = Number((((r.y0 + r.y1) / 2) * state.pv.paperHcm - state.pv.usableCenterCm[1]).toFixed(2));

      const isEdgeStretch = wasMode !== "move" && wasMode.length === 1;
      const patch = {
        offset_x_cm: Math.abs(newOx) < 0.08 ? 0 : newOx,
        offset_y_cm: Math.abs(newOy) < 0.08 ? 0 : newOy,
      };
      if (wasMode !== "move") {
        patch.target_width_cm = newW;
        patch.target_height_cm = newH;
        patch.lock_aspect = isEdgeStretch ? false : state.pv.lockAspect;
      } else {
        // Keep current physical cm size fixed when user drags image on the page!
        const curItem = state.queue.find((x) => x.id === state.pv.itemId);
        if (curItem && !(curItem.overrides || {}).target_width_cm) {
          patch.target_width_cm = newW;
          patch.target_height_cm = newH;
          patch.lock_aspect = state.pv.lockAspect;
        }
      }

      capturePvUndoSnapshot([state.pv.itemId]);
      const res = await api().update_item_overrides(state.pv.itemId, patch);
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        const updated = state.queue.find((x) => x.id === state.pv.itemId);
        if (updated) syncPreviewControls(updated);
      }
      refreshPreviewImage();
    });
  }

  function renderGutterGuide(side, ratio) {
    const g = $("pvGutterGuide");
    if (!g) return;
    if (!side || side === "none" || !ratio || ratio <= 0.001 || state.pv.cropMode) {
      g.classList.add("hidden");
      return;
    }
    g.className = "pv-gutter-guide " + side;
    const pct = Math.min(35, Math.max(1.5, ratio * 100));
    if (side === "left" || side === "right") {
      g.style.width = `${pct}%`;
      g.style.height = "100%";
    } else {
      g.style.height = `${pct}%`;
      g.style.width = "100%";
    }
  }

  function _cloneOverridesMap(targetIds) {
    const snap = {};
    (targetIds || []).forEach((id) => {
      const it = state.queue.find((x) => x.id === id);
      if (it) snap[id] = JSON.parse(JSON.stringify(it.overrides || {}));
    });
    return snap;
  }

  function updatePvUndoButtons() {
    const btnUndo = $("btnPvBarUndo");
    const btnRedo = $("btnPvBarRedo");
    const canUndo = state.pv.cropMode
      ? state.pv.cropDragUndo.length > 0
      : state.pv.undoStack.length > 0;
    const canRedo = !state.pv.cropMode && state.pv.redoStack.length > 0;
    if (btnUndo) btnUndo.disabled = !canUndo;
    if (btnRedo) btnRedo.disabled = !canRedo;
  }

  function capturePvUndoSnapshot(targetIds) {
    const ids = (targetIds && targetIds.length ? targetIds : [state.pv.itemId]).filter(Boolean);
    if (!ids.length) return;
    state.pv.undoStack.push({
      ids,
      before: _cloneOverridesMap(ids),
    });
    if (state.pv.undoStack.length > 40) state.pv.undoStack.shift();
    state.pv.redoStack = [];
    updatePvUndoButtons();
  }

  async function performPvUndo() {
    if (!state.pv.open) return;
    if (state.pv.cropMode) {
      if (state.pv.cropDragUndo.length > 0) {
        state.pv.cropRect = state.pv.cropDragUndo.pop();
        updateCropBoxVisual();
        updatePvUndoButtons();
        showToast(state.lang === "ar" ? "↩ تم التراجع عن خطوة القص" : "↩ Undid crop adjustment", 1500);
      }
      return;
    }
    if (!state.pv.undoStack.length) {
      showToast(state.lang === "ar" ? "لا توجد خطوات سابقة للتراجع" : "Nothing to undo", 1400);
      return;
    }
    const entry = state.pv.undoStack.pop();
    const currentAfter = _cloneOverridesMap(entry.ids);
    state.pv.redoStack.push({ ids: entry.ids, before: currentAfter });
    updatePvUndoButtons();
    const res = await api().restore_items_overrides(entry.before);
    if (res) {
      state.queue = res.queue;
      state.totals = res.totals;
      renderTotals();
      renderQueue();
      const updated = state.queue.find((x) => x.id === state.pv.itemId);
      if (updated) syncPreviewControls(updated);
    }
    await refreshPreviewImage();
    showToast(state.lang === "ar" ? "↩ تم التراجع (Ctrl+Z)" : "↩ Undone (Ctrl+Z)", 1600);
  }

  async function performPvRedo() {
    if (!state.pv.open || state.pv.cropMode || !state.pv.redoStack.length) return;
    const entry = state.pv.redoStack.pop();
    const currentBefore = _cloneOverridesMap(entry.ids);
    state.pv.undoStack.push({ ids: entry.ids, before: currentBefore });
    updatePvUndoButtons();
    const res = await api().restore_items_overrides(entry.before);
    if (res) {
      state.queue = res.queue;
      state.totals = res.totals;
      renderTotals();
      renderQueue();
      const updated = state.queue.find((x) => x.id === state.pv.itemId);
      if (updated) syncPreviewControls(updated);
    }
    await refreshPreviewImage();
    showToast(state.lang === "ar" ? "↪ تم الإعادة (Ctrl+Y)" : "↪ Redone (Ctrl+Y)", 1600);
  }

  function rotateNormRectCW(rect, deltaCW) {
    if (!rect || typeof rect !== "object") return rect;
    const d = ((Number(deltaCW) || 0) % 360 + 360) % 360;
    let x0 = Number(rect.x0) || 0;
    let y0 = Number(rect.y0) || 0;
    let x1 = Number(rect.x1) || 1;
    let y1 = Number(rect.y1) || 1;
    if (d === 90) {
      [x0, y0, x1, y1] = [1 - y1, x0, 1 - y0, x1];
    } else if (d === 180) {
      [x0, y0, x1, y1] = [1 - x1, 1 - y1, 1 - x0, 1 - y0];
    } else if (d === 270) {
      [x0, y0, x1, y1] = [y0, 1 - x1, y1, 1 - x0];
    }
    const clamp01 = (v) => Number(Math.max(0, Math.min(1, v)).toFixed(4));
    return { x0: clamp01(x0), y0: clamp01(y0), x1: clamp01(x1), y1: clamp01(y1) };
  }

  function updateCropBoxVisual() {
    const r = state.pv.cropRect;
    const box = $("pvCropBox");
    if (!box) return;
    box.style.left = `${(r.x0 * 100).toFixed(2)}%`;
    box.style.top = `${(r.y0 * 100).toFixed(2)}%`;
    box.style.width = `${((r.x1 - r.x0) * 100).toFixed(2)}%`;
    box.style.height = `${((r.y1 - r.y0) * 100).toFixed(2)}%`;
    const badge = $("pvCropDimBadge");
    if (badge) {
      const wCm = Math.max(0.1, (r.x1 - r.x0) * (state.pv.paperWcm || 21.0));
      const hCm = Math.max(0.1, (r.y1 - r.y0) * (state.pv.paperHcm || 29.7));
      badge.textContent = `${wCm.toFixed(1)} × ${hCm.toFixed(1)} cm`;
    }
  }

  async function enterCropMode() {
    const item = state.queue.find((x) => x.id === state.pv.itemId);
    if (!item) return;
    state.pv.cropMode = true;
    state.pv.cropDragUndo = [];
    $("pvCropToolbar").classList.remove("hidden");
    $("pvSelectLayer").classList.add("hidden");
    $("btnPvToggleSelect").classList.remove("active");
    $("btnPvBarSelect").classList.remove("active");
    $("btnPvToggleCrop").classList.add("active");
    $("btnPvBarCrop").classList.add("active");

    // 1. First render the FULL uncropped source page so we know its EXACT content_box_norm on the sheet!
    await refreshPreviewImage();
    if (!state.pv.cropMode) return;

    const cb = state.pv.cropContentBox || { x0: 0, y0: 0, x1: 1, y1: 1 };
    const cw = Math.max(0.05, cb.x1 - cb.x0);
    const ch = Math.max(0.05, cb.y1 - cb.y0);
    const existing = (item.overrides || {}).crop_box;
    if (existing && typeof existing === "object") {
      // Map saved source-page normalized crop [0..1] -> exact visual paper-sheet coordinates!
      state.pv.cropRect = {
        x0: cb.x0 + Math.max(0, Math.min(0.95, Number(existing.x0) || 0)) * cw,
        y0: cb.y0 + Math.max(0, Math.min(0.95, Number(existing.y0) || 0)) * ch,
        x1: cb.x0 + Math.max(0.05, Math.min(1, Number(existing.x1) || 1)) * cw,
        y1: cb.y0 + Math.max(0.05, Math.min(1, Number(existing.y1) || 1)) * ch,
      };
    } else {
      // Clean inset strictly inside the actual uncropped content area!
      state.pv.cropRect = {
        x0: cb.x0 + cw * 0.05,
        y0: cb.y0 + ch * 0.05,
        x1: cb.x0 + cw * 0.95,
        y1: cb.y0 + ch * 0.95,
      };
    }
    $("pvCropLayer").classList.remove("hidden");
    updateCropBoxVisual();
    updatePvUndoButtons();
  }

  async function exitCropMode(refresh = true) {
    if (!state.pv.cropMode) return;
    state.pv.cropMode = false;
    state.pv.cropDragUndo = [];
    $("pvCropToolbar").classList.add("hidden");
    $("pvCropLayer").classList.add("hidden");
    $("btnPvToggleCrop").classList.remove("active");
    $("btnPvBarCrop").classList.remove("active");
    $("btnPvToggleSelect").classList.toggle("active", state.pv.selectMode);
    $("btnPvBarSelect").classList.toggle("active", state.pv.selectMode);
    updatePvUndoButtons();
    if (refresh) await refreshPreviewImage();
    updateSelectBoxVisual();
  }

  async function applyCurrentCrop() {
    if (!state.pv.itemId) return;
    const r = state.pv.cropRect;
    const cb = state.pv.cropContentBox || { x0: 0, y0: 0, x1: 1, y1: 1 };
    const cw = Math.max(0.02, cb.x1 - cb.x0);
    const ch = Math.max(0.02, cb.y1 - cb.y0);

    // Map visual paper-sheet crop box -> EXACT source-page normalized coordinates [0..1]!
    const clamp01 = (v) => Math.max(0, Math.min(1, v));
    let sx0 = clamp01((r.x0 - cb.x0) / cw);
    let sy0 = clamp01((r.y0 - cb.y0) / ch);
    let sx1 = clamp01((r.x1 - cb.x0) / cw);
    let sy1 = clamp01((r.y1 - cb.y0) / ch);
    if (sx1 - sx0 < 0.05) sx1 = Math.min(1, sx0 + 0.05);
    if (sy1 - sy0 < 0.05) sy1 = Math.min(1, sy0 + 0.05);

    const cropVal =
      sx0 <= 0.005 && sy0 <= 0.005 && sx1 >= 0.995 && sy1 >= 0.995
        ? ""
        : {
            x0: Number(sx0.toFixed(4)),
            y0: Number(sy0.toFixed(4)),
            x1: Number(sx1.toFixed(4)),
            y1: Number(sy1.toFixed(4)),
          };

    const patch = {
      crop_box: cropVal,
      target_width_cm: "",
      target_height_cm: "",
      offset_x_cm: "",
      offset_y_cm: "",
      lock_aspect: true,
    };

    // Crop ALWAYS applies strictly to the current image/file being cropped (never overwrites other selected photos!)
    const targets = [state.pv.itemId];
    capturePvUndoSnapshot(targets);

    state.pv.cropMode = false;
    state.pv.cropDragUndo = [];
    $("pvCropToolbar").classList.add("hidden");
    $("pvCropLayer").classList.add("hidden");
    $("btnPvToggleCrop").classList.remove("active");
    $("btnPvBarCrop").classList.remove("active");
    const res = await api().update_items_overrides_bulk(targets, patch);
    if (res) {
      state.queue = res.queue;
      state.totals = res.totals;
      renderTotals();
      renderQueue();
      const updated = state.queue.find((x) => x.id === state.pv.itemId);
      if (updated) syncPreviewControls(updated);
    }
    updatePvUndoButtons();
    await refreshPreviewImage();
  }

  function setupInteractiveCropDrag() {
    const box = $("pvCropBox");
    const layer = $("pvCropLayer");
    if (!box || !layer) return;

    let mode = null; // "move" or handle name ("nw","n","ne","e","se","s","sw","w")
    let startX = 0;
    let startY = 0;
    let orig = null;
    let dragged = false;

    box.addEventListener("mousedown", (e) => {
      if (!state.pv.cropMode || e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      const h = e.target.closest(".crop-handle");
      mode = h ? h.dataset.handle : "move";
      startX = e.clientX;
      startY = e.clientY;
      orig = Object.assign({}, state.pv.cropRect);
      dragged = false;
    });

    window.addEventListener("mousemove", (e) => {
      if (!mode || !orig) return;
      const lr = layer.getBoundingClientRect();
      if (lr.width < 10 || lr.height < 10) return;
      const dx = (e.clientX - startX) / lr.width;
      const dy = (e.clientY - startY) / lr.height;
      if (!dragged && (Math.abs(e.clientX - startX) > 2 || Math.abs(e.clientY - startY) > 2)) {
        dragged = true;
        state.pv.cropDragUndo.push(Object.assign({}, orig));
        if (state.pv.cropDragUndo.length > 30) state.pv.cropDragUndo.shift();
        updatePvUndoButtons();
      }

      const cb = state.pv.cropContentBox || { x0: 0, y0: 0, x1: 1, y1: 1 };
      const cw = Math.max(0.05, cb.x1 - cb.x0);
      const ch = Math.max(0.05, cb.y1 - cb.y0);
      const minW = Math.max(0.03, cw * 0.06);
      const minH = Math.max(0.03, ch * 0.06);
      let { x0, y0, x1, y1 } = orig;

      if (mode === "move") {
        const w = x1 - x0;
        const h = y1 - y0;
        x0 = Math.max(cb.x0, Math.min(cb.x1 - w, x0 + dx));
        y0 = Math.max(cb.y0, Math.min(cb.y1 - h, y0 + dy));
        x1 = x0 + w;
        y1 = y0 + h;
      } else {
        if (mode.includes("w")) x0 = Math.max(cb.x0, Math.min(x1 - minW, x0 + dx));
        if (mode.includes("e")) x1 = Math.min(cb.x1, Math.max(x0 + minW, x1 + dx));
        if (mode.includes("n")) y0 = Math.max(cb.y0, Math.min(y1 - minH, y0 + dy));
        if (mode.includes("s")) y1 = Math.min(cb.y1, Math.max(y0 + minH, y1 + dy));
      }
      state.pv.cropRect = { x0, y0, x1, y1 };
      updateCropBoxVisual();
    });

    window.addEventListener("mouseup", () => {
      mode = null;
      orig = null;
      dragged = false;
    });
  }

  async function refreshPreviewImage() {
    if (!state.pv.open || !state.pv.itemId) return;
    const mySeq = ++state.pv.reqSeq;
    $("pvLoading").classList.remove("hidden");
    $("pvError").classList.add("hidden");

    const res = await api().render_preview_page(state.pv.itemId, state.pv.pageIndex, null, state.pv.cropMode);
    if (mySeq !== state.pv.reqSeq) return;
    $("pvLoading").classList.add("hidden");

    if (!res || !res.ok) {
      $("pvError").textContent = (res && res.error) || "Cannot preview this document";
      $("pvError").classList.remove("hidden");
      return;
    }

    state.pv.pageIndex = res.page_index;
    state.pv.totalPages = res.total_pages;
    state.pv.naturalW = Math.min(720, res.width || 620);
    state.pv.paperWcm = res.paper_w_cm || 21.0;
    state.pv.paperHcm = res.paper_h_cm || 29.7;
    state.pv.contentWcm = res.content_w_cm || state.pv.paperWcm;
    state.pv.contentHcm = res.content_h_cm || state.pv.paperHcm;
    state.pv.usableCenterCm = res.usable_center_cm || [state.pv.paperWcm / 2, state.pv.paperHcm / 2];
    if (res.content_box_norm) {
      state.pv.selectRect = Object.assign({}, res.content_box_norm);
      if (state.pv.cropMode) {
        state.pv.cropContentBox = Object.assign({}, res.content_box_norm);
      }
    }

    $("pvPaperCmLabel").textContent = `${state.pv.paperWcm.toFixed(1)} × ${state.pv.paperHcm.toFixed(1)} cm`;
    $("pv_width_cm").value = state.pv.contentWcm.toFixed(1);
    $("pv_height_cm").value = state.pv.contentHcm.toFixed(1);

    $("pvImage").src = res.image;
    $("pvPageInput").value = res.page_index + 1;
    $("pvPageInput").max = res.total_pages;
    $("pvPageTotal").textContent = res.total_pages;
    $("btnPvPrevPage").disabled = res.page_index <= 0;
    $("btnPvNextPage").disabled = res.page_index >= res.total_pages - 1;
    $("pvSheetsSummary").textContent = t("pv_total_sheets", { sheets: res.sheets, pages: res.total_pages });

    renderStapleOverlay(res.staple);
    renderGutterGuide(res.gutter_side, res.gutter_ratio);
    applyPreviewZoom();
    updateSelectBoxVisual();
    if (state.pv.cropMode) updateCropBoxVisual();
  }

  function renderPreviewFileStrip() {
    const ids = (state.pv.fileIds || []).filter((id) => state.queue.some((q) => q.id === id));
    state.pv.fileIds = ids;
    const strip = $("pvFileStrip");
    const counter = $("pvFileCounter");
    const printAllBtn = $("btnPvPrintSelected");
    const applyAllRow = $("pvApplyAllRow");
    const curIdx = ids.indexOf(state.pv.itemId);

    $("btnPvPrevFile").disabled = curIdx <= 0;
    $("btnPvNextFile").disabled = curIdx < 0 || curIdx >= ids.length - 1;

    if (ids.length <= 1) {
      strip.classList.add("hidden");
      counter.classList.add("hidden");
      printAllBtn.classList.add("hidden");
      if (applyAllRow) applyAllRow.classList.add("hidden");
      return;
    }

    counter.textContent = `${curIdx + 1}/${ids.length}`;
    counter.classList.remove("hidden");
    printAllBtn.textContent = t("pv_print_selected", { count: ids.length });
    printAllBtn.classList.remove("hidden");
    if (applyAllRow) {
      applyAllRow.classList.remove("hidden");
      $("pvApplyAllChk").checked = Boolean(state.pv.applyToAll);
      $("pvApplyAllLabel").textContent = t("pv_apply_all_selected", { count: ids.length });
    }

    $("pvStripLabel").textContent = state.pv.fromSelection
      ? t("pv_selected_files", { count: ids.length })
      : t("pv_all_files", { count: ids.length });

    const tabs = $("pvStripTabs");
    tabs.innerHTML = "";
    ids.forEach((id, i) => {
      const it = state.queue.find((x) => x.id === id);
      if (!it) return;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pv-strip-tab" + (id === state.pv.itemId ? " active" : "");
      btn.dataset.id = id;
      btn.title = it.name;
      const pgTxt = it.pages ? `${it.pages}p` : "";
      btn.innerHTML = `<span class="pv-tab-idx">${i + 1}</span><span class="pv-tab-name">${escapeHtml(it.name)}</span>${pgTxt ? `<span class="pv-tab-pg">${pgTxt}</span>` : ""}`;
      btn.addEventListener("click", () => {
        if (id !== state.pv.itemId) openPreviewModal(id, 0, state.pv.fileIds, state.pv.fromSelection);
      });
      tabs.appendChild(btn);
    });
    strip.classList.remove("hidden");
    const activeTab = tabs.querySelector(".pv-strip-tab.active");
    if (activeTab) activeTab.scrollIntoView({ behavior: "smooth", inline: "nearest", block: "nearest" });
  }

  function openPreviewModal(itemId, initialPage = 0, scopeIds = null, fromSelection = null) {
    let ids;
    let isFromSel = fromSelection;
    if (Array.isArray(scopeIds) && scopeIds.length > 0) {
      ids = scopeIds.filter((id) => state.queue.some((q) => q.id === id));
      if (isFromSel === null) isFromSel = ids.length < state.queue.length;
    } else {
      const selOrdered = getOrderedSelectedIds();
      if (selOrdered.length > 1 && (!itemId || selOrdered.includes(itemId))) {
        ids = selOrdered;
        isFromSel = true;
      } else {
        ids = state.queue.map((x) => x.id);
        isFromSel = false;
      }
    }

    const chosenId = (itemId && ids.includes(itemId)) ? itemId : (ids[0] || (state.queue[0] && state.queue[0].id));
    const item = state.queue.find((x) => x.id === chosenId);
    if (!item) return;

    const wasOpen = state.pv.open;
    state.pv.open = true;
    state.pv.itemId = item.id;
    state.pv.fileIds = ids.length ? ids : [item.id];
    state.pv.fromSelection = Boolean(isFromSel);
    // When opening Preview freshly from a multi-selection, default Apply-to-All ON!
    if (!wasOpen) {
      state.pv.applyToAll = Boolean(isFromSel && state.pv.fileIds.length > 1);
    }
    state.pv.pageIndex = Math.max(0, Number(initialPage) || 0);
    state.pv.zoom = "fit";
    state.pv.cropMode = false;
    $("pvCropToolbar").classList.add("hidden");
    $("pvCropLayer").classList.add("hidden");
    // Instant visual handoff if sidebar preview already rendered this exact item & page!
    const spvImg = $("spvImage");
    if (state.spv.itemId === item.id && state.spv.pageIndex === state.pv.pageIndex && spvImg && spvImg.src) {
      $("pvImage").src = spvImg.src;
    }
    syncPreviewControls(item);
    renderPreviewFileStrip();
    $("previewModal").classList.remove("hidden");
    refreshPreviewImage();
  }

  function closePreviewModal() {
    state.pv.open = false;
    state.pv.cropMode = false;
    $("pvCropToolbar").classList.add("hidden");
    $("pvCropLayer").classList.add("hidden");
    $("previewModal").classList.add("hidden");
  }

  function bindPreviewEvents() {
    const pvFields = [
      ["pv_printer", "printer", "value"],
      ["pv_copies", "copies", "number_opt"],
      ["pv_page_range", "page_range", "value"],
      ["pv_orientation", "orientation", "value"],
      ["pv_two_sided", "two_sided", "value"],
      ["pv_staple", "staple", "value"],
      ["pv_color_mode", "color_mode", "value"],
      ["pv_pages_per_sheet", "pages_per_sheet", "number_opt"],
      ["pv_tray", "tray", "value"],
      ["pv_paper_size", "paper_size", "value"],
      ["pv_scaling", "scaling", "value"],
      ["pv_binding_edge", "binding_edge", "value"],
      ["pv_gutter_mm", "gutter_mm", "number_zero"],
    ];

    const getPvTargetIds = () => {
      if (state.pv.applyToAll && state.pv.fileIds && state.pv.fileIds.length > 1) {
        return [...state.pv.fileIds];
      }
      return state.pv.itemId ? [state.pv.itemId] : [];
    };

    const collectLivePvOverrides = () => {
      // Every <select> in Preview already saves immediately on `change` (and we await `pendingSave`).
      // Only flush the 3 typed text/number inputs here so DOM <select> defaults can NEVER overwrite
      // per-file printer/tray/paper settings captured by Printer Properties!
      const patch = {};
      const typedFields = [
        ["pv_copies", "copies", "number_opt"],
        ["pv_page_range", "page_range", "value"],
        ["pv_gutter_mm", "gutter_mm", "number_zero"],
      ];
      typedFields.forEach(([elId, key, kind]) => {
        const el = $(elId);
        if (!el) return;
        let val = el.value;
        if (kind === "number_opt") {
          val = val.trim() ? Math.max(1, parseInt(val, 10) || 1) : "";
        } else if (kind === "number_zero") {
          val = val.trim() !== "" ? Math.max(0, Math.min(40, Number(val) || 0)) : "";
        } else {
          val = val.trim();
        }
        patch[key] = val;
      });
      return patch;
    };

    if ($("pvApplyAllChk")) {
      $("pvApplyAllChk").addEventListener("change", (e) => {
        state.pv.applyToAll = Boolean(e.target.checked);
      });
    }

    $("btnPvPrinterProps").addEventListener("click", async () => {
      if (!state.pv.itemId) return;
      const effPrinter = $("pv_printer").value || state.settings.printer || $("printerSelect").value;
      if (!effPrinter) return;
      const targets = getPvTargetIds();
      if (!targets.length) return;
      const res = await api().open_item_printer_settings(targets, effPrinter);
      if (res && res.ok && res.accepted) {
        if (res.queue) state.queue = res.queue;
        if (res.totals) state.totals = res.totals;
        renderTotals();
        renderQueue();
        const updated = state.queue.find((x) => x.id === state.pv.itemId);
        if (updated) syncPreviewControls(updated);
        refreshPreviewImage();
        const lbl = (res.driver_profile && res.driver_profile.label) || "Custom";
        showToast(t("toast_item_driver_saved", { count: targets.length, label: lbl }), 3200);
      } else if (res && !res.ok && res.error) {
        showToast(res.error, 4000);
      }
    });

    if ($("btnPvClearDriver")) {
      $("btnPvClearDriver").addEventListener("click", async () => {
        const targets = getPvTargetIds();
        if (!targets.length) return;
        const res = await api().clear_item_printer_settings(targets);
        if (res && res.ok) {
          if (res.queue) state.queue = res.queue;
          if (res.totals) state.totals = res.totals;
          renderTotals();
          renderQueue();
          const updated = state.queue.find((x) => x.id === state.pv.itemId);
          if (updated) syncPreviewControls(updated);
          showToast(t("toast_item_driver_cleared"), 2400);
        }
      });
    }

    pvFields.forEach(([elId, key, kind]) => {
      $(elId).addEventListener("change", async (e) => {
        if (!state.pv.itemId) return;
        let val = e.target.value;
        if (kind === "number_opt") {
          val = val.trim() ? Math.max(1, parseInt(val, 10) || 1) : "";
        } else if (kind === "number_zero") {
          val = val.trim() !== "" ? Math.max(0, Math.min(40, Number(val) || 0)) : "";
        } else {
          val = val.trim();
        }
        const patch = { [key]: val };
        // If user picks a book binding side in preview and gutter is 0, default gutter to 12mm for instant feedback!
        if (key === "binding_edge" && val && val !== "none") {
          const curItem = state.queue.find((x) => x.id === state.pv.itemId);
          const curGutter = Number((curItem && curItem.overrides && curItem.overrides.gutter_mm) ?? state.settings.gutter_mm ?? 0);
          if (curGutter <= 0) {
            patch.gutter_mm = 12;
            $("pv_gutter_mm").value = 12;
          }
        }
        const targets = getPvTargetIds();
        capturePvUndoSnapshot(targets);
        const saveTask = api().update_items_overrides_bulk(targets, patch);
        state.pv.pendingSave = saveTask;
        const res = await saveTask;
        if (res) {
          state.queue = res.queue;
          state.totals = res.totals;
          renderTotals();
          renderQueue();
          const updatedItem = state.queue.find((x) => x.id === state.pv.itemId);
          if (updatedItem) syncPreviewControls(updatedItem);
          state.pv.pageIndex = 0;
          refreshPreviewImage();
          if (targets.length > 1) {
            showToast(t("toast_applied_multi", { count: targets.length }), 2200);
          }
        }
      });
    });

    // Live Page Scale / Shrink (%) slider & preset pills inside Preview
    const applyPvScalePct = async (pct) => {
      if (!state.pv.itemId) return;
      const clamped = Math.max(50, Math.min(150, Math.round(Number(pct) || 100)));
      $("pv_page_scale_pct").value = clamped;
      $("pvScalePctLabel").textContent = `${clamped}%`;
      document.querySelectorAll("#pvScalePresets .qpill").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.val) === clamped);
      });
      const targets = getPvTargetIds();
      capturePvUndoSnapshot(targets);
      const res = await api().update_items_overrides_bulk(targets, { page_scale_pct: clamped });
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        refreshPreviewImage();
      }
    };
    $("pv_page_scale_pct").addEventListener("input", (e) => {
      $("pvScalePctLabel").textContent = `${e.target.value}%`;
    });
    $("pv_page_scale_pct").addEventListener("change", (e) => applyPvScalePct(e.target.value));
    $("pvScalePresets").addEventListener("click", (e) => {
      const btn = e.target.closest(".qpill");
      if (btn) applyPvScalePct(btn.dataset.val);
    });

    // Select & Move Tool + Exact CM Size / Offset controls inside Preview
    const commitTransformPatch = async (patch) => {
      if (!state.pv.itemId) return;
      capturePvUndoSnapshot([state.pv.itemId]);
      const res = await api().update_item_overrides(state.pv.itemId, patch);
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        const updated = state.queue.find((x) => x.id === state.pv.itemId);
        if (updated) syncPreviewControls(updated);
      }
      refreshPreviewImage();
    };

    const toggleSelectTool = () => setSelectToolActive(!state.pv.selectMode || state.pv.cropMode);
    $("btnPvToggleSelect").addEventListener("click", toggleSelectTool);
    $("btnPvBarSelect").addEventListener("click", toggleSelectTool);

    $("btnPvLockAspect").addEventListener("click", () => {
      state.pv.lockAspect = !state.pv.lockAspect;
      $("btnPvLockAspect").classList.toggle("active", state.pv.lockAspect);
      commitTransformPatch({ lock_aspect: state.pv.lockAspect });
    });

    $("pv_width_cm").addEventListener("change", (e) => {
      const w = parseFloat(e.target.value);
      if (!w || w <= 0) return;
      const clampedW = Math.max(1, Math.min(50, w));
      if (state.pv.lockAspect) {
        const aspect = state.pv.contentWcm / Math.max(state.pv.contentHcm, 0.1);
        const h = Number((clampedW / Math.max(aspect, 0.05)).toFixed(2));
        commitTransformPatch({ target_width_cm: clampedW, target_height_cm: h, lock_aspect: true });
      } else {
        commitTransformPatch({ target_width_cm: clampedW, target_height_cm: state.pv.contentHcm, lock_aspect: false });
      }
    });

    $("pv_height_cm").addEventListener("change", (e) => {
      const h = parseFloat(e.target.value);
      if (!h || h <= 0) return;
      const clampedH = Math.max(1, Math.min(50, h));
      if (state.pv.lockAspect) {
        const aspect = state.pv.contentWcm / Math.max(state.pv.contentHcm, 0.1);
        const w = Number((clampedH * aspect).toFixed(2));
        commitTransformPatch({ target_width_cm: w, target_height_cm: clampedH, lock_aspect: true });
      } else {
        commitTransformPatch({ target_width_cm: state.pv.contentWcm, target_height_cm: clampedH, lock_aspect: false });
      }
    });

    $("pvCmPresets").addEventListener("click", (e) => {
      const btn = e.target.closest(".qpill");
      if (!btn) return;
      const w = parseFloat(btn.dataset.w);
      const h = parseFloat(btn.dataset.h);
      if (w > 0 && h > 0) {
        commitTransformPatch({ target_width_cm: w, target_height_cm: h, lock_aspect: false });
      }
    });

    $("pv_offset_x_cm").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value) || 0;
      commitTransformPatch({ offset_x_cm: Math.max(-30, Math.min(30, v)) });
    });
    $("pv_offset_y_cm").addEventListener("change", (e) => {
      const v = parseFloat(e.target.value) || 0;
      commitTransformPatch({ offset_y_cm: Math.max(-30, Math.min(30, v)) });
    });

    $("btnPvCenterPos").addEventListener("click", () => {
      commitTransformPatch({ offset_x_cm: 0, offset_y_cm: 0 });
    });
    $("btnPvResetTransform").addEventListener("click", () => {
      commitTransformPatch({
        target_width_cm: "",
        target_height_cm: "",
        offset_x_cm: "",
        offset_y_cm: "",
        lock_aspect: true,
        page_scale_pct: "",
      });
    });

    // Quick Crop buttons inside Preview
    const toggleCrop = () => {
      if (state.pv.cropMode) exitCropMode(true);
      else enterCropMode();
    };
    $("btnPvToggleCrop").addEventListener("click", toggleCrop);
    $("btnPvBarCrop").addEventListener("click", toggleCrop);
    $("btnPvApplyCrop").addEventListener("click", applyCurrentCrop);
    $("btnPvCancelCrop").addEventListener("click", () => exitCropMode(true));
    $("btnPvResetCrop").addEventListener("click", async () => {
      if (!state.pv.itemId) return;
      // Reset Crop strictly on the current image/file only
      const targets = [state.pv.itemId];
      capturePvUndoSnapshot(targets);
      await exitCropMode(false);
      const res = await api().update_items_overrides_bulk(targets, {
        crop_box: "",
        target_width_cm: "",
        target_height_cm: "",
        offset_x_cm: "",
        offset_y_cm: "",
        lock_aspect: true,
      });
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        const updated = state.queue.find((x) => x.id === state.pv.itemId);
        if (updated) syncPreviewControls(updated);
      }
      refreshPreviewImage();
    });

    // Live Rotate Controls inside Preview (sidebar + floating bar + keyboard R / Shift+R)
    // Applies strictly to the current image/file being viewed (never rotates unrelated selected photos!)
    const applyPreviewRotation = async (deltaOrReset) => {
      if (!state.pv.itemId) return;
      const targets = [state.pv.itemId];
      capturePvUndoSnapshot(targets);

      const nextOverridesById = {};
      let activeDelta = 0;
      targets.forEach((id) => {
        const it = state.queue.find((x) => x.id === id);
        if (!it) return;
        const ov = JSON.parse(JSON.stringify(it.overrides || {}));
        const curRot = (((Number(ov.rotation) || 0) % 360) + 360) % 360;
        const newRot = deltaOrReset === "reset" ? 0 : (((curRot + Number(deltaOrReset)) % 360) + 360) % 360;
        const delta = (((newRot - curRot) % 360) + 360) % 360;
        if (id === state.pv.itemId) activeDelta = delta;

        if (newRot === 0) delete ov.rotation;
        else ov.rotation = newRot;

        // Keep any existing crop_box locked to the exact same visual region after rotation!
        if (ov.crop_box && typeof ov.crop_box === "object" && delta !== 0) {
          ov.crop_box = rotateNormRectCW(ov.crop_box, delta);
        }
        // Swap custom cm width & height if rotated by 90° or 270° so image never squashes
        if ((delta === 90 || delta === 270) && ov.target_width_cm && ov.target_height_cm) {
          const oldW = ov.target_width_cm;
          ov.target_width_cm = ov.target_height_cm;
          ov.target_height_cm = oldW;
        }
        nextOverridesById[id] = ov;
      });

      // If rotating while Crop Mode is open, rotate the live crop frame smoothly too!
      if (state.pv.cropMode && activeDelta !== 0) {
        state.pv.cropRect = rotateNormRectCW(state.pv.cropRect, activeDelta);
      }

      const saveTask = api().restore_items_overrides(nextOverridesById);
      state.pv.pendingSave = saveTask;
      const res = await saveTask;
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        const updated = state.queue.find((x) => x.id === state.pv.itemId);
        if (updated) syncPreviewControls(updated);
      }
      await refreshPreviewImage();
    };
    if ($("btnPvRotCCW")) $("btnPvRotCCW").addEventListener("click", () => applyPreviewRotation(-90));
    if ($("btnPvRotCW")) $("btnPvRotCW").addEventListener("click", () => applyPreviewRotation(90));
    if ($("btnPvRot180")) $("btnPvRot180").addEventListener("click", () => applyPreviewRotation(180));
    if ($("btnPvRotReset")) $("btnPvRotReset").addEventListener("click", () => applyPreviewRotation("reset"));
    if ($("btnPvBarRotCCW")) $("btnPvBarRotCCW").addEventListener("click", () => applyPreviewRotation(-90));
    if ($("btnPvBarRotCW")) $("btnPvBarRotCW").addEventListener("click", () => applyPreviewRotation(90));

    // Dedicated Rotate Page / Sheet button (flips sheet Portrait <-> Landscape without touching image rotation!)
    const togglePreviewSheetOrientation = async () => {
      if (!state.pv.itemId) return;
      const it = state.queue.find((x) => x.id === state.pv.itemId);
      if (!it) return;
      capturePvUndoSnapshot([state.pv.itemId]);
      const ov = JSON.parse(JSON.stringify(it.overrides || {}));
      const isCurLand = (state.pv.paperWcm || 21.0) > (state.pv.paperHcm || 29.7) + 0.05;
      ov.orientation = isCurLand ? "portrait" : "landscape";
      const saveTask = api().restore_items_overrides({ [state.pv.itemId]: ov });
      state.pv.pendingSave = saveTask;
      const res = await saveTask;
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        const updated = state.queue.find((x) => x.id === state.pv.itemId);
        if (updated) syncPreviewControls(updated);
      }
      await refreshPreviewImage();
    };
    if ($("btnPvRotateSheet")) $("btnPvRotateSheet").addEventListener("click", togglePreviewSheetOrientation);
    if ($("btnPvBarRotSheet")) $("btnPvBarRotSheet").addEventListener("click", togglePreviewSheetOrientation);
    if ($("btnPvBarUndo")) $("btnPvBarUndo").addEventListener("click", performPvUndo);
    if ($("btnPvBarRedo")) $("btnPvBarRedo").addEventListener("click", performPvRedo);
    setupInteractiveSelectTransform();
    setupInteractiveCropDrag();

    $("btnClosePreview").addEventListener("click", closePreviewModal);
    $("btnPvDone").addEventListener("click", closePreviewModal);
    $("previewModal").addEventListener("click", (e) => {
      if (e.target === $("previewModal")) closePreviewModal();
    });

    $("btnPvPrevFile").addEventListener("click", () => {
      const ids = state.pv.fileIds && state.pv.fileIds.length ? state.pv.fileIds : state.queue.map((x) => x.id);
      const idx = ids.indexOf(state.pv.itemId);
      if (idx > 0) openPreviewModal(ids[idx - 1], 0, ids, state.pv.fromSelection);
    });
    $("btnPvNextFile").addEventListener("click", () => {
      const ids = state.pv.fileIds && state.pv.fileIds.length ? state.pv.fileIds : state.queue.map((x) => x.id);
      const idx = ids.indexOf(state.pv.itemId);
      if (idx >= 0 && idx < ids.length - 1) openPreviewModal(ids[idx + 1], 0, ids, state.pv.fromSelection);
    });

    $("btnPvComposeSelected").addEventListener("click", () => {
      const ids = state.pv.fileIds && state.pv.fileIds.length ? [...state.pv.fileIds] : [state.pv.itemId];
      closePreviewModal();
      openComposeModal(ids);
    });
    $("btnPvMergeSelected").addEventListener("click", () => {
      const ids = state.pv.fileIds && state.pv.fileIds.length ? [...state.pv.fileIds] : [];
      closePreviewModal();
      mergeFilesAction(ids);
    });

    $("btnPvPrevPage").addEventListener("click", () => {
      if (state.pv.pageIndex > 0) {
        state.pv.pageIndex--;
        refreshPreviewImage();
      }
    });
    $("btnPvNextPage").addEventListener("click", () => {
      if (state.pv.pageIndex < state.pv.totalPages - 1) {
        state.pv.pageIndex++;
        refreshPreviewImage();
      }
    });
    $("pvPageInput").addEventListener("change", (e) => {
      const p = Math.max(1, Math.min(state.pv.totalPages, parseInt(e.target.value, 10) || 1));
      state.pv.pageIndex = p - 1;
      refreshPreviewImage();
    });

    $("btnPvZoomOut").addEventListener("click", () => {
      const cur = state.pv.zoom === "fit" ? 100 : state.pv.zoom;
      state.pv.zoom = Math.max(40, cur - 20);
      applyPreviewZoom();
    });
    $("btnPvZoomIn").addEventListener("click", () => {
      const cur = state.pv.zoom === "fit" ? 100 : state.pv.zoom;
      state.pv.zoom = Math.min(240, cur + 20);
      applyPreviewZoom();
    });
    $("btnPvZoomFit").addEventListener("click", () => {
      state.pv.zoom = "fit";
      applyPreviewZoom();
    });

    $("btnPvPrintNow").addEventListener("click", async () => {
      if (!state.pv.itemId) return;
      if (document.activeElement && document.activeElement.closest("#previewModal")) {
        document.activeElement.blur();
      }
      if (state.pv.pendingSave) {
        try { await state.pv.pendingSave; } catch (_) {}
      }
      const itemId = state.pv.itemId;
      const liveOv = collectLivePvOverrides();
      closePreviewModal();
      const res = await api().print_single_item_now(itemId, liveOv);
      if (res && !res.ok && res.error) showToast(res.error, 4000);
    });
    $("btnPvPrintSelected").addEventListener("click", async () => {
      const ids = state.pv.fileIds && state.pv.fileIds.length ? [...state.pv.fileIds] : [];
      if (!ids.length) return;
      if (document.activeElement && document.activeElement.closest("#previewModal")) {
        document.activeElement.blur();
      }
      if (state.pv.pendingSave) {
        try { await state.pv.pendingSave; } catch (_) {}
      }
      closePreviewModal();
      const res = await api().print_selected_items_now(ids, null);
      if (res && !res.ok && res.error) showToast(res.error, 4000);
    });

    // Inline Sidebar Preview controls
    const expandFromSidebar = () => {
      if (!state.spv.itemId) return;
      openPreviewModal(state.spv.itemId, state.spv.pageIndex || 0);
    };
    $("btnSpvExpand").addEventListener("click", expandFromSidebar);
    $("spvSheet").addEventListener("click", expandFromSidebar);
    $("btnSpvPrev").addEventListener("click", () => {
      if (state.spv.pageIndex > 0) {
        state.spv.pageIndex--;
        refreshSidebarPreview();
      }
    });
    $("btnSpvNext").addEventListener("click", () => {
      if (state.spv.pageIndex < state.spv.totalPages - 1) {
        state.spv.pageIndex++;
        refreshSidebarPreview();
      }
    });
  }

  // ── Per-File OR Bulk Document Settings Modal ──────────────────────────────
  function refreshDocModalDriverStatus() {
    const statusEl = $("doc_driver_status");
    const clearBtn = $("doc_btnClearDriver");
    if (!statusEl || !clearBtn) return;
    const items = (state.docModalIds || []).map((id) => state.queue.find((x) => x.id === id)).filter(Boolean);
    const profiles = items.map((x) => x.driver_profile || null);
    const anyCustom = profiles.some(Boolean);
    const allSame = anyCustom && profiles.every((p) => p && profiles[0] && p.label === profiles[0].label && p.printer === profiles[0].printer);
    if (allSame) {
      statusEl.textContent = `✓ ${profiles[0].label || "Custom"}`;
      statusEl.classList.add("active");
      clearBtn.classList.remove("hidden");
    } else if (anyCustom) {
      statusEl.textContent = t("doc_driver_mixed");
      statusEl.classList.add("active");
      clearBtn.classList.remove("hidden");
    } else {
      statusEl.textContent = t("doc_driver_default");
      statusEl.classList.remove("active");
      clearBtn.classList.add("hidden");
    }
  }

  async function openItemPrinterProps(itemIds, explicitPrinter = "") {
    const ids = (Array.isArray(itemIds) ? itemIds : [itemIds]).filter(Boolean);
    if (!ids.length) return;
    const res = await api().open_item_printer_settings(ids, explicitPrinter || "");
    if (res && res.ok && res.accepted) {
      if (res.queue) state.queue = res.queue;
      if (res.totals) state.totals = res.totals;
      renderTotals();
      renderQueue();
      if (!$("docSettingsModal").classList.contains("hidden") && state.docModalIds && state.docModalIds.length) {
        openDocSettingsModal(state.docModalIds);
      }
      const lbl = (res.driver_profile && res.driver_profile.label) || "Custom";
      showToast(t("toast_item_driver_saved", { count: ids.length, label: lbl }), 3200);
    } else if (res && !res.ok && res.error) {
      showToast(res.error, 4000);
    }
  }

  function openDocSettingsModal(itemIds) {
    const ids = Array.isArray(itemIds) ? itemIds : [itemIds];
    const items = ids.map((id) => state.queue.find((x) => x.id === id)).filter(Boolean);
    if (!items.length) return;

    state.docModalIds = items.map((x) => x.id);
    const isMulti = items.length > 1;
    $("docModalTitle").textContent = isMulti
      ? t("bulk_modal_title", { count: items.length })
      : t("doc_settings_title");
    $("docModalFilename").textContent = isMulti
      ? items.map((x) => x.name).slice(0, 4).join(", ") + (items.length > 4 ? ` +${items.length - 4}` : "")
      : items[0].name;

    const firstOv = items[0].overrides || {};
    const commonVal = (key) => {
      if (!isMulti) return firstOv[key] ?? "";
      const v0 = firstOv[key] ?? "";
      return items.every((it) => ((it.overrides || {})[key] ?? "") === v0) ? v0 : "__KEEP__";
    };

    const pExtra = isMulti ? [["__KEEP__", t("keep_individual")], ["", t("inherit_batch")]] : [["", t("inherit_batch")]];
    const pVal = commonVal("printer");
    fillPrinterSelect($("doc_printer"), pVal, pExtra);
    refreshDocModalDriverStatus();

    const effPrinter = (pVal && pVal !== "__KEEP__") ? pVal : state.settings.printer;
    fillStapleSelect($("doc_staple"), effPrinter, commonVal("staple"), pExtra);
    fillTraySelect($("doc_tray"), effPrinter, t("inherit_batch"), commonVal("tray"), isMulti);

    const setSelectWithKeep = (elId, key) => {
      const el = $(elId);
      const existingKeep = el.querySelector('option[value="__KEEP__"]');
      if (isMulti && !existingKeep) {
        const ko = document.createElement("option");
        ko.value = "__KEEP__";
        ko.textContent = t("keep_individual");
        el.insertBefore(ko, el.firstChild);
      } else if (!isMulti && existingKeep) {
        existingKeep.remove();
      }
      el.value = commonVal(key);
    };

    setSelectWithKeep("doc_paper_size", "paper_size");
    setSelectWithKeep("doc_orientation", "orientation");
    setSelectWithKeep("doc_two_sided", "two_sided");
    setSelectWithKeep("doc_pages_per_sheet", "pages_per_sheet");
    setSelectWithKeep("doc_scaling", "scaling");
    setSelectWithKeep("doc_binding_edge", "binding_edge");
    setSelectWithKeep("doc_color_mode", "color_mode");

    const scVal = commonVal("page_scale_pct");
    $("doc_page_scale_pct").value = scVal === "__KEEP__" ? "" : scVal;
    $("doc_page_scale_pct").placeholder = scVal === "__KEEP__" ? t("keep_individual") : `${state.settings.page_scale_pct || 100}%`;
    $("doc_page_scale_pct").dataset.mixed = scVal === "__KEEP__" ? "1" : "0";

    const gtVal = commonVal("gutter_mm");
    $("doc_gutter_mm").value = gtVal === "__KEEP__" ? "" : gtVal;
    $("doc_gutter_mm").placeholder = gtVal === "__KEEP__" ? t("keep_individual") : `${state.settings.gutter_mm || 0} mm`;
    $("doc_gutter_mm").dataset.mixed = gtVal === "__KEEP__" ? "1" : "0";

    const cVal = commonVal("copies");
    $("doc_copies").value = cVal === "__KEEP__" ? "" : cVal;
    $("doc_copies").placeholder = cVal === "__KEEP__" ? t("keep_individual") : t("inherit_batch");
    $("doc_copies").dataset.mixed = cVal === "__KEEP__" ? "1" : "0";

    const rVal = commonVal("page_range");
    $("doc_page_range").value = rVal === "__KEEP__" ? "" : rVal;
    $("doc_page_range").placeholder = rVal === "__KEEP__" ? t("keep_individual") : "1-3, 5";
    $("doc_page_range").dataset.mixed = rVal === "__KEEP__" ? "1" : "0";

    $("docSettingsModal").classList.remove("hidden");
  }

  // ── Global Settings Modal ─────────────────────────────────────────────────
  const SETTINGS_FIELDS = [
    ["set_copies", "copies", "number"],
    ["set_collation", "collation", "value"],
    ["set_repeat_batch", "repeat_batch", "number"],
    ["set_page_range", "page_range", "value"],
    ["set_orientation", "orientation", "value"],
    ["set_two_sided", "two_sided", "value"],
    ["set_staple", "staple", "value"],
    ["set_color_mode", "color_mode", "value"],
    ["set_tray", "tray", "value"],
    ["set_paper_size", "paper_size", "value"],
    ["set_scaling", "scaling", "value"],
    ["set_page_scale_pct", "page_scale_pct", "number"],
    ["set_binding_edge", "binding_edge", "value"],
    ["set_gutter_mm", "gutter_mm", "number"],
    ["set_center_content", "center_content", "bool"],
    ["set_page_order", "page_order", "value"],
    ["set_page_subset", "page_subset", "value"],
    ["set_auto_rotate", "auto_rotate", "bool"],
    ["set_margins_mm", "margins_mm", "number"],
    ["set_pages_per_sheet", "pages_per_sheet", "number"],
    ["set_nup_order", "nup_order", "value"],
    ["set_nup_borders", "nup_borders", "bool"],
    ["set_duplex_front_side", "duplex_front_side", "bool"],
    ["set_separator_sheet", "separator_sheet", "bool"],
    ["set_watermark_enabled", "watermark_enabled", "bool"],
    ["set_watermark_text", "watermark_text", "value"],
    ["set_watermark_position", "watermark_position", "value"],
    ["set_watermark_size", "watermark_size", "number"],
    ["set_watermark_opacity", "watermark_opacity", "number"],
    ["set_watermark_color", "watermark_color", "value"],
    ["set_header_footer_enabled", "header_footer_enabled", "bool"],
    ["set_include_subfolders", "include_subfolders", "bool"],
    ["set_extract_zip", "extract_zip", "bool"],
    ["set_print_email_attachments", "print_email_attachments", "bool"],
    ["set_skip_hidden_sheets", "skip_hidden_sheets", "bool"],
    ["set_on_error", "on_error", "value"],
    ["set_pdf_password", "pdf_password", "value"],
    ["set_print_dpi", "print_dpi", "number"],
    ["set_show_report", "show_report", "bool"],
    ["set_auto_print_report", "auto_print_report", "bool"],
    ["set_auto_save_report", "auto_save_report", "bool"],
    ["set_report_folder", "report_folder", "value"],
    ["set_language", "language", "value"],
    ["set_minimize_to_tray", "minimize_to_tray", "bool"],
    ["set_start_with_windows", "start_with_windows", "bool"],
    ["set_remember_settings", "remember_settings", "bool"],
  ];

  function syncVisualPrintControls() {
    const ts = state.settings.two_sided || "one_sided";
    const isTwo = ts !== "one_sided";
    document.querySelectorAll("#quickDuplexSeg .qseg-btn").forEach((btn) => {
      const wantTwo = btn.dataset.duplex !== "one_sided";
      btn.classList.toggle("active", wantTwo === isTwo);
    });
    document.querySelectorAll("#vcTwoSided .vcard").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.val === ts);
    });
    const ori = state.settings.orientation || "auto";
    document.querySelectorAll("#vcOrientation .vcard").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.val === ori);
    });
    const cm = state.settings.color_mode || "auto";
    document.querySelectorAll("#vcColor .vcard").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.val === cm);
    });
    const sl = $("set_page_scale_slider");
    if (sl) sl.value = Number(state.settings.page_scale_pct ?? 100);
  }

  function syncSettingsUI() {
    SETTINGS_FIELDS.forEach(([elId, key, kind]) => {
      const el = $(elId);
      if (!el) return;
      const val = state.settings[key];
      if (kind === "bool") el.checked = Boolean(val);
      else el.value = val ?? "";
    });
    syncVisualPrintControls();
  }

  function setActiveSettingsTab(tab) {
    document.querySelectorAll("#settingsNav .nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll("#settingsContent .tab-pane").forEach((p) => p.classList.toggle("active", p.dataset.pane === tab));
  }

  function filterSettings(query) {
    const panes = document.querySelectorAll("#settingsContent .tab-pane");
    if (!query) {
      panes.forEach((p) => p.querySelectorAll(".setting-row, .setting-section-title").forEach((r) => r.classList.remove("hidden")));
      const activeBtn = document.querySelector("#settingsNav .nav-item.active");
      setActiveSettingsTab(activeBtn ? activeBtn.dataset.tab : "general");
      return;
    }
    panes.forEach((p) => {
      let anyMatch = false;
      p.querySelectorAll(".setting-section-title").forEach((s) => s.classList.add("hidden"));
      p.querySelectorAll(".setting-row").forEach((row) => {
        const hay = (row.textContent + " " + (row.dataset.search || "")).toLowerCase();
        const match = hay.includes(query);
        row.classList.toggle("hidden", !match);
        if (match) anyMatch = true;
      });
      p.classList.toggle("active", anyMatch);
    });
  }

  // ── Batch Finished Report View ────────────────────────────────────────────
  function showReportView(report) {
    $("reportTitle").textContent = report.cancelled ? t("batch_cancelled") : t("batch_finished");
    $("repPrinted").textContent = report.printed ?? 0;
    $("repSkipped").textContent = report.skipped ?? 0;
    $("repPages").textContent = report.pages ?? 0;
    $("repSheets").textContent = report.sheets ?? 0;
    $("repTime").textContent = report.time_str || "0.0 s";

    const tbody = $("reportTableBody");
    tbody.innerHTML = "";
    (report.items || []).forEach((r, idx) => {
      const tr = document.createElement("tr");
      const ok = r.status === "Printed";
      const cls = ok ? "status-printed" : "status-skipped";
      const txt = ok ? "Printed" : `Skipped: ${r.reason || "Error"}`;
      tr.innerHTML = `
        <td class="col-num">${idx + 1}</td>
        <td title="${escapeAttr(r.path || "")}">${escapeHtml(r.name || "")}</td>
        <td title="${escapeAttr(r.printer || "")}">${escapeHtml(shortPrinterName(r.printer || report.printer || ""))}</td>
        <td>${escapeHtml(stapleLabel(r.staple || "none"))}</td>
        <td class="num">${r.pages ?? 0}</td>
        <td class="num">${r.sheets ?? 0}</td>
        <td class="num">${r.copies ?? 0}</td>
        <td><span class="status-pill ${cls}" title="${escapeAttr(txt)}">${escapeHtml(txt)}</span></td>
      `;
      tbody.appendChild(tr);
    });

    $("viewQueue").classList.add("hidden");
    $("viewReport").classList.remove("hidden");
  }

  // ── Backend Event Stream (Batched In-Place Updates!) ──────────────────────
  window.__onBackendEvent = (eventName, payload) => {
    if (eventName === "queue_updated") {
      state.queue = payload.queue || [];
      state.totals = payload.totals || state.totals;
      $("viewReport").classList.add("hidden");
      $("viewQueue").classList.remove("hidden");
      renderTotals();
      renderQueue();
    } else if (eventName === "items_analyzed_batch") {
      // Lightning-fast in-place DOM patching — zero table rebuild!
      const items = payload.items || [];
      const byId = new Map(state.queue.map((x, i) => [x.id, i]));
      items.forEach((u) => {
        const idx = byId.get(u.id);
        if (idx !== undefined) {
          // Preserve current per-file overrides & checked state so background analysis NEVER clobbers user edits!
          const cur = state.queue[idx];
          state.queue[idx] = Object.assign({}, cur, u, {
            overrides: cur.overrides || u.overrides || {},
            checked: cur.checked,
          });
          patchRowInPlace(state.queue[idx]);
          // If Stage-2 background Word conversion just revealed the exact full page count, unlock Next Page live!
          if (u.pages && u.pages > 1) {
            if (state.pv.open && state.pv.itemId === u.id && u.pages !== state.pv.totalPages) {
              state.pv.totalPages = u.pages;
              $("pvPageInput").max = u.pages;
              $("pvPageTotal").textContent = u.pages;
              $("btnPvNextPage").disabled = state.pv.pageIndex >= u.pages - 1;
            }
            if (state.spv.itemId === u.id && u.pages !== state.spv.totalPages) {
              state.spv.totalPages = u.pages;
              $("spvPageLabel").textContent = `${state.spv.pageIndex + 1} / ${u.pages}`;
              $("btnSpvNext").disabled = state.spv.pageIndex >= u.pages - 1;
            }
          }
        }
      });
      state.totals = payload.totals || state.totals;
      renderTotals();
    } else if (eventName === "item_status") {
      const item = state.queue.find((x) => x.id === payload.id);
      if (item) {
        item.status = payload.status;
        item.status_detail = payload.detail || "";
        patchRowInPlace(item);
      }
    } else if (eventName === "print_started") {
      state.printing = true;
      state.paused = false;
      $("printProgressBox").classList.remove("hidden");
      $("progressFill").style.width = "4%";
      $("progressCountLabel").textContent = `0 / ${payload.total || 0}`;
      $("btnPausePrint").textContent = t("pause");
      renderTotals();
    } else if (eventName === "print_progress") {
      const pct = Math.min(100, Math.round(((payload.current || 1) / Math.max(1, payload.total || 1)) * 100));
      $("progressFileLabel").textContent = payload.file || t("printing");
      $("progressCountLabel").textContent = `${payload.current} / ${payload.total}`;
      $("progressFill").style.width = `${pct}%`;
    } else if (eventName === "print_paused") {
      state.paused = Boolean(payload.paused);
      $("btnPausePrint").textContent = state.paused ? t("resume") : t("pause");
    } else if (eventName === "manual_duplex_prompt") {
      $("manualDuplexMsg").textContent = payload.message || "";
      $("manualDuplexModal").classList.remove("hidden");
    } else if (eventName === "print_finished") {
      state.printing = false;
      state.paused = false;
      $("printProgressBox").classList.add("hidden");
      if (payload.canon_reset) {
        if (payload.printer_caps) {
          const idx = state.printers.findIndex((p) => p.name === payload.printer_caps.name);
          if (idx >= 0) state.printers[idx] = Object.assign(state.printers[idx], payload.printer_caps);
        }
        if (payload.settings) state.settings = payload.settings;
        if (payload.queue) state.queue = payload.queue;
        if (payload.totals) state.totals = payload.totals;
        syncSettingsUI();
        renderPrinters();
        renderQueue();
      }
      renderTotals();
      if (payload.show_report && payload.report) {
        showReportView(payload.report);
      } else {
        showToast(t("batch_finished"));
      }
    }
  };

  function applyTheme(theme) {
    const mode = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", mode);
    const btn = $("btnThemeQuick");
    if (btn) {
      btn.textContent = mode === "dark" ? "☀" : "☾";
      btn.title = mode === "dark" ? "Switch to Light Bone theme" : "Switch to Dark Ink theme";
    }
  }

  // ── Init & Event Wiring ───────────────────────────────────────────────────
  async function init() {
    const data = await api().get_initial_state();
    state.settings = data.settings || {};
    state.printers = data.printers || [];
    state.queue = data.queue || [];
    state.totals = data.totals || state.totals;
    state.printing = Boolean(data.printing);

    applyTheme(state.settings.theme || "dark");
    applyLanguage(state.settings.language || "en");
    syncSettingsUI();
    renderPrinters();
    renderTotals();
    renderQueue();

    setInterval(async () => {
      if (state.printing) return;
      const pName = $("printerSelect").value;
      if (!pName) return;
      try {
        const cap = await api().get_printer_status(pName);
        const idx = state.printers.findIndex((p) => p.name === pName);
        if (idx >= 0) {
          state.printers[idx] = Object.assign(state.printers[idx], cap);
          const stEl = $("printerStatus");
          stEl.textContent = cap.status || "Ready";
          stEl.className = "printer-status " + (cap.status_level || "ready");
        }
      } catch (_) {}
    }, 15000);
  }

  function wireUI() {
    $("btnMin").addEventListener("click", () => api().win_minimize());
    $("btnMax").addEventListener("click", () => api().win_toggle_maximize());
    $("btnClose").addEventListener("click", () => api().win_close());
    $("titlebar").addEventListener("dblclick", (e) => {
      if (e.target.closest("button")) return;
      api().win_toggle_maximize();
    });

    $("btnThemeQuick").addEventListener("click", async () => {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      const next = cur === "dark" ? "light" : "dark";
      applyTheme(next);
      const res = await api().update_settings({ theme: next });
      if (res && res.settings) state.settings = res.settings;
    });

    $("btnLangQuick").addEventListener("click", async () => {
      const next = state.lang === "ar" ? "en" : "ar";
      const res = await api().update_settings({ language: next });
      if (res) state.settings = res.settings;
      $("set_language").value = next;
      applyLanguage(next);
    });

    $("btnAddFiles").addEventListener("click", () => api().pick_files());
    $("btnAddFolder").addEventListener("click", () => api().pick_folder());

    const applySyncedResult = (res, showMsg = true) => {
      if (!res || !res.ok) return;
      if (res.printer_caps) {
        const idx = state.printers.findIndex((p) => p.name === res.printer_caps.name);
        if (idx >= 0) state.printers[idx] = Object.assign(state.printers[idx], res.printer_caps);
      }
      if (res.settings) state.settings = res.settings;
      if (res.totals) state.totals = res.totals;
      syncSettingsUI();
      renderPrinters();
      renderTotals();
      renderQueue();
      if (showMsg) showToast(t("toast_synced"));
    };

    const doOpenDriverProps = async () => {
      const res = await api().open_printer_settings($("printerSelect").value);
      if (res && res.ok && res.accepted) applySyncedResult(res, true);
    };

    const doSyncFromPrinter = async (showMsg = true) => {
      const res = await api().sync_from_printer($("printerSelect").value);
      applySyncedResult(res, showMsg);
    };

    $("printerSelect").addEventListener("change", async (e) => {
      const name = e.target.value;
      const res = await api().select_printer(name);
      if (res && res.ok) {
        applySyncedResult(res, false);
      } else {
        const r2 = await api().update_settings({ printer: name, tray: "" });
        if (r2) { state.settings = r2.settings; state.totals = r2.totals; }
        syncSettingsUI(); renderPrinters(); renderTotals(); renderQueue();
      }
    });

    $("btnPrinterProps").addEventListener("click", doOpenDriverProps);
    $("btnSetDriverProps").addEventListener("click", doOpenDriverProps);
    $("btnQuickSync").addEventListener("click", () => doSyncFromPrinter(true));
    $("btnSetSyncFromPrinter").addEventListener("click", () => doSyncFromPrinter(true));

    // Quick 1-Sided / 2-Sided Segmented Toggle right in Sidebar
    $("quickDuplexSeg").addEventListener("click", async (e) => {
      const btn = e.target.closest(".qseg-btn");
      if (!btn) return;
      const val = btn.dataset.duplex;
      const res = await api().update_settings({ two_sided: val });
      if (res) {
        state.settings = res.settings;
        state.totals = res.totals;
        syncSettingsUI();
        renderTotals();
        renderQueue();
      }
    });

    // Visual Cards in Settings Modal (Two-sided, Orientation, Color) + Copies Stepper
    const bindVisualGroup = (groupId, settingKey) => {
      const grp = $(groupId);
      if (!grp) return;
      grp.addEventListener("click", async (e) => {
        const btn = e.target.closest(".vcard");
        if (!btn) return;
        const val = btn.dataset.val;
        const res = await api().update_settings({ [settingKey]: val });
        if (res) {
          state.settings = res.settings;
          state.totals = res.totals;
          syncSettingsUI();
          renderTotals();
          renderQueue();
        }
      });
    };
    bindVisualGroup("vcTwoSided", "two_sided");
    bindVisualGroup("vcOrientation", "orientation");
    bindVisualGroup("vcColor", "color_mode");

    $("btnCopiesDec").addEventListener("click", async () => {
      const next = Math.max(1, (Number(state.settings.copies) || 1) - 1);
      const res = await api().update_settings({ copies: next });
      if (res) { state.settings = res.settings; state.totals = res.totals; syncSettingsUI(); renderTotals(); renderQueue(); }
    });
    $("btnCopiesInc").addEventListener("click", async () => {
      const next = Math.min(999, (Number(state.settings.copies) || 1) + 1);
      const res = await api().update_settings({ copies: next });
      if (res) { state.settings = res.settings; state.totals = res.totals; syncSettingsUI(); renderTotals(); renderQueue(); }
    });
    $("btnTestPage").addEventListener("click", async () => {
      const pName = $("printerSelect").value;
      showToast(`Sending test page to ${pName}...`);
      const res = await api().print_test_page(pName);
      if (res && res.ok) showToast("Test page sent to printer");
      else showToast("Test page failed: " + ((res && res.error) || "Unknown error"), 4500);
    });

    $("btnPrint").addEventListener("click", async () => {
      const res = await api().start_batch_print($("printerSelect").value);
      if (res && !res.ok && res.error) showToast(res.error, 4000);
    });
    $("btnPausePrint").addEventListener("click", () => api().toggle_pause_print());
    $("btnCancelPrint").addEventListener("click", () => api().cancel_batch_print());

    $("btnHeaderPreview").addEventListener("click", () => {
      const sel = getOrderedSelectedIds();
      if (sel.length > 1) openPreviewModal(sel[0], 0, sel, true);
      else if (sel.length === 1) openPreviewModal(sel[0]);
      else if (state.queue[0]) openPreviewModal(state.queue[0].id);
    });
    $("btnHeaderMerge").addEventListener("click", () => {
      const sel = getOrderedSelectedIds();
      const ids = sel.length >= 2 ? sel : state.queue.filter((x) => x.checked).map((x) => x.id);
      mergeFilesAction(ids);
    });
    $("btnHeaderCompose").addEventListener("click", () => {
      const sel = getOrderedSelectedIds();
      const ids = sel.length > 0 ? sel : state.queue.slice(0, 2).map((x) => x.id);
      openComposeModal(ids);
    });

    $("btnLoadList").addEventListener("click", () => api().load_queue_dialog());
    $("btnSaveList").addEventListener("click", async () => {
      const res = await api().save_queue_dialog();
      if (res && res.ok) showToast("Document list saved");
    });
    $("btnClearList").addEventListener("click", async () => {
      state.selectedIds.clear();
      const res = await api().clear_queue();
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
      }
    });

    // Bulk Selection Bar actions
    const applyBulkPatch = async (patch) => {
      const ids = getOrderedSelectedIds();
      if (!ids.length) return;
      const res = await api().update_items_overrides_bulk(ids, patch);
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        if (ids.length > 1) {
          showToast(t("toast_applied_multi", { count: ids.length }), 2400);
        }
      }
    };

    $("bulkPrinter").addEventListener("change", (e) => {
      if (e.target.value !== "__NOOP__") applyBulkPatch({ printer: e.target.value });
    });
    $("bulkStaple").addEventListener("change", (e) => {
      if (e.target.value !== "__NOOP__") applyBulkPatch({ staple: e.target.value });
    });
    $("bulkDuplex").addEventListener("change", (e) => {
      if (e.target.value !== "__NOOP__") applyBulkPatch({ two_sided: e.target.value });
    });
    $("bulkCopies").addEventListener("change", (e) => {
      const raw = e.target.value.trim();
      if (!raw) return;
      applyBulkPatch({ copies: Math.max(1, parseInt(raw, 10) || 1) });
    });
    $("btnBulkCompose").addEventListener("click", () => openComposeModal(getOrderedSelectedIds()));
    $("btnBulkMerge").addEventListener("click", () => mergeFilesAction(getOrderedSelectedIds()));
    $("btnBulkPrinterProps").addEventListener("click", () => openItemPrinterProps(getOrderedSelectedIds()));
    $("btnBulkSettings").addEventListener("click", () => openDocSettingsModal(getOrderedSelectedIds()));
    $("btnBulkPreview").addEventListener("click", () => {
      const sel = getOrderedSelectedIds();
      if (sel.length > 0) openPreviewModal(sel[0], 0, sel, sel.length > 1);
    });
    $("btnBulkRemove").addEventListener("click", async () => {
      const ids = Array.from(state.selectedIds);
      if (!ids.length) return;
      state.selectedIds.clear();
      const res = await api().remove_items(ids);
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
      }
    });
    $("btnClearSelection").addEventListener("click", () => {
      state.selectedIds.clear();
      updateRowSelectionClasses();
    });

    $("chkAll").addEventListener("change", async (e) => {
      const res = await api().toggle_all(e.target.checked);
      if (res) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
      }
    });

    document.querySelectorAll("#docTable thead th.sortable").forEach((th) => {
      th.addEventListener("click", async () => {
        const col = th.dataset.sort;
        if (state.sortCol === col) state.sortAsc = !state.sortAsc;
        else { state.sortCol = col; state.sortAsc = true; }
        document.querySelectorAll("#docTable thead th .sort-ind").forEach((s) => (s.textContent = ""));
        th.querySelector(".sort-ind").textContent = state.sortAsc ? " ▲" : " ▼";
        const res = await api().sort_queue(col, state.sortAsc);
        if (res) {
          state.queue = res.queue;
          renderQueue();
        }
      });
    });

    // Global Settings modal
    SETTINGS_FIELDS.forEach(([elId, key, kind]) => {
      const el = $(elId);
      if (!el) return;
      el.addEventListener("change", async () => {
        const val = kind === "bool" ? el.checked : kind === "number" ? Number(el.value) || 0 : el.value;
        const patch = { [key]: val };
        if (key === "binding_edge" && val && val !== "none" && !(Number(state.settings.gutter_mm) > 0)) {
          patch.gutter_mm = 12;
        }
        const res = await api().update_settings(patch);
        if (res) {
          state.settings = res.settings;
          state.totals = res.totals;
          if (key === "language") applyLanguage(val);
          syncSettingsUI();
          renderTotals();
          renderQueue();
        }
      });
    });
    const scaleSlider = $("set_page_scale_slider");
    if (scaleSlider) {
      scaleSlider.addEventListener("input", (e) => {
        $("set_page_scale_pct").value = e.target.value;
      });
      scaleSlider.addEventListener("change", async (e) => {
        const val = Math.max(50, Math.min(150, Number(e.target.value) || 100));
        const res = await api().update_settings({ page_scale_pct: val });
        if (res) { state.settings = res.settings; state.totals = res.totals; syncSettingsUI(); renderQueue(); }
      });
    }
    $("settingsNav").addEventListener("click", (e) => {
      const btn = e.target.closest(".nav-item");
      if (!btn) return;
      $("settingsSearch").value = "";
      filterSettings("");
      setActiveSettingsTab(btn.dataset.tab);
    });
    $("settingsSearch").addEventListener("input", (e) => filterSettings(e.target.value.trim().toLowerCase()));
    $("btnOpenSettings").addEventListener("click", () => {
      syncSettingsUI();
      renderPrinters();
      $("settingsModal").classList.remove("hidden");
    });
    $("btnCloseSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
    $("settingsModal").addEventListener("click", (e) => {
      if (e.target === $("settingsModal")) $("settingsModal").classList.add("hidden");
    });
    $("btnResetSettings").addEventListener("click", async () => {
      const res = await api().reset_settings();
      if (res) {
        state.settings = res.settings;
        state.totals = res.totals;
        syncSettingsUI();
        applyLanguage(state.settings.language || "en");
        showToast("Settings reset to defaults");
      }
    });

    // Context menu actions
    document.addEventListener("click", closeContextMenu);
    $("rowContextMenu").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn || !state.ctxItemId) return;
      const id = state.ctxItemId;
      const selOrdered = getOrderedSelectedIds();
      const ids = selOrdered.length > 0 ? selOrdered : [id];
      const item = state.queue.find((x) => x.id === id);
      const action = btn.dataset.action;
      closeContextMenu();
      if (!item) return;

      if (action === "preview") { openPreviewModal(id, 0, ids.length > 1 ? ids : null, ids.length > 1); return; }
      if (action === "compose_page") { openComposeModal(ids); return; }
      if (action === "merge_files") { mergeFilesAction(ids, false); return; }
      if (action === "merge_files_save") { mergeFilesAction(ids, true); return; }
      if (action === "doc_settings") { openDocSettingsModal(ids); return; }
      if (action === "item_printer_props") { openItemPrinterProps(ids); return; }
      if (action === "check_sel") {
        const res = await api().toggle_items_bulk(ids, true);
        state.queue = res.queue; state.totals = res.totals; renderTotals();
      } else if (action === "uncheck_sel") {
        const res = await api().toggle_items_bulk(ids, false);
        state.queue = res.queue; state.totals = res.totals; renderTotals();
      } else if (action === "move_up") state.queue = (await api().move_item(id, "up")).queue;
      else if (action === "move_down") state.queue = (await api().move_item(id, "down")).queue;
      else if (action === "move_top") state.queue = (await api().move_item(id, "top")).queue;
      else if (action === "move_bottom") state.queue = (await api().move_item(id, "bottom")).queue;
      else if (action === "open_file") api().open_item_file(item.path);
      else if (action === "copy_files") {
        const res = await api().copy_items_to_clipboard(ids);
        if (res && res.ok) showToast(t("toast_copied_files", { count: res.count || ids.length }), 2200);
        else if (res && res.error) showToast(res.error, 3200);
        return;
      }
      else if (action === "reveal") api().reveal_in_explorer(item.path);
      else if (action === "reset_overrides") {
        const res = await api().reset_items_overrides_bulk(ids);
        state.queue = res.queue; state.totals = res.totals; renderTotals();
      } else if (action === "remove") {
        state.selectedIds.clear();
        const res = await api().remove_items(ids);
        state.queue = res.queue; state.totals = res.totals; renderTotals();
      }
      renderQueue();
    });

    // Document Settings modal (single or bulk)
    $("doc_btnPrinterProps").addEventListener("click", async () => {
      if (!state.docModalIds.length) return;
      const pVal = $("doc_printer").value;
      const explicitP = (pVal && pVal !== "__KEEP__") ? pVal : "";
      await openItemPrinterProps(state.docModalIds, explicitP);
    });
    $("doc_btnClearDriver").addEventListener("click", async () => {
      if (!state.docModalIds.length) return;
      const res = await api().clear_item_printer_settings(state.docModalIds);
      if (res && res.ok) {
        state.queue = res.queue;
        state.totals = res.totals;
        renderTotals();
        renderQueue();
        refreshDocModalDriverStatus();
        showToast(t("toast_item_driver_cleared"), 2400);
      }
    });

    $("doc_printer").addEventListener("change", (e) => {
      const pVal = e.target.value;
      const effP = (pVal && pVal !== "__KEEP__") ? pVal : state.settings.printer;
      const isMulti = state.docModalIds.length > 1;
      const extra = isMulti ? [["__KEEP__", t("keep_individual")], ["", t("inherit_batch")]] : [["", t("inherit_batch")]];
      const prevStaple = $("doc_staple").value;
      const availStaples = getStapleOptionsForPrinter(effP);
      const keepStaple = prevStaple === "__KEEP__" || prevStaple === "" || availStaples.includes(prevStaple) ? prevStaple : "";
      fillStapleSelect($("doc_staple"), effP, keepStaple, extra);
      fillTraySelect($("doc_tray"), effP, t("inherit_batch"), isMulti ? "__KEEP__" : "", isMulti);
    });

    $("btnCloseDocSettings").addEventListener("click", () => $("docSettingsModal").classList.add("hidden"));
    $("btnDocCancel").addEventListener("click", () => $("docSettingsModal").classList.add("hidden"));
    $("btnDocReset").addEventListener("click", async () => {
      if (!state.docModalIds.length) return;
      const res = await api().reset_items_overrides_bulk(state.docModalIds);
      state.queue = res.queue; state.totals = res.totals;
      $("docSettingsModal").classList.add("hidden");
      renderTotals(); renderQueue();
    });
    $("btnDocSave").addEventListener("click", async () => {
      if (!state.docModalIds.length) return;
      const isMulti = state.docModalIds.length > 1;
      const cRaw = $("doc_copies").value.trim();
      const rRaw = $("doc_page_range").value.trim();
      const scRaw = $("doc_page_scale_pct").value.trim();
      const gtRaw = $("doc_gutter_mm").value.trim();
      const patch = {
        printer: $("doc_printer").value,
        staple: $("doc_staple").value,
        copies: cRaw ? Math.max(1, parseInt(cRaw, 10) || 1) : (isMulti && $("doc_copies").dataset.mixed === "1" ? "__KEEP__" : ""),
        page_range: rRaw ? rRaw : (isMulti && $("doc_page_range").dataset.mixed === "1" ? "__KEEP__" : ""),
        tray: $("doc_tray").value,
        paper_size: $("doc_paper_size").value,
        orientation: $("doc_orientation").value,
        two_sided: $("doc_two_sided").value,
        pages_per_sheet: $("doc_pages_per_sheet").value === "__KEEP__" ? "__KEEP__" : ($("doc_pages_per_sheet").value ? parseInt($("doc_pages_per_sheet").value, 10) : ""),
        scaling: $("doc_scaling").value,
        page_scale_pct: scRaw ? Math.max(50, Math.min(150, Number(scRaw) || 100)) : (isMulti && $("doc_page_scale_pct").dataset.mixed === "1" ? "__KEEP__" : ""),
        binding_edge: $("doc_binding_edge").value,
        gutter_mm: gtRaw !== "" ? Math.max(0, Math.min(40, Number(gtRaw) || 0)) : (isMulti && $("doc_gutter_mm").dataset.mixed === "1" ? "__KEEP__" : ""),
        color_mode: $("doc_color_mode").value,
      };
      const res = await api().update_items_overrides_bulk(state.docModalIds, patch);
      state.queue = res.queue; state.totals = res.totals;
      const savedCount = state.docModalIds.length;
      $("docSettingsModal").classList.add("hidden");
      renderTotals(); renderQueue();
      if (savedCount > 1) {
        showToast(t("toast_applied_multi", { count: savedCount }), 2600);
      }
    });

    // Report View actions
    $("btnCloseReport").addEventListener("click", () => {
      $("viewReport").classList.add("hidden");
      $("viewQueue").classList.remove("hidden");
    });
    $("btnPrintReport").addEventListener("click", async () => {
      const res = await api().print_last_report();
      if (res && res.ok) showToast("Report sent to printer");
      else showToast("Could not print report: " + ((res && res.error) || ""), 4000);
    });
    $("btnExportCsv").addEventListener("click", async () => {
      const res = await api().export_report_csv();
      if (res && res.ok) showToast("CSV report exported");
    });

    // Manual Duplex modal
    $("btnDuplexContinue").addEventListener("click", () => {
      $("manualDuplexModal").classList.add("hidden");
      api().respond_manual_duplex(true);
    });
    $("btnDuplexCancel").addEventListener("click", () => {
      $("manualDuplexModal").classList.add("hidden");
      api().respond_manual_duplex(false);
    });

    // Zero-Lag Native File Explorer Drag & Drop (NO dragover Python bridge calls!)
    let dragDepth = 0;
    document.addEventListener("dragenter", (e) => {
      e.preventDefault();
      dragDepth++;
      $("dropOverlay").classList.remove("hidden");
    });
    document.addEventListener("dragleave", (e) => {
      e.preventDefault();
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) $("dropOverlay").classList.add("hidden");
    });
    document.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    });
    document.addEventListener("drop", (e) => {
      e.preventDefault();
      dragDepth = 0;
      $("dropOverlay").classList.add("hidden");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length > 0 && window.chrome && window.chrome.webview && window.chrome.webview.postMessageWithAdditionalObjects) {
        window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", files);
        api().consume_dropped_files();
      }
    });

    // Full Microsoft Windows / Print / Explorer Keyboard Shortcuts (layout-independent via e.code — works in Arabic & English!)
    document.addEventListener("keydown", async (e) => {
      const target = e.target;
      const inTextInput = Boolean(
        target &&
        (target.tagName === "TEXTAREA" ||
          (target.tagName === "INPUT" && !["checkbox", "radio", "button", "range"].includes((target.type || "").toLowerCase())))
      );
      const inAnyControl = Boolean(target && target.closest("input, select, textarea"));
      const code = e.code || "";
      const ctrl = e.ctrlKey || e.metaKey;
      const modalOpen =
        state.pv.open ||
        state.cmp.open ||
        !$("settingsModal").classList.contains("hidden") ||
        !$("docSettingsModal").classList.contains("hidden") ||
        !$("manualDuplexModal").classList.contains("hidden");

      // Escape: Cancel crop -> Close modal -> Clear context menu / selection
      if (e.key === "Escape") {
        if (state.cmp.open) { closeComposeModal(); return; }
        if (state.pv.open && state.pv.cropMode) { exitCropMode(true); return; }
        if (state.pv.open) { closePreviewModal(); return; }
        if (!$("settingsModal").classList.contains("hidden")) { $("settingsModal").classList.add("hidden"); return; }
        if (!$("docSettingsModal").classList.contains("hidden")) { $("docSettingsModal").classList.add("hidden"); return; }
        if (!$("rowContextMenu").classList.contains("hidden")) { closeContextMenu(); return; }
        if (state.selectedIds.size > 0) {
          state.selectedIds.clear();
          updateRowSelectionClasses();
        }
        return;
      }

      // Single-Page Composer shortcuts (Arrow keys nudge selected item by 1mm / Shift = 5mm, R rotates, Del removes)
      if (state.cmp.open) {
        if (!inTextInput && state.cmp.selectedUid) {
          const it = state.cmp.items.find((x) => x.uid === state.cmp.selectedUid);
          if (it) {
            const step = e.shiftKey ? 0.5 : 0.1;
            if (e.key === "ArrowLeft") { e.preventDefault(); it.x_cm = Number(Math.max(0, it.x_cm - step).toFixed(2)); renderComposeCanvas(); syncComposeInspector(); return; }
            if (e.key === "ArrowRight") { e.preventDefault(); it.x_cm = Number(Math.min(state.cmp.paperWcm - 0.5, it.x_cm + step).toFixed(2)); renderComposeCanvas(); syncComposeInspector(); return; }
            if (e.key === "ArrowUp") { e.preventDefault(); it.y_cm = Number(Math.max(0, it.y_cm - step).toFixed(2)); renderComposeCanvas(); syncComposeInspector(); return; }
            if (e.key === "ArrowDown") { e.preventDefault(); it.y_cm = Number(Math.min(state.cmp.paperHcm - 0.5, it.y_cm + step).toFixed(2)); renderComposeCanvas(); syncComposeInspector(); return; }
            if (code === "KeyR" && !ctrl) { e.preventDefault(); $("btnCmpRotateItem").click(); return; }
            if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); $("btnCmpDelItem").click(); return; }
          }
        }
        return;
      }

      // Preview-specific Microsoft shortcuts (Ctrl+Z Undo, Ctrl+Y Redo, ArrowLeft/Right, PageUp/Down, Zoom, Crop, Print, Enter to apply crop)
      if (state.pv.open) {
        if (ctrl && !e.shiftKey && code === "KeyZ" && !inTextInput) {
          e.preventDefault();
          performPvUndo();
          return;
        }
        if (ctrl && ((e.shiftKey && code === "KeyZ") || code === "KeyY") && !inTextInput) {
          e.preventDefault();
          performPvRedo();
          return;
        }
        if (e.key === "Enter" && state.pv.cropMode) {
          e.preventDefault();
          applyCurrentCrop();
          return;
        }
        if (ctrl && code === "KeyP") {
          e.preventDefault();
          $("btnPvPrintNow").click();
          return;
        }
        if (ctrl && (code === "Equal" || code === "NumpadAdd")) {
          e.preventDefault();
          $("btnPvZoomIn").click();
          return;
        }
        if (ctrl && (code === "Minus" || code === "NumpadSubtract")) {
          e.preventDefault();
          $("btnPvZoomOut").click();
          return;
        }
        if (ctrl && (code === "Digit0" || code === "Numpad0")) {
          e.preventDefault();
          $("btnPvZoomFit").click();
          return;
        }
        if (!inTextInput) {
          if (e.key === "ArrowLeft" || e.key === "PageUp") { e.preventDefault(); $("btnPvPrevPage").click(); return; }
          if (e.key === "ArrowRight" || e.key === "PageDown") { e.preventDefault(); $("btnPvNextPage").click(); return; }
          if (code === "KeyV" && !ctrl) { e.preventDefault(); $("btnPvToggleSelect").click(); return; }
          if (code === "KeyC" && !ctrl) { e.preventDefault(); $("btnPvToggleCrop").click(); return; }
          if (code === "KeyR" && !ctrl) {
            e.preventDefault();
            if (e.shiftKey) $("btnPvRotCCW")?.click();
            else $("btnPvRotCW")?.click();
            return;
          }
        }
        return;
      }

      // Global Microsoft shortcuts (work in BOTH English & Arabic keyboard layouts!)
      if (ctrl && !e.shiftKey && !e.altKey && code === "KeyV" && !inTextInput && !modalOpen) {
        e.preventDefault();
        state._lastPasteTs = Date.now();
        const res = await api().paste_from_clipboard();
        if (res && res.ok) {
          if (res.queue) state.queue = res.queue;
          if (res.totals) state.totals = res.totals;
          if (res.item_id) {
            state.selectedIds.clear();
            state.selectedIds.add(res.item_id);
            state.lastAnchorId = res.item_id;
          }
          renderTotals();
          renderQueue();
          if (res.kind === "image") {
            showToast(t("toast_pasted_image", { name: res.filename || "Image" }), 2600);
          } else if ((res.added || 0) > 0) {
            showToast(t("toast_pasted_files", { count: res.added }), 2400);
          } else {
            showToast(t("toast_pasted_already"), 2200);
          }
        } else if (res && res.empty) {
          showToast(t("toast_clipboard_empty"), 2200);
        } else if (res && res.error) {
          showToast(res.error, 3200);
        }
        return;
      }
      if (ctrl && !e.shiftKey && !e.altKey && code === "KeyC" && !inTextInput && !modalOpen && state.selectedIds.size > 0) {
        const selTxt = (window.getSelection && window.getSelection().toString()) || "";
        if (!selTxt) {
          e.preventDefault();
          const ids = getOrderedSelectedIds();
          const res = await api().copy_items_to_clipboard(ids);
          if (res && res.ok) {
            showToast(t("toast_copied_files", { count: res.count || ids.length }), 2200);
          } else if (res && res.error) {
            showToast(res.error, 3200);
          }
          return;
        }
      }
      if (ctrl && code === "KeyA" && !inTextInput && !modalOpen && state.queue.length > 0) {
        e.preventDefault();
        state.selectedIds = new Set(state.queue.map((x) => x.id));
        state.lastAnchorId = state.queue[0].id;
        updateRowSelectionClasses();
        return;
      }
      if (ctrl && code === "KeyD" && !inTextInput && !modalOpen) {
        e.preventDefault();
        state.selectedIds.clear();
        updateRowSelectionClasses();
        return;
      }
      if (ctrl && e.shiftKey && code === "KeyO") {
        e.preventDefault();
        api().pick_folder();
        return;
      }
      if (ctrl && !e.shiftKey && code === "KeyO") {
        e.preventDefault();
        api().pick_files();
        return;
      }
      if (ctrl && code === "KeyP") {
        e.preventDefault();
        if (!$("btnPrint").disabled) $("btnPrint").click();
        return;
      }
      if (ctrl && code === "KeyS" && !modalOpen && state.queue.length > 0) {
        e.preventDefault();
        $("btnSaveList").click();
        return;
      }
      if (ctrl && code === "KeyL" && !modalOpen) {
        e.preventDefault();
        $("btnLoadList").click();
        return;
      }
      if (ctrl && code === "Comma") {
        e.preventDefault();
        $("btnOpenSettings").click();
        return;
      }
      if (e.key === "F5" && !modalOpen) {
        e.preventDefault();
        $("btnQuickSync").click();
        return;
      }

      if (modalOpen || inAnyControl) return;

      // Queue navigation & manipulation shortcuts
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        if (!state.queue.length) return;
        e.preventDefault();
        const curId = state.lastAnchorId || (state.selectedIds.size ? Array.from(state.selectedIds)[0] : null);
        const curIdx = curId ? state.queue.findIndex((x) => x.id === curId) : -1;

        if (e.altKey && curId) {
          const dir = e.key === "ArrowUp" ? "up" : "down";
          const res = await api().move_item(curId, dir);
          if (res) { state.queue = res.queue; renderQueue(); }
          return;
        }
        const delta = e.key === "ArrowDown" ? 1 : -1;
        const nextIdx = curIdx < 0 ? 0 : Math.max(0, Math.min(state.queue.length - 1, curIdx + delta));
        const nextId = state.queue[nextIdx].id;
        if (e.shiftKey) {
          state.selectedIds.add(nextId);
        } else {
          state.selectedIds.clear();
          state.selectedIds.add(nextId);
        }
        state.lastAnchorId = nextId;
        updateRowSelectionClasses();
        const rowEl = document.querySelector(`#docTableBody tr[data-id="${nextId}"]`);
        if (rowEl) rowEl.scrollIntoView({ block: "nearest" });
        return;
      }
      if (e.key === " " && state.queue.length > 0) {
        e.preventDefault();
        const sel = getOrderedSelectedIds();
        if (sel.length > 1) openPreviewModal(sel[0], 0, sel, true);
        else openPreviewModal(sel[0] || state.queue[0].id);
        return;
      }
      if (e.key === "Enter" && state.selectedIds.size > 0) {
        e.preventDefault();
        openDocSettingsModal(Array.from(state.selectedIds));
        return;
      }
      if (e.key === "F2" && state.selectedIds.size > 0) {
        e.preventDefault();
        const firstId = Array.from(state.selectedIds)[0];
        const inp = document.querySelector(`#docTableBody tr[data-id="${firstId}"] .cell-copies`);
        if (inp) { inp.focus(); inp.select(); }
        return;
      }
      if (ctrl && e.shiftKey && e.key === "Delete" && state.queue.length > 0) {
        e.preventDefault();
        $("btnClearList").click();
        return;
      }
      if ((e.key === "Delete" || e.key === "Backspace") && state.selectedIds.size > 0) {
        e.preventDefault();
        $("btnBulkRemove").click();
      }
    });

    bindPreviewEvents();
    bindComposeEvents();
    setupDesktopMarqueeSelection();
    window.addEventListener("resize", () => {
      if (state.pv.open) applyPreviewZoom();
      if (state.cmp.open) layoutComposePaperViewport();
      if (state.spv.itemId && !$("spvSheet").classList.contains("hidden")) {
        const stage = $("spvStage");
        $("spvImage").style.maxHeight = `${Math.max(84, stage.clientHeight - 16)}px`;
        $("spvImage").style.maxWidth = `${Math.max(84, stage.clientWidth - 16)}px`;
      }
    });
  }

  // ── Merge Multiple Files into 1 PDF ───────────────────────────────────────
  async function mergeFilesAction(itemIds, saveAs = false) {
    const ids = (itemIds || []).filter((id) => state.queue.some((q) => q.id === id));
    if (ids.length < 2) {
      showToast(t("err_need_two_merge"), 3200);
      return;
    }
    showToast("…", 8000);
    const res = await api().merge_items_to_single_file(ids, false, Boolean(saveAs));
    if (!res || !res.ok) {
      if (!res || !res.cancelled) showToast((res && res.error) || "Merge failed", 4000);
      return;
    }
    state.queue = res.queue;
    state.totals = res.totals;
    state.selectedIds.clear();
    if (res.item_id) {
      state.selectedIds.add(res.item_id);
      state.lastAnchorId = res.item_id;
    }
    renderTotals();
    renderQueue();
    showToast(t("toast_merged_ok", { count: ids.length, pages: res.pages }), 4000);
  }

  // ── Single-Page Multi-Image / ID Card Front & Back Composer Studio ────────
  const CMP_PAPER_CM = {
    a4: [21.0, 29.7],
    a5: [14.8, 21.0],
    letter: [21.59, 27.94],
    a3: [29.7, 42.0],
  };

  function updateComposePaperDims() {
    const base = CMP_PAPER_CM[state.cmp.paperSize] || CMP_PAPER_CM.a4;
    if (state.cmp.orientation === "landscape") {
      state.cmp.paperWcm = Math.max(base[0], base[1]);
      state.cmp.paperHcm = Math.min(base[0], base[1]);
    } else {
      state.cmp.paperWcm = Math.min(base[0], base[1]);
      state.cmp.paperHcm = Math.max(base[0], base[1]);
    }
    $("cmpPaperInfo").textContent = `${state.cmp.paperSize.toUpperCase()} · ${state.cmp.paperWcm.toFixed(1)} × ${state.cmp.paperHcm.toFixed(1)} cm`;
    layoutComposePaperViewport();
  }

  function layoutComposePaperViewport() {
    const wrap = $("cmpCanvasWrap");
    const paper = $("cmpPaper");
    if (!wrap || !paper) return;
    const availW = Math.max(260, wrap.clientWidth - 48);
    const availH = Math.max(260, wrap.clientHeight - 48);
    const pxPerCm = Math.min(availW / state.cmp.paperWcm, availH / state.cmp.paperHcm);
    paper.style.width = `${Math.round(state.cmp.paperWcm * pxPerCm)}px`;
    paper.style.height = `${Math.round(state.cmp.paperHcm * pxPerCm)}px`;
    paper.style.setProperty("--cmp-cm-px", `${pxPerCm.toFixed(2)}px`);
    paper.classList.toggle("show-grid", Boolean(state.cmp.showGrid));
  }

  function applyComposePreset(presetKey) {
    const items = state.cmp.items;
    if (!items.length) return;
    const pw = state.cmp.paperWcm;
    const ph = state.cmp.paperHcm;

    document.querySelectorAll("#cmpPresets .cmp-preset-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.preset === presetKey);
    });

    if (presetKey === "id_card" || presetKey === "id_large") {
      // Real ISO/IEC 7810 ID-1 card size (Saudi National ID / Iqama / License): 8.56 × 5.4 cm
      const cardW = presetKey === "id_large" ? 10.5 : 8.56;
      const cardH = presetKey === "id_large" ? 6.6 : 5.4;
      const gapY = 1.8;
      const startY = Math.max(1.5, Math.min(4.2, (ph - (items.length * cardH + Math.max(0, items.length - 1) * gapY)) / 2));
      items.forEach((it, idx) => {
        const col = items.length > 4 ? idx % 2 : 0;
        const row = items.length > 4 ? Math.floor(idx / 2) : idx;
        it.w_cm = cardW;
        it.h_cm = cardH;
        it.x_cm = items.length > 4
          ? Number(((pw - 2 * cardW - 1.2) / 2 + col * (cardW + 1.2)).toFixed(2))
          : Number(((pw - cardW) / 2).toFixed(2));
        it.y_cm = Number(Math.min(ph - cardH - 0.5, startY + row * (cardH + gapY)).toFixed(2));
      });
    } else if (presetKey === "stack2") {
      const margin = 1.2;
      const gap = 0.8;
      const count = Math.max(2, items.length);
      const slotH = (ph - margin * 2 - gap * (count - 1)) / count;
      const slotW = pw - margin * 2;
      items.forEach((it, idx) => {
        const asp = it.rotation % 180 === 0 ? it.aspect : 1 / Math.max(it.aspect, 0.1);
        let w = slotW;
        let h = w / Math.max(asp, 0.1);
        if (h > slotH) { h = slotH; w = h * asp; }
        it.w_cm = Number(w.toFixed(2));
        it.h_cm = Number(h.toFixed(2));
        it.x_cm = Number(((pw - w) / 2).toFixed(2));
        it.y_cm = Number((margin + idx * (slotH + gap) + (slotH - h) / 2).toFixed(2));
      });
    } else if (presetKey === "side2") {
      const margin = 1.0;
      const gap = 0.8;
      const cols = Math.min(2, Math.max(2, items.length));
      const rows = Math.ceil(items.length / cols);
      const slotW = (pw - margin * 2 - gap * (cols - 1)) / cols;
      const slotH = (ph - margin * 2 - gap * (rows - 1)) / rows;
      items.forEach((it, idx) => {
        const c = idx % cols;
        const r = Math.floor(idx / cols);
        const asp = it.rotation % 180 === 0 ? it.aspect : 1 / Math.max(it.aspect, 0.1);
        let w = slotW;
        let h = w / Math.max(asp, 0.1);
        if (h > slotH) { h = slotH; w = h * asp; }
        it.w_cm = Number(w.toFixed(2));
        it.h_cm = Number(h.toFixed(2));
        it.x_cm = Number((margin + c * (slotW + gap) + (slotW - w) / 2).toFixed(2));
        it.y_cm = Number((margin + r * (slotH + gap) + (slotH - h) / 2).toFixed(2));
      });
    } else if (presetKey === "grid4") {
      const margin = 1.0;
      const gap = 0.8;
      const cols = 2;
      const rows = Math.max(2, Math.ceil(items.length / 2));
      const slotW = (pw - margin * 2 - gap) / cols;
      const slotH = (ph - margin * 2 - gap * (rows - 1)) / rows;
      items.forEach((it, idx) => {
        const c = idx % cols;
        const r = Math.floor(idx / cols);
        const asp = it.rotation % 180 === 0 ? it.aspect : 1 / Math.max(it.aspect, 0.1);
        let w = slotW;
        let h = w / Math.max(asp, 0.1);
        if (h > slotH) { h = slotH; w = h * asp; }
        it.w_cm = Number(w.toFixed(2));
        it.h_cm = Number(h.toFixed(2));
        it.x_cm = Number((margin + c * (slotW + gap) + (slotW - w) / 2).toFixed(2));
        it.y_cm = Number((margin + r * (slotH + gap) + (slotH - h) / 2).toFixed(2));
      });
    }

    renderComposeItemsList();
    renderComposeCanvas();
    syncComposeInspector();
  }

  function renderComposeItemsList() {
    const list = $("cmpItemsList");
    list.innerHTML = "";
    state.cmp.items.forEach((it, idx) => {
      const row = document.createElement("div");
      row.className = "cmp-layer-row" + (it.uid === state.cmp.selectedUid ? " active" : "");
      row.innerHTML = `
        <img class="cmp-layer-thumb" src="${it.image}" alt="" />
        <div class="cmp-layer-meta">
          <div class="cmp-layer-name">${idx + 1}. ${escapeHtml(it.name)}</div>
          <div class="cmp-layer-dim">${it.w_cm.toFixed(1)} × ${it.h_cm.toFixed(1)} cm${it.rotation ? ` · ${it.rotation}°` : ""}</div>
        </div>
      `;
      row.addEventListener("click", () => {
        state.cmp.selectedUid = it.uid;
        renderComposeItemsList();
        renderComposeCanvas();
        syncComposeInspector();
      });
      list.appendChild(row);
    });
  }

  function syncComposeInspector() {
    const it = state.cmp.items.find((x) => x.uid === state.cmp.selectedUid);
    const panel = $("cmpItemInspector");
    if (!it) {
      panel.style.opacity = "0.45";
      panel.style.pointerEvents = "none";
      return;
    }
    panel.style.opacity = "1";
    panel.style.pointerEvents = "auto";
    $("cmpSelItemName").textContent = it.name;
    $("cmp_w_cm").value = it.w_cm.toFixed(2);
    $("cmp_h_cm").value = it.h_cm.toFixed(2);
    $("cmp_x_cm").value = it.x_cm.toFixed(2);
    $("cmp_y_cm").value = it.y_cm.toFixed(2);
    $("btnCmpLockAspect").classList.toggle("active", state.cmp.lockAspect);

    const pgRow = $("cmpPageRow");
    if ((it.total_pages || 1) > 1) {
      pgRow.classList.remove("hidden");
      $("cmpItemPage").value = (it.page_index || 0) + 1;
      $("cmpItemPage").max = it.total_pages;
      $("cmpItemPageMax").textContent = `/ ${it.total_pages}`;
    } else {
      pgRow.classList.add("hidden");
    }
  }

  function renderComposeCanvas() {
    const layer = $("cmpLayer");
    layer.innerHTML = "";
    const pw = state.cmp.paperWcm;
    const ph = state.cmp.paperHcm;

    state.cmp.items.forEach((it, idx) => {
      const box = document.createElement("div");
      box.className = "cmp-box" + (it.uid === state.cmp.selectedUid ? " selected" : "");
      box.dataset.uid = String(it.uid);
      box.style.left = `${((it.x_cm / pw) * 100).toFixed(3)}%`;
      box.style.top = `${((it.y_cm / ph) * 100).toFixed(3)}%`;
      box.style.width = `${((it.w_cm / pw) * 100).toFixed(3)}%`;
      box.style.height = `${((it.h_cm / ph) * 100).toFixed(3)}%`;
      box.style.zIndex = String(it.z || idx + 1);

      const rotStyle = it.rotation ? `transform: rotate(${it.rotation}deg);` : "";
      // When rotated 90/270 inside CSS box, swap img inner sizing so image fills cleanly without distortion!
      const isQuarter = it.rotation === 90 || it.rotation === 270;
      const imgInnerStyle = isQuarter
        ? `width:${((it.h_cm / Math.max(it.w_cm, 0.1)) * 100).toFixed(2)}%;height:${((it.w_cm / Math.max(it.h_cm, 0.1)) * 100).toFixed(2)}%;${rotStyle}`
        : rotStyle;

      box.innerHTML = `
        <div class="cmp-box-img-wrap">
          <img class="cmp-box-img" src="${it.image}" alt="" draggable="false" style="${imgInnerStyle}" />
        </div>
        <div class="cmp-box-index">${idx + 1}</div>
        <div class="cmp-box-badge">${it.w_cm.toFixed(1)} × ${it.h_cm.toFixed(1)} cm</div>
        <div class="sel-handle nw" data-handle="nw"></div>
        <div class="sel-handle n" data-handle="n"></div>
        <div class="sel-handle ne" data-handle="ne"></div>
        <div class="sel-handle e" data-handle="e"></div>
        <div class="sel-handle se" data-handle="se"></div>
        <div class="sel-handle s" data-handle="s"></div>
        <div class="sel-handle sw" data-handle="sw"></div>
        <div class="sel-handle w" data-handle="w"></div>
      `;
      layer.appendChild(box);
    });
  }

  function setupComposeCanvasDrag() {
    const layer = $("cmpLayer");
    if (!layer) return;
    let dragUid = null;
    let mode = null;
    let startX = 0;
    let startY = 0;
    let orig = null;

    layer.addEventListener("mousedown", (e) => {
      if (!state.cmp.open || e.button !== 0) return;
      const box = e.target.closest(".cmp-box");
      if (!box) return;
      e.preventDefault();
      e.stopPropagation();
      const uid = Number(box.dataset.uid);
      const it = state.cmp.items.find((x) => x.uid === uid);
      if (!it) return;

      const changedSel = state.cmp.selectedUid !== uid;
      state.cmp.selectedUid = uid;
      it.z = ++state.cmp.maxZ;
      if (changedSel) {
        renderComposeItemsList();
        renderComposeCanvas();
        syncComposeInspector();
      }
      const h = e.target.closest(".sel-handle");
      dragUid = uid;
      mode = h ? h.dataset.handle : "move";
      startX = e.clientX;
      startY = e.clientY;
      orig = { x_cm: it.x_cm, y_cm: it.y_cm, w_cm: it.w_cm, h_cm: it.h_cm };
    });

    window.addEventListener("mousemove", (e) => {
      if (!dragUid || !mode || !orig || !state.cmp.open) return;
      const it = state.cmp.items.find((x) => x.uid === dragUid);
      if (!it) return;
      const lr = layer.getBoundingClientRect();
      if (lr.width < 20 || lr.height < 20) return;
      const dxCm = ((e.clientX - startX) / lr.width) * state.cmp.paperWcm;
      const dyCm = ((e.clientY - startY) / lr.height) * state.cmp.paperHcm;

      const pw = state.cmp.paperWcm;
      const ph = state.cmp.paperHcm;
      let x = orig.x_cm;
      let y = orig.y_cm;
      let w = orig.w_cm;
      let h = orig.h_cm;
      let snapV = false;
      let snapH = false;

      if (mode === "move") {
        x = Math.max(-w * 0.5, Math.min(pw - w * 0.5, orig.x_cm + dxCm));
        y = Math.max(-h * 0.5, Math.min(ph - h * 0.5, orig.y_cm + dyCm));
        // Snap to paper center
        const cx = x + w / 2;
        const cy = y + h / 2;
        if (Math.abs(cx - pw / 2) < 0.35) { x = pw / 2 - w / 2; snapV = true; }
        if (Math.abs(cy - ph / 2) < 0.35) { y = ph / 2 - h / 2; snapH = true; }
        // Snap to align left-edge or center with sibling items!
        for (const other of state.cmp.items) {
          if (other.uid === it.uid) continue;
          if (!snapV && Math.abs((other.x_cm + other.w_cm / 2) - (x + w / 2)) < 0.3) {
            x = other.x_cm + other.w_cm / 2 - w / 2;
            snapV = true;
          } else if (!snapV && Math.abs(other.x_cm - x) < 0.25) {
            x = other.x_cm;
          }
          if (!snapH && Math.abs(other.y_cm - y) < 0.25) {
            y = other.y_cm;
          }
        }
      } else {
        const minCm = 1.2;
        const isCorner = mode.length === 2;
        const origAspect = orig.w_cm / Math.max(orig.h_cm, 0.1);
        let x0 = orig.x_cm;
        let y0 = orig.y_cm;
        let x1 = orig.x_cm + orig.w_cm;
        let y1 = orig.y_cm + orig.h_cm;

        if (mode.includes("w")) x0 = Math.min(x1 - minCm, orig.x_cm + dxCm);
        if (mode.includes("e")) x1 = Math.max(x0 + minCm, orig.x_cm + orig.w_cm + dxCm);
        if (mode.includes("n")) y0 = Math.min(y1 - minCm, orig.y_cm + dyCm);
        if (mode.includes("s")) y1 = Math.max(y0 + minCm, orig.y_cm + orig.h_cm + dyCm);

        if (isCorner && state.cmp.lockAspect) {
          const nw = Math.max(minCm, x1 - x0);
          const nh = nw / Math.max(origAspect, 0.05);
          if (mode.includes("n")) y0 = y1 - nh;
          else y1 = y0 + nh;
        }
        x = x0; y = y0; w = x1 - x0; h = y1 - y0;
      }

      it.x_cm = Number(x.toFixed(2));
      it.y_cm = Number(y.toFixed(2));
      it.w_cm = Number(Math.max(1.0, w).toFixed(2));
      it.h_cm = Number(Math.max(1.0, h).toFixed(2));

      $("cmpSnapV").classList.toggle("hidden", !snapV);
      $("cmpSnapH").classList.toggle("hidden", !snapH);
      renderComposeCanvas();
      syncComposeInspector();
    });

    window.addEventListener("mouseup", () => {
      if (!dragUid) return;
      dragUid = null;
      mode = null;
      orig = null;
      $("cmpSnapV").classList.add("hidden");
      $("cmpSnapH").classList.add("hidden");
      renderComposeItemsList();
    });
  }

  async function openComposeModal(itemIds) {
    const ids = (itemIds || []).filter((id) => state.queue.some((q) => q.id === id));
    if (!ids.length) return;

    state.cmp.open = true;
    state.cmp.sourceIds = [...ids];
    state.cmp.items = [];
    state.cmp.selectedUid = null;
    state.cmp.paperSize = "a4";
    state.cmp.orientation = "portrait";
    $("cmpPaperSize").value = "a4";
    $("cmpOrientation").value = "portrait";
    $("cmpShowGrid").checked = state.cmp.showGrid;
    $("composeModal").classList.remove("hidden");
    $("cmpLoading").classList.remove("hidden");
    updateComposePaperDims();

    const res = await api().get_composer_items(ids);
    $("cmpLoading").classList.add("hidden");
    if (!res || !res.ok || !(res.items || []).length) {
      closeComposeModal();
      showToast((res && res.error) || "Could not load files for page composer", 4000);
      return;
    }

    state.cmp.items = res.items.map((it) => ({
      uid: state.cmp.nextUid++,
      source_id: it.source_id,
      path: it.path,
      name: it.name,
      image: it.image,
      page_index: it.page_index || 0,
      total_pages: it.total_pages || 1,
      aspect: it.aspect || 1.585,
      x_cm: 6.22,
      y_cm: 4.0,
      w_cm: 8.56,
      h_cm: 5.4,
      rotation: 0,
      z: ++state.cmp.maxZ,
    }));
    state.cmp.selectedUid = state.cmp.items[0].uid;

    // Default to exact ID Front & Back (8.56 × 5.4 cm) for 1-2 items, or 2x2 grid for 3+ items!
    const defaultPreset = state.cmp.items.length <= 2 ? "id_card" : "grid4";
    applyComposePreset(defaultPreset);
  }

  function closeComposeModal() {
    state.cmp.open = false;
    $("composeModal").classList.add("hidden");
  }

  function bindComposeEvents() {
    $("btnCloseCompose").addEventListener("click", closeComposeModal);
    $("composeModal").addEventListener("click", (e) => {
      if (e.target === $("composeModal")) closeComposeModal();
    });

    $("cmpPaperSize").addEventListener("change", (e) => {
      state.cmp.paperSize = e.target.value;
      updateComposePaperDims();
      renderComposeCanvas();
    });
    $("cmpOrientation").addEventListener("change", (e) => {
      state.cmp.orientation = e.target.value;
      updateComposePaperDims();
      renderComposeCanvas();
    });
    $("cmpShowGrid").addEventListener("change", (e) => {
      state.cmp.showGrid = e.target.checked;
      $("cmpPaper").classList.toggle("show-grid", state.cmp.showGrid);
    });

    $("cmpPresets").addEventListener("click", (e) => {
      const btn = e.target.closest(".cmp-preset-btn");
      if (btn) applyComposePreset(btn.dataset.preset);
    });

    $("btnCmpAddMore").addEventListener("click", async () => {
      $("cmpLoading").classList.remove("hidden");
      const res = await api().pick_files_for_composer();
      $("cmpLoading").classList.add("hidden");
      if (!res || !res.ok || !(res.items || []).length) return;
      res.items.forEach((it) => {
        const w = 8.56;
        const h = Number((w / Math.max(it.aspect || 1.585, 0.2)).toFixed(2));
        const offset = (state.cmp.items.length % 5) * 1.4;
        const newItem = {
          uid: state.cmp.nextUid++,
          source_id: it.source_id,
          path: it.path,
          name: it.name,
          image: it.image,
          page_index: it.page_index || 0,
          total_pages: it.total_pages || 1,
          aspect: it.aspect || 1.585,
          x_cm: Number(Math.max(1, (state.cmp.paperWcm - w) / 2).toFixed(2)),
          y_cm: Number(Math.min(state.cmp.paperHcm - h - 0.5, 4.0 + offset * 4.5).toFixed(2)),
          w_cm: w,
          h_cm: Math.min(state.cmp.paperHcm - 2, h),
          rotation: 0,
          z: ++state.cmp.maxZ,
        };
        state.cmp.items.push(newItem);
        state.cmp.selectedUid = newItem.uid;
      });
      renderComposeItemsList();
      renderComposeCanvas();
      syncComposeInspector();
    });

    const getSel = () => state.cmp.items.find((x) => x.uid === state.cmp.selectedUid);

    $("btnCmpLockAspect").addEventListener("click", () => {
      state.cmp.lockAspect = !state.cmp.lockAspect;
      $("btnCmpLockAspect").classList.toggle("active", state.cmp.lockAspect);
    });

    $("cmp_w_cm").addEventListener("change", (e) => {
      const it = getSel();
      const v = parseFloat(e.target.value);
      if (!it || !v || v <= 0) return;
      const oldAspect = it.w_cm / Math.max(it.h_cm, 0.1);
      it.w_cm = Number(Math.max(1, Math.min(state.cmp.paperWcm, v)).toFixed(2));
      if (state.cmp.lockAspect) {
        it.h_cm = Number(Math.max(1, it.w_cm / Math.max(oldAspect, 0.05)).toFixed(2));
      }
      renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
    });

    $("cmp_h_cm").addEventListener("change", (e) => {
      const it = getSel();
      const v = parseFloat(e.target.value);
      if (!it || !v || v <= 0) return;
      const oldAspect = it.w_cm / Math.max(it.h_cm, 0.1);
      it.h_cm = Number(Math.max(1, Math.min(state.cmp.paperHcm, v)).toFixed(2));
      if (state.cmp.lockAspect) {
        it.w_cm = Number(Math.max(1, it.h_cm * oldAspect).toFixed(2));
      }
      renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
    });

    $("cmp_x_cm").addEventListener("change", (e) => {
      const it = getSel();
      if (!it) return;
      it.x_cm = Number(Math.max(0, Math.min(state.cmp.paperWcm - 0.5, parseFloat(e.target.value) || 0)).toFixed(2));
      renderComposeCanvas(); syncComposeInspector();
    });

    $("cmp_y_cm").addEventListener("change", (e) => {
      const it = getSel();
      if (!it) return;
      it.y_cm = Number(Math.max(0, Math.min(state.cmp.paperHcm - 0.5, parseFloat(e.target.value) || 0)).toFixed(2));
      renderComposeCanvas(); syncComposeInspector();
    });

    $("cmpItemSizePresets").addEventListener("click", (e) => {
      const btn = e.target.closest(".qpill");
      const it = getSel();
      if (!btn || !it) return;
      const w = parseFloat(btn.dataset.w);
      const h = parseFloat(btn.dataset.h);
      if (w > 0 && h > 0) {
        const cx = it.x_cm + it.w_cm / 2;
        const cy = it.y_cm + it.h_cm / 2;
        it.w_cm = w;
        it.h_cm = h;
        it.x_cm = Number(Math.max(0.2, Math.min(state.cmp.paperWcm - w - 0.2, cx - w / 2)).toFixed(2));
        it.y_cm = Number(Math.max(0.2, Math.min(state.cmp.paperHcm - h - 0.2, cy - h / 2)).toFixed(2));
        renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
      }
    });

    $("btnCmpCenterX").addEventListener("click", () => {
      const it = getSel();
      if (!it) return;
      it.x_cm = Number(((state.cmp.paperWcm - it.w_cm) / 2).toFixed(2));
      renderComposeCanvas(); syncComposeInspector();
    });

    $("btnCmpBringFront").addEventListener("click", () => {
      const it = getSel();
      if (!it) return;
      it.z = ++state.cmp.maxZ;
      renderComposeCanvas();
    });

    $("btnCmpRotateItem").addEventListener("click", () => {
      const it = getSel();
      if (!it) return;
      const cx = it.x_cm + it.w_cm / 2;
      const cy = it.y_cm + it.h_cm / 2;
      it.rotation = (it.rotation + 90) % 360;
      const oldW = it.w_cm;
      it.w_cm = it.h_cm;
      it.h_cm = oldW;
      it.x_cm = Number(Math.max(0.2, Math.min(state.cmp.paperWcm - it.w_cm - 0.2, cx - it.w_cm / 2)).toFixed(2));
      it.y_cm = Number(Math.max(0.2, Math.min(state.cmp.paperHcm - it.h_cm - 0.2, cy - it.h_cm / 2)).toFixed(2));
      renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
    });

    $("btnCmpDupItem").addEventListener("click", () => {
      const it = getSel();
      if (!it) return;
      const copy = Object.assign({}, it, {
        uid: state.cmp.nextUid++,
        y_cm: Number(Math.min(state.cmp.paperHcm - it.h_cm - 0.5, it.y_cm + it.h_cm + 1.4).toFixed(2)),
        z: ++state.cmp.maxZ,
      });
      state.cmp.items.push(copy);
      state.cmp.selectedUid = copy.uid;
      renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
    });

    $("btnCmpDelItem").addEventListener("click", () => {
      if (!state.cmp.selectedUid) return;
      state.cmp.items = state.cmp.items.filter((x) => x.uid !== state.cmp.selectedUid);
      state.cmp.selectedUid = state.cmp.items[0] ? state.cmp.items[0].uid : null;
      renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
    });

    $("cmpItemPage").addEventListener("change", async (e) => {
      const it = getSel();
      if (!it) return;
      const pg = Math.max(1, Math.min(it.total_pages || 1, parseInt(e.target.value, 10) || 1)) - 1;
      const res = await api().get_composer_item_page(it.path, it.name, it.source_id, pg);
      if (res && res.ok && res.item) {
        it.page_index = res.item.page_index;
        it.image = res.item.image;
        it.aspect = res.item.aspect;
        renderComposeItemsList(); renderComposeCanvas(); syncComposeInspector();
      }
    });

    const submitCompose = async (action) => {
      if (!state.cmp.items.length) return;
      // Sort by z-order so overlapping layers render in exact visual stack order
      const sorted = [...state.cmp.items].sort((a, b) => (a.z || 0) - (b.z || 0));
      const placements = sorted.map((it) => ({
        path: it.path,
        page_index: it.page_index || 0,
        x_cm: it.x_cm,
        y_cm: it.y_cm,
        w_cm: it.w_cm,
        h_cm: it.h_cm,
        rotation: it.rotation || 0,
      }));
      $("cmpLoading").classList.remove("hidden");
      const res = await api().compose_single_page(
        state.cmp.paperSize,
        state.cmp.orientation,
        placements,
        action,
        state.cmp.sourceIds
      );
      $("cmpLoading").classList.add("hidden");
      if (!res || !res.ok) {
        if (!res || !res.cancelled) showToast((res && res.error) || "Compose failed", 4000);
        return;
      }
      if (action === "save") {
        showToast(t("toast_saved_pdf"), 3200);
        return;
      }
      state.queue = res.queue;
      state.totals = res.totals;
      state.selectedIds.clear();
      if (res.item_id) {
        state.selectedIds.add(res.item_id);
        state.lastAnchorId = res.item_id;
      }
      closeComposeModal();
      renderTotals();
      renderQueue();
      showToast(t("toast_composed_ok", { count: placements.length }), 3800);
    };

    $("btnCmpAddQueue").addEventListener("click", () => submitCompose("queue"));
    $("btnCmpPrint").addEventListener("click", () => submitCompose("print"));
    $("btnCmpSavePdf").addEventListener("click", () => submitCompose("save"));

    setupComposeCanvasDrag();
  }

  wireUI();
  if (window.pywebview && window.pywebview.api) {
    init();
  } else {
    window.addEventListener("pywebviewready", init);
  }
})();
