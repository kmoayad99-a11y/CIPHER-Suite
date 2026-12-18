/* CIPHER Drop Floating Shelf UI Controller */

let appState = null;
let dragDepth = 0;
let toastTimer = null;
let booted = false;

const $ = (id) => document.getElementById(id);

function showToast(msg, isError = false) {
  const el = $("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle("error", Boolean(isError));
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), isError ? 4200 : 2400);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function applyTheme(theme) {
  const t = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", t);
  $("icon-sun").classList.toggle("hidden", t === "light");
  $("icon-moon").classList.toggle("hidden", t === "dark");
}

const MOD_LABELS = {
  alt: "Alt + سحب",
  shift: "Shift + سحب",
  ctrl: "Ctrl + سحب",
  any: "Alt/Shift/Ctrl + سحب",
  off: "معطّل",
};

function renderState(state) {
  if (!state) return;
  appState = state;
  const cfg = state.settings || {};

  applyTheme(cfg.theme || "dark");
  $("btn-shake").classList.toggle("active", Boolean(cfg.shake_enabled));
  $("btn-pin").classList.toggle("active", Boolean(cfg.on_top));

  const modVal = cfg.drag_modifier || "any";
  const modSel = $("sel-drag-mod");
  if (modSel) {
    modSel.value = modVal;
    modSel.classList.toggle("active", modVal !== "off");
  }
  const guideKey = $("guide-mod-key");
  if (guideKey) {
    guideKey.textContent = MOD_LABELS[modVal] || "Alt/Shift/Ctrl + سحب";
  }

  const items = state.items || [];
  const results = state.results || [];
  const targets = state.targets || [];
  const quick = state.quick_actions || [];
  const busy = Boolean(state.busy);

  const hasFiles = items.length > 0;
  $("drop-zone").classList.toggle("compact", hasFiles || results.length > 0);
  $("files-section").classList.toggle("hidden", !hasFiles);
  $("targets-section").classList.toggle("hidden", !hasFiles);
  $("results-section").classList.toggle("hidden", results.length === 0);
  $("guide-section").classList.toggle("hidden", hasFiles || results.length > 0);
  $("progress-box").classList.toggle("hidden", !busy);

  // Active shelf files
  $("files-count").textContent = String(items.length);
  const filesList = $("files-list");
  filesList.innerHTML = items
    .map(
      (it) => `
      <div class="file-pill">
        <span class="fmt-badge fmt-${escapeHtml(it.format)}">${escapeHtml(it.format_tag)}</span>
        <div class="file-meta">
          <div class="file-name" title="${escapeHtml(it.path)}">${escapeHtml(it.name)}</div>
          <div class="file-sub">${escapeHtml(it.size_str)}</div>
        </div>
        <button class="remove-btn" data-remove="${escapeHtml(it.id)}" title="إزالة من الرفّ">×</button>
      </div>`
    )
    .join("");

  filesList.querySelectorAll("[data-remove]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const next = await window.pywebview.api.remove_item(btn.dataset.remove);
      renderState(next);
    });
  });

  // Smart auto-hidden source format pill
  const hiddenBadge = $("hidden-fmt-badge");
  if (state.hidden_format) {
    hiddenBadge.textContent = `ملف ${String(state.hidden_format).toUpperCase()} (مخفي تلقائياً)`;
    hiddenBadge.classList.remove("hidden");
  } else if ((state.source_formats || []).length > 1) {
    hiddenBadge.textContent = `ملفات متعددة الصيغ`;
    hiddenBadge.classList.remove("hidden");
  } else {
    hiddenBadge.classList.add("hidden");
  }

  // Conversion Target Grid (automatically excludes source file's own format!)
  const grid = $("targets-grid");
  grid.innerHTML = targets
    .map(
      (t) => `
      <button class="target-btn" data-target="${escapeHtml(t.id)}" ${busy ? "disabled" : ""} title="${escapeHtml(t.desc)}">
        <span class="target-tag fmt-${escapeHtml(t.id)}">${escapeHtml(t.tag)}</span>
        <span class="target-label">${escapeHtml(t.label)}</span>
        <span class="target-desc">${escapeHtml(t.desc)}</span>
      </button>`
    )
    .join("");

  grid.querySelectorAll("[data-target]").forEach((btn) => {
    btn.addEventListener("click", () => startConversion(btn.dataset.target));
  });

  // Quick Actions
  const qa = $("quick-actions");
  qa.innerHTML = quick
    .map(
      (q) => `
      <button class="quick-btn" data-target="${escapeHtml(q.id)}" ${busy ? "disabled" : ""} title="${escapeHtml(q.desc)}">
        <span>${escapeHtml(q.label)}</span>
      </button>`
    )
    .join("");

  qa.querySelectorAll("[data-target]").forEach((btn) => {
    btn.addEventListener("click", () => startConversion(btn.dataset.target));
  });

  // Sibling CIPHER apps bar
  const sib = state.sibling_apps || {};
  const hasPrint = Boolean(sib.cipher_print);
  const hasPdf = Boolean(sib.cipher_pdf);
  $("sibling-bar").classList.toggle("hidden", !(hasPrint || hasPdf));
  $("btn-send-print").classList.toggle("hidden", !hasPrint);
  $("btn-send-pdf").classList.toggle("hidden", !hasPdf);

  // Converted Results Shelf
  const resList = $("results-list");
  resList.innerHTML = results
    .map(
      (r) => `
      <div class="result-card">
        <div class="result-top">
          <span class="fmt-badge fmt-${escapeHtml(r.format)}">${escapeHtml(r.format_tag)}</span>
          <div class="result-info">
            <div class="result-name" title="${escapeHtml(r.path)}">${escapeHtml(r.name)}</div>
            <div class="result-summary">${escapeHtml(r.summary)} • ${escapeHtml(r.elapsed_s)}ث</div>
          </div>
        </div>
        <div class="result-actions">
          <button class="res-btn primary" data-copy="${escapeHtml(r.path)}" title="نسخ الملف للصقه مباشرة بـ Ctrl+V في واتساب أو أي برنامج">📋 نسخ (Ctrl+V)</button>
          <button class="res-btn" data-open="${escapeHtml(r.path)}" title="فتح الملف الآن">▶ فتح</button>
          <button class="res-btn" data-reveal="${escapeHtml(r.path)}" title="إظهار الملف في المجلد">📂 المجلد</button>
          <button class="res-btn" data-reconvert="${escapeHtml(r.path)}" title="إرجاع الناتج للرفّ لتحويله لصيغة أخرى">🔄 تحويل</button>
        </div>
      </div>`
    )
    .join("");

  resList.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cardRes = (appState?.results || []).find((x) => x.path === btn.dataset.copy);
      const pathsToCopy = (cardRes && cardRes.output_paths && cardRes.output_paths.length)
        ? cardRes.output_paths
        : [btn.dataset.copy];
      const r = await window.pywebview.api.copy_files(pathsToCopy);
      if (r && r.ok) {
        const orig = btn.textContent;
        btn.textContent = "✓ تم النسخ!";
        showToast(
          pathsToCopy.length > 1
            ? `تم نسخ ${pathsToCopy.length} ملفات — الصقها مباشرة بـ Ctrl+V!`
            : "تم نسخ الملف — الصقه مباشرة بـ Ctrl+V في أي تطبيق!"
        );
        setTimeout(() => (btn.textContent = orig), 1600);
      } else {
        showToast((r && r.error) || "تعذر نسخ الملف", true);
      }
    });
  });

  resList.querySelectorAll("[data-open]").forEach((btn) => {
    btn.addEventListener("click", () => window.pywebview.api.open_file(btn.dataset.open));
  });

  resList.querySelectorAll("[data-reveal]").forEach((btn) => {
    btn.addEventListener("click", () => window.pywebview.api.reveal_file(btn.dataset.reveal));
  });

  resList.querySelectorAll("[data-reconvert]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const next = await window.pywebview.api.load_result_to_shelf(btn.dataset.reconvert);
      renderState(next);
      showToast("تم تحميل الملف على الرفّ — اختر الصيغة الجديدة");
    });
  });
}

async function startConversion(targetId) {
  if (!window.pywebview || !window.pywebview.api) return;
  $("progress-fill").style.width = "18%";
  $("progress-label").textContent = "جاري التحضير والتحويل...";
  const res = await window.pywebview.api.convert_items(targetId);
  if (res && !res.ok && res.error) {
    showToast(res.error, true);
  }
}

// Python -> JS live callbacks
window.onCipherDropState = (state) => {
  renderState(state);
};

window.onCipherDropSummoned = () => {
  const dz = $("drop-zone");
  if (!dz) return;
  dz.classList.remove("summoned");
  void dz.offsetWidth;
  dz.classList.add("summoned");
};

window.onCipherDropProgress = (info) => {
  $("progress-box").classList.remove("hidden");
  $("progress-label").textContent = info.label || "جاري التحويل...";
  const pct = Math.max(15, Math.min(95, Math.round((info.current / Math.max(1, info.total)) * 90)));
  $("progress-fill").style.width = `${pct}%`;
};

window.onCipherDropComplete = (payload) => {
  if (payload && payload.state) {
    renderState(payload.state);
  }
  const created = (payload && payload.created) || [];
  const errors = (payload && payload.errors) || [];
  if (created.length > 0 && errors.length === 0) {
    showToast(`✓ تم تحويل ${created.length} ملف بنجاح وحفظه بجانب الأصل`);
  } else if (errors.length > 0) {
    const extra = errors.length > 1 ? ` (+${errors.length - 1} أخطاء أخرى)` : "";
    showToast(`تنبيه: ${errors[0]}${extra}`, true);
  }
};

// Native Drag & Drop handlers (WebView2 CoreWebView2File path consumer)
function setupDragAndDrop() {
  const overlay = $("drop-overlay");

  document.addEventListener("dragenter", (e) => {
    e.preventDefault();
    e.stopPropagation();
    dragDepth += 1;
    overlay.classList.remove("hidden");
  });

  document.addEventListener("dragover", (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
  });

  document.addEventListener("dragleave", (e) => {
    e.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) overlay.classList.add("hidden");
  });

  document.addEventListener("drop", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    dragDepth = 0;
    overlay.classList.add("hidden");
    const files = e.dataTransfer && e.dataTransfer.files;
    if (
      files &&
      files.length > 0 &&
      window.chrome &&
      window.chrome.webview &&
      window.chrome.webview.postMessageWithAdditionalObjects
    ) {
      window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", files);
    }
    if (window.pywebview && window.pywebview.api) {
      const next = await window.pywebview.api.consume_dropped_files();
      renderState(next);
      if (next && next.ignored_count > 0) {
        showToast(`تم تجاهل ${next.ignored_count} ملف بصيغة غير مدعومة`, true);
      }
    }
  });
  document.addEventListener("dragend", () => {
    dragDepth = 0;
    overlay.classList.add("hidden");
  });

  window.addEventListener("blur", () => {
    dragDepth = 0;
    overlay.classList.add("hidden");
  });
}

function setupControls() {
  // Native Win32 HTCAPTION window drag from anywhere on the topbar except buttons/selects!
  const topbar = $("topbar");
  if (topbar) {
    topbar.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest(".win-controls, button, select, option, input")) return;
      e.preventDefault();
      if (window.pywebview && window.pywebview.api && window.pywebview.api.start_window_drag) {
        window.pywebview.api.start_window_drag();
      }
    });
  }

  const dz = $("drop-zone");
  const openPicker = async () => {
    if (!window.pywebview) return;
    const next = await window.pywebview.api.pick_files();
    renderState(next);
    if (next && next.ignored_count > 0) {
      showToast(`تم تجاهل ${next.ignored_count} ملف بصيغة غير مدعومة`, true);
    }
  };
  dz.addEventListener("click", openPicker);
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      openPicker();
    }
  });

  $("btn-clear-shelf").addEventListener("click", async () => {
    const next = await window.pywebview.api.clear_shelf();
    renderState(next);
  });

  $("btn-clear-results").addEventListener("click", async () => {
    const next = await window.pywebview.api.clear_results();
    renderState(next);
  });

  $("sel-drag-mod").addEventListener("change", async (e) => {
    const val = e.target.value;
    const next = await window.pywebview.api.set_drag_modifier(val);
    renderState(next);
    showToast(val === "off" ? "تم إيقاف اختصار السحب بالزر" : `✓ تم التفعيل: ${MOD_LABELS[val] || val}`);
  });

  $("btn-shake").addEventListener("click", async () => {
    const cur = Boolean(appState?.settings?.shake_enabled);
    const next = await window.pywebview.api.set_shake_enabled(!cur);
    renderState(next);
    showToast(!cur ? "✓ تم تفعيل فتح الرفّ بهزّ الماوس" : "تم إيقاف فتح الرفّ بهزّ الماوس");
  });

  $("btn-pin").addEventListener("click", async () => {
    const cur = Boolean(appState?.settings?.on_top);
    const next = await window.pywebview.api.set_on_top(!cur);
    renderState(next);
    showToast(!cur ? "✓ الرفّ مثبّت فوق جميع النوافذ" : "تم فكّ التثبيت");
  });

  $("btn-theme").addEventListener("click", async () => {
    const cur = appState?.settings?.theme === "light" ? "light" : "dark";
    const next = await window.pywebview.api.set_theme(cur === "dark" ? "light" : "dark");
    renderState(next);
  });

  if ($("btn-hide")) {
    $("btn-hide").addEventListener("click", () => {
      window.pywebview.api.hide_to_tray();
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !appState?.busy && window.pywebview && window.pywebview.api) {
      window.pywebview.api.hide_to_tray();
    }
  });

  $("btn-send-print").addEventListener("click", async () => {
    const res = await window.pywebview.api.send_to_app("cipher_print", []);
    if (res && res.ok) showToast("✓ تم إرسال الملفات إلى CIPHER Print");
    else showToast((res && res.error) || "تعذر فتح CIPHER Print", true);
  });

  $("btn-send-pdf").addEventListener("click", async () => {
    const res = await window.pywebview.api.send_to_app("cipher_pdf", []);
    if (res && res.ok) showToast("✓ تم فتح الملفات في CIPHER PDF Studio");
    else showToast((res && res.error) || "تعذر فتح PDF Studio", true);
  });
}

async function boot() {
  if (booted) return;
  booted = true;
  setupDragAndDrop();
  setupControls();
  if (window.pywebview && window.pywebview.api) {
    const st = await window.pywebview.api.get_state();
    renderState(st);
  }
}

window.addEventListener("pywebviewready", boot);
if (window.pywebview && window.pywebview.api) {
  boot();
}
