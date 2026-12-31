(function (global) {
  "use strict";

  var PT_PER_CM = 72.0 / 2.54;
  var PT_PER_MM = 72.0 / 25.4;

  function toUnitVal(pt, unit) {
    return unit === "mm" ? +(pt / PT_PER_MM).toFixed(2) : +(pt / PT_PER_CM).toFixed(3);
  }

  function unitToPt(val, unit) {
    var n = parseFloat(val);
    if (isNaN(n)) return 0;
    return unit === "mm" ? n * PT_PER_MM : n * PT_PER_CM;
  }

  function unitLabel(ctx) {
    return ctx.unit === "mm" ? "مم" : "سم";
  }

  function esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function buildScopeHtml(doc, prefix) {
    var total = doc.page_count || 1;
    var cur = doc.current_page || 1;
    return (
      '<div class="wiz-section">' +
        '<h4>نطاق الصفحات</h4>' +
        '<div class="two-col">' +
          '<div class="radio-stack">' +
            '<label class="radio-row"><input type="radio" name="' + prefix + '-scope" value="current" ' + (total === 1 ? 'checked' : '') + ' /> الصفحة الحالية (' + cur + ')</label>' +
            '<label class="radio-row"><input type="radio" name="' + prefix + '-scope" value="all" ' + (total > 1 ? 'checked' : '') + ' /> جميع الصفحات (1 – ' + total + ')</label>' +
            '<label class="radio-row"><input type="radio" name="' + prefix + '-scope" value="range" /> من <input id="' + prefix + '-start" type="number" min="1" max="' + total + '" value="1" style="width:54px" /> إلى <input id="' + prefix + '-end" type="number" min="1" max="' + total + '" value="' + total + '" style="width:54px" /></label>' +
          '</div>' +
          '<div class="radio-stack">' +
            '<label class="radio-row"><input type="radio" name="' + prefix + '-subset" value="all" checked /> جميع صفحات النطاق</label>' +
            '<label class="radio-row"><input type="radio" name="' + prefix + '-subset" value="odd" /> الصفحات الفردية فقط</label>' +
            '<label class="radio-row"><input type="radio" name="' + prefix + '-subset" value="even" /> الصفحات الزوجية فقط</label>' +
          '</div>' +
        '</div>' +
      '</div>'
    );
  }

  function readScopeObj(prefix, doc) {
    var scEl = document.querySelector('input[name="' + prefix + '-scope"]:checked');
    var subEl = document.querySelector('input[name="' + prefix + '-subset"]:checked');
    return {
      scope: scEl ? scEl.value : "all",
      current_page: doc.current_page || 1,
      start_page: parseInt((document.getElementById(prefix + "-start") || {}).value || "1", 10) || 1,
      end_page: parseInt((document.getElementById(prefix + "-end") || {}).value || String(doc.page_count), 10) || doc.page_count,
      subset: subEl ? subEl.value : "all"
    };
  }

  function buildSheetSelectOptions(presets, selectedId) {
    return presets.map(function (p) {
      return '<option value="' + esc(p.id) + '" ' + (p.id === selectedId ? "selected" : "") + '>' + esc(p.name) + "</option>";
    }).join("") + '<option value="custom" ' + (selectedId === "custom" ? "selected" : "") + ">مقاس مخصص آخر...</option>";
  }

  // -------------------------------------------------------------------------
  // 1. Booklet Wizard (Supports Multi-Copy on Sheet + 0.1pt Manual Crop Marks)
  // -------------------------------------------------------------------------
  function openBookletWizard(ctx) {
    var doc = ctx.doc;
    var uLbl = unitLabel(ctx);
    var activeStep = 1;
    var previewSheetIdx = 0;
    var previewBack = false;
    var lastMeta = null;

    var defGap = ctx.unit === "mm" ? 8 : 0.8;
    var defMargin = ctx.unit === "mm" ? 8 : 0.8;
    var defCropLen = ctx.unit === "mm" ? 8 : 0.8;
    var defCropOff = ctx.unit === "mm" ? 1.5 : 0.15;

    var sheetOpts = buildSheetSelectOptions(ctx.presets, "digital_sheet");
    ctx.openModal("📖", "معالج إنشاء الكتيّب وتكراره على الشيت (Create Booklet)",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="wiz-steps-bar">' +
            '<button type="button" class="step-pill active" data-bstep="1">1. الشيت والتكرار</button>' +
            '<button type="button" class="step-pill" data-bstep="2">2. التجليد والقص</button>' +
            '<button type="button" class="step-pill" data-bstep="3">3. الوجوه والظهور</button>' +
            '<button type="button" class="step-pill" data-bstep="4">4. المحاذاة</button>' +
          '</div>' +

          '<div class="wiz-section" id="bk-panel-1">' +
            '<h4>مقاس الورقة / الشيت وتكرار الكتيّب</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="bk-size" value="double_largest" checked /> مقاس الكتيّب الفعلي 100% (تلقائي حسب الصفحات)</label>' +
              '<label class="radio-row"><input type="radio" name="bk-size" value="a4_landscape" /> ورقة A4 (29.7 × 21 سم)</label>' +
              '<label class="radio-row"><input type="radio" name="bk-size" value="letter_landscape" /> ورقة US Letter (27.94 × 21.59 سم)</label>' +
              '<label class="radio-row"><input type="radio" name="bk-size" value="custom_sheet" /> اختيار مقاس شيت الطباعة (مثل 33×48.7 سم) أو مخصص:</label>' +
            '</div>' +
            '<select id="bk-sheet-preset" class="hidden">' + sheetOpts + "</select>" +
            '<div id="bk-custom-dims" class="two-col hidden">' +
              '<div class="field-row"><label>العرض (' + uLbl + ')</label><input id="bk-cw" type="number" step="0.1" value="' + toUnitVal(33 * PT_PER_CM, ctx.unit) + '" /></div>' +
              '<div class="field-row"><label>الارتفاع (' + uLbl + ')</label><input id="bk-ch" type="number" step="0.1" value="' + toUnitVal(48.7 * PT_PER_CM, ctx.unit) + '" /></div>' +
            '</div>' +

            '<div style="border-top:1px solid var(--border);padding-top:8px;margin-top:4px;display:flex;flex-direction:column;gap:8px">' +
              '<div class="inline-inline" style="justify-content:space-between">' +
                '<strong style="font-size:12.5px;color:var(--accent)">تكرار الكتيّب في نفس الشيت:</strong>' +
                '<div class="inline-inline">' +
                  '<button type="button" class="qty-pill active" data-bk-qty="1">1 كتيّب</button>' +
                  '<button type="button" class="qty-pill" data-bk-qty="2">2 (مثل 2×A5)</button>' +
                  '<button type="button" class="qty-pill" data-bk-qty="3">3</button>' +
                  '<button type="button" class="qty-pill" data-bk-qty="4">4</button>' +
                  '<input id="bk-copies" type="number" min="1" max="16" value="1" style="width:54px" />' +
                '</div>' +
              '</div>' +
              '<div id="bk-repeat-opts" class="hidden" style="display:flex;flex-direction:column;gap:8px">' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>ترتيب التكرار بالشيت</label>' +
                    '<select id="bk-layout"><option value="auto" selected>تلقائي (أفضل احتواء 100%)</option><option value="stack_v">فوق بعض عمودياً (مثل 2× A5)</option><option value="side_h">بجانب بعض أفقياً</option><option value="grid">شبكة تلقائية</option></select>' +
                  '</div>' +
                  '<div class="field-row"><label>اتجاه الشيت</label>' +
                    '<select id="bk-orient"><option value="auto" selected>تلقائي (أعلى مقياس)</option><option value="portrait">عمودي (Portrait)</option><option value="landscape">أفقي (Landscape)</option></select>' +
                  '</div>' +
                '</div>' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>الفراغ بين الكتيّبات (' + uLbl + ')</label><input id="bk-copy-gap" type="number" step="0.1" min="0" value="' + defGap + '" /></div>' +
                  '<div class="field-row"><label>هامش أطراف الشيت (' + uLbl + ')</label><input id="bk-edge-m" type="number" step="0.1" min="0" value="' + defMargin + '" /></div>' +
                '</div>' +
                '<div class="field-row"><label>التحكم بالمقاس داخل الشيت</label>' +
                  '<select id="bk-scale-mode"><option value="actual_or_shrink" selected>الحجم الفعلي 100% (تصغير فقط إذا كان أكبر من الشيت)</option><option value="fit_sheet">تكبير/تصغير تلقائي ليملأ المساحة</option></select>' +
                '</div>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section hidden" id="bk-panel-2">' +
            '<h4>طريقة التجليد واتجاه القراءة</h4>' +
            '<label class="radio-row"><input type="radio" name="bk-bind" value="saddle_stitched" checked /> تدبيس منتصف (Saddle Stitched — طي جميع الأوراق من المنتصف)</label>' +
            '<div class="field-row" style="margin-top:4px"><label>اتجاه فتح الكتيّب</label>' +
              '<div class="radio-stack">' +
                '<label class="radio-row"><input type="radio" name="bk-dir" value="rtl" checked /> عربي (يمين ← يسار — الغلاف من اليمين)</label>' +
                '<label class="radio-row"><input type="radio" name="bk-dir" value="ltr" /> إنجليزي (يسار → يمين)</label>' +
              '</div>' +
            '</div>' +
            '<div style="border-top:1px solid var(--border);padding-top:8px;margin-top:4px;display:flex;flex-direction:column;gap:7px">' +
              '<h4>حدود القص اليدوي وعلامة خط الطي</h4>' +
              '<label class="check-row"><input id="bk-crop-on" type="checkbox" /> إضافة حدود قص يدوي (مقصلة) حول الكتيّب</label>' +
              '<label class="check-row"><input id="bk-fold-on" type="checkbox" /> إضافة علامة خط الطي بالمنتصف</label>' +
              '<div id="bk-crop-opts" class="hidden" style="display:flex;flex-direction:column;gap:6px">' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>طول الحد (' + uLbl + ')</label><input id="bk-crop-len" type="number" step="0.05" min="0.1" value="' + defCropLen + '" /></div>' +
                  '<div class="field-row"><label>البعد عن التصميم (' + uLbl + ')</label><input id="bk-crop-off" type="number" step="0.05" min="0" value="' + defCropOff + '" /></div>' +
                '</div>' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>السماكة ثابتة (pt)</label><input id="bk-crop-width" type="number" step="0.05" min="0.05" value="0.5" /></div>' +
                  '<div class="field-row"><label>نمط الحدود</label><select id="bk-crop-style"><option value="manual_extended" selected>قص يدوي طويل (مقصلة)</option><option value="outer_only">خارجي فقط</option><option value="all">كل ركن</option></select></div>' +
                '</div>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section hidden" id="bk-panel-3">' +
            '<h4>ترتيب الوجوه والظهور (Fronts &amp; Backs)</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="bk-fb" value="interleave_normal" checked /> متداخل عادي (وجه، قفا، وجه، قفا — للدوبلكس أو وجه واحد)</label>' +
              '<label class="radio-row"><input type="radio" name="bk-fb" value="interleave_flip_backs" /> متداخل مع قلب الظهور 180° عمودياً</label>' +
              '<label class="radio-row"><input type="radio" name="bk-fb" value="fronts_then_backs_normal" /> جميع الوجوه أولاً ثم جميع الظهور (عادي)</label>' +
              '<label class="radio-row"><input type="radio" name="bk-fb" value="fronts_then_backs_reverse" /> جميع الوجوه أولاً ثم الظهور معكوسة الترتيب</label>' +
              '<label class="radio-row"><input type="radio" name="bk-fb" value="two_docs_normal" /> إنشاء مستندين منفصلين: ملف الوجوه + ملف الظهور</label>' +
              '<label class="radio-row"><input type="radio" name="bk-fb" value="two_docs_reverse" /> إنشاء مستندين منفصلين (مع عكس ترتيب ملف الظهور)</label>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section hidden" id="bk-panel-4">' +
            '<h4>محاذاة الصفحات داخل نصفي الورقة (L | R)</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="bk-align" value="center_half" checked /> توسيط كل صفحة داخل نصفها المخصص (موصى به)</label>' +
              '<label class="radio-row"><input type="radio" name="bk-align" value="pull_to_spine" /> سحب الصفحات نحو خط الطي بالمنتصف (ملتصقة بالظهر L|R)</label>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header">' +
            '<span>معاينة الكتيّب ومكان الطي</span>' +
            '<div class="inline-inline">' +
              '<button type="button" id="bk-prev-face" class="tb-btn">وجه / قفا</button>' +
              '<button type="button" id="bk-prev-sh-dec" data-prev-nav="dec" class="tb-icon-btn" title="الورقة السابقة (سهم يمين / أعلى)">◀</button>' +
              '<span id="bk-prev-sh-lbl">ورقة 1</span>' +
              '<button type="button" id="bk-prev-sh-inc" data-prev-nav="inc" class="tb-icon-btn" title="الورقة التالية (سهم يسار / أسفل)">▶</button>' +
            '</div>' +
          '</div>' +
          '<div class="prev-canvas-wrap"><canvas id="bk-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>الأوراق / التكرار</span><strong id="bk-st-sheets">—</strong></div>' +
            '<div><span>مقاس الشيت</span><strong id="bk-st-size">—</strong></div>' +
            '<div><span>نسبة التكبير/التصغير</span><strong id="bk-st-scale">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<button type="button" id="bk-btn-prev" class="btn-secondary hidden">السابق</button>' +
      '<span id="bk-warn-msg" style="flex:1;color:#fca5a5;font-size:12px"></span>' +
      '<button type="button" id="bk-btn-next" class="btn-secondary">التالي</button>' +
      '<button type="button" id="bk-btn-finish" class="btn-primary">إنشاء الكتيّب الآن</button>'
    );

    function collectCfg() {
      var szMode = document.querySelector('input[name="bk-size"]:checked').value;
      var pid = document.getElementById("bk-sheet-preset").value;
      var swPt, shPt;
      if (pid === "custom") {
        swPt = unitToPt(document.getElementById("bk-cw").value, ctx.unit);
        shPt = unitToPt(document.getElementById("bk-ch").value, ctx.unit);
      } else {
        var found = ctx.presets.find(function (x) { return x.id === pid; });
        swPt = (found ? found.w_cm : 33.0) * PT_PER_CM;
        shPt = (found ? found.h_cm : 48.7) * PT_PER_CM;
      }
      var copies = Math.max(1, Math.min(16, parseInt(document.getElementById("bk-copies").value || "1", 10) || 1));
      var cropOn = document.getElementById("bk-crop-on").checked;
      var foldOn = document.getElementById("bk-fold-on").checked;
      var useMargin = copies > 1 || cropOn || foldOn;
      var edgeM = useMargin ? unitToPt(document.getElementById("bk-edge-m").value, ctx.unit) : 0;
      var copyGap = copies > 1 ? unitToPt(document.getElementById("bk-copy-gap").value, ctx.unit) : 0;
      return {
        size_mode: szMode,
        sheet_w_pt: swPt,
        sheet_h_pt: shPt,
        copies_per_sheet: copies,
        repeat_layout: document.getElementById("bk-layout").value,
        sheet_orientation: document.getElementById("bk-orient").value,
        copy_gap_pt: copyGap,
        edge_margin_pt: edgeM,
        scale_mode: copies > 1 ? document.getElementById("bk-scale-mode").value : (szMode === "double_largest" ? "actual_or_shrink" : "fit_sheet"),
        add_crop_marks: cropOn,
        add_fold_marks: foldOn,
        crop_length_pt: unitToPt(document.getElementById("bk-crop-len").value, ctx.unit),
        crop_offset_pt: unitToPt(document.getElementById("bk-crop-off").value, ctx.unit),
        crop_width_pt: parseFloat(document.getElementById("bk-crop-width").value || "0.5") || 0.5,
        crop_style: document.getElementById("bk-crop-style").value,
        reading_dir: document.querySelector('input[name="bk-dir"]:checked').value,
        front_back_mode: document.querySelector('input[name="bk-fb"]:checked').value,
        align_mode: document.querySelector('input[name="bk-align"]:checked').value
      };
    }

    function applyMultiCopyDefaults(copies) {
      if (copies > 1) {
        var doubleRadio = document.querySelector('input[name="bk-size"][value="double_largest"]');
        var customRadio = document.querySelector('input[name="bk-size"][value="custom_sheet"]');
        if (doubleRadio && doubleRadio.checked && customRadio) {
          customRadio.checked = true;
        }
        document.getElementById("bk-crop-on").checked = true;
        document.getElementById("bk-fold-on").checked = true;
      }
    }

    function switchStep(st) {
      activeStep = Math.max(1, Math.min(4, st));
      for (var i = 1; i <= 4; i++) {
        document.getElementById("bk-panel-" + i).classList.toggle("hidden", i !== activeStep);
      }
      var pills = document.querySelectorAll('[data-bstep]');
      for (var j = 0; j < pills.length; j++) {
        pills[j].classList.toggle("active", parseInt(pills[j].getAttribute("data-bstep"), 10) === activeStep);
      }
      document.getElementById("bk-btn-prev").classList.toggle("hidden", activeStep === 1);
      document.getElementById("bk-btn-next").classList.toggle("hidden", activeStep === 4);
    }

    function syncCond() {
      var szMode = document.querySelector('input[name="bk-size"]:checked').value;
      document.getElementById("bk-sheet-preset").classList.toggle("hidden", szMode !== "custom_sheet");
      var pid = document.getElementById("bk-sheet-preset").value;
      document.getElementById("bk-custom-dims").classList.toggle("hidden", szMode !== "custom_sheet" || pid !== "custom");
      var copies = Math.max(1, Math.min(16, parseInt(document.getElementById("bk-copies").value || "1", 10) || 1));
      document.getElementById("bk-repeat-opts").classList.toggle("hidden", copies <= 1 && szMode === "double_largest");
      document.querySelectorAll("[data-bk-qty]").forEach(function (qBtn) {
        qBtn.classList.toggle("active", parseInt(qBtn.getAttribute("data-bk-qty"), 10) === copies);
      });
      var cropOn = document.getElementById("bk-crop-on").checked;
      document.getElementById("bk-crop-opts").classList.toggle("hidden", !cropOn);
    }

    function redrawBookletLocal() {
      var canvas = document.getElementById("bk-preview-canvas");
      if (!canvas || !lastMeta) return;
      var totalS = Math.max(1, lastMeta.sheet_count || 1);
      previewSheetIdx = Math.max(0, Math.min(totalS - 1, previewSheetIdx));
      document.getElementById("bk-prev-sh-lbl").textContent = "ورقة " + (previewSheetIdx + 1) + " / " + totalS;
      var repInfo = lastMeta.copies_per_sheet > 1 ? (" • " + lastMeta.copies_per_sheet + " كتيب/شيت") : "";
      document.getElementById("bk-st-sheets").textContent = totalS + " ورقات" + repInfo;
      document.getElementById("bk-st-size").textContent = global.StudioPreviews.fmtDim(lastMeta.sheet_w_pt, ctx.unit) + " × " + global.StudioPreviews.fmtDim(lastMeta.sheet_h_pt, ctx.unit);
      document.getElementById("bk-st-scale").textContent = lastMeta.scale_pct + "%";
      global.StudioPreviews.drawBookletPreview(
        canvas,
        lastMeta,
        ctx.thumbMap,
        { unit: ctx.unit, sheetIndex: previewSheetIdx, showBack: previewBack }
      );
    }

    var timer = null;
    function refreshPreview() {
      if (!document.getElementById("bk-sheet-preset")) return;
      syncCond();
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (!document.getElementById("bk-sheet-preset")) return;
        var errEl = document.getElementById("bk-warn-msg");
        var cfg = collectCfg();
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/booklet", cfg).then(function (res) {
          if (!res.ok || !document.getElementById("bk-preview-canvas")) return;
          errEl.textContent = "";
          document.getElementById("bk-btn-finish").disabled = false;
          lastMeta = res.preview;
          redrawBookletLocal();
        }).catch(function (err) {
          if (errEl) errEl.textContent = (err && err.message) || String(err);
          document.getElementById("bk-btn-finish").disabled = true;
        });
      }, 80);
    }

    document.querySelectorAll('[data-bk-qty]').forEach(function (qBtn) {
      qBtn.addEventListener("click", function () {
        var q = parseInt(this.getAttribute("data-bk-qty"), 10) || 1;
        document.getElementById("bk-copies").value = String(q);
        applyMultiCopyDefaults(q);
        refreshPreview();
      });
    });
    document.getElementById("bk-copies").addEventListener("change", function () {
      var q = Math.max(1, Math.min(16, parseInt(this.value || "1", 10) || 1));
      applyMultiCopyDefaults(q);
    });
    document.querySelectorAll('[data-bstep]').forEach(function (btn) {
      btn.addEventListener("click", function () { switchStep(parseInt(this.getAttribute("data-bstep"), 10)); });
    });
    document.getElementById("bk-btn-prev").addEventListener("click", function () { switchStep(activeStep - 1); });
    document.getElementById("bk-btn-next").addEventListener("click", function () { switchStep(activeStep + 1); });
    document.getElementById("bk-prev-face").addEventListener("click", function () {
      previewBack = !previewBack;
      if (lastMeta) redrawBookletLocal(); else refreshPreview();
    });
    document.getElementById("bk-prev-sh-dec").addEventListener("click", function () {
      if (previewSheetIdx > 0) { previewSheetIdx--; if (lastMeta) redrawBookletLocal(); else refreshPreview(); }
    });
    document.getElementById("bk-prev-sh-inc").addEventListener("click", function () {
      if (lastMeta && previewSheetIdx < lastMeta.sheet_count - 1) { previewSheetIdx++; redrawBookletLocal(); }
    });
    document.querySelectorAll("#modal-body input, #modal-body select").forEach(function (el) {
      el.addEventListener("change", refreshPreview);
      el.addEventListener("input", refreshPreview);
    });

    document.getElementById("bk-btn-finish").addEventListener("click", function () {
      clearTimeout(timer);
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/booklet", collectCfg(), "تم إنشاء الكتيّب بنجاح!");
    });
    refreshPreview();
  }

  // -------------------------------------------------------------------------
  // 2 & 3. Shared Grid Wizard: Step & Repeat OR Make N-Up (مع نافذة عرض للتكرار)
  // -------------------------------------------------------------------------
  function openGridWizard(ctx, mode) {
    var doc = ctx.doc;
    var isNup = (mode === "n_up");
    var uLbl = unitLabel(ctx);
    var activeStep = 1;
    var previewSheetIdx = 0;
    var lastLayout = null;
    var itemRotate = 0;
    var repeatCount = 0;
    var sheetOpts = buildSheetSelectOptions(ctx.presets, "digital_sheet");

    var defaultGap = ctx.unit === "mm" ? 0 : 0;
    var defaultEdge = ctx.unit === "mm" ? 0 : 0;
    var defaultCropLen = ctx.unit === "mm" ? 8 : 0.8;
    var defaultCropOff = ctx.unit === "mm" ? 1.5 : 0.15;

    ctx.openModal(
      isNup ? "▦" : "⊞",
      isNup ? "توزيع صفحات في الشيت (Make N-Up)" : "التكرار على الشيت (Step & Repeat)",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="wiz-steps-bar">' +
            '<button type="button" class="step-pill active" data-gstep="1">1. المقياس والتقليم</button>' +
            '<button type="button" class="step-pill" data-gstep="2">2. الهوامش وعلامات القص</button>' +
            '<button type="button" class="step-pill" data-gstep="3">3. مقاس الشيت والشبكة</button>' +
          '</div>' +

          '<div class="wiz-section" id="gr-panel-1">' +
            '<h4>خيارات الإنشاء والمقاس</h4>' +
            '<label class="check-row"><input id="gr-new-doc" type="checkbox" checked /> إنشاء مستند جديد بدلاً من تعديل الملف الحالي</label>' +
            '<label class="check-row"><input id="gr-trim-unused" type="checkbox" /> إزالة الفراغ الزائد حول أطراف الشيت بعد الرص (Trim)</label>' +
            (!isNup ? (
              '<div class="field-row" style="margin-top:4px"><label>عدد الحبات في الشيت</label>' +
                '<div class="inline-inline" style="flex-wrap:wrap;gap:6px">' +
                  '<button type="button" class="qty-pill active" data-gr-qty="0">ملء الشيت (تلقائي)</button>' +
                  '<button type="button" class="qty-pill" data-gr-qty="1">حبة واحدة فقط (1)</button>' +
                  '<input id="gr-repeat-count" type="number" min="0" step="1" value="0" title="0 = ملء الشيت تلقائياً، أو اكتب عدداً محدداً" style="width:74px" />' +
                '</div>' +
                '<span id="gr-qty-hint" class="hint-mini">0 = ملء الشيت بالكامل، أو اختر «حبة واحدة فقط» لوضع نسخة واحدة في الشيت.</span>' +
              '</div>'
            ) : "") +
            '<div class="field-row" style="margin-top:4px"><label>تدوير الشكل داخل الصفحة (بدون تدوير الشيت)</label>' +
              '<div class="inline-inline" style="flex-wrap:wrap;gap:6px">' +
                '<button type="button" class="qty-pill active" data-gr-rot="0">0°</button>' +
                '<button type="button" class="qty-pill" data-gr-rot="90">↻ 90° يمين</button>' +
                '<button type="button" class="qty-pill" data-gr-rot="180">180°</button>' +
                '<button type="button" class="qty-pill" data-gr-rot="270">↺ 270° يسار</button>' +
              '</div>' +
            '</div>' +
            '<div class="field-row" style="margin-top:4px"><label>التحكم بمقاس الصفحات</label>' +
              '<div class="radio-stack">' +
                '<label class="radio-row"><input type="radio" name="gr-scale" value="no" checked /> لا، ضع الصفحات بالحجم الفعلي الكامل 100%</label>' +
                '<label class="radio-row"><input type="radio" name="gr-scale" value="yes" /> نعم، صغّر/كبّر تلقائياً ليناسب الأعمدة والصفوف</label>' +
              '</div>' +
            '</div>' +
            (isNup ? buildScopeHtml(doc, "grn") : "") +
          '</div>' +

          '<div class="wiz-section hidden" id="gr-panel-2">' +
            '<h4>الهوامش وعلامات القص والحدود</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="gr-m-mode" value="none" /> بدون هوامش أو علامات قص</label>' +
              '<label class="radio-row"><input type="radio" name="gr-m-mode" value="margins" checked /> هوامش وعلامات مخصصة</label>' +
            '</div>' +
            '<div id="gr-margins-box" style="display:flex;flex-direction:column;gap:8px;padding-top:4px">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>هامش طرف الشيت (' + uLbl + ')</label><input id="gr-edge-m" type="number" step="0.1" min="0" value="' + defaultEdge + '" /></div>' +
                '<div class="field-row"><label>المسافة بين التكرارات (' + uLbl + ')</label><input id="gr-gap" type="number" step="0.1" min="0" value="' + defaultGap + '" /></div>' +
              '</div>' +
              '<label class="check-row"><input id="gr-adv-m" type="checkbox" /> هوامش ومسافات متقدمة لكل جهة (أعلى/أسفل/يمين/يسار)</label>' +
              '<div id="gr-adv-box" class="hidden" style="display:flex;flex-direction:column;gap:6px">' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>أعلى (' + uLbl + ')</label><input id="gr-mt" type="number" step="0.1" min="0" value="0" /></div>' +
                  '<div class="field-row"><label>أسفل (' + uLbl + ')</label><input id="gr-mb" type="number" step="0.1" min="0" value="0" /></div>' +
                  '<div class="field-row"><label>يمين (' + uLbl + ')</label><input id="gr-mr" type="number" step="0.1" min="0" value="0" /></div>' +
                  '<div class="field-row"><label>يسار (' + uLbl + ')</label><input id="gr-ml" type="number" step="0.1" min="0" value="0" /></div>' +
                '</div>' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>مسافة أفقية (' + uLbl + ')</label><input id="gr-gh" type="number" step="0.1" min="0" value="0" /></div>' +
                  '<div class="field-row"><label>مسافة عمودية (' + uLbl + ')</label><input id="gr-gv" type="number" step="0.1" min="0" value="0" /></div>' +
                '</div>' +
              '</div>' +
              '<label class="check-row"><input id="gr-crop-on" type="checkbox" checked /> إضافة علامات القص (Crop Marks)</label>' +
              '<div id="gr-crop-opts" style="display:flex;flex-direction:column;gap:6px">' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>الطول (' + uLbl + ')</label><input id="gr-crop-len" type="number" step="0.05" min="0.1" value="' + defaultCropLen + '" /></div>' +
                  '<div class="field-row"><label>البعد (' + uLbl + ')</label><input id="gr-crop-off" type="number" step="0.05" min="0" value="' + defaultCropOff + '" /></div>' +
                '</div>' +
                '<div class="two-col">' +
                  '<div class="field-row"><label>السماكة ثابتة (pt)</label><input id="gr-crop-width" type="number" step="0.05" min="0.05" value="0.5" /></div>' +
                  '<div class="field-row"><label>النمط</label><select id="gr-crop-style"><option value="manual_extended" selected>قص يدوي طويل (مقصلة)</option><option value="outer_only">مقصلة خارجي فقط</option><option value="all">شامل كل قطعة</option></select></div>' +
                '</div>' +
              '</div>' +
              '<label class="check-row"><input id="gr-frames" type="checkbox" /> رسم إطار خط رفيع حول كل صفحة</label>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section hidden" id="gr-panel-3">' +
            '<h4>مقاس الشيت وترتيب الشبكة</h4>' +
            '<div class="field-row"><label>مقاس الشيت</label>' +
              '<div class="inline-inline">' +
                '<select id="gr-sheet-id" style="flex:1">' + sheetOpts + '</select>' +
                '<button type="button" id="gr-save-sheet" class="tb-btn" title="حفظ هذا المقاس للاستخدام دائماً">💾 حفظ</button>' +
              '</div>' +
            '</div>' +
            '<div id="gr-custom-sheet" class="two-col hidden">' +
              '<div class="field-row" style="grid-column:1 / -1"><label>اسم المقاس عند الحفظ (اختياري)</label><input id="gr-custom-name" type="text" placeholder="مثال: شيت 35 × 50 سم" /></div>' +
              '<div class="field-row"><label>عرض الشيت (' + uLbl + ')</label><input id="gr-sw" type="number" step="0.1" value="' + toUnitVal(33 * PT_PER_CM, ctx.unit) + '" /></div>' +
              '<div class="field-row"><label>ارتفاع الشيت (' + uLbl + ')</label><input id="gr-sh" type="number" step="0.1" value="' + toUnitVal(48.7 * PT_PER_CM, ctx.unit) + '" /></div>' +
            '</div>' +
            '<div class="inline-inline">' +
              '<label class="radio-row"><input type="radio" name="gr-orient" value="tall" /> عمودي (Tall)</label>' +
              '<label class="radio-row"><input type="radio" name="gr-orient" value="wide" checked /> أفقي (Wide)</label>' +
              '<label class="radio-row"><input type="radio" name="gr-orient" value="best_fit" /> أفضل احتواء تلقائي</label>' +
            '</div>' +
            '<div class="two-col">' +
              '<div class="field-row"><label>أقصى أعمدة (0 = تلقائي)</label><input id="gr-cols" type="number" min="0" value="0" /></div>' +
              '<div class="field-row"><label>أقصى صفوف (0 = تلقائي)</label><input id="gr-rows" type="number" min="0" value="0" /></div>' +
            '</div>' +
            '<div class="two-col">' +
              '<div class="field-row"><label>المحاذاة داخل الشيت</label>' +
                '<select id="gr-align"><option value="center" selected>توسيط (Centre)</option><option value="top_right">أعلى اليمين</option><option value="top_left">أعلى اليسار</option><option value="bottom_right">أسفل اليمين</option><option value="bottom_left">أسفل اليسار</option></select>' +
              '</div>' +
              '<div class="field-row"><label>اتجاه التدفق (Flow)</label>' +
                '<select id="gr-flow"><option value="center" selected>توسيط (Center)</option><option value="rtl_rows">يمين لليسار (عربي)</option><option value="ltr_rows">يسار لليمين ثم لأسفل</option><option value="top_to_bottom">من أعلى لأسفل (أعمدة)</option><option value="cut_and_stack">قص وتكديس (Cut &amp; Stack)</option><option value="duplex_mirror">طباعة وجهين متطابق (Duplex)</option></select>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header">' +
            '<span>نافذة عرض التكرار المباشرة</span>' +
            '<div class="inline-inline">' +
              '<button type="button" id="gr-rot-ccw" class="tb-icon-btn" title="تدوير الشكل 90° يسار داخل الصفحة">↺</button>' +
              '<button type="button" id="gr-rot-cw" class="tb-icon-btn" title="تدوير الشكل 90° يمين داخل الصفحة">↻</button>' +
              '<button type="button" id="gr-prev-dec" data-prev-nav="dec" class="tb-icon-btn" title="الشيت السابق (سهم يمين / أعلى)">◀</button>' +
              '<span id="gr-prev-lbl">شيت 1</span>' +
              '<button type="button" id="gr-prev-inc" data-prev-nav="inc" class="tb-icon-btn" title="الشيت التالي (سهم يسار / أسفل)">▶</button>' +
            '</div>' +
          '</div>' +
          '<div class="prev-canvas-wrap"><canvas id="gr-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>الشبكة في الشيت</span><strong id="gr-st-grid">—</strong></div>' +
            '<div><span>العناصر بكل شيت / الإجمالي</span><strong id="gr-st-cnt">—</strong></div>' +
            '<div><span>الشيتات / المقياس</span><strong id="gr-st-scale">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<button type="button" id="gr-btn-prev" class="btn-secondary hidden">السابق</button>' +
      '<span id="gr-warn-msg" style="flex:1;color:#fca5a5;font-size:12px"></span>' +
      '<button type="button" id="gr-btn-next" class="btn-secondary">التالي</button>' +
      '<button type="button" id="gr-btn-finish" class="btn-primary">' + (isNup ? "توزيع الصفحات الآن" : "تنفيذ التكرار الآن") + "</button>"
    );

    function collectCfg() {
      var pid = document.getElementById("gr-sheet-id").value;
      var swPt, shPt;
      if (pid === "custom") {
        swPt = unitToPt(document.getElementById("gr-sw").value, ctx.unit);
        shPt = unitToPt(document.getElementById("gr-sh").value, ctx.unit);
      } else {
        var f = ctx.presets.find(function (x) { return x.id === pid; });
        swPt = (f ? f.w_cm : 33.0) * PT_PER_CM;
        shPt = (f ? f.h_cm : 48.7) * PT_PER_CM;
      }
      var mMode = document.querySelector('input[name="gr-m-mode"]:checked').value;
      var useM = (mMode === "margins");
      var adv = document.getElementById("gr-adv-m").checked;
      var cfg = {
        mode: mode,
        create_new: document.getElementById("gr-new-doc").checked,
        trim_unused: document.getElementById("gr-trim-unused").checked,
        item_rotate: itemRotate,
        rotate_item_90: (itemRotate === 90 || itemRotate === 270),
        repeat_count: isNup ? 0 : repeatCount,
        allow_scale: document.querySelector('input[name="gr-scale"]:checked').value === "yes",
        use_margins: useM,
        advanced_margins: adv,
        edge_margin_pt: unitToPt(document.getElementById("gr-edge-m").value, ctx.unit),
        gap_pt: unitToPt(document.getElementById("gr-gap").value, ctx.unit),
        margin_top_pt: unitToPt(document.getElementById("gr-mt").value, ctx.unit),
        margin_bottom_pt: unitToPt(document.getElementById("gr-mb").value, ctx.unit),
        margin_right_pt: unitToPt(document.getElementById("gr-mr").value, ctx.unit),
        margin_left_pt: unitToPt(document.getElementById("gr-ml").value, ctx.unit),
        gap_h_pt: unitToPt(document.getElementById("gr-gh").value, ctx.unit),
        gap_v_pt: unitToPt(document.getElementById("gr-gv").value, ctx.unit),
        add_crop_marks: useM && document.getElementById("gr-crop-on").checked,
        crop_length_pt: unitToPt(document.getElementById("gr-crop-len").value, ctx.unit),
        crop_offset_pt: unitToPt(document.getElementById("gr-crop-off").value, ctx.unit),
        crop_width_pt: parseFloat(document.getElementById("gr-crop-width").value || "0.5") || 0.5,
        crop_style: document.getElementById("gr-crop-style").value,
        add_frames: useM && document.getElementById("gr-frames").checked,
        sheet_w_pt: swPt,
        sheet_h_pt: shPt,
        orientation: document.querySelector('input[name="gr-orient"]:checked').value,
        max_cols: parseInt(document.getElementById("gr-cols").value || "0", 10) || 0,
        max_rows: parseInt(document.getElementById("gr-rows").value || "0", 10) || 0,
        align: document.getElementById("gr-align").value,
        flow: document.getElementById("gr-flow").value
      };
      if (isNup) {
        var sc = readScopeObj("grn", doc);
        Object.assign(cfg, sc);
      }
      return cfg;
    }

    function syncCond() {
      var mMode = document.querySelector('input[name="gr-m-mode"]:checked').value;
      document.getElementById("gr-margins-box").classList.toggle("hidden", mMode !== "margins");
      document.getElementById("gr-adv-box").classList.toggle("hidden", !document.getElementById("gr-adv-m").checked);
      document.getElementById("gr-crop-opts").classList.toggle("hidden", !document.getElementById("gr-crop-on").checked);
      var pid = document.getElementById("gr-sheet-id").value;
      document.getElementById("gr-custom-sheet").classList.toggle("hidden", pid !== "custom");
      document.getElementById("gr-save-sheet").classList.toggle("hidden", pid !== "custom");
    }

    function switchStep(st) {
      activeStep = Math.max(1, Math.min(3, st));
      for (var i = 1; i <= 3; i++) {
        document.getElementById("gr-panel-" + i).classList.toggle("hidden", i !== activeStep);
      }
      document.querySelectorAll('[data-gstep]').forEach(function (b) {
        b.classList.toggle("active", parseInt(b.getAttribute("data-gstep"), 10) === activeStep);
      });
      document.getElementById("gr-btn-prev").classList.toggle("hidden", activeStep === 1);
      document.getElementById("gr-btn-next").classList.toggle("hidden", activeStep === 3);
    }

    function redrawGridLocal() {
      var canvas = document.getElementById("gr-preview-canvas");
      if (!canvas || !lastLayout) return;
      var cfg = collectCfg();
      var totS = Math.max(1, lastLayout.total_sheets || 1);
      previewSheetIdx = Math.max(0, Math.min(totS - 1, previewSheetIdx));
      document.getElementById("gr-prev-lbl").textContent = "شيت " + (previewSheetIdx + 1) + " / " + totS;
      var rotTag = lastLayout.item_rotate ? (" • " + lastLayout.item_rotate + "°") : "";
      document.getElementById("gr-st-grid").textContent = (
        !isNup && lastLayout.repeat_count === 1
          ? "حبة واحدة (1×1)"
          : (lastLayout.cols + " أعمدة × " + lastLayout.rows + " صفوف")
      ) + rotTag;
      document.getElementById("gr-st-cnt").textContent = (
        !isNup && lastLayout.repeat_count > 0 && lastLayout.capacity_per_sheet
          ? (lastLayout.pages_per_sheet + " (سعة الشيت " + lastLayout.capacity_per_sheet + ")")
          : (lastLayout.pages_per_sheet + " / " + lastLayout.total_placed)
      );
      document.getElementById("gr-st-scale").textContent = totS + " شيت • " + lastLayout.scale_pct + "%";
      global.StudioPreviews.drawGridPreview(
        canvas,
        lastLayout,
        ctx.thumbMap,
        {
          unit: ctx.unit,
          sheetIndex: previewSheetIdx,
          add_crop_marks: cfg.add_crop_marks,
          crop_length_pt: cfg.crop_length_pt,
          crop_offset_pt: cfg.crop_offset_pt,
          crop_style: cfg.crop_style,
          add_frames: cfg.add_frames
        }
      );
    }

    var timer = null;
    function refreshPreview() {
      if (!document.getElementById("gr-sheet-id")) return;
      syncCond();
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (!document.getElementById("gr-sheet-id")) return;
        var cfg = collectCfg();
        var errEl = document.getElementById("gr-warn-msg");
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/grid", cfg).then(function (res) {
          if (!document.getElementById("gr-preview-canvas")) return;
          errEl.textContent = "";
          document.getElementById("gr-btn-finish").disabled = false;
          lastLayout = res.preview;
          redrawGridLocal();
        }).catch(function (err) {
          errEl.textContent = err.message || String(err);
          document.getElementById("gr-btn-finish").disabled = true;
        });
      }, 70);
    }

    function setItemRotate(deg) {
      itemRotate = ((parseInt(deg, 10) || 0) % 360 + 360) % 360;
      document.querySelectorAll('[data-gr-rot]').forEach(function (b) {
        b.classList.toggle("active", parseInt(b.getAttribute("data-gr-rot"), 10) === itemRotate);
      });
      refreshPreview();
    }

    function setRepeatCount(val, syncInput) {
      repeatCount = Math.max(0, parseInt(val || "0", 10) || 0);
      var inp = document.getElementById("gr-repeat-count");
      if (inp && syncInput !== false) inp.value = String(repeatCount);
      document.querySelectorAll('[data-gr-qty]').forEach(function (b) {
        b.classList.toggle("active", parseInt(b.getAttribute("data-gr-qty"), 10) === repeatCount);
      });
      var hint = document.getElementById("gr-qty-hint");
      if (hint) {
        if (repeatCount === 1) {
          hint.textContent = "وضع حبة واحدة فقط من التصميم داخل الشيت (مع إمكانية التدوير وعلامات القص).";
        } else if (repeatCount > 1) {
          hint.textContent = "سيتم وضع " + repeatCount + " حبات فقط في الشيت (بحسب سعة الشيت المتاحة).";
        } else {
          hint.textContent = "0 = ملء الشيت بالكامل، أو اختر «حبة واحدة فقط» لوضع نسخة واحدة في الشيت.";
        }
      }
      refreshPreview();
    }

    document.querySelectorAll('[data-gr-rot]').forEach(function (b) {
      b.addEventListener("click", function () { setItemRotate(this.getAttribute("data-gr-rot")); });
    });
    document.getElementById("gr-rot-ccw").addEventListener("click", function () { setItemRotate(itemRotate + 270); });
    document.getElementById("gr-rot-cw").addEventListener("click", function () { setItemRotate(itemRotate + 90); });
    if (!isNup) {
      document.querySelectorAll('[data-gr-qty]').forEach(function (b) {
        b.addEventListener("click", function () { setRepeatCount(this.getAttribute("data-gr-qty"), true); });
      });
      var qtyInp = document.getElementById("gr-repeat-count");
      if (qtyInp) {
        qtyInp.addEventListener("input", function () { setRepeatCount(this.value, false); });
        qtyInp.addEventListener("change", function () { setRepeatCount(this.value, true); });
      }
    }

    document.querySelectorAll('[data-gstep]').forEach(function (b) {
      b.addEventListener("click", function () { switchStep(parseInt(this.getAttribute("data-gstep"), 10)); });
    });
    document.getElementById("gr-btn-prev").addEventListener("click", function () { switchStep(activeStep - 1); });
    document.getElementById("gr-btn-next").addEventListener("click", function () { switchStep(activeStep + 1); });
    document.getElementById("gr-prev-dec").addEventListener("click", function () {
      if (previewSheetIdx > 0) { previewSheetIdx--; if (lastLayout) redrawGridLocal(); else refreshPreview(); }
    });
    document.getElementById("gr-prev-inc").addEventListener("click", function () {
      if (lastLayout && previewSheetIdx < lastLayout.total_sheets - 1) { previewSheetIdx++; redrawGridLocal(); }
    });
    document.getElementById("gr-save-sheet").addEventListener("click", function () {
      var wCm = unitToPt(document.getElementById("gr-sw").value, ctx.unit) / PT_PER_CM;
      var hCm = unitToPt(document.getElementById("gr-sh").value, ctx.unit) / PT_PER_CM;
      if (!(wCm > 0 && hCm > 0)) {
        if (ctx.showToast) ctx.showToast("أدخل أبعاد شيت صحيحة أكبر من صفر.", "err");
        return;
      }
      var customName = (document.getElementById("gr-custom-name").value || "").trim();
      var sName = customName || ("مقاس شيت (" + wCm.toFixed(1) + "×" + hCm.toFixed(1) + " سم)");
      ctx.api("POST", "/api/presets/sheets", { name: sName, w_cm: wCm, h_cm: hCm }).then(function (r) {
        ctx.presets = r.presets;
        if (ctx.setPresets) ctx.setPresets(r.presets);
        var sel = document.getElementById("gr-sheet-id");
        sel.innerHTML = buildSheetSelectOptions(ctx.presets, r.preset.id);
        document.getElementById("gr-custom-name").value = "";
        refreshPreview();
        if (ctx.showToast) ctx.showToast("تم حفظ مقاس الشيت بنجاح!", "ok");
      }).catch(function (e) {
        if (ctx.showToast) ctx.showToast("تعذر حفظ المقاس: " + e.message, "err");
      });
    });

    document.querySelectorAll("#modal-body input, #modal-body select").forEach(function (el) {
      el.addEventListener("change", refreshPreview);
      el.addEventListener("input", refreshPreview);
    });
    document.getElementById("gr-btn-finish").addEventListener("click", function () {
      clearTimeout(timer);
      var ep = isNup ? "n-up" : "step-repeat";
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/" + ep, collectCfg(), isNup ? "تم توزيع الصفحات في الشيت!" : "تم تكرار الصفحات على الشيت!");
    });
    refreshPreview();
  }

  // -------------------------------------------------------------------------
  // 4. Trim & Shift Wizard
  // -------------------------------------------------------------------------
  function openTrimShiftWizard(ctx) {
    var doc = ctx.doc;
    var uLbl = unitLabel(ctx);
    var activeStep = 1;
    var lastMeta = null;

    ctx.openModal("✂", "قص وإزاحة الصفحات والزحف (Trim & Shift)",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="wiz-steps-bar">' +
            '<button type="button" class="step-pill active" data-tstep="1">1. اختيار الصفحات</button>' +
            '<button type="button" class="step-pill" data-tstep="2">2. القص أو الزيادة</button>' +
            '<button type="button" class="step-pill" data-tstep="3">3. الإزاحة والزحف (Creep)</button>' +
          '</div>' +

          '<div class="wiz-section" id="ts-panel-1">' +
            '<label class="check-row"><input id="ts-new-doc" type="checkbox" checked /> إنشاء مستند جديد بدلاً من تعديل هذا الملف</label>' +
            buildScopeHtml(doc, "ts") +
          '</div>' +

          '<div class="wiz-section hidden" id="ts-panel-2">' +
            '<h4>تعديل مقاس الصفحات (Trim / Add Space)</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="ts-mode" value="unchanged" /> إبقاء مقاسات جميع الصفحات بدون تغيير</label>' +
              '<label class="radio-row"><input type="radio" name="ts-mode" value="crop" checked /> قص الحافة (Crop) لإنقاص المقاس</label>' +
              '<label class="radio-row"><input type="radio" name="ts-mode" value="add_space" /> إضافة مساحة فارغة حول الحافة</label>' +
              '<label class="radio-row"><input type="radio" name="ts-mode" value="make_same_size" /> توحيد مقاس جميع الصفحات لمقاس ثابت</label>' +
            '</div>' +
            '<div id="ts-edge-box">' +
              '<label style="font-size:12px;color:var(--text-muted)">الحافة المراد تعديلها:</label>' +
              '<div class="inline-inline" style="margin:6px 0">' +
                '<label class="radio-row"><input type="radio" name="ts-edge" value="top" /> أعلى</label>' +
                '<label class="radio-row"><input type="radio" name="ts-edge" value="bottom" checked /> أسفل</label>' +
                '<label class="radio-row"><input type="radio" name="ts-edge" value="left" /> يسار</label>' +
                '<label class="radio-row"><input type="radio" name="ts-edge" value="right" /> يمين</label>' +
                '<label class="radio-row"><input type="radio" name="ts-edge" value="all" /> جميع الجهات</label>' +
              '</div>' +
              '<div class="inline-inline"><span>المقدار:</span><input id="ts-amount" type="number" step="0.1" min="0" value="' + (ctx.unit === "mm" ? 10 : 1) + '" /><span>' + uLbl + '</span></div>' +
            '</div>' +
            '<div id="ts-same-box" class="two-col hidden">' +
              '<div class="field-row"><label>العرض المستهدف (' + uLbl + ')</label><input id="ts-tw" type="number" step="0.1" value="' + toUnitVal(doc.pages[0].width_pt, ctx.unit) + '" /></div>' +
              '<div class="field-row"><label>الارتفاع المستهدف (' + uLbl + ')</label><input id="ts-th" type="number" step="0.1" value="' + toUnitVal(doc.pages[0].height_pt, ctx.unit) + '" /></div>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section hidden" id="ts-panel-3">' +
            '<h4>خيارات إزاحة المحتوى والزحف (Shifting &amp; Creep)</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="ts-shift" value="none" checked /> بدون إزاحة محتوى الصفحات</label>' +
              '<label class="radio-row"><input type="radio" name="ts-shift" value="fixed" /> إزاحة بمقدار ثابت (X / Y)</label>' +
              '<label class="radio-row"><input type="radio" name="ts-shift" value="variable" /> إزاحة متدرجة من الصفحة الأولى للأخيرة</label>' +
              '<label class="radio-row"><input type="radio" name="ts-shift" value="creep" /> زحف طي الكتيّب التلقائي (Creep)</label>' +
            '</div>' +
            '<div id="ts-fixed-box" class="two-col hidden">' +
              '<div class="field-row"><label>إزاحة أفقية X (' + uLbl + ')</label><input id="ts-fx" type="number" step="0.05" value="0" /></div>' +
              '<div class="field-row"><label>إزاحة عمودية Y (' + uLbl + ')</label><input id="ts-fy" type="number" step="0.05" value="0" /></div>' +
            '</div>' +
            '<div id="ts-var-box" class="two-col hidden">' +
              '<div class="field-row"><label>بداية X (' + uLbl + ')</label><input id="ts-vx0" type="number" step="0.05" value="0" /></div>' +
              '<div class="field-row"><label>نهاية X (' + uLbl + ')</label><input id="ts-vx1" type="number" step="0.05" value="0" /></div>' +
              '<div class="field-row"><label>بداية Y (' + uLbl + ')</label><input id="ts-vy0" type="number" step="0.05" value="0" /></div>' +
              '<div class="field-row"><label>نهاية Y (' + uLbl + ')</label><input id="ts-vy1" type="number" step="0.05" value="0" /></div>' +
            '</div>' +
            '<div id="ts-creep-box" class="hidden" style="display:flex;flex-direction:column;gap:8px">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>مساعد الزحف: وزن الورق (جم)</label><input id="ts-gsm" type="number" step="10" value="115" /></div>' +
                '<div class="field-row"><label>إجمالي الزحف (' + uLbl + ' — 0 للتلقائي)</label><input id="ts-creep-val" type="number" step="0.05" value="0" /></div>' +
              '</div>' +
              '<div class="field-row"><label>اتجاه الكتيب</label><select id="ts-creep-dir"><option value="rtl" selected>عربي (الظهر من اليمين)</option><option value="ltr">إنجليزي (الظهر من اليسار)</option></select></div>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header"><span>نافذة عرض القص والإزاحة المباشرة</span><span id="ts-prev-lbl">صفحة 1</span></div>' +
          '<div class="prev-canvas-wrap"><canvas id="ts-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>المقاس الأصلي</span><strong id="ts-st-orig">—</strong></div>' +
            '<div><span>المقاس بعد التعديل</span><strong id="ts-st-new">—</strong></div>' +
            '<div><span>الصفحات المتأثرة</span><strong id="ts-st-cnt">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<button type="button" id="ts-btn-prev" class="btn-secondary hidden">السابق</button>' +
      '<span style="flex:1"></span>' +
      '<button type="button" id="ts-btn-next" class="btn-secondary">التالي</button>' +
      '<button type="button" id="ts-btn-finish" class="btn-primary">تطبيق القص والإزاحة</button>'
    );

    function collectCfg() {
      var sc = readScopeObj("ts", doc);
      return Object.assign(sc, {
        create_new: document.getElementById("ts-new-doc").checked,
        trim_mode: document.querySelector('input[name="ts-mode"]:checked').value,
        edge: document.querySelector('input[name="ts-edge"]:checked').value,
        amount_pt: unitToPt(document.getElementById("ts-amount").value, ctx.unit),
        target_w_pt: unitToPt(document.getElementById("ts-tw").value, ctx.unit),
        target_h_pt: unitToPt(document.getElementById("ts-th").value, ctx.unit),
        shift_mode: document.querySelector('input[name="ts-shift"]:checked').value,
        shift_dx_pt: unitToPt(document.getElementById("ts-fx").value, ctx.unit),
        shift_dy_pt: unitToPt(document.getElementById("ts-fy").value, ctx.unit),
        var_start_dx_pt: unitToPt(document.getElementById("ts-vx0").value, ctx.unit),
        var_end_dx_pt: unitToPt(document.getElementById("ts-vx1").value, ctx.unit),
        var_start_dy_pt: unitToPt(document.getElementById("ts-vy0").value, ctx.unit),
        var_end_dy_pt: unitToPt(document.getElementById("ts-vy1").value, ctx.unit),
        paper_gsm: parseFloat(document.getElementById("ts-gsm").value || "115") || 115,
        creep_total_pt: unitToPt(document.getElementById("ts-creep-val").value, ctx.unit),
        reading_dir: document.getElementById("ts-creep-dir").value
      });
    }

    function syncCond() {
      var tm = document.querySelector('input[name="ts-mode"]:checked').value;
      document.getElementById("ts-edge-box").classList.toggle("hidden", tm !== "crop" && tm !== "add_space");
      document.getElementById("ts-same-box").classList.toggle("hidden", tm !== "make_same_size");
      var sm = document.querySelector('input[name="ts-shift"]:checked').value;
      document.getElementById("ts-fixed-box").classList.toggle("hidden", sm !== "fixed");
      document.getElementById("ts-var-box").classList.toggle("hidden", sm !== "variable");
      document.getElementById("ts-creep-box").classList.toggle("hidden", sm !== "creep");
    }

    function switchStep(st) {
      activeStep = Math.max(1, Math.min(3, st));
      for (var i = 1; i <= 3; i++) document.getElementById("ts-panel-" + i).classList.toggle("hidden", i !== activeStep);
      document.querySelectorAll('[data-tstep]').forEach(function (b) {
        b.classList.toggle("active", parseInt(b.getAttribute("data-tstep"), 10) === activeStep);
      });
      document.getElementById("ts-btn-prev").classList.toggle("hidden", activeStep === 1);
      document.getElementById("ts-btn-next").classList.toggle("hidden", activeStep === 3);
    }

    var timer = null;
    function refreshPreview() {
      if (!document.getElementById("ts-amount")) return;
      syncCond();
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (!document.getElementById("ts-amount")) return;
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/trim-shift", collectCfg()).then(function (res) {
          if (!document.getElementById("ts-preview-canvas")) return;
          lastMeta = res.preview;
          document.getElementById("ts-prev-lbl").textContent = "معاينة صفحة " + lastMeta.preview_page;
          document.getElementById("ts-st-orig").textContent = global.StudioPreviews.fmtDim(lastMeta.orig_w_pt, ctx.unit) + " × " + global.StudioPreviews.fmtDim(lastMeta.orig_h_pt, ctx.unit);
          document.getElementById("ts-st-new").textContent = global.StudioPreviews.fmtDim(lastMeta.new_w_pt, ctx.unit) + " × " + global.StudioPreviews.fmtDim(lastMeta.new_h_pt, ctx.unit);
          document.getElementById("ts-st-cnt").textContent = lastMeta.affected_count + " / " + lastMeta.total_pages;
          var pImg = ctx.thumbMap[lastMeta.preview_page] || ctx.pageImg;
          global.StudioPreviews.drawTrimShiftPreview(document.getElementById("ts-preview-canvas"), lastMeta, pImg, { unit: ctx.unit });
        }).catch(function () {});
      }, 60);
    }

    document.querySelectorAll('[data-tstep]').forEach(function (b) {
      b.addEventListener("click", function () { switchStep(parseInt(this.getAttribute("data-tstep"), 10)); });
    });
    document.getElementById("ts-btn-prev").addEventListener("click", function () { switchStep(activeStep - 1); });
    document.getElementById("ts-btn-next").addEventListener("click", function () { switchStep(activeStep + 1); });
    document.querySelectorAll("#modal-body input, #modal-body select").forEach(function (el) {
      el.addEventListener("change", refreshPreview);
      el.addEventListener("input", refreshPreview);
    });
    document.getElementById("ts-btn-finish").addEventListener("click", function () {
      clearTimeout(timer);
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/trim-shift", collectCfg(), "تم تطبيق القص والإزاحة!");
    });
    refreshPreview();
  }

  // -------------------------------------------------------------------------
  // 5. Insert Pages Dialog
  // -------------------------------------------------------------------------
  function openInsertWizard(ctx) {
    var doc = ctx.doc;
    var total = doc.page_count || 1;
    var cur = doc.current_page || 1;
    var uLbl = unitLabel(ctx);
    var sheetOpts = buildSheetSelectOptions(ctx.presets, "a4");
    var openDocsOpts = ctx.allDocs.map(function (d) {
      return '<option value="' + esc(d.doc_id) + '">' + esc(d.name) + " (" + d.page_count + " ص)</option>";
    }).join("");
    var pickedTempId = "";

    ctx.openModal("➕", "إدراج صفحات (Insert Pages)",
      '<div class="wiz-controls">' +
        '<div class="wiz-steps-bar">' +
          '<button type="button" class="step-pill active" id="ins-tab-blank">إدراج صفحات فارغة</button>' +
          '<button type="button" class="step-pill" id="ins-tab-file">إدراج صفحات من ملف آخر</button>' +
        '</div>' +

        '<div id="ins-blank-sec" class="wiz-section">' +
          '<div class="inline-inline"><span>إدراج عدد:</span><input id="ins-count" type="number" min="1" max="500" value="1" /><span>صفحة فارغة</span></div>' +
          '<label class="check-row"><input id="ins-intervals" type="checkbox" /> تكرار الإدراج على فترات منتظمة — كل <input id="ins-every" type="number" min="1" value="1" style="width:54px" /> صفحة</label>' +
        '</div>' +

        '<div id="ins-file-sec" class="wiz-section hidden">' +
          '<div class="field-row"><label>اختر ملف المصدر (من التبويبات المفتوحة أو الجهاز)</label>' +
            '<div class="inline-inline">' +
              '<select id="ins-src-doc" style="flex:1">' + openDocsOpts + '</select>' +
              '<button type="button" id="ins-pick-ext" class="tb-btn">📂 من الجهاز...</button>' +
            '</div>' +
          '</div>' +
          '<div id="ins-ext-label" class="hint-mini"></div>' +
          '<div class="field-row"><label>نطاق الصفحات من المصدر (اتركه فارغاً للكل، مثال: 1-3, LAST)</label><input id="ins-src-range" type="text" dir="ltr" placeholder="1-3, LAST" /></div>' +
        '</div>' +

        '<div class="wiz-section">' +
          '<h4>الموضع (أين يتم الإدراج؟)</h4>' +
          '<div class="two-col radio-stack">' +
            '<label class="radio-row"><input type="radio" name="ins-where" value="before_current" checked /> قبل الصفحة الحالية (' + cur + ')</label>' +
            '<label class="radio-row"><input type="radio" name="ins-where" value="after_current" /> بعد الصفحة الحالية (' + cur + ')</label>' +
            '<label class="radio-row"><input type="radio" name="ins-where" value="before_first" /> قبل الصفحة الأولى</label>' +
            '<label class="radio-row"><input type="radio" name="ins-where" value="after_last" /> بعد الصفحة الأخيرة</label>' +
            '<label class="radio-row"><input type="radio" name="ins-where" value="as_new_doc" /> كمستند جديد</label>' +
            '<label class="radio-row"><input type="radio" name="ins-where" value="after_page" /> بعد صفحة <input id="ins-after-expr" type="text" dir="ltr" value="1" style="width:74px" title="يدعم LAST-1" /></label>' +
          '</div>' +
        '</div>' +

        '<div id="ins-size-sec" class="wiz-section">' +
          '<h4>مقاس الصفحات الفارغة المضافة</h4>' +
          '<div class="radio-stack">' +
            '<label class="radio-row"><input type="radio" name="ins-sz" value="same_as_page" /> نفس مقاس صفحة رقم <input id="ins-ref-p" type="number" min="1" max="' + total + '" value="1" style="width:60px" /></label>' +
            '<label class="radio-row"><input type="radio" name="ins-sz" value="same_as_current" checked /> نفس مقاس الصفحة الحالية (' + global.StudioPreviews.fmtDim(doc.pages[cur - 1].width_pt, ctx.unit) + ' × ' + global.StudioPreviews.fmtDim(doc.pages[cur - 1].height_pt, ctx.unit) + ')</label>' +
            '<label class="radio-row"><input type="radio" name="ins-sz" value="custom_sheet" /> مقاس آخر: <select id="ins-preset" style="width:220px">' + sheetOpts + '</select></label>' +
          '</div>' +
          '<div id="ins-cust-wh" class="two-col hidden">' +
            '<div class="field-row"><label>العرض (' + uLbl + ')</label><input id="ins-cw" type="number" step="0.1" value="' + toUnitVal(21 * PT_PER_CM, ctx.unit) + '" /></div>' +
            '<div class="field-row"><label>الارتفاع (' + uLbl + ')</label><input id="ins-ch" type="number" step="0.1" value="' + toUnitVal(29.7 * PT_PER_CM, ctx.unit) + '" /></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span style="flex:1"></span><button type="button" id="ins-ok" class="btn-primary">تطبيق الإدراج</button>',
      true
    );

    var modeType = "blank";
    function syncTab() {
      document.getElementById("ins-tab-blank").classList.toggle("active", modeType === "blank");
      document.getElementById("ins-tab-file").classList.toggle("active", modeType === "from_file");
      document.getElementById("ins-blank-sec").classList.toggle("hidden", modeType !== "blank");
      document.getElementById("ins-size-sec").classList.toggle("hidden", modeType !== "blank");
      document.getElementById("ins-file-sec").classList.toggle("hidden", modeType !== "from_file");
    }
    document.getElementById("ins-tab-blank").addEventListener("click", function () { modeType = "blank"; syncTab(); });
    document.getElementById("ins-tab-file").addEventListener("click", function () { modeType = "from_file"; syncTab(); });
    document.getElementById("ins-preset").addEventListener("change", function () {
      document.getElementById("ins-cust-wh").classList.toggle("hidden", this.value !== "custom");
    });
    document.getElementById("ins-src-doc").addEventListener("change", function () {
      pickedTempId = "";
      document.getElementById("ins-ext-label").textContent = "";
    });
    document.getElementById("ins-pick-ext").addEventListener("click", function () {
      ctx.pickTempPdfs(false).then(function (list) {
        if (list && list.length > 0) {
          pickedTempId = list[0].temp_id;
          document.getElementById("ins-ext-label").textContent = "المصدر المحدد: " + list[0].name + " (" + list[0].page_count + " ص)";
        }
      });
    });

    document.getElementById("ins-ok").addEventListener("click", function () {
      var srcDocId = document.getElementById("ins-src-doc").value;
      if (modeType === "from_file" && !pickedTempId && !srcDocId) {
        if (ctx.showToast) ctx.showToast("اختر ملف PDF مصدر للإدراج أولاً.", "err");
        return;
      }
      var pid = document.getElementById("ins-preset").value;
      var swPt, shPt;
      if (pid === "custom") {
        swPt = unitToPt(document.getElementById("ins-cw").value, ctx.unit);
        shPt = unitToPt(document.getElementById("ins-ch").value, ctx.unit);
      } else {
        var f = ctx.presets.find(function (x) { return x.id === pid; });
        swPt = (f ? f.w_cm : 21) * PT_PER_CM;
        shPt = (f ? f.h_cm : 29.7) * PT_PER_CM;
      }
      var payload = {
        insert_type: modeType,
        count: parseInt(document.getElementById("ins-count").value || "1", 10) || 1,
        at_intervals: modeType === "blank" && document.getElementById("ins-intervals").checked,
        interval_every: parseInt(document.getElementById("ins-every").value || "1", 10) || 1,
        where: document.querySelector('input[name="ins-where"]:checked').value,
        after_page_expr: document.getElementById("ins-after-expr").value,
        size_mode: document.querySelector('input[name="ins-sz"]:checked').value,
        ref_page: parseInt(document.getElementById("ins-ref-p").value || "1", 10) || 1,
        current_page: doc.current_page || 1,
        sheet_w_pt: swPt,
        sheet_h_pt: shPt,
        source_doc_id: pickedTempId ? null : srcDocId,
        source_temp_id: pickedTempId || null,
        source_range: document.getElementById("ins-src-range").value
      };
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/insert-pages", payload, "تم إدراج الصفحات بنجاح!");
    });
  }

  // -------------------------------------------------------------------------
  // 6. Define / Remove Bleed Wizard (مع نافذة استعراض لمكان البليد)
  // -------------------------------------------------------------------------
  function openBleedWizard(ctx) {
    var doc = ctx.doc;
    var uLbl = unitLabel(ctx);
    var defBleed = ctx.unit === "mm" ? 3 : 0.3;
    var previewPno = doc.current_page || 1;

    ctx.openModal("🟥", "تعريف وإزالة البليد (Define / Remove Bleed)",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="wiz-section">' +
            '<h4>طريقة تحديد هوامش البليد (BleedBox &amp; TrimBox)</h4>' +
            '<div class="radio-stack">' +
              '<label class="radio-row"><input type="radio" name="bl-mode" value="fixed_all" checked /> 1. جميع الحواف لها بليد بمقدار ثابت</label>' +
              '<label class="radio-row"><input type="radio" name="bl-mode" value="three_except_fold" /> 2. ثلاث حواف لها بليد ثابت ما عدا حافة الطي (الظهر)</label>' +
              '<label class="radio-row"><input type="radio" name="bl-mode" value="four_separate" /> 3. تحديد مقدار البليد لكل حافة بشكل مستقل</label>' +
              '<label class="radio-row"><input type="radio" name="bl-mode" value="from_crop_and_media" /> 4. اعتماد حدود القص من CropBox وحدود البليد من MediaBox</label>' +
              '<label class="radio-row"><input type="radio" name="bl-mode" value="remove" /> 5. إزالة معلومات البليد من الصفحات المحددة</label>' +
            '</div>' +

            '<div id="bl-single-wrap" class="inline-inline" style="margin-top:6px"><span>قيمة البليد:</span><input id="bl-amt" type="number" step="0.05" min="0" value="' + defBleed + '" /><span>' + uLbl + '</span></div>' +
            '<div id="bl-fold-wrap" class="inline-inline hidden"><span>حافة الطي بالصفحة الفردية:</span><select id="bl-fold-side"><option value="right" selected>اليمين (عربي)</option><option value="left">اليسار (إنجليزي)</option></select></div>' +
            '<div id="bl-four-wrap" class="two-col hidden">' +
              '<div class="field-row"><label>أعلى (' + uLbl + ')</label><input id="bl-top" type="number" step="0.05" min="0" value="' + defBleed + '" /></div>' +
              '<div class="field-row"><label>أسفل (' + uLbl + ')</label><input id="bl-bot" type="number" step="0.05" min="0" value="' + defBleed + '" /></div>' +
              '<div class="field-row"><label>يمين (' + uLbl + ')</label><input id="bl-right" type="number" step="0.05" min="0" value="' + defBleed + '" /></div>' +
              '<div class="field-row"><label>يسار (' + uLbl + ')</label><input id="bl-left" type="number" step="0.05" min="0" value="' + defBleed + '" /></div>' +
            '</div>' +

            '<label class="check-row" style="margin-top:6px"><input id="bl-outside" type="checkbox" /> البليد يقع خارج المنطقة المرئية حالياً (توسيع حافة البليد للخارج، وإلا فهو مقتطع للداخل)</label>' +
          '</div>' +
          buildScopeHtml(doc, "bl") +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header">' +
            '<span>نافذة استعراض مكان البليد والقص</span>' +
            '<div class="inline-inline">' +
              '<button type="button" id="bl-p-dec" data-prev-nav="dec" class="tb-icon-btn" title="الصفحة السابقة (سهم يمين / أعلى)">◀</button>' +
              '<span id="bl-p-lbl">صفحة ' + previewPno + ' / ' + doc.page_count + '</span>' +
              '<button type="button" id="bl-p-inc" data-prev-nav="inc" class="tb-icon-btn" title="الصفحة التالية (سهم يسار / أسفل)">▶</button>' +
            '</div>' +
          '</div>' +
          '<div class="prev-canvas-wrap"><canvas id="bl-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>مقاس التصميم</span><strong id="bl-st-vis">—</strong></div>' +
            '<div><span>صافي القص (TrimBox)</span><strong id="bl-st-trim">—</strong></div>' +
            '<div><span>خارجي (BleedBox)</span><strong id="bl-st-bleed">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span style="flex:1"></span><button type="button" id="bl-apply" class="btn-primary">تطبيق البليد</button>'
    );

    function collectCfg() {
      var sc = readScopeObj("bl", doc);
      return Object.assign(sc, {
        bleed_mode: document.querySelector('input[name="bl-mode"]:checked').value,
        bleed_pt: unitToPt(document.getElementById("bl-amt").value, ctx.unit),
        fold_side: document.getElementById("bl-fold-side").value,
        top_pt: unitToPt(document.getElementById("bl-top").value, ctx.unit),
        bottom_pt: unitToPt(document.getElementById("bl-bot").value, ctx.unit),
        right_pt: unitToPt(document.getElementById("bl-right").value, ctx.unit),
        left_pt: unitToPt(document.getElementById("bl-left").value, ctx.unit),
        bleed_outside_visible: document.getElementById("bl-outside").checked
      });
    }

    function renderPrev() {
      var cfg = collectCfg();
      var m = cfg.bleed_mode;
      document.getElementById("bl-single-wrap").classList.toggle("hidden", m !== "fixed_all" && m !== "three_except_fold");
      document.getElementById("bl-fold-wrap").classList.toggle("hidden", m !== "three_except_fold");
      document.getElementById("bl-four-wrap").classList.toggle("hidden", m !== "four_separate");

      var pInfo = doc.pages[previewPno - 1] || doc.pages[0];
      var vw = pInfo.width_pt, vh = pInfo.height_pt;
      var bt = 0, bb = 0, bl = 0, br = 0;
      if (m === "fixed_all" || m === "three_except_fold") {
        bt = bb = bl = br = cfg.bleed_pt;
        if (m === "three_except_fold") {
          var isOdd = (previewPno % 2 === 1);
          if (cfg.fold_side === "right") { if (isOdd) br = 0; else bl = 0; }
          else { if (isOdd) bl = 0; else br = 0; }
        }
      } else if (m === "four_separate") {
        bt = cfg.top_pt; bb = cfg.bottom_pt; bl = cfg.left_pt; br = cfg.right_pt;
      }
      var tw = cfg.bleed_outside_visible ? vw : Math.max(1, vw - bl - br);
      var th = cfg.bleed_outside_visible ? vh : Math.max(1, vh - bt - bb);
      var bw = cfg.bleed_outside_visible ? (vw + bl + br) : vw;
      var bh = cfg.bleed_outside_visible ? (vh + bt + bb) : vh;

      document.getElementById("bl-p-lbl").textContent = "صفحة " + previewPno + " / " + doc.page_count;
      document.getElementById("bl-st-vis").textContent = global.StudioPreviews.fmtDim(vw, ctx.unit) + " × " + global.StudioPreviews.fmtDim(vh, ctx.unit);
      document.getElementById("bl-st-trim").textContent = global.StudioPreviews.fmtDim(tw, ctx.unit) + " × " + global.StudioPreviews.fmtDim(th, ctx.unit);
      document.getElementById("bl-st-bleed").textContent = global.StudioPreviews.fmtDim(bw, ctx.unit) + " × " + global.StudioPreviews.fmtDim(bh, ctx.unit);

      var pImg = ctx.thumbMap[previewPno] || ctx.pageImg;
      global.StudioPreviews.drawBleedPreview(
        document.getElementById("bl-preview-canvas"),
        Object.assign({}, cfg, { unit: ctx.unit }),
        pInfo,
        pImg
      );
    }

    document.getElementById("bl-p-dec").addEventListener("click", function () {
      if (previewPno > 1) { previewPno--; renderPrev(); }
    });
    document.getElementById("bl-p-inc").addEventListener("click", function () {
      if (previewPno < doc.page_count) { previewPno++; renderPrev(); }
    });
    document.querySelectorAll("#modal-body input, #modal-body select").forEach(function (el) {
      el.addEventListener("change", renderPrev);
      el.addEventListener("input", renderPrev);
    });
    document.getElementById("bl-apply").addEventListener("click", function () {
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/bleed", collectCfg(), "تم تحديث معلومات البليد والقص في الملف!");
    });
    renderPrev();
  }

  // -------------------------------------------------------------------------
  // 7. Page Tools (Duplicate, Move, Delete, Rotate)
  // -------------------------------------------------------------------------
  function openPageToolsWizard(ctx) {
    var doc = ctx.doc;
    var total = doc.page_count || 1;
    var activeAction = "duplicate";

    ctx.openModal("⚙", "أدوات الصفحات (Page Tools)",
      '<div class="wiz-controls">' +
        '<div class="wiz-steps-bar">' +
          '<button type="button" class="step-pill active" data-ptab="duplicate">تكرار الصفحات</button>' +
          '<button type="button" class="step-pill" data-ptab="move">نقل الصفحات</button>' +
          '<button type="button" class="step-pill" data-ptab="delete">حذف الصفحات</button>' +
          '<button type="button" class="step-pill" data-ptab="rotate">تدوير الصفحات</button>' +
        '</div>' +

        buildScopeHtml(doc, "pt") +

        '<div class="wiz-section" id="pt-sec-duplicate">' +
          '<h4>نسخ متعددة</h4>' +
          '<div class="inline-inline"><span>عدد النسخ:</span><input id="pt-copies" type="number" min="1" max="500" value="2" /></div>' +
          '<div class="field-row" style="margin-top:6px"><label>تجميع النسخ (Collate):</label>' +
            '<div class="inline-inline">' +
              '<label class="radio-row"><input type="radio" name="pt-collate" value="yes" /> نعم (1 2 3... 1 2 3...)</label>' +
              '<label class="radio-row"><input type="radio" name="pt-collate" value="no" checked /> لا (1 1 1... 2 2 2...)</label>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-section hidden" id="pt-sec-move">' +
          '<h4>الوجهة الجديدة للصفحات المحددة</h4>' +
          '<div class="radio-stack">' +
            '<label class="radio-row"><input type="radio" name="pt-mpos" value="before" /> قبل الصفحة رقم <input id="pt-m-target" type="number" min="1" max="' + total + '" value="1" style="width:65px" /></label>' +
            '<label class="radio-row"><input type="radio" name="pt-mpos" value="after" checked /> بعد الصفحة المذكورة</label>' +
            '<label class="radio-row"><input type="radio" name="pt-mpos" value="start" /> إلى بداية المستند</label>' +
            '<label class="radio-row"><input type="radio" name="pt-mpos" value="end" /> إلى نهاية المستند</label>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-section hidden" id="pt-sec-delete">' +
          '<p style="margin:0;color:#fca5a5">تحذير: سيتم حذف الصفحات المحددة في النطاق أعلاه (يمكنك التراجع دائماً عبر Ctrl+Z).</p>' +
        '</div>' +

        '<div class="wiz-section hidden" id="pt-sec-rotate">' +
          '<h4>زاوية التدوير</h4>' +
          '<div class="radio-stack">' +
            '<label class="radio-row"><input type="radio" name="pt-rot" value="90" checked /> 90° مع عقارب الساعة</label>' +
            '<label class="radio-row"><input type="radio" name="pt-rot" value="-90" /> 90° عكس عقارب الساعة</label>' +
            '<label class="radio-row"><input type="radio" name="pt-rot" value="180" /> 180° قلب رأسي</label>' +
            '<label class="radio-row"><input type="radio" name="pt-rot" value="auto_portrait" /> توحيد الكل بالاتجاه العمودي (Portrait)</label>' +
            '<label class="radio-row"><input type="radio" name="pt-rot" value="auto_landscape" /> توحيد الكل بالاتجاه الأفقي (Landscape)</label>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span style="flex:1"></span><button type="button" id="pt-apply" class="btn-primary">تنفيذ على الصفحات</button>',
      true
    );

    function switchTab(act) {
      activeAction = act;
      ["duplicate", "move", "delete", "rotate"].forEach(function (k) {
        document.getElementById("pt-sec-" + k).classList.toggle("hidden", k !== activeAction);
      });
      document.querySelectorAll("[data-ptab]").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-ptab") === activeAction);
      });
    }
    document.querySelectorAll("[data-ptab]").forEach(function (b) {
      b.addEventListener("click", function () { switchTab(this.getAttribute("data-ptab")); });
    });

    document.getElementById("pt-apply").addEventListener("click", function () {
      var sc = readScopeObj("pt", doc);
      var payload = Object.assign(sc, {
        action: activeAction,
        copies: parseInt(document.getElementById("pt-copies").value || "2", 10) || 2,
        collate: document.querySelector('input[name="pt-collate"]:checked').value === "yes",
        position: document.querySelector('input[name="pt-mpos"]:checked').value,
        target_page: parseInt(document.getElementById("pt-m-target").value || "1", 10) || 1,
        angle: document.querySelector('input[name="pt-rot"]:checked').value
      });
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/page-tools", payload, "تم تحديث صفحات المستند بنجاح!");
    });
  }

  // -------------------------------------------------------------------------
  // 8. Merge & Split PDFs Dialog
  // -------------------------------------------------------------------------
  function openMergeSplitWizard(ctx) {
    var doc = ctx.doc;
    var mergeList = ctx.allDocs.map(function (d) {
      return { type: "doc", doc_id: d.doc_id, name: d.name + " (" + d.page_count + " ص)" };
    });

    ctx.openModal("🔗", "دمج وفصل ملفات PDF (Merge & Split)",
      '<div class="wiz-controls">' +
        '<div class="wiz-steps-bar">' +
          '<button type="button" class="step-pill active" id="ms-t-merge">دمج عدة ملفات في ملف واحد</button>' +
          '<button type="button" class="step-pill" id="ms-t-split" ' + (!doc ? "disabled" : "") + '>فصل الملف الحالي</button>' +
        '</div>' +

        '<div class="wiz-section" id="ms-sec-merge">' +
          '<div class="inline-inline" style="justify-content:space-between">' +
            '<strong>قائمة الملفات للدمج (بالترتيب)</strong>' +
            '<button type="button" id="ms-add-files" class="tb-btn">➕ إضافة ملفات PDF من الجهاز</button>' +
          '</div>' +
          '<div id="ms-merge-list" style="display:flex;flex-direction:column;gap:6px;max-height:240px;overflow:auto"></div>' +
          '<div class="field-row"><label>اسم الملف الناتج</label><input id="ms-out-name" type="text" value="ملف_مدمج.pdf" /></div>' +
        '</div>' +

        '<div class="wiz-section hidden" id="ms-sec-split">' +
          '<h4>طريقة تقسيم الصفحات' + (doc ? (" (" + esc(doc.name) + " — " + doc.page_count + " ص)") : "") + '</h4>' +
          '<div class="radio-stack">' +
            '<label class="radio-row"><input type="radio" name="sp-mode" value="equal_parts" checked /> تقسيم إلى <input id="sp-num-parts" type="number" min="2" max="' + Math.max(2, doc ? doc.page_count : 2) + '" value="2" style="width:60px" /> أجزاء متساوية</label>' +
            '<label class="radio-row"><input type="radio" name="sp-mode" value="every_n" /> تقسيم كل <input id="sp-every-n" type="number" min="1" value="1" style="width:60px" /> صفحة في ملف</label>' +
            '<label class="radio-row"><input type="radio" name="sp-mode" value="all_single" /> فصل كل صفحة في ملف مستقل</label>' +
            '<label class="radio-row"><input type="radio" name="sp-mode" value="ranges" /> نطاقات مخصصة: <input id="sp-ranges" type="text" dir="ltr" placeholder="1-3; 4-6; 7-10" style="width:200px" /></label>' +
          '</div>' +
          '<div class="field-row" style="margin-top:6px"><label>وجهة المخرجات</label>' +
            '<select id="sp-out-mode"><option value="tabs" selected>فتح الأجزاء في تبويبات البرنامج</option><option value="folder">حفظ جميع الأجزاء مباشرة في مجلد</option></select>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span style="flex:1"></span><button type="button" id="ms-run" class="btn-primary">تنفيذ الدمج</button>',
      true
    );

    var mode = "merge";
    function renderMergeList() {
      var box = document.getElementById("ms-merge-list");
      if (mergeList.length === 0) {
        box.innerHTML = '<div class="hint-mini">اضغط "إضافة ملفات PDF" لإضافة ملفات للدمج.</div>';
        return;
      }
      box.innerHTML = mergeList.map(function (item, idx) {
        return '<div class="inline-inline" style="background:var(--bg-input);padding:5px 8px;border-radius:7px;justify-content:space-between">' +
          '<span>' + (idx + 1) + ". " + esc(item.name) + '</span>' +
          '<div class="inline-inline">' +
            '<button type="button" class="tb-icon-btn" data-up="' + idx + '">▲</button>' +
            '<button type="button" class="tb-icon-btn" data-dn="' + idx + '">▼</button>' +
            '<button type="button" class="tb-icon-btn" data-rm="' + idx + '">×</button>' +
          '</div>' +
        "</div>";
      }).join("");
      box.querySelectorAll("[data-up]").forEach(function (b) {
        b.addEventListener("click", function () {
          var i = parseInt(this.getAttribute("data-up"), 10);
          if (i > 0) { var t = mergeList[i - 1]; mergeList[i - 1] = mergeList[i]; mergeList[i] = t; renderMergeList(); }
        });
      });
      box.querySelectorAll("[data-dn]").forEach(function (b) {
        b.addEventListener("click", function () {
          var i = parseInt(this.getAttribute("data-dn"), 10);
          if (i < mergeList.length - 1) { var t = mergeList[i + 1]; mergeList[i + 1] = mergeList[i]; mergeList[i] = t; renderMergeList(); }
        });
      });
      box.querySelectorAll("[data-rm]").forEach(function (b) {
        b.addEventListener("click", function () {
          var i = parseInt(this.getAttribute("data-rm"), 10);
          mergeList.splice(i, 1);
          renderMergeList();
        });
      });
    }

    document.getElementById("ms-t-merge").addEventListener("click", function () {
      mode = "merge";
      this.classList.add("active");
      document.getElementById("ms-t-split").classList.remove("active");
      document.getElementById("ms-sec-merge").classList.remove("hidden");
      document.getElementById("ms-sec-split").classList.add("hidden");
      document.getElementById("ms-run").textContent = "تنفيذ الدمج";
    });
    document.getElementById("ms-t-split").addEventListener("click", function () {
      if (!doc) return;
      mode = "split";
      this.classList.add("active");
      document.getElementById("ms-t-merge").classList.remove("active");
      document.getElementById("ms-sec-split").classList.remove("hidden");
      document.getElementById("ms-sec-merge").classList.add("hidden");
      document.getElementById("ms-run").textContent = "تنفيذ الفصل";
    });
    document.getElementById("ms-add-files").addEventListener("click", function () {
      ctx.pickTempPdfs(true).then(function (list) {
        if (list && list.length > 0) {
          list.forEach(function (it) {
            mergeList.push({ type: "temp", temp_id: it.temp_id, name: it.name + " (" + it.page_count + " ص)" });
          });
          renderMergeList();
        }
      });
    });

    document.getElementById("ms-run").addEventListener("click", function () {
      if (mode === "merge") {
        if (mergeList.length < 2) {
          if (ctx.showToast) ctx.showToast("أضف ملفين على الأقل لتنفيذ الدمج.", "err");
          return;
        }
        var itemsPayload = mergeList.map(function (it) {
          return it.type === "doc" ? { type: "doc", doc_id: it.doc_id } : { type: "temp", temp_id: it.temp_id };
        });
        ctx.runOp("/api/ops/merge", {
          items: itemsPayload,
          output_name: document.getElementById("ms-out-name").value || "ملف_مدمج.pdf"
        }, "تم دمج الملفات في مستند جديد!");
      } else if (doc) {
        var outMode = document.getElementById("sp-out-mode").value;
        var splitPayload = {
          split_mode: document.querySelector('input[name="sp-mode"]:checked').value,
          num_parts: parseInt((document.getElementById("sp-num-parts") && document.getElementById("sp-num-parts").value) || "2", 10) || 2,
          every_n: parseInt(document.getElementById("sp-every-n").value || "1", 10) || 1,
          ranges: document.getElementById("sp-ranges").value
        };
        if (outMode === "folder") {
          ctx.saveDirectorySplit(doc.doc_id, splitPayload, "تم فصل صفحات الملف بنجاح!");
        } else {
          ctx.runOp(
            "/api/docs/" + doc.doc_id + "/ops/split",
            Object.assign(splitPayload, { output_mode: "tabs" }),
            "تم فصل صفحات الملف بنجاح!"
          );
        }
      }
    });
    renderMergeList();
  }

  // -------------------------------------------------------------------------
  // 8b. Quick Split PDF into N Equal Parts Dialog
  // -------------------------------------------------------------------------
  function openSplitPartsWizard(ctx) {
    var doc = ctx.doc;
    if (!doc) return;
    var totalPages = Math.max(0, parseInt(doc.page_count || 0, 10));
    var canSplit = totalPages >= 2;
    var maxParts = Math.max(2, totalPages);
    var quickOpts = [
      { n: 2, lbl: "جزئين (2)" },
      { n: 3, lbl: "3 أجزاء" },
      { n: 4, lbl: "4 أجزاء" },
      { n: 5, lbl: "5 أجزاء" },
      { n: 6, lbl: "6 أجزاء" },
      { n: 8, lbl: "8 أجزاء" },
      { n: 10, lbl: "10 أجزاء" }
    ];
    var pillsHtml = quickOpts.map(function (opt) {
      var dis = (!canSplit || opt.n > totalPages) ? " disabled" : "";
      var act = (canSplit && opt.n === 2) ? " active" : "";
      return '<button type="button" class="qty-pill' + act + '" data-spq-n="' + opt.n + '"' + dis + '>' + opt.lbl + '</button>';
    }).join("");

    ctx.openModal("📑", "تقسيم الملف إلى عدة أجزاء",
      '<div class="wiz-controls">' +
        '<div class="wiz-section">' +
          '<h4>' + esc(doc.name) + ' — <span style="color:var(--accent)">' + totalPages + ' صفحة</span></h4>' +
          '<div class="field-row"><label>اختر عدد الأجزاء السريع</label>' +
            '<div class="inline-inline" style="flex-wrap:wrap;gap:6px;margin-top:4px">' + pillsHtml + '</div>' +
          '</div>' +
          '<div class="field-row" style="margin-top:8px">' +
            '<label>أو اكتب عدد الأجزاء المطلوب (من 2 إلى ' + maxParts + ')</label>' +
            '<input id="spq-num-parts" type="number" min="2" max="' + maxParts + '" value="' + (canSplit ? 2 : 1) + '"' + (canSplit ? "" : " disabled") + ' />' +
          '</div>' +
        '</div>' +

        '<div class="wiz-section">' +
          '<h4>توزيع الصفحات على الأجزاء</h4>' +
          '<div id="spq-preview" style="display:flex;flex-direction:column;gap:5px;max-height:200px;overflow:auto"></div>' +
          '<div class="hint-mini" style="margin-top:6px">سيتم فتح جميع الأجزاء مباشرة في تبويبات التطبيق دون تعديل الملف الأصلي.</div>' +
        '</div>' +
      '</div>',
      '<span id="spq-err" style="flex:1;color:#fca5a5;font-size:12px"></span>' +
      '<button type="button" id="spq-run" class="btn-primary"' + (canSplit ? "" : " disabled") + '>تقسيم وفتح الأجزاء الآن</button>',
      true
    );

    var inp = document.getElementById("spq-num-parts");
    var previewBox = document.getElementById("spq-preview");
    var errEl = document.getElementById("spq-err");
    var runBtn = document.getElementById("spq-run");

    function getClampedParts() {
      var v = parseInt(inp.value, 10);
      if (isNaN(v)) return 0;
      return v;
    }

    function updatePreview() {
      if (!canSplit) {
        previewBox.innerHTML = '<div class="hint-mini" style="color:#fca5a5">الملف يحتوي على صفحة واحدة فقط ولا يمكن تقسيمه.</div>';
        runBtn.disabled = true;
        return;
      }
      var k = getClampedParts();
      var valid = k >= 2 && k <= totalPages;
      document.querySelectorAll("[data-spq-n]").forEach(function (b) {
        b.classList.toggle("active", parseInt(b.getAttribute("data-spq-n"), 10) === k);
      });
      if (!valid) {
        errEl.textContent = "أدخل عدداً بين 2 و " + totalPages + ".";
        previewBox.innerHTML = "";
        runBtn.disabled = true;
        return;
      }
      errEl.textContent = "";
      runBtn.disabled = false;
      var q = Math.floor(totalPages / k);
      var rem = totalPages % k;
      var pos = 1;
      var rows = [];
      for (var i = 0; i < k; i++) {
        var sz = q + (i < rem ? 1 : 0);
        var pFrom = pos;
        var pTo = pos + sz - 1;
        pos += sz;
        rows.push(
          '<div class="inline-inline" style="background:var(--bg-input);padding:5px 10px;border-radius:7px;justify-content:space-between;font-size:12.5px">' +
            '<strong>جزء ' + (i + 1) + '</strong>' +
            '<span>صفحة ' + pFrom + ' – ' + pTo + ' <span style="color:var(--accent);font-weight:700">(' + sz + ' صفحة)</span></span>' +
          '</div>'
        );
      }
      previewBox.innerHTML = rows.join("");
    }

    document.querySelectorAll("[data-spq-n]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (this.disabled) return;
        inp.value = this.getAttribute("data-spq-n");
        updatePreview();
      });
    });

    inp.addEventListener("input", updatePreview);
    inp.addEventListener("change", updatePreview);

    runBtn.addEventListener("click", function () {
      var k = getClampedParts();
      if (!canSplit || k < 2 || k > totalPages) return;
      runBtn.disabled = true;
      ctx.runOp(
        "/api/docs/" + doc.doc_id + "/ops/split",
        { split_mode: "equal_parts", num_parts: k, output_mode: "tabs" },
        "تم تقسيم الملف إلى " + k + " أجزاء وفتحها في التطبيق!"
      ).catch(function () {
        if (document.getElementById("spq-run")) runBtn.disabled = false;
      });
    });

    updatePreview();
  }

  // -------------------------------------------------------------------------
  // Sheet Preset Manager Dialog
  // -------------------------------------------------------------------------
  function openSheetManagerWizard(ctx) {
    ctx.openModal("📏", "إدارة مقاسات الشيتات المخصصة",
      '<div class="wiz-controls">' +
        '<div class="wiz-section">' +
          '<h4>إضافة مقاس شيت جديد</h4>' +
          '<div class="three-col">' +
            '<div class="field-row"><label>اسم الشيت</label><input id="sm-name" type="text" placeholder="شيت كوشيه 50×70" /></div>' +
            '<div class="field-row"><label>العرض (سم)</label><input id="sm-w" type="number" step="0.1" value="33.0" /></div>' +
            '<div class="field-row"><label>الارتفاع (سم)</label><input id="sm-h" type="number" step="0.1" value="48.7" /></div>' +
          '</div>' +
          '<button type="button" id="sm-add" class="btn-primary" style="align-self:flex-start">💾 حفظ المقاس</button>' +
        '</div>' +
        '<div class="wiz-section">' +
          '<h4>المقاسات المحفوظة</h4>' +
          '<div id="sm-list" style="display:flex;flex-direction:column;gap:6px;max-height:240px;overflow:auto"></div>' +
        '</div>' +
      '</div>',
      '<span style="flex:1"></span><button type="button" id="sm-done" class="btn-secondary">إغلاق</button>',
      true
    );

    function render() {
      var box = document.getElementById("sm-list");
      box.innerHTML = ctx.presets.map(function (p) {
        return '<div class="inline-inline" style="justify-content:space-between;background:var(--bg-input);padding:6px 10px;border-radius:7px">' +
          '<span>' + esc(p.name) + ' <small style="color:var(--text-muted)">(' + p.w_cm + ' × ' + p.h_cm + ' سم)</small></span>' +
          (p.builtin ? '<span class="dock-badge">أساسي</span>' : '<button type="button" class="btn-danger" data-del="' + esc(p.id) + '" style="padding:3px 9px;font-size:11px">حذف</button>') +
        '</div>';
      }).join("");
      box.querySelectorAll("[data-del]").forEach(function (b) {
        b.addEventListener("click", function () {
          ctx.api("DELETE", "/api/presets/sheets/" + this.getAttribute("data-del")).then(function (r) {
            ctx.presets = r.presets;
            if (ctx.setPresets) ctx.setPresets(r.presets);
            render();
            if (ctx.showToast) ctx.showToast("تم حذف المقاس.", "info");
          }).catch(function (e) {
            if (ctx.showToast) ctx.showToast("تعذر حذف المقاس: " + e.message, "err");
          });
        });
      });
    }
    document.getElementById("sm-add").addEventListener("click", function () {
      var nm = (document.getElementById("sm-name").value || "").trim();
      var wCm = parseFloat(document.getElementById("sm-w").value || "0");
      var hCm = parseFloat(document.getElementById("sm-h").value || "0");
      if (!nm || !(wCm > 0 && hCm > 0)) {
        if (ctx.showToast) ctx.showToast("أدخل اسم الشيت والعرض والارتفاع بشكل صحيح.", "err");
        return;
      }
      ctx.api("POST", "/api/presets/sheets", { name: nm, w_cm: wCm, h_cm: hCm }).then(function (r) {
        ctx.presets = r.presets;
        if (ctx.setPresets) ctx.setPresets(r.presets);
        document.getElementById("sm-name").value = "";
        render();
        if (ctx.showToast) ctx.showToast("تم حفظ مقاس الشيت بنجاح!", "ok");
      }).catch(function (e) {
        if (ctx.showToast) ctx.showToast("تعذر حفظ المقاس: " + e.message, "err");
      });
    });
    document.getElementById("sm-done").addEventListener("click", ctx.closeModal);
    render();
  }

  // Tracks any in-flight print sync across rapid tab switches so the next tab always reads fresh server state
  var lastGlobalPrintSyncPromise = Promise.resolve();

  // -------------------------------------------------------------------------
  // Exact Adobe Acrobat Print Dialog (Real Windows Printers + 4 Sizing Modes)
  // -------------------------------------------------------------------------
  function openPrintDialog(ctx) {
    var doc = ctx.doc;
    var uLbl = unitLabel(ctx);
    var cur = doc.current_page || 1;
    var total = doc.page_count || 1;
    var activeTab = "size";
    var previewSheetIdx = 0;
    var lastMeta = null;
    var printersData = [];
    var cachedSettingsMap = {};

    if (ctx.printersCache && ctx.printersCache.cached_settings) {
      Object.keys(ctx.printersCache.cached_settings).forEach(function (pn) {
        if (ctx.printersCache.cached_settings[pn]) {
          cachedSettingsMap[pn] = Object.assign({}, ctx.printersCache.cached_settings[pn]);
        }
      });
    }

    ctx.openModal("🖨", "طباعة — Print",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="pr-box">' +
            '<div class="two-col" style="grid-template-columns:1.5fr auto auto;align-items:end;gap:6px">' +
              '<div class="field-row"><label>الطابعة (Printer)</label><select id="pr-printer"><option value="">جاري تحميل الطابعات...</option></select></div>' +
              '<button type="button" id="pr-refresh-btn" class="tb-icon-btn" title="تحديث قائمة الطابعات وإعداداتها" style="height:32px;width:32px">↻</button>' +
              '<button type="button" id="pr-props-btn" class="tb-btn" style="height:32px">⚙ خصائص...</button>' +
            '</div>' +
            '<div class="inline-inline" style="justify-content:space-between">' +
              '<div class="inline-inline"><span>النسخ:</span><input id="pr-copies" type="number" min="1" max="999" value="1" style="width:64px" /></div>' +
              '<label class="check-row" title="يرتب صفحات كل نسخة كاملة (1-2-3، 1-2-3...) داخل أمر طباعة واحد لتدبيس وتجميع كل نسخة لحالها"><input id="pr-collate" type="checkbox" checked /> تجميع وتدبيس كل نسخة لحالها (Collate)</label>' +
              '<label class="check-row"><input id="pr-gray" type="checkbox" /> طباعة بتدرج رمادي (أبيض وأسود)</label>' +
            '</div>' +
            '<div id="pr-sync-badge" class="pr-sync-badge">🔄 الإعدادات موحّدة تلقائياً بين التطبيق وخصائص الطابعة</div>' +
          '</div>' +

          '<div class="pr-box">' +
            '<div class="pr-box-title">الصفحات المراد طباعتها (Pages to Print)</div>' +
            '<div class="inline-inline" style="gap:14px">' +
              '<label class="radio-row"><input type="radio" name="pr-range" value="all" checked /> الكل (1 – ' + total + ')</label>' +
              '<label class="radio-row"><input type="radio" name="pr-range" value="current" /> الصفحة الحالية (' + cur + ')</label>' +
              '<label class="radio-row"><input type="radio" name="pr-range" value="pages" /> صفحات: <input id="pr-pages-expr" type="text" dir="ltr" placeholder="مثال: 1-3, 5, LAST" style="width:130px" /></label>' +
            '</div>' +
            '<div class="inline-inline" style="justify-content:space-between">' +
              '<div class="inline-inline"><span>المجموعة:</span>' +
                '<select id="pr-subset" style="width:165px"><option value="all" selected>جميع الصفحات</option><option value="odd">الصفحات الفردية فقط</option><option value="even">الصفحات الزوجية فقط</option></select>' +
              '</div>' +
              '<label class="check-row"><input id="pr-reverse" type="checkbox" /> عكس ترتيب الصفحات</label>' +
            '</div>' +
          '</div>' +

          '<div class="pr-box">' +
            '<div class="pr-box-title">حجم الصفحة والمعالجة (Page Sizing &amp; Handling)</div>' +
            '<div class="pr-tabs-bar">' +
              '<button type="button" class="pr-tab active" data-prtab="size">الحجم (Size)</button>' +
              '<button type="button" class="pr-tab" data-prtab="poster">بوستر (Poster)</button>' +
              '<button type="button" class="pr-tab" data-prtab="multiple">متعدد (Multiple)</button>' +
              '<button type="button" class="pr-tab" data-prtab="booklet">كتيّب (Booklet)</button>' +
            '</div>' +

            '<div id="pr-panel-size" style="display:flex;flex-direction:column;gap:6px;padding-top:4px">' +
              '<div class="two-col">' +
                '<label class="radio-row"><input type="radio" name="pr-sz" value="fit" checked /> ملاءمة الورق (Fit)</label>' +
                '<label class="radio-row"><input type="radio" name="pr-sz" value="actual" /> الحجم الفعلي (Actual Size 100%)</label>' +
                '<label class="radio-row"><input type="radio" name="pr-sz" value="shrink" /> تصغير الصفحات الكبيرة فقط</label>' +
                '<label class="radio-row"><input type="radio" name="pr-sz" value="custom" /> مقياس مخصص: <input id="pr-scale-pct" type="number" min="10" max="500" value="100" style="width:62px" /> %</label>' +
              '</div>' +
              '<label class="check-row"><input id="pr-by-pdf" type="checkbox" /> اختيار مصدر الورق حسب مقاس صفحة الـ PDF</label>' +
            '</div>' +

            '<div id="pr-panel-poster" class="hidden" style="display:flex;flex-direction:column;gap:6px;padding-top:4px">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>مقياس البلاط (%)</label><input id="pr-tile-scale" type="number" min="10" max="1000" value="100" /></div>' +
                '<div class="field-row"><label>التداخل بين الألواح (' + uLbl + ')</label><input id="pr-overlap" type="number" min="0" step="0.1" value="0" /></div>' +
              '</div>' +
              '<label class="check-row"><input id="pr-poster-marks" type="checkbox" checked /> إضافة علامات قص البلاط (0.1 pt)</label>' +
            '</div>' +

            '<div id="pr-panel-multiple" class="hidden" style="display:flex;flex-direction:column;gap:6px;padding-top:4px">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>صفحات بكل ورقة</label>' +
                  '<select id="pr-multi-n"><option value="2">2</option><option value="4" selected>4</option><option value="6">6</option><option value="9">9</option><option value="16">16</option><option value="custom">مخصص</option></select>' +
                '</div>' +
                '<div class="field-row"><label>ترتيب الصفحات</label>' +
                  '<select id="pr-multi-order"><option value="rtl_rows" selected>أفقي عربي (يمين ← يسار)</option><option value="ltr_rows">أفقي (يسار → يمين)</option><option value="top_to_bottom">عمودي (أعلى ↓ أسفل)</option><option value="rtl_top_to_bottom">عمودي من اليمين</option></select>' +
                '</div>' +
              '</div>' +
              '<div id="pr-multi-custom-grid" class="two-col hidden">' +
                '<div class="field-row"><label>أعمدة</label><input id="pr-m-cols" type="number" min="1" max="10" value="2" /></div>' +
                '<div class="field-row"><label>صفوف</label><input id="pr-m-rows" type="number" min="1" max="10" value="2" /></div>' +
              '</div>' +
              '<div class="inline-inline" style="gap:14px">' +
                '<label class="check-row"><input id="pr-multi-frames" type="checkbox" /> طباعة حدود الصفحة</label>' +
                '<label class="check-row"><input id="pr-multi-autorot" type="checkbox" checked /> تدوير تلقائي لأفضل احتواء</label>' +
              '</div>' +
            '</div>' +

            '<div id="pr-panel-booklet" class="hidden" style="display:flex;flex-direction:column;gap:6px;padding-top:4px">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>مجموعة الكتيّب</label>' +
                  '<select id="pr-bk-sub"><option value="both" selected>الجانبان معاً (Both Sides)</option><option value="front_only">الوجوه فقط (Front Side Only)</option><option value="back_only">الظهور فقط (Back Side Only)</option></select>' +
                '</div>' +
                '<div class="field-row"><label>التجليد (Binding)</label>' +
                  '<select id="pr-bk-bind"><option value="rtl" selected>يمين — عربي (Right)</option><option value="ltr">يسار — إنجليزي (Left)</option></select>' +
                '</div>' +
              '</div>' +
              '<div class="two-col" style="align-items:center">' +
                '<div class="field-row"><label>تكرار الكتيّب بالشيت</label><input id="pr-bk-copies" type="number" min="1" max="16" value="1" /></div>' +
                '<label class="check-row" style="margin-top:14px"><input id="pr-bk-crops" type="checkbox" checked /> حدود قص يدوي (0.1 pt)</label>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<div class="pr-box">' +
            '<div class="two-col">' +
              '<div class="field-row"><label>الطباعة على الوجهين (Duplex)</label>' +
                '<select id="pr-duplex"><option value="simplex" selected>وجه واحد (One-sided)</option><option value="long_edge">الوجهين — قلب الحافة الطويلة</option><option value="short_edge">الوجهين — قلب الحافة القصيرة</option></select>' +
              '</div>' +
              '<div class="field-row"><label>مقاس الورق (Paper Size)</label>' +
                '<select id="pr-paper"><option value="9|210.0x297.0|0" data-pid="9" data-wmm="210" data-hmm="297">A4 (210 × 297 مم)</option></select>' +
              '</div>' +
            '</div>' +
            '<div class="inline-inline" style="justify-content:space-between">' +
              '<span>الاتجاه (Orientation):</span>' +
              '<div class="inline-inline">' +
                '<label class="radio-row"><input type="radio" name="pr-orient" value="auto" checked /> تلقائي</label>' +
                '<label class="radio-row"><input type="radio" name="pr-orient" value="portrait" /> عمودي (Portrait)</label>' +
                '<label class="radio-row"><input type="radio" name="pr-orient" value="landscape" /> أفقي (Landscape)</label>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header">' +
            '<span>معاينة الطباعة الفعلية</span>' +
            '<div class="inline-inline">' +
              '<button type="button" id="pr-prev-dec" data-prev-nav="dec" class="tb-icon-btn" title="الورقة السابقة (سهم يمين / أعلى)">◀</button>' +
              '<span id="pr-prev-lbl">ورقة 1 / 1</span>' +
              '<button type="button" id="pr-prev-inc" data-prev-nav="inc" class="tb-icon-btn" title="الورقة التالية (سهم يسار / أسفل)">▶</button>' +
            '</div>' +
          '</div>' +
          '<div class="prev-canvas-wrap"><canvas id="pr-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>إجمالي الأوراق</span><strong id="pr-st-sheets">—</strong></div>' +
            '<div><span>مقاس الورق</span><strong id="pr-st-size">—</strong></div>' +
            '<div><span>المقياس</span><strong id="pr-st-scale">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span id="pr-warn-msg" style="flex:1;color:#fca5a5;font-size:12px"></span>' +
      '<button type="button" id="pr-btn-cancel" class="btn-secondary">إلغاء</button>' +
      '<button type="button" id="pr-btn-submit" class="btn-primary" title="إرسال الأمر للطابعة (Enter)">🖨 طباعة الآن (Enter)</button>',
      "print"
    );

    var printerSel = document.getElementById("pr-printer");
    var activePrinterName = "";
    var printerGen = 0;
    var loadController = null;
    var previewTimer = null;
    var previewSeq = 0;
    var previewController = null;
    var syncTimer = null;
    var uiSyncTimer = null;
    var syncInFlight = false;
    var syncPromise = Promise.resolve();
    var pendingSync = null;
    var pendingUiSyncPayload = null;
    var dirtySinceDriverSync = {};
    var userTouchedOnCurrentPrinter = {};
    var fromDriverProperties = false;
    var isApplyingDriverSync = false;
    var userModifiedInDialog = false;

    function isModalAlive() {
      return Boolean(printerSel && document.body.contains(printerSel));
    }

    function updatePrintersCacheEntry(pName, settings, extraMeta) {
      if (pName && settings && typeof settings === "object" && Object.keys(settings).length > 0) {
        cachedSettingsMap[pName] = Object.assign({}, settings);
      }
      var cache = ctx.printersCache;
      if (cache) {
        if (pName && settings && typeof settings === "object" && Object.keys(settings).length > 0) {
          if (!cache.cached_settings) cache.cached_settings = {};
          cache.cached_settings[pName] = Object.assign({}, settings);
        }
        if (extraMeta && typeof extraMeta === "object") {
          if (extraMeta.last_printer) cache.last_printer = extraMeta.last_printer;
          if (extraMeta.last_print_cfg) cache.last_print_cfg = Object.assign({}, extraMeta.last_print_cfg);
        }
        if (typeof ctx.setPrintersCache === "function") ctx.setPrintersCache(cache);
      }
    }

    function selectedPaperInfo() {
      var sel = document.getElementById("pr-paper");
      if (!sel || sel.selectedIndex < 0) return { paper_id: 9, w_mm: 210, h_mm: 297 };
      var opt = sel.options[sel.selectedIndex];
      return {
        paper_id: parseInt(opt.getAttribute("data-pid") || "0", 10) || 0,
        w_mm: parseFloat(opt.getAttribute("data-wmm") || "210") || 210,
        h_mm: parseFloat(opt.getAttribute("data-hmm") || "297") || 297
      };
    }

    function populatePaperSizes(printerName) {
      var pObj = printersData.find(function (x) { return x.name === printerName; }) || printersData[0];
      var sel = document.getElementById("pr-paper");
      if (!sel || !pObj || !pObj.papers || pObj.papers.length === 0) return;
      sel.innerHTML = pObj.papers.map(function (pp, idx) {
        var dimTxt = ctx.unit === "mm"
          ? (pp.w_mm.toFixed(0) + " × " + pp.h_mm.toFixed(0) + " مم")
          : ((pp.w_mm / 10).toFixed(1) + " × " + (pp.h_mm / 10).toFixed(1) + " سم");
        var uVal = String(pp.id) + "|" + pp.w_mm.toFixed(1) + "x" + pp.h_mm.toFixed(1) + "|" + idx;
        return '<option data-pid="' + pp.id + '" data-wmm="' + pp.w_mm + '" data-hmm="' + pp.h_mm + '" value="' + uVal + '">' + esc(pp.name) + " (" + dimTxt + ")</option>";
      }).join("");
      var a4Idx = pObj.papers.findIndex(function (pp) { return Math.round(pp.w_mm) === 210 && Math.round(pp.h_mm) === 297; });
      if (a4Idx >= 0) sel.selectedIndex = a4Idx;
    }

    function collectCfg() {
      var pInfo = selectedPaperInfo();
      var multiVal = document.getElementById("pr-multi-n").value;
      var rangeEl = document.querySelector('input[name="pr-range"]:checked');
      var szEl = document.querySelector('input[name="pr-sz"]:checked');
      var orientEl = document.querySelector('input[name="pr-orient"]:checked');
      return {
        printer: printerSel ? printerSel.value : "",
        copies: Math.max(1, Math.min(999, parseInt(document.getElementById("pr-copies").value || "1", 10) || 1)),
        collate: document.getElementById("pr-collate").checked,
        grayscale: document.getElementById("pr-gray").checked,
        page_range_mode: rangeEl ? rangeEl.value : "all",
        current_page: cur,
        pages_expr: document.getElementById("pr-pages-expr").value,
        subset: document.getElementById("pr-subset").value,
        reverse_pages: document.getElementById("pr-reverse").checked,
        handling_mode: activeTab,
        size_submode: szEl ? szEl.value : "fit",
        custom_scale_pct: parseFloat(document.getElementById("pr-scale-pct").value || "100") || 100,
        choose_paper_by_pdf_size: document.getElementById("pr-by-pdf").checked,
        tile_scale_pct: parseFloat(document.getElementById("pr-tile-scale").value || "100") || 100,
        overlap_pt: unitToPt(document.getElementById("pr-overlap").value, ctx.unit),
        poster_cut_marks: document.getElementById("pr-poster-marks").checked,
        pages_per_sheet: multiVal === "custom" ? 4 : (parseInt(multiVal, 10) || 4),
        multiple_cols: multiVal === "custom" ? (parseInt(document.getElementById("pr-m-cols").value || "2", 10) || 2) : 0,
        multiple_rows: multiVal === "custom" ? (parseInt(document.getElementById("pr-m-rows").value || "2", 10) || 2) : 0,
        page_order: document.getElementById("pr-multi-order").value,
        add_frames: document.getElementById("pr-multi-frames").checked,
        auto_rotate: document.getElementById("pr-multi-autorot").checked,
        booklet_subset: document.getElementById("pr-bk-sub").value,
        booklet_binding: document.getElementById("pr-bk-bind").value,
        booklet_copies_per_sheet: parseInt(document.getElementById("pr-bk-copies").value || "1", 10) || 1,
        booklet_crop_marks: document.getElementById("pr-bk-crops").checked,
        duplex: document.getElementById("pr-duplex").value,
        orientation: orientEl ? orientEl.value : "auto",
        paper_id: pInfo.paper_id,
        paper_w_mm: pInfo.w_mm,
        paper_h_mm: pInfo.h_mm,
        from_driver_properties: fromDriverProperties,
        _doc_id: doc.doc_id
      };
    }

    function syncPanels() {
      ["size", "poster", "multiple", "booklet"].forEach(function (t) {
        document.getElementById("pr-panel-" + t).classList.toggle("hidden", t !== activeTab);
      });
      document.querySelectorAll("[data-prtab]").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-prtab") === activeTab);
      });
      document.getElementById("pr-multi-custom-grid").classList.toggle("hidden", document.getElementById("pr-multi-n").value !== "custom");
    }

    function applySavedPrintCfgToUi(savedCfg) {
      if (!savedCfg || typeof savedCfg !== "object" || !isModalAlive()) return;
      isApplyingDriverSync = true;
      try {
        if (savedCfg.handling_mode && ["size", "poster", "multiple", "booklet"].indexOf(savedCfg.handling_mode) >= 0) {
          activeTab = savedCfg.handling_mode;
        }
        var rMode = savedCfg.page_range_mode || "all";
        var targetRange = "all";
        if (rMode === "current") {
          targetRange = "current";
        } else if (rMode === "pages" && savedCfg._doc_id && savedCfg._doc_id === doc.doc_id && savedCfg.pages_expr) {
          targetRange = "pages";
          document.getElementById("pr-pages-expr").value = String(savedCfg.pages_expr);
        }
        var rEl = document.querySelector('input[name="pr-range"][value="' + targetRange + '"]');
        if (rEl) rEl.checked = true;

        if (savedCfg.subset) document.getElementById("pr-subset").value = String(savedCfg.subset);
        if (typeof savedCfg.reverse_pages === "boolean") document.getElementById("pr-reverse").checked = savedCfg.reverse_pages;

        if (savedCfg.size_submode) {
          var szEl = document.querySelector('input[name="pr-sz"][value="' + savedCfg.size_submode + '"]');
          if (szEl) szEl.checked = true;
        }
        if (savedCfg.custom_scale_pct != null) {
          document.getElementById("pr-scale-pct").value = String(savedCfg.custom_scale_pct);
        }
        if (typeof savedCfg.choose_paper_by_pdf_size === "boolean") {
          document.getElementById("pr-by-pdf").checked = savedCfg.choose_paper_by_pdf_size;
        }

        if (savedCfg.tile_scale_pct != null) {
          document.getElementById("pr-tile-scale").value = String(savedCfg.tile_scale_pct);
        }
        if (savedCfg.overlap_pt != null) {
          document.getElementById("pr-overlap").value = String(toUnitVal(parseFloat(savedCfg.overlap_pt) || 0, ctx.unit));
        }
        if (typeof savedCfg.poster_cut_marks === "boolean") {
          document.getElementById("pr-poster-marks").checked = savedCfg.poster_cut_marks;
        }

        var mCols = parseInt(savedCfg.multiple_cols || "0", 10) || 0;
        var mRows = parseInt(savedCfg.multiple_rows || "0", 10) || 0;
        if (mCols > 0 && mRows > 0) {
          document.getElementById("pr-multi-n").value = "custom";
          document.getElementById("pr-m-cols").value = String(mCols);
          document.getElementById("pr-m-rows").value = String(mRows);
        } else if (savedCfg.pages_per_sheet) {
          var ppsStr = String(savedCfg.pages_per_sheet);
          var mSel = document.getElementById("pr-multi-n");
          if (Array.prototype.some.call(mSel.options, function (o) { return o.value === ppsStr; })) {
            mSel.value = ppsStr;
          }
        }
        if (savedCfg.page_order) document.getElementById("pr-multi-order").value = String(savedCfg.page_order);
        if (typeof savedCfg.add_frames === "boolean") document.getElementById("pr-multi-frames").checked = savedCfg.add_frames;
        if (typeof savedCfg.auto_rotate === "boolean") document.getElementById("pr-multi-autorot").checked = savedCfg.auto_rotate;

        if (savedCfg.booklet_subset) document.getElementById("pr-bk-sub").value = String(savedCfg.booklet_subset);
        if (savedCfg.booklet_binding) document.getElementById("pr-bk-bind").value = String(savedCfg.booklet_binding);
        if (savedCfg.booklet_copies_per_sheet != null) {
          document.getElementById("pr-bk-copies").value = String(Math.max(1, parseInt(savedCfg.booklet_copies_per_sheet, 10) || 1));
        }
        if (typeof savedCfg.booklet_crop_marks === "boolean") {
          document.getElementById("pr-bk-crops").checked = savedCfg.booklet_crop_marks;
        }

        syncPanels();
      } finally {
        isApplyingDriverSync = false;
      }
    }

    function applyDriverSettingsToUi(s, skipFields) {
      if (!s || !isModalAlive()) return;
      var skip = skipFields || {};
      isApplyingDriverSync = true;
      try {
        if (!skip.copies && s.copies != null) {
          document.getElementById("pr-copies").value = String(Math.max(1, parseInt(s.copies, 10) || 1));
        }
        if (!skip.collate && typeof s.collate === "boolean") {
          document.getElementById("pr-collate").checked = s.collate;
        }
        if (!skip.grayscale && typeof s.grayscale === "boolean") {
          document.getElementById("pr-gray").checked = s.grayscale;
        }
        if (!skip.duplex && s.duplex != null) {
          var dStr = String(s.duplex);
          var dVal = (dStr === "long_edge" || dStr === "2") ? "long_edge" : ((dStr === "short_edge" || dStr === "3") ? "short_edge" : "simplex");
          document.getElementById("pr-duplex").value = dVal;
        }
        if (!skip.orientation && s.orientation) {
          var orEl = document.querySelector('input[name="pr-orient"][value="' + s.orientation + '"]');
          if (orEl) orEl.checked = true;
        }
        if (!skip.paper) {
          var pSel = document.getElementById("pr-paper");
          var pid = parseInt(s.paper_size_id || s.paper_id || "0", 10) || 0;
          var wMm = parseFloat(s.paper_w_mm || "0") || 0;
          var hMm = parseFloat(s.paper_h_mm || "0") || 0;
          if (pSel && (pid > 0 || (wMm >= 20 && hMm >= 20))) {
            var matchIdx = -1;
            var i;
            if (pid > 0 && pid !== 256 && pid !== 32767) {
              for (i = 0; i < pSel.options.length; i++) {
                if (parseInt(pSel.options[i].getAttribute("data-pid") || "0", 10) === pid) {
                  if (wMm >= 20 && hMm >= 20) {
                    var owCheck = parseFloat(pSel.options[i].getAttribute("data-wmm") || "0") || 0;
                    var ohCheck = parseFloat(pSel.options[i].getAttribute("data-hmm") || "0") || 0;
                    if (owCheck > 0 && ohCheck > 0) {
                      var dimD = Math.min(
                        Math.abs(owCheck - wMm) + Math.abs(ohCheck - hMm),
                        Math.abs(owCheck - hMm) + Math.abs(ohCheck - wMm)
                      );
                      if (dimD > 5.0) continue;
                    }
                  }
                  matchIdx = i;
                  break;
                }
              }
            }
            if (matchIdx < 0 && wMm >= 20 && hMm >= 20) {
              var bestScore = 999;
              for (i = 0; i < pSel.options.length; i++) {
                var oPid = parseInt(pSel.options[i].getAttribute("data-pid") || "0", 10) || 0;
                var ow = parseFloat(pSel.options[i].getAttribute("data-wmm") || "0") || 0;
                var oh = parseFloat(pSel.options[i].getAttribute("data-hmm") || "0") || 0;
                var diffA = Math.abs(ow - wMm) + Math.abs(oh - hMm);
                var diffB = Math.abs(ow - hMm) + Math.abs(oh - wMm);
                var diff = Math.min(diffA, diffB);
                var pidPenalty = (oPid > 0 && oPid < 120) ? 0.0 : 0.25;
                var score = diff + pidPenalty;
                if (diff <= 3.0 && score < bestScore) {
                  bestScore = score;
                  matchIdx = i;
                }
              }
            }
            if (matchIdx >= 0) {
              pSel.selectedIndex = matchIdx;
            } else if (wMm >= 20 && hMm >= 20) {
              var customVal = "0|" + wMm.toFixed(1) + "x" + hMm.toFixed(1) + "|custom";
              var existCustom = -1;
              for (i = 0; i < pSel.options.length; i++) {
                if (pSel.options[i].value === customVal) {
                  existCustom = i;
                  break;
                }
              }
              if (existCustom >= 0) {
                pSel.selectedIndex = existCustom;
              } else {
                var cDimTxt = ctx.unit === "mm"
                  ? (wMm.toFixed(0) + " × " + hMm.toFixed(0) + " مم")
                  : ((wMm / 10).toFixed(1) + " × " + (hMm / 10).toFixed(1) + " سم");
                var lbl = (s.form_name || "مقاس الطابعة") + " (" + cDimTxt + ")";
                var opt = document.createElement("option");
                opt.setAttribute("data-pid", "0");
                opt.setAttribute("data-wmm", String(wMm));
                opt.setAttribute("data-hmm", String(hMm));
                opt.value = customVal;
                opt.textContent = lbl;
                pSel.appendChild(opt);
                pSel.selectedIndex = pSel.options.length - 1;
              }
            }
          }
        }
      } finally {
        isApplyingDriverSync = false;
      }
    }

    function dispatchQueuedSync() {
      clearTimeout(syncTimer);
      syncTimer = null;
      if (syncInFlight || !pendingSync) return syncPromise;
      var item = pendingSync;
      pendingSync = null;
      syncInFlight = true;
      var payload = Object.assign({}, item.cfg, { changed_fields: Object.keys(item.fields) });
      syncPromise = ctx.api("POST", "/api/printers/sync", payload).then(function (r) {
        if (r && r.ok) {
          var meta = { last_printer: r.last_printer || item.printer };
          if (r.last_print_cfg && typeof r.last_print_cfg === "object") {
            meta.last_print_cfg = r.last_print_cfg;
          }
          updatePrintersCacheEntry(item.printer, r.settings || null, meta);
        }
        if (isModalAlive() && printerSel.value === item.printer && r && r.ok) {
          var b = document.getElementById("pr-sync-badge");
          if (b) b.textContent = "🔄 الإعدادات متزامنة عبر جميع الملفات: " + item.printer;
        }
        return r;
      }).catch(function () {
        return null;
      }).finally(function () {
        syncInFlight = false;
        if (pendingSync) {
          dispatchQueuedSync();
        }
      });
      lastGlobalPrintSyncPromise = syncPromise;
      return syncPromise;
    }

    function dispatchUiOnlySync() {
      clearTimeout(uiSyncTimer);
      uiSyncTimer = null;
      if (!pendingUiSyncPayload) return syncPromise;
      var payload = pendingUiSyncPayload;
      pendingUiSyncPayload = null;
      var p = ctx.api("POST", "/api/printers/sync", payload).then(function (r) {
        if (r && r.ok) {
          var meta = { last_printer: r.last_printer || payload.printer };
          if (r.last_print_cfg && typeof r.last_print_cfg === "object") {
            meta.last_print_cfg = r.last_print_cfg;
          }
          updatePrintersCacheEntry(payload.printer, r.settings || null, meta);
        }
        return r;
      }).catch(function () { return null; });
      syncPromise = syncPromise.then(function () { return p; }, function () { return p; });
      lastGlobalPrintSyncPromise = syncPromise;
      return syncPromise;
    }

    function buildSessionUiPayload(omitHardwareFields) {
      var cfg = collectCfg();
      delete cfg.copies;
      delete cfg.orientation;
      delete cfg.collate;
      if (omitHardwareFields) {
        delete cfg.grayscale;
        delete cfg.duplex;
        delete cfg.paper_id;
        delete cfg.paper_w_mm;
        delete cfg.paper_h_mm;
        delete cfg.from_driver_properties;
      }
      return Object.assign({}, cfg, { ui_only: true });
    }

    function enqueueSessionUiSync(immediate, omitHardwareFields) {
      if (isApplyingDriverSync) return;
      var pName = printerSel ? printerSel.value : "";
      if (!pName) return;
      userModifiedInDialog = true;
      var payload = buildSessionUiPayload(Boolean(omitHardwareFields));
      var localCfg = Object.assign({}, payload);
      delete localCfg.ui_only;
      if (omitHardwareFields && cachedSettingsMap[pName]) {
        var cs = cachedSettingsMap[pName];
        if (typeof cs.grayscale === "boolean") localCfg.grayscale = cs.grayscale;
        if (cs.duplex) localCfg.duplex = cs.duplex;
        if (cs.paper_size_id != null) localCfg.paper_id = cs.paper_size_id;
        if (cs.paper_w_mm) localCfg.paper_w_mm = cs.paper_w_mm;
        if (cs.paper_h_mm) localCfg.paper_h_mm = cs.paper_h_mm;
      }
      updatePrintersCacheEntry(pName, null, { last_printer: pName, last_print_cfg: localCfg });
      pendingUiSyncPayload = payload;
      clearTimeout(uiSyncTimer);
      if (immediate) {
        dispatchUiOnlySync();
      } else {
        uiSyncTimer = setTimeout(function () {
          if (pendingUiSyncPayload) dispatchUiOnlySync();
        }, 120);
      }
    }

    function flushPendingSync() {
      clearTimeout(syncTimer);
      syncTimer = null;
      clearTimeout(uiSyncTimer);
      uiSyncTimer = null;
      if (pendingSync) {
        dispatchQueuedSync();
      }
      if (pendingUiSyncPayload) {
        dispatchUiOnlySync();
      }
      return syncPromise;
    }

    function enqueueDriverSync(pName, cfg, changedList, immediate) {
      if (!pName || isApplyingDriverSync) return;
      userModifiedInDialog = true;
      (changedList || []).forEach(function (k) {
        userTouchedOnCurrentPrinter[k] = true;
        dirtySinceDriverSync[k] = true;
      });
      if (pendingSync && pendingSync.printer !== pName) {
        flushPendingSync();
      }
      var mergedFields = pendingSync ? Object.assign({}, pendingSync.fields) : {};
      (changedList || []).forEach(function (k) { mergedFields[k] = true; });
      var localSnap = Object.assign({}, cfg);
      delete localSnap.copies;
      delete localSnap.orientation;
      delete localSnap.collate;
      var optSettings = cachedSettingsMap[pName] ? Object.assign({}, cachedSettingsMap[pName]) : null;
      if (optSettings) {
        if (mergedFields.grayscale) optSettings.grayscale = Boolean(cfg.grayscale);
        if (mergedFields.duplex && cfg.duplex) optSettings.duplex = cfg.duplex;
        if (mergedFields.paper) {
          optSettings.paper_size_id = cfg.paper_id;
          optSettings.paper_w_mm = cfg.paper_w_mm;
          optSettings.paper_h_mm = cfg.paper_h_mm;
        }
      }
      updatePrintersCacheEntry(pName, optSettings, { last_printer: pName, last_print_cfg: localSnap });
      pendingSync = {
        printer: pName,
        cfg: cfg,
        fields: mergedFields
      };
      clearTimeout(syncTimer);
      if (immediate) {
        dispatchQueuedSync();
      } else {
        syncTimer = setTimeout(function () {
          if (pendingSync) dispatchQueuedSync();
        }, 140);
      }
    }

    function redrawPreviewLocal() {
      if (!isModalAlive() || !lastMeta) return;
      var canvas = document.getElementById("pr-preview-canvas");
      if (!canvas) return;
      var cfg = collectCfg();
      lastMeta.grayscale = Boolean(cfg.grayscale);
      var totalS = Math.max(1, lastMeta.sheet_count || 1);
      previewSheetIdx = Math.max(0, Math.min(totalS - 1, previewSheetIdx));
      var curSheet = (lastMeta.sheets && lastMeta.sheets[previewSheetIdx]) || {};
      document.getElementById("pr-prev-lbl").textContent = "ورقة " + (previewSheetIdx + 1) + " / " + totalS;
      document.getElementById("pr-st-sheets").textContent = totalS + " ورقات";
      document.getElementById("pr-st-size").textContent = global.StudioPreviews.fmtDim(curSheet.w_pt || 595, ctx.unit) + " × " + global.StudioPreviews.fmtDim(curSheet.h_pt || 842, ctx.unit);
      document.getElementById("pr-st-scale").textContent = (curSheet.scale_pct || lastMeta.scale_pct || 100) + "%";
      global.StudioPreviews.drawPrintPreview(
        canvas,
        lastMeta,
        ctx.thumbMap,
        { unit: ctx.unit, sheetIndex: previewSheetIdx, add_frames: cfg.add_frames }
      );
    }

    function refreshPreview(immediate) {
      if (!isModalAlive()) return;
      syncPanels();
      clearTimeout(previewTimer);
      var runFetch = function () {
        if (!isModalAlive()) return;
        if (previewController) {
          try { previewController.abort(); } catch (_e) {}
        }
        previewController = (typeof AbortController === "function") ? new AbortController() : null;
        var mySeq = ++previewSeq;
        var errEl = document.getElementById("pr-warn-msg");
        var cfg = collectCfg();
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/print", cfg, previewController ? { signal: previewController.signal } : null)
          .then(function (res) {
            if (mySeq !== previewSeq || !isModalAlive() || !res || !res.ok) return;
            if (errEl) errEl.textContent = "";
            var submitBtn = document.getElementById("pr-btn-submit");
            if (submitBtn) submitBtn.disabled = false;
            lastMeta = res.preview;
            redrawPreviewLocal();
          })
          .catch(function (err) {
            if (err && err.name === "AbortError") return;
            if (mySeq !== previewSeq || !isModalAlive()) return;
            if (errEl) errEl.textContent = (err && err.message) || String(err);
            var submitBtn = document.getElementById("pr-btn-submit");
            if (submitBtn) submitBtn.disabled = true;
          });
      };
      if (immediate) {
        runFetch();
      } else {
        previewTimer = setTimeout(runFetch, 70);
      }
    }

    function loadPrinterSettings(pName, forceRefresh) {
      if (!pName) {
        refreshPreview(true);
        return;
      }
      if (loadController) {
        try { loadController.abort(); } catch (_e) {}
      }
      loadController = (typeof AbortController === "function") ? new AbortController() : null;
      var myGen = printerGen;
      var badge = document.getElementById("pr-sync-badge");
      if (badge) badge.textContent = "⏳ جاري مزامنة إعدادات: " + pName + "...";
      var url = "/api/printers/settings?printer=" + encodeURIComponent(pName) + (forceRefresh ? "&refresh=1" : "");
      ctx.api("GET", url, null, loadController ? { signal: loadController.signal } : null).then(function (res) {
        if (!isModalAlive() || myGen !== printerGen || printerSel.value !== pName) return;
        if (res && res.settings) {
          updatePrintersCacheEntry(pName, res.settings);
          applyDriverSettingsToUi(res.settings, Object.assign({ copies: true, orientation: true, collate: true }, userTouchedOnCurrentPrinter));
        }
        var b = document.getElementById("pr-sync-badge");
        if (b) b.textContent = "🔄 الإعدادات متزامنة مع خصائص: " + pName;
        if (!userTouchedOnCurrentPrinter.paper || !userTouchedOnCurrentPrinter.orientation) {
          refreshPreview(true);
        }
      }).catch(function (err) {
        if (err && err.name === "AbortError") return;
        if (!isModalAlive() || myGen !== printerGen || printerSel.value !== pName) return;
        var b = document.getElementById("pr-sync-badge");
        if (b) b.textContent = "🔄 الإعدادات موحّدة تلقائياً بين التطبيق وخصائص الطابعة";
        refreshPreview(true);
      });
    }

    function seedFromPrintersPayload(res, forceSettingsRefresh) {
      if (!isModalAlive()) return;
      printersData = (res && res.printers) || [];
      if (res && res.cached_settings) {
        Object.keys(res.cached_settings).forEach(function (pn) {
          if (res.cached_settings[pn]) {
            cachedSettingsMap[pn] = Object.assign({}, res.cached_settings[pn]);
          }
        });
      }
      if (printersData.length === 0) {
        printerSel.innerHTML = '<option value="">لا توجد طابعات مثبتة</option>';
        refreshPreview(true);
        return;
      }
      var savedLastPrinter = (res && res.last_printer && printersData.some(function (x) { return x.name === res.last_printer; }))
        ? res.last_printer
        : "";
      var targetDef = (activePrinterName && printersData.some(function (x) { return x.name === activePrinterName; }))
        ? activePrinterName
        : (savedLastPrinter || res.default_printer || printersData[0].name);
      printerSel.innerHTML = printersData.map(function (p) {
        return '<option value="' + esc(p.name) + '" ' + (p.name === targetDef ? "selected" : "") + ">" + esc(p.name) + "</option>";
      }).join("");
      activePrinterName = printerSel.value;
      populatePaperSizes(activePrinterName);
      var lastCfg = (!forceSettingsRefresh && res && res.last_print_cfg && typeof res.last_print_cfg === "object")
        ? res.last_print_cfg
        : null;
      var skipDriverFields = { copies: true, orientation: true, collate: true };
      var cpInput = document.getElementById("pr-copies");
      if (cpInput) cpInput.value = "1";
      var colInput = document.getElementById("pr-collate");
      if (colInput) colInput.checked = true;
      var autoOrientEl = document.querySelector('input[name="pr-orient"][value="auto"]');
      if (autoOrientEl) autoOrientEl.checked = true;
      if (lastCfg && Object.keys(lastCfg).length > 0) {
        applySavedPrintCfgToUi(lastCfg);
        if (savedLastPrinter && activePrinterName === savedLastPrinter) {
          if (lastCfg.from_driver_properties) fromDriverProperties = true;
        }
      }
      if (!forceSettingsRefresh && cachedSettingsMap[activePrinterName]) {
        applyDriverSettingsToUi(cachedSettingsMap[activePrinterName], skipDriverFields);
        var b = document.getElementById("pr-sync-badge");
        if (b) b.textContent = savedLastPrinter && activePrinterName === savedLastPrinter
          ? ("📌 الإعدادات متزامنة عبر جميع الملفات: " + activePrinterName)
          : ("🔄 الإعدادات متزامنة مع خصائص: " + activePrinterName);
        refreshPreview(true);
      } else {
        if (!forceSettingsRefresh && lastCfg && (!lastCfg.printer || lastCfg.printer === activePrinterName)) {
          applyDriverSettingsToUi(lastCfg, skipDriverFields);
        }
        refreshPreview(true);
        loadPrinterSettings(activePrinterName, Boolean(forceSettingsRefresh));
      }
    }

    function onPrintKeyDown(e) {
      if (!isModalAlive()) {
        window.removeEventListener("keydown", onPrintKeyDown, true);
        return;
      }
      if (
        (e.key !== "Enter" && e.code !== "Enter" && e.code !== "NumpadEnter") ||
        e.altKey || e.shiftKey || e.ctrlKey || e.metaKey || e.isComposing || e.repeat
      ) {
        return;
      }
      var target = e.target;
      if (target && target.id && (target.id === "pr-btn-cancel" || target.id === "modal-close")) {
        return;
      }
      var propsBtn = document.getElementById("pr-props-btn");
      var submitBtn = document.getElementById("pr-btn-submit");
      if (!submitBtn || submitBtn.disabled || !printerSel || printerSel.disabled || !printerSel.value) return;
      if (propsBtn && propsBtn.disabled) return;
      e.preventDefault();
      e.stopPropagation();
      submitBtn.click();
    }
    window.addEventListener("keydown", onPrintKeyDown, true);

    function abortDialogRequests() {
      window.removeEventListener("keydown", onPrintKeyDown, true);
      clearTimeout(previewTimer);
      flushPendingSync();
      if (previewController) { try { previewController.abort(); } catch (_e) {} }
      if (loadController) { try { loadController.abort(); } catch (_e) {} }
    }
    if (typeof ctx.setModalCleanup === "function") {
      ctx.setModalCleanup(abortDialogRequests);
    }

    document.querySelectorAll("[data-prtab]").forEach(function (b) {
      b.addEventListener("click", function () {
        activeTab = this.getAttribute("data-prtab");
        previewSheetIdx = 0;
        enqueueSessionUiSync(false, false);
        refreshPreview(true);
      });
    });
    document.getElementById("pr-pages-expr").addEventListener("focus", function () {
      var r = document.querySelector('input[name="pr-range"][value="pages"]');
      if (r && !r.checked) { r.checked = true; enqueueSessionUiSync(false, false); refreshPreview(true); }
    });
    document.getElementById("pr-scale-pct").addEventListener("focus", function () {
      var r = document.querySelector('input[name="pr-sz"][value="custom"]');
      if (r && !r.checked) { r.checked = true; enqueueSessionUiSync(false, false); refreshPreview(true); }
    });

    printerSel.addEventListener("change", function () {
      var newPrinter = this.value;
      userModifiedInDialog = true;
      if (activePrinterName && activePrinterName !== newPrinter) {
        flushPendingSync();
      }
      activePrinterName = newPrinter;
      printerGen++;
      if (loadController) {
        try { loadController.abort(); } catch (_e) {}
        loadController = null;
      }
      userTouchedOnCurrentPrinter = {};
      dirtySinceDriverSync = {};
      fromDriverProperties = false;
      populatePaperSizes(newPrinter);
      if (cachedSettingsMap[newPrinter]) {
        applyDriverSettingsToUi(cachedSettingsMap[newPrinter], { copies: true, orientation: true, collate: true });
        var b = document.getElementById("pr-sync-badge");
        if (b) b.textContent = "🔄 الإعدادات متزامنة عبر جميع الملفات: " + newPrinter;
        enqueueSessionUiSync(true, true);
        refreshPreview(true);
      } else {
        enqueueSessionUiSync(true, true);
        loadPrinterSettings(newPrinter, false);
      }
    });

    document.getElementById("pr-refresh-btn").addEventListener("click", function () {
      var rBtn = this;
      rBtn.disabled = true;
      printerGen++;
      userTouchedOnCurrentPrinter = {};
      dirtySinceDriverSync = {};
      fromDriverProperties = false;
      ctx.api("GET", "/api/printers?refresh=1").then(function (res) {
        if (!isModalAlive()) return;
        if (typeof ctx.setPrintersCache === "function") ctx.setPrintersCache(res);
        seedFromPrintersPayload(res, true);
      }).catch(function (e) {
        if (ctx.showToast) ctx.showToast("تعذر تحديث الطابعات: " + ((e && e.message) || String(e)), "err");
      }).finally(function () {
        if (document.body.contains(rBtn)) rBtn.disabled = false;
      });
    });

    document.getElementById("pr-props-btn").addEventListener("click", function () {
      var btn = this;
      var pName = printerSel.value;
      if (!pName) return;
      btn.disabled = true;
      printerSel.disabled = true;
      btn.textContent = "جاري الفتح...";
      flushPendingSync().then(function () {
        if (!isModalAlive()) return null;
        var payload = Object.assign({}, collectCfg(), { dirty_fields: Object.keys(dirtySinceDriverSync) });
        return ctx.api("POST", "/api/printers/properties", payload);
      }).then(function (r) {
        if (!r || !isModalAlive() || printerSel.value !== pName) return;
        if (r.accepted && (r.settings || r.summary)) {
          var newSet = r.settings || r.summary;
          userModifiedInDialog = true;
          fromDriverProperties = true;
          var propsMeta = { last_printer: pName };
          if (r.last_print_cfg && typeof r.last_print_cfg === "object") {
            propsMeta.last_print_cfg = r.last_print_cfg;
          }
          updatePrintersCacheEntry(pName, newSet, propsMeta);
          applyDriverSettingsToUi(newSet, { orientation: true, collate: true });
          dirtySinceDriverSync = {};
          userTouchedOnCurrentPrinter = {};
          var pwM = parseFloat(newSet.paper_w_mm || "0") || 0;
          var phM = parseFloat(newSet.paper_h_mm || "0") || 0;
          var syncedDimTxt = (pwM >= 20 && phM >= 20)
            ? (ctx.unit === "mm" ? (pwM.toFixed(0) + " × " + phM.toFixed(0) + " مم") : ((pwM / 10).toFixed(1) + " × " + (phM / 10).toFixed(1) + " سم"))
            : "";
          var b = document.getElementById("pr-sync-badge");
          if (b) {
            b.textContent = syncedDimTxt
              ? ("✓ تم استيراد إعدادات الطابعة وتوحيدها (" + syncedDimTxt + ")")
              : "✓ تم استيراد إعدادات خصائص الطابعة وتوحيدها";
          }
          if (ctx.showToast) ctx.showToast("تمت مزامنة وتطبيق خصائص الطابعة بنجاح.", "ok");
          refreshPreview(true);
        }
      }).catch(function (e) {
        if (ctx.showToast) ctx.showToast("تعذر فتح خصائص الطابعة: " + e.message, "err");
      }).finally(function () {
        if (document.body.contains(btn)) {
          btn.disabled = false;
          btn.textContent = "⚙ خصائص...";
        }
        if (isModalAlive()) {
          printerSel.disabled = false;
        }
      });
    });

    document.getElementById("pr-prev-dec").addEventListener("click", function () {
      if (previewSheetIdx > 0) { previewSheetIdx--; redrawPreviewLocal(); }
    });
    document.getElementById("pr-prev-inc").addEventListener("click", function () {
      if (lastMeta && previewSheetIdx < lastMeta.sheet_count - 1) { previewSheetIdx++; redrawPreviewLocal(); }
    });
    document.getElementById("pr-btn-cancel").addEventListener("click", function () {
      abortDialogRequests();
      ctx.closeModal();
    });
    document.getElementById("pr-btn-submit").addEventListener("click", function () {
      clearTimeout(previewTimer);
      clearTimeout(syncTimer);
      clearTimeout(uiSyncTimer);
      pendingSync = null;
      pendingUiSyncPayload = null;
      if (previewController) { try { previewController.abort(); } catch (_e) {} }
      if (loadController) { try { loadController.abort(); } catch (_e) {} }
      var btn = this;
      var cfg = Object.assign({}, collectCfg(), {
        dirty_fields: Object.keys(dirtySinceDriverSync),
        from_driver_properties: fromDriverProperties,
        _doc_id: doc.doc_id
      });
      if (!cfg.printer) {
        if (ctx.showToast) ctx.showToast("اختر طابعة أولاً.", "err");
        return;
      }
      btn.disabled = true;
      btn.textContent = "جاري الإرسال للطابعة...";
      Promise.resolve(syncPromise).catch(function () { return null; }).then(function () {
        return ctx.api("POST", "/api/docs/" + doc.doc_id + "/ops/print", cfg);
      }).then(function (r) {
        if (r && r.settings) {
          var fallbackCfg = Object.assign({}, cfg);
          delete fallbackCfg.copies;
          delete fallbackCfg.orientation;
          delete fallbackCfg.collate;
          updatePrintersCacheEntry(r.printer || cfg.printer, r.settings, {
            last_printer: r.last_printer || r.printer || cfg.printer,
            last_print_cfg: r.last_print_cfg || fallbackCfg
          });
        }
        ctx.closeModal();
        var copiesTxt = (r.copies && r.copies > 1)
          ? (" × " + r.copies + " نسخة (أمر واحد)")
          : "";
        if (ctx.showToast) ctx.showToast("تم إرسال الطباعة (" + (r.sheet_count || 1) + " ورقة" + copiesTxt + ") إلى: " + r.printer, "ok");
      }).catch(function (err) {
        if (ctx.showToast) ctx.showToast("تعذرت الطباعة: " + ((err && err.message) || String(err)), "err");
      }).finally(function () {
        if (document.body.contains(btn)) {
          btn.disabled = false;
          btn.textContent = "🖨 طباعة الآن (Enter)";
        }
      });
    });

    // Driver-synced controls (never rebuild preview when only driver spool options change)
    ["pr-copies"].forEach(function (sid) {
      var el = document.getElementById(sid);
      if (!el) return;
      var syncCopies = function () { enqueueDriverSync(printerSel.value, collectCfg(), ["copies"], false); };
      el.addEventListener("change", syncCopies);
      el.addEventListener("input", syncCopies);
    });
    document.getElementById("pr-collate").addEventListener("change", function () {
      enqueueDriverSync(printerSel.value, collectCfg(), ["collate"], false);
    });
    document.getElementById("pr-duplex").addEventListener("change", function () {
      enqueueDriverSync(printerSel.value, collectCfg(), ["duplex"], false);
    });
    document.getElementById("pr-gray").addEventListener("change", function () {
      enqueueDriverSync(printerSel.value, collectCfg(), ["grayscale"], false);
      redrawPreviewLocal();
    });
    document.getElementById("pr-paper").addEventListener("change", function () {
      fromDriverProperties = false;
      enqueueDriverSync(printerSel.value, collectCfg(), ["paper"], true);
      refreshPreview(true);
    });
    document.querySelectorAll('input[name="pr-orient"]').forEach(function (el) {
      el.addEventListener("change", function () {
        enqueueDriverSync(printerSel.value, collectCfg(), ["orientation"], false);
        refreshPreview(true);
      });
    });

    // Discrete geometry / pagination controls -> instant 0 ms preview refresh + session sync
    [
      "pr-subset", "pr-reverse", "pr-by-pdf", "pr-poster-marks",
      "pr-multi-n", "pr-multi-order", "pr-multi-frames", "pr-multi-autorot",
      "pr-bk-sub", "pr-bk-bind", "pr-bk-crops"
    ].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.addEventListener("change", function () {
        enqueueSessionUiSync(false, false);
        refreshPreview(true);
      });
    });
    document.querySelectorAll('input[name="pr-range"], input[name="pr-sz"]').forEach(function (el) {
      el.addEventListener("change", function () {
        enqueueSessionUiSync(false, false);
        refreshPreview(true);
      });
    });

    // Typed numeric / text inputs -> 70 ms debounced preview refresh + session sync
    ["pr-pages-expr", "pr-scale-pct", "pr-tile-scale", "pr-overlap", "pr-m-cols", "pr-m-rows", "pr-bk-copies"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      var deb = function () {
        enqueueSessionUiSync(false, false);
        refreshPreview(false);
      };
      el.addEventListener("input", deb);
      el.addEventListener("change", deb);
    });

    function printersSyncSignature(res) {
      if (!res) return "";
      var lp = res.last_printer || res.default_printer || "";
      var cs = (res.cached_settings && lp) ? res.cached_settings[lp] : null;
      return JSON.stringify({
        lp: lp,
        lcfg: res.last_print_cfg || null,
        cs: cs || null
      });
    }

    var seededSig = "";
    if (ctx.printersCache && Array.isArray(ctx.printersCache.printers) && ctx.printersCache.printers.length > 0) {
      seededSig = printersSyncSignature(ctx.printersCache);
      seedFromPrintersPayload(ctx.printersCache, false);
    }
    // Always reconcile with live server session state (after any prior tab's in-flight sync finishes)
    Promise.resolve(lastGlobalPrintSyncPromise).catch(function () { return null; }).then(function () {
      if (!isModalAlive()) return null;
      return ctx.api("GET", "/api/printers");
    }).then(function (res) {
      if (!res || !res.ok || !isModalAlive()) return;
      if (typeof ctx.setPrintersCache === "function") ctx.setPrintersCache(res);
      var liveSig = printersSyncSignature(res);
      if (!userModifiedInDialog && (!seededSig || liveSig !== seededSig)) {
        activePrinterName = "";
        seedFromPrintersPayload(res, false);
      }
    }).catch(function () {
      if (!seededSig && isModalAlive()) refreshPreview(true);
    });
  }

  // -------------------------------------------------------------------------
  // 9. Dedicated Slides / Handouts Imposition Wizard (2 / 4 / 6 / 8 / 9 per Sheet)
  // -------------------------------------------------------------------------
  function openSlidesWizard(ctx) {
    var doc = ctx.doc;
    var uLbl = unitLabel(ctx);
    var perSheet = 4;
    var previewSheetIdx = 0;
    var lastLayout = null;
    var sheetOpts = buildSheetSelectOptions(ctx.presets, "a4");
    var defMargin = ctx.unit === "mm" ? 8 : 0.8;
    var defGap = ctx.unit === "mm" ? 5 : 0.5;

    ctx.openModal("📊", "تجهيز وطباعة السلايدات / المحاضرات (Slides)",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="wiz-section">' +
            '<h4>عدد السلايدات في كل ورقة</h4>' +
            '<div class="inline-inline" style="justify-content:space-between">' +
              '<button type="button" class="qty-pill" data-sl-qty="2">2 سلايد</button>' +
              '<button type="button" class="qty-pill active" data-sl-qty="4">4 سلايدات</button>' +
              '<button type="button" class="qty-pill" data-sl-qty="6">6 سلايدات</button>' +
              '<button type="button" class="qty-pill" data-sl-qty="8">8 سلايدات</button>' +
              '<button type="button" class="qty-pill" data-sl-qty="9">9 سلايدات</button>' +
            '</div>' +
            '<div class="two-col" style="margin-top:4px">' +
              '<div class="field-row"><label>مقاس الورقة</label><select id="sl-sheet-id">' + sheetOpts + '</select></div>' +
              '<div class="field-row"><label>اتجاه الورقة</label>' +
                '<select id="sl-orient"><option value="auto" selected>تلقائي (أكبر حجم)</option><option value="portrait">عمودي (Portrait)</option><option value="landscape">أفقي (Landscape)</option></select>' +
              '</div>' +
            '</div>' +
            '<div id="sl-custom-sheet" class="two-col hidden">' +
              '<div class="field-row"><label>العرض (' + uLbl + ')</label><input id="sl-sw" type="number" step="0.1" value="' + toUnitVal(21 * PT_PER_CM, ctx.unit) + '" /></div>' +
              '<div class="field-row"><label>الارتفاع (' + uLbl + ')</label><input id="sl-sh" type="number" step="0.1" value="' + toUnitVal(29.7 * PT_PER_CM, ctx.unit) + '" /></div>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section">' +
            '<h4>ترتيب السلايدات والهوامش والخيارات</h4>' +
            '<div class="two-col">' +
              '<div class="field-row"><label>ترتيب القراءة</label>' +
                '<select id="sl-flow"><option value="ltr_rows" selected>يسار ← يمين (عروض إنجليزية)</option><option value="rtl_rows">يمين → يسار (عروض عربية)</option><option value="top_to_bottom">من أعلى لأسفل (أعمدة)</option></select>' +
              '</div>' +
              '<div class="field-row"><label>كثافة المسافات</label>' +
                '<div class="inline-inline">' +
                  '<button type="button" class="qty-pill" data-sl-dens="tight">مضغوط</button>' +
                  '<button type="button" class="qty-pill active" data-sl-dens="std">قياسي</button>' +
                  '<button type="button" class="qty-pill" data-sl-dens="wide">مريح</button>' +
                '</div>' +
              '</div>' +
            '</div>' +
            '<div class="two-col">' +
              '<div class="field-row"><label>هامش الأطراف (' + uLbl + ')</label><input id="sl-margin" type="number" step="0.1" min="0" value="' + defMargin + '" /></div>' +
              '<div class="field-row"><label>المسافة بين السلايدات (' + uLbl + ')</label><input id="sl-gap" type="number" step="0.1" min="0" value="' + defGap + '" /></div>' +
            '</div>' +
            '<div class="two-col">' +
              '<label class="check-row"><input id="sl-frames" type="checkbox" checked /> إطار رفيع حول كل سلايد</label>' +
              '<label class="check-row"><input id="sl-notes" type="checkbox" /> إضافة أسطر ملاحظات</label>' +
              '<label class="check-row"><input id="sl-pnums" type="checkbox" checked /> ترقيم الورق بالأسفل</label>' +
              '<label class="check-row"><input id="sl-crops" type="checkbox" /> علامات قص يدوي (0.1 pt)</label>' +
            '</div>' +
            '<label class="check-row"><input id="sl-new-doc" type="checkbox" checked /> إنشاء مستند جديد في تبويب مستقل</label>' +
          '</div>' +

          buildScopeHtml(doc, "sl") +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header">' +
            '<span>معاينة ورقة السلايدات المباشرة</span>' +
            '<div class="inline-inline">' +
              '<button type="button" id="sl-prev-dec" data-prev-nav="dec" class="tb-icon-btn" title="الورقة السابقة (سهم يمين / أعلى)">◀</button>' +
              '<span id="sl-prev-lbl">ورقة 1 / 1</span>' +
              '<button type="button" id="sl-prev-inc" data-prev-nav="inc" class="tb-icon-btn" title="الورقة التالية (سهم يسار / أسفل)">▶</button>' +
            '</div>' +
          '</div>' +
          '<div class="prev-canvas-wrap"><canvas id="sl-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>الشبكة</span><strong id="sl-st-grid">—</strong></div>' +
            '<div><span>عدد السلايدات</span><strong id="sl-st-cnt">—</strong></div>' +
            '<div><span>الأوراق / المقياس</span><strong id="sl-st-sheets">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span id="sl-warn-msg" style="flex:1;color:#fca5a5;font-size:12px"></span>' +
      '<button type="button" id="sl-btn-finish" class="btn-primary">إنشاء ملف السلايدات الآن</button>'
    );

    function collectCfg() {
      var pid = document.getElementById("sl-sheet-id").value;
      var swPt, shPt;
      if (pid === "custom") {
        swPt = unitToPt(document.getElementById("sl-sw").value, ctx.unit);
        shPt = unitToPt(document.getElementById("sl-sh").value, ctx.unit);
      } else {
        var f = ctx.presets.find(function (x) { return x.id === pid; });
        swPt = (f ? f.w_cm : 21.0) * PT_PER_CM;
        shPt = (f ? f.h_cm : 29.7) * PT_PER_CM;
      }
      var sc = readScopeObj("sl", doc);
      return Object.assign(sc, {
        slides_per_sheet: perSheet,
        sheet_w_pt: swPt,
        sheet_h_pt: shPt,
        orientation: document.getElementById("sl-orient").value,
        flow: document.getElementById("sl-flow").value,
        margin_pt: unitToPt(document.getElementById("sl-margin").value, ctx.unit),
        gap_pt: unitToPt(document.getElementById("sl-gap").value, ctx.unit),
        add_frames: document.getElementById("sl-frames").checked,
        notes_lines: document.getElementById("sl-notes").checked,
        add_page_numbers: document.getElementById("sl-pnums").checked,
        add_crop_marks: document.getElementById("sl-crops").checked,
        create_new: document.getElementById("sl-new-doc").checked
      });
    }

    function syncCond() {
      document.getElementById("sl-custom-sheet").classList.toggle("hidden", document.getElementById("sl-sheet-id").value !== "custom");
      document.querySelectorAll("[data-sl-qty]").forEach(function (b) {
        b.classList.toggle("active", parseInt(b.getAttribute("data-sl-qty"), 10) === perSheet);
      });
    }

    function redrawSlidesLocal() {
      var canvas = document.getElementById("sl-preview-canvas");
      if (!canvas || !lastLayout) return;
      var totS = Math.max(1, lastLayout.total_sheets || 1);
      previewSheetIdx = Math.max(0, Math.min(totS - 1, previewSheetIdx));
      document.getElementById("sl-prev-lbl").textContent = "ورقة " + (previewSheetIdx + 1) + " / " + totS;
      document.getElementById("sl-st-grid").textContent = lastLayout.cols + " أعمدة × " + lastLayout.rows + " صفوف";
      document.getElementById("sl-st-cnt").textContent = lastLayout.total_slides + " سلايد (" + lastLayout.slides_per_sheet + "/ورقة)";
      document.getElementById("sl-st-sheets").textContent = totS + " ورقة • " + lastLayout.scale_pct + "%";
      global.StudioPreviews.drawSlidesPreview(
        canvas,
        lastLayout,
        ctx.thumbMap,
        { unit: ctx.unit, sheetIndex: previewSheetIdx }
      );
    }

    var timer = null;
    function refreshPreview() {
      if (!document.getElementById("sl-sheet-id")) return;
      syncCond();
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (!document.getElementById("sl-sheet-id")) return;
        var errEl = document.getElementById("sl-warn-msg");
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/slides", collectCfg()).then(function (res) {
          if (!res.ok || !document.getElementById("sl-preview-canvas")) return;
          errEl.textContent = "";
          document.getElementById("sl-btn-finish").disabled = false;
          lastLayout = res.preview;
          redrawSlidesLocal();
        }).catch(function (err) {
          if (errEl) errEl.textContent = (err && err.message) || String(err);
          document.getElementById("sl-btn-finish").disabled = true;
        });
      }, 70);
    }

    document.querySelectorAll("[data-sl-qty]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        perSheet = parseInt(this.getAttribute("data-sl-qty"), 10) || 4;
        previewSheetIdx = 0;
        refreshPreview();
      });
    });
    document.querySelectorAll("[data-sl-dens]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var d = this.getAttribute("data-sl-dens");
        document.querySelectorAll("[data-sl-dens]").forEach(function (b) { b.classList.toggle("active", b === btn); });
        var mult = ctx.unit === "mm" ? 10 : 1;
        if (d === "tight") {
          document.getElementById("sl-margin").value = String(+(0.4 * mult).toFixed(2));
          document.getElementById("sl-gap").value = String(+(0.25 * mult).toFixed(2));
        } else if (d === "wide") {
          document.getElementById("sl-margin").value = String(+(1.4 * mult).toFixed(2));
          document.getElementById("sl-gap").value = String(+(0.9 * mult).toFixed(2));
        } else {
          document.getElementById("sl-margin").value = String(+(0.8 * mult).toFixed(2));
          document.getElementById("sl-gap").value = String(+(0.5 * mult).toFixed(2));
        }
        refreshPreview();
      });
    });
    document.getElementById("sl-prev-dec").addEventListener("click", function () {
      if (previewSheetIdx > 0) { previewSheetIdx--; if (lastLayout) redrawSlidesLocal(); else refreshPreview(); }
    });
    document.getElementById("sl-prev-inc").addEventListener("click", function () {
      if (lastLayout && previewSheetIdx < lastLayout.total_sheets - 1) { previewSheetIdx++; redrawSlidesLocal(); }
    });
    document.querySelectorAll("#modal-body input, #modal-body select").forEach(function (el) {
      el.addEventListener("change", refreshPreview);
      el.addEventListener("input", refreshPreview);
    });
    document.getElementById("sl-btn-finish").addEventListener("click", function () {
      clearTimeout(timer);
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/slides", collectCfg(), "تم تجهيز ملف السلايدات بنجاح!");
    });
    refreshPreview();
  }

  // -------------------------------------------------------------------------
  // 10. Design Resize & Target Page Placement with Crop Marks
  // -------------------------------------------------------------------------
  function openResizePlaceWizard(ctx) {
    var doc = ctx.doc;
    var uLbl = unitLabel(ctx);
    var curPage = (doc.pages && doc.pages[(doc.current_page || 1) - 1]) || (doc.pages && doc.pages[0]) || { width_pt: 595.28, height_pt: 841.89 };
    var origW = curPage.width_pt || 595.28;
    var origH = curPage.height_pt || 841.89;
    var aspect = origW / Math.max(1, origH);
    var designMode = "custom";
    var previewPageIdx = 0;
    var lastLayout = null;

    var defCropLen = toUnitVal(8.0 * PT_PER_MM, ctx.unit);
    var defCropOff = toUnitVal(1.5 * PT_PER_MM, ctx.unit);
    var defMargin = ctx.unit === "mm" ? 20 : 2;
    var pagePresetOpts = ctx.presets.map(function (p) {
      return '<option value="' + esc(p.id) + '" ' + (p.id === "a4" ? "selected" : "") + ">" + esc(p.name) + "</option>";
    }).join("") +
      '<option value="design_plus_margin">تلقائي (مقاس التصميم + هامش للقص)</option>' +
      '<option value="custom">مقاس صفحة مخصص...</option>';

    ctx.openModal("📐", "تعديل مقاس التصميم وتحديد مقاس الصفحة مع علامات القص",
      '<div class="wizard-split">' +
        '<div class="wiz-controls">' +
          '<div class="wiz-section">' +
            '<h4>1. مقاس التصميم والمستند</h4>' +
            '<label class="check-row" style="font-weight:700;color:var(--accent);margin-bottom:6px"><input id="rp-sync-both" type="checkbox" checked /> 🔗 توحيد مقاس الورقة والمحتوى معاً (نفس المقاس للورقة واللي جواها)</label>' +
            '<div class="inline-inline" style="justify-content:space-between">' +
              '<button type="button" class="qty-pill active" data-rp-dmode="custom">مقاس محدد</button>' +
              '<button type="button" class="qty-pill" data-rp-dmode="scale_pct">نسبة مئوية %</button>' +
              '<button type="button" class="qty-pill" data-rp-dmode="keep_original">الأصلي 100%</button>' +
            '</div>' +
            '<div id="rp-design-custom-wrap">' +
              '<div class="field-row"><label>قوالب جاهزة لمقاس التصميم</label>' +
                '<select id="rp-design-preset">' +
                  '<option value="orig" selected>المقاس الأصلي (' + toUnitVal(origW, ctx.unit) + " × " + toUnitVal(origH, ctx.unit) + " " + uLbl + ')</option>' +
                  '<option value="a3">A3 (29.7 × 42 سم)</option>' +
                  '<option value="a4">A4 (21 × 29.7 سم)</option>' +
                  '<option value="b5">B5 (17.6 × 25 سم)</option>' +
                  '<option value="a5">A5 (14.8 × 21 سم)</option>' +
                  '<option value="a6">A6 (10.5 × 14.8 سم)</option>' +
                  '<option value="card">كارت شخصي (9 × 5 سم)</option>' +
                  '<option value="flyer">فلاير (10 × 15 سم)</option>' +
                  '<option value="square10">مربع (10 × 10 سم)</option>' +
                  '<option value="custom">مقاس مخصص</option>' +
                '</select>' +
              '</div>' +
              '<div class="two-col" style="margin-top:6px">' +
                '<div class="field-row"><label>عرض التصميم (' + uLbl + ')</label><input id="rp-dw" type="number" step="0.1" min="0.5" value="' + toUnitVal(origW, ctx.unit) + '" /></div>' +
                '<div class="field-row"><label>ارتفاع التصميم (' + uLbl + ')</label><input id="rp-dh" type="number" step="0.1" min="0.5" value="' + toUnitVal(origH, ctx.unit) + '" /></div>' +
              '</div>' +
              '<div class="two-col" style="margin-top:6px;align-items:center">' +
                '<div class="inline-inline" style="gap:8px;flex-wrap:wrap">' +
                  '<label class="check-row"><input id="rp-lock-aspect" type="checkbox" checked /> 🔒 ربط التناسب</label>' +
                  '<button type="button" id="rp-swap-dims" class="qty-pill" title="تبديل العرض والارتفاع (الطول ↔ العرض)">⇄ قلب الصفحة</button>' +
                '</div>' +
                '<div class="field-row"><label>أسلوب الملاءمة داخل المقاس</label>' +
                  '<select id="rp-fit-mode">' +
                    '<option value="fit" selected>احتواء متناسب بدون قص (Fit)</option>' +
                    '<option value="fill">تعبئة كامل المقاس مع قص الزوائد (Fill)</option>' +
                    '<option value="stretch">ضبط العرض والارتفاع بالضبط (Stretch)</option>' +
                  '</select>' +
                '</div>' +
              '</div>' +
              '<label class="check-row" style="margin-top:6px"><input id="rp-auto-orient" type="checkbox" checked /> 🔄 اتجاه تلقائي لكل صفحة (الطولي طولي والعرضي عرضي)</label>' +
            '</div>' +
            '<div id="rp-scale-wrap" class="field-row hidden"><label>نسبة تكبير/تصغير التصميم (%)</label><input id="rp-scale-pct" type="number" min="5" max="500" step="1" value="100" /></div>' +
          '</div>' +

          '<div class="wiz-section">' +
            '<h4>2. مقاس الصفحة / الشيت وموضع التصميم</h4>' +
            '<div id="rp-sync-note" class="hint-mini" style="color:#34d399;padding:4px 0">مقاس الورقة موحّد تلقائياً مع مقاس التصميم المختار أعلاه — أزل التحديد أعلاه لوضع التصميم داخل شيت أكبر مع علامات قص.</div>' +
            '<div id="rp-page-controls-wrap" class="hidden">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>مقاس الصفحة الهدف</label><select id="rp-page-preset">' + pagePresetOpts + '</select></div>' +
                '<div class="field-row"><label>اتجاه الصفحة</label>' +
                  '<select id="rp-orient">' +
                    '<option value="auto" selected>تلقائي (أنسب احتواء)</option>' +
                    '<option value="portrait">عمودي (Portrait)</option>' +
                    '<option value="landscape">أفقي (Landscape)</option>' +
                  '</select>' +
                '</div>' +
              '</div>' +
              '<div id="rp-page-custom-wrap" class="two-col hidden">' +
                '<div class="field-row"><label>عرض الصفحة (' + uLbl + ')</label><input id="rp-pw" type="number" step="0.1" min="2" value="' + toUnitVal(21.0 * PT_PER_CM, ctx.unit) + '" /></div>' +
                '<div class="field-row"><label>ارتفاع الصفحة (' + uLbl + ')</label><input id="rp-ph" type="number" step="0.1" min="2" value="' + toUnitVal(29.7 * PT_PER_CM, ctx.unit) + '" /></div>' +
              '</div>' +
              '<div id="rp-page-margin-wrap" class="field-row hidden">' +
                '<label>هامش الصفحة حول التصميم من كل جهة (' + uLbl + ')</label>' +
                '<input id="rp-auto-margin" type="number" step="0.1" min="0" value="' + defMargin + '" />' +
              '</div>' +
              '<div class="three-col">' +
                '<div class="field-row"><label>موضع التصميم</label>' +
                  '<select id="rp-align">' +
                    '<option value="center" selected>توسط تماماً</option>' +
                    '<option value="top_right">أعلى اليمين</option>' +
                    '<option value="top_center">أعلى المنتصف</option>' +
                    '<option value="top_left">أعلى اليسار</option>' +
                    '<option value="center_right">يمين المنتصف</option>' +
                    '<option value="center_left">يسار المنتصف</option>' +
                    '<option value="bottom_right">أسفل اليمين</option>' +
                    '<option value="bottom_center">أسفل المنتصف</option>' +
                    '<option value="bottom_left">أسفل اليسار</option>' +
                  '</select>' +
                '</div>' +
                '<div class="field-row"><label>إزاحة أفقية (' + uLbl + ')</label><input id="rp-offx" type="number" step="0.1" value="0" /></div>' +
                '<div class="field-row"><label>إزاحة رأسية (' + uLbl + ')</label><input id="rp-offy" type="number" step="0.1" value="0" /></div>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<div class="wiz-section">' +
            '<h4>3. علامات القص (Crop Marks) والناتج</h4>' +
            '<div class="two-col">' +
              '<label class="check-row"><input id="rp-crop-on" type="checkbox" /> إضافة علامات قص على مقاس التصميم</label>' +
              '<label class="check-row"><input id="rp-frame" type="checkbox" /> إطار خط رفيع حول حدود التصميم</label>' +
            '</div>' +
            '<div id="rp-crop-opts">' +
              '<div class="two-col">' +
                '<div class="field-row"><label>نمط العلامات</label>' +
                  '<select id="rp-crop-style"><option value="manual_extended" selected>طويلة نحيفة للقص اليدوي</option><option value="all">زوايا جميع الأركان</option></select>' +
                '</div>' +
                '<div class="field-row"><label>بليد حول التصميم (' + uLbl + ')</label><input id="rp-bleed" type="number" step="0.05" min="0" value="0" /></div>' +
              '</div>' +
              '<div class="three-col" style="margin-top:6px">' +
                '<div class="field-row"><label>طول العلامة (' + uLbl + ')</label><input id="rp-crop-len" type="number" step="0.05" min="0.1" value="' + defCropLen + '" /></div>' +
                '<div class="field-row"><label>بعد العلامة (' + uLbl + ')</label><input id="rp-crop-off" type="number" step="0.05" min="0" value="' + defCropOff + '" /></div>' +
                '<div class="field-row"><label>سُمك الخط (pt)</label><input id="rp-crop-w" type="number" step="0.05" min="0.05" max="2" value="0.5" /></div>' +
              '</div>' +
            '</div>' +
            '<label class="check-row"><input id="rp-new-doc" type="checkbox" checked /> إنشاء مستند جديد في تبويب مستقل</label>' +
          '</div>' +

          buildScopeHtml(doc, "rp") +
        '</div>' +

        '<div class="wiz-preview-pane">' +
          '<div class="prev-header">' +
            '<span>معاينة التصميم داخل الصفحة المباشرة</span>' +
            '<div class="inline-inline">' +
              '<button type="button" id="rp-prev-dec" data-prev-nav="dec" class="tb-icon-btn" title="الصفحة السابقة (سهم يمين / أعلى)">◀</button>' +
              '<span id="rp-prev-lbl">صفحة 1 / 1</span>' +
              '<button type="button" id="rp-prev-inc" data-prev-nav="inc" class="tb-icon-btn" title="الصفحة التالية (سهم يسار / أسفل)">▶</button>' +
            '</div>' +
          '</div>' +
          '<div class="prev-canvas-wrap"><canvas id="rp-preview-canvas" class="prev-canvas" width="460" height="330"></canvas></div>' +
          '<div class="prev-stats">' +
            '<div><span>مقاس التصميم</span><strong id="rp-st-design">—</strong></div>' +
            '<div><span>مقاس الصفحة</span><strong id="rp-st-page">—</strong></div>' +
            '<div><span>المقياس الفعلي</span><strong id="rp-st-scale">—</strong></div>' +
          '</div>' +
        '</div>' +
      '</div>',
      '<span id="rp-warn-msg" style="flex:1;color:#fca5a5;font-size:12px"></span>' +
      '<button type="button" id="rp-btn-finish" class="btn-primary">تطبيق التعديل وعلامات القص الآن</button>'
    );

    function applyDesignPreset(val) {
      var mapCm = {
        orig: [origW / PT_PER_CM, origH / PT_PER_CM],
        a3: [29.7, 42.0],
        a4: [21.0, 29.7],
        b5: [17.6, 25.0],
        a5: [14.8, 21.0],
        a6: [10.5, 14.8],
        card: [9.0, 5.0],
        flyer: [10.0, 15.0],
        square10: [10.0, 10.0]
      };
      var pair = mapCm[val];
      if (!pair) return;
      var wPt = pair[0] * PT_PER_CM;
      var hPt = pair[1] * PT_PER_CM;
      aspect = wPt / Math.max(1, hPt);
      document.getElementById("rp-dw").value = String(toUnitVal(wPt, ctx.unit));
      document.getElementById("rp-dh").value = String(toUnitVal(hPt, ctx.unit));
    }

    function collectCfg() {
      var syncBoth = Boolean(document.getElementById("rp-sync-both") && document.getElementById("rp-sync-both").checked);
      var dwPt = unitToPt(document.getElementById("rp-dw").value, ctx.unit);
      var dhPt = unitToPt(document.getElementById("rp-dh").value, ctx.unit);
      var pPreset = document.getElementById("rp-page-preset").value;
      var pMode = syncBoth
        ? "same_as_design"
        : (pPreset === "design_plus_margin" ? "design_plus_margin" : (pPreset === "custom" ? "custom" : "preset"));
      var pwPt, phPt;
      if (syncBoth) {
        pwPt = dwPt;
        phPt = dhPt;
      } else if (pPreset === "custom") {
        pwPt = unitToPt(document.getElementById("rp-pw").value, ctx.unit);
        phPt = unitToPt(document.getElementById("rp-ph").value, ctx.unit);
      } else {
        var found = ctx.presets.find(function (x) { return x.id === pPreset; });
        pwPt = (found ? found.w_cm : 21.0) * PT_PER_CM;
        phPt = (found ? found.h_cm : 29.7) * PT_PER_CM;
      }
      var sc = readScopeObj("rp", doc);
      return Object.assign(sc, {
        design_mode: designMode,
        design_w_pt: dwPt,
        design_h_pt: dhPt,
        sync_page_with_design: syncBoth,
        scale_pct: parseFloat(document.getElementById("rp-scale-pct").value || "100") || 100,
        fit_mode: document.getElementById("rp-fit-mode").value,
        auto_orient_per_page: Boolean(document.getElementById("rp-auto-orient") && document.getElementById("rp-auto-orient").checked),
        design_rotate: 0,
        page_size_mode: pMode,
        page_w_pt: pwPt,
        page_h_pt: phPt,
        page_orientation: document.getElementById("rp-orient").value,
        page_margin_pt: unitToPt(document.getElementById("rp-auto-margin").value, ctx.unit),
        align: syncBoth ? "center" : document.getElementById("rp-align").value,
        offset_x_pt: syncBoth ? 0 : unitToPt(document.getElementById("rp-offx").value, ctx.unit),
        offset_y_pt: syncBoth ? 0 : unitToPt(document.getElementById("rp-offy").value, ctx.unit),
        bleed_pt: unitToPt(document.getElementById("rp-bleed").value, ctx.unit),
        add_crop_marks: document.getElementById("rp-crop-on").checked,
        crop_style: document.getElementById("rp-crop-style").value,
        crop_length_pt: unitToPt(document.getElementById("rp-crop-len").value, ctx.unit),
        crop_offset_pt: unitToPt(document.getElementById("rp-crop-off").value, ctx.unit),
        crop_width_pt: parseFloat(document.getElementById("rp-crop-w").value || "0.5") || 0.5,
        add_frame: document.getElementById("rp-frame").checked,
        create_new: document.getElementById("rp-new-doc").checked
      });
    }

    function syncCond() {
      var syncBoth = Boolean(document.getElementById("rp-sync-both") && document.getElementById("rp-sync-both").checked);
      document.querySelectorAll("[data-rp-dmode]").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-rp-dmode") === designMode);
      });
      document.getElementById("rp-design-custom-wrap").classList.toggle("hidden", designMode !== "custom");
      document.getElementById("rp-scale-wrap").classList.toggle("hidden", designMode !== "scale_pct");
      document.getElementById("rp-sync-note").classList.toggle("hidden", !syncBoth);
      document.getElementById("rp-page-controls-wrap").classList.toggle("hidden", syncBoth);
      var pVal = document.getElementById("rp-page-preset").value;
      document.getElementById("rp-page-custom-wrap").classList.toggle("hidden", syncBoth || pVal !== "custom");
      document.getElementById("rp-page-margin-wrap").classList.toggle("hidden", syncBoth || pVal !== "design_plus_margin");
      document.getElementById("rp-orient").disabled = (syncBoth || pVal === "design_plus_margin");
      document.getElementById("rp-crop-opts").classList.toggle("hidden", !document.getElementById("rp-crop-on").checked);
    }

    function redrawResizePlaceLocal() {
      var canvas = document.getElementById("rp-preview-canvas");
      if (!canvas || !lastLayout) return;
      var errEl = document.getElementById("rp-warn-msg");
      var totP = Math.max(1, lastLayout.total_pages || 1);
      previewPageIdx = Math.max(0, Math.min(totP - 1, previewPageIdx));
      var curPg = (lastLayout.pages && lastLayout.pages[previewPageIdx]) || lastLayout;
      document.getElementById("rp-prev-lbl").textContent = "صفحة " + (previewPageIdx + 1) + " / " + totP;
      document.getElementById("rp-st-design").textContent =
        global.StudioPreviews.fmtDim(curPg.design_w_pt, ctx.unit) + " × " + global.StudioPreviews.fmtDim(curPg.design_h_pt, ctx.unit);
      document.getElementById("rp-st-page").textContent =
        global.StudioPreviews.fmtDim(curPg.page_w_pt, ctx.unit) + " × " + global.StudioPreviews.fmtDim(curPg.page_h_pt, ctx.unit);
      document.getElementById("rp-st-scale").textContent = (curPg.scale_pct || 100) + "%";
      if (errEl) {
        errEl.textContent = lastLayout.any_overflow
          ? "تنبيه: مقاس التصميم يتجاوز حدود الصفحة المختارة — غيّر مقاس الصفحة أو فعل التلقائي."
          : "";
      }
      document.getElementById("rp-btn-finish").disabled = false;
      global.StudioPreviews.drawResizePlacePreview(
        canvas,
        lastLayout,
        ctx.thumbMap,
        { unit: ctx.unit, pageIndex: previewPageIdx }
      );
    }

    var timer = null;
    function refreshPreview() {
      if (!document.getElementById("rp-page-preset")) return;
      syncCond();
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (!document.getElementById("rp-page-preset")) return;
        var errEl = document.getElementById("rp-warn-msg");
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/resize-place", collectCfg()).then(function (res) {
          if (!res.ok || !document.getElementById("rp-preview-canvas")) return;
          lastLayout = res.preview;
          redrawResizePlaceLocal();
        }).catch(function (err) {
          if (errEl) errEl.textContent = (err && err.message) || String(err);
          document.getElementById("rp-btn-finish").disabled = true;
        });
      }, 70);
    }

    document.querySelectorAll("[data-rp-dmode]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        designMode = this.getAttribute("data-rp-dmode");
        refreshPreview();
      });
    });

    document.getElementById("rp-design-preset").addEventListener("change", function () {
      if (this.value !== "custom") applyDesignPreset(this.value);
      refreshPreview();
    });

    document.getElementById("rp-dw").addEventListener("input", function () {
      document.getElementById("rp-design-preset").value = "custom";
      var val = parseFloat(this.value);
      if (document.getElementById("rp-lock-aspect").checked && val > 0) {
        document.getElementById("rp-dh").value = String(ctx.unit === "mm" ? +(val / aspect).toFixed(2) : +(val / aspect).toFixed(3));
      }
      refreshPreview();
    });

    document.getElementById("rp-dh").addEventListener("input", function () {
      document.getElementById("rp-design-preset").value = "custom";
      var val = parseFloat(this.value);
      if (document.getElementById("rp-lock-aspect").checked && val > 0) {
        document.getElementById("rp-dw").value = String(ctx.unit === "mm" ? +(val * aspect).toFixed(2) : +(val * aspect).toFixed(3));
      }
      refreshPreview();
    });

    document.getElementById("rp-swap-dims").addEventListener("click", function () {
      var dwEl = document.getElementById("rp-dw");
      var dhEl = document.getElementById("rp-dh");
      var oldW = dwEl.value;
      var oldH = dhEl.value;
      dwEl.value = oldH;
      dhEl.value = oldW;
      var wNum = parseFloat(dwEl.value);
      var hNum = parseFloat(dhEl.value);
      if (wNum > 0 && hNum > 0) {
        aspect = wNum / hNum;
      }
      var autoOrientEl = document.getElementById("rp-auto-orient");
      if (autoOrientEl) autoOrientEl.checked = false;
      document.getElementById("rp-design-preset").value = "custom";
      refreshPreview();
    });

    document.getElementById("rp-prev-dec").addEventListener("click", function () {
      if (previewPageIdx > 0) { previewPageIdx--; if (lastLayout) redrawResizePlaceLocal(); else refreshPreview(); }
    });
    document.getElementById("rp-prev-inc").addEventListener("click", function () {
      if (lastLayout && previewPageIdx < lastLayout.total_pages - 1) { previewPageIdx++; redrawResizePlaceLocal(); }
    });

    document.getElementById("rp-sync-both").addEventListener("change", function () {
      document.getElementById("rp-crop-on").checked = !this.checked;
      refreshPreview();
    });

    document.querySelectorAll("#modal-body input, #modal-body select").forEach(function (el) {
      if (el.id === "rp-dw" || el.id === "rp-dh" || el.id === "rp-design-preset" || el.id === "rp-sync-both") return;
      el.addEventListener("change", refreshPreview);
      el.addEventListener("input", refreshPreview);
    });

    document.getElementById("rp-btn-finish").addEventListener("click", function () {
      clearTimeout(timer);
      ctx.runOp("/api/docs/" + doc.doc_id + "/ops/resize-place", collectCfg(), "تم تعديل مقاس التصميم ووضعه على الصفحة بنجاح!");
    });
    refreshPreview();
  }

  // -------------------------------------------------------------------------
  // 11. Print-Safe PDF Resolution & Image Compression Wizard
  // -------------------------------------------------------------------------
  function openCompressWizard(ctx) {
    var doc = ctx.doc;
    var activePreset = "balanced_200";
    var presetMap = {
      print_300: { dpi: 300, quality: 90 },
      balanced_200: { dpi: 200, quality: 84 },
      web_150: { dpi: 150, quality: 76 },
      small_100: { dpi: 100, quality: 65 }
    };

    function fmtBytes(n) {
      var v = Math.max(0, Number(n) || 0);
      if (v >= 1048576) return (v / 1048576).toFixed(2) + " ميجا";
      if (v >= 1024) return (v / 1024).toFixed(1) + " ك.ب";
      return Math.round(v) + " بايت";
    }

    ctx.openModal("🗜", "ضغط ريزلوشن وتقليل حجم الـ PDF (مع الحفاظ على الجودة)",
      '<div class="wiz-controls">' +
        '<div class="wiz-section">' +
          '<div class="prev-stats">' +
            '<div><span>الحجم الحالي</span><strong id="cmp-orig-size">...</strong></div>' +
            '<div><span>الصور / أعلى دقة</span><strong id="cmp-imgs-info">...</strong></div>' +
            '<div><span>الحجم المتوقع</span><strong id="cmp-est-size" style="color:var(--success)">...</strong></div>' +
          '</div>' +
          '<div style="font-size:11.5px;color:var(--accent);background:var(--accent-bg);border:1px solid var(--border);border-radius:8px;padding:7px 10px">' +
            '✅ النصوص العربية والإنجليزية والفيكتور وعلامات القص تبقى <strong>100% أصلية بدون أي تغبيش</strong> — يتم ضغط الصور النقطية ذات الدقة الزائدة فقط.' +
          '</div>' +
        '</div>' +

        '<div class="wiz-section">' +
          '<h4>مستويات الضغط الجاهزة</h4>' +
          '<div class="two-col">' +
            '<button type="button" class="qty-pill" data-cmp-preset="print_300">🖨 طباعة احترافية (300 DPI • جودة 90%)</button>' +
            '<button type="button" class="qty-pill active" data-cmp-preset="balanced_200">⚡ متوازن للمطبعة والعميل (200 DPI • جودة 84%)</button>' +
            '<button type="button" class="qty-pill" data-cmp-preset="web_150">📱 مشاركة سريعة / واتساب (150 DPI • جودة 76%)</button>' +
            '<button type="button" class="qty-pill" data-cmp-preset="small_100">📉 أقصى ضغط ممكن (100 DPI • جودة 65%)</button>' +
          '</div>' +
        '</div>' +

        '<div class="wiz-section">' +
          '<h4>ضبط الدقة (DPI) وجودة الصور يدوياً</h4>' +
          '<div class="two-col" style="align-items:center">' +
            '<div class="field-row"><label>الحد الأقصى لدقة الصور (DPI)</label><input id="cmp-dpi" type="number" min="72" max="600" step="10" value="200" /></div>' +
            '<div class="field-row"><label>جودة ضغط الصور: <strong id="cmp-quality-lbl" style="color:var(--accent)">84%</strong></label><input id="cmp-quality" type="range" min="40" max="98" step="1" value="84" /></div>' +
          '</div>' +
          '<div class="check-stack">' +
            '<label class="check-row"><input id="cmp-keep-cmyk" type="checkbox" checked /> الحفاظ على ألوان الطباعة CMYK والشفافية بدون تغيير</label>' +
            '<label class="check-row"><input id="cmp-subset-fonts" type="checkbox" /> ضغط الخطوط المضمنة وتنظيف الكائنات المكررة</label>' +
            '<label class="check-row"><input id="cmp-clean-meta" type="checkbox" checked /> إزالة البيانات الوصفية والمصغرات المخفية الزائدة</label>' +
            '<label class="check-row"><input id="cmp-gray" type="checkbox" /> تحويل الصور إلى أبيض وأسود (رمادي)</label>' +
            '<label class="check-row"><input id="cmp-new-doc" type="checkbox" checked /> إنشاء ملف مضغوط جديد في تبويب مستقل</label>' +
          '</div>' +
        '</div>' +

        '<div id="cmp-progress-box" class="cmp-progress-box hidden">' +
          '<div class="cmp-progress-head">' +
            '<span id="cmp-prog-stage">جاري التجهيز...</span>' +
            '<span id="cmp-prog-pct" class="cmp-progress-pct">0%</span>' +
          '</div>' +
          '<div class="progress-track"><div id="cmp-prog-fill" class="progress-fill"></div></div>' +
        '</div>' +
      '</div>',
      '<span id="cmp-status-note" style="flex:1;font-size:11.5px;color:var(--text-muted)"></span>' +
      '<button type="button" id="cmp-btn-cancel" class="btn-secondary">إلغاء</button>' +
      '<button type="button" id="cmp-btn-run" class="btn-primary">🗜 ضغط الـ PDF الآن</button>',
      "compact"
    );

    var activeJobId = null;
    var pollTimer = null;
    if (typeof ctx.setModalCleanup === "function") {
      ctx.setModalCleanup(function () {
        clearTimeout(timer);
        clearTimeout(pollTimer);
        if (activeJobId) {
          var jid = activeJobId;
          activeJobId = null;
          ctx.api("POST", "/api/jobs/" + jid + "/cancel", {}).catch(function () {});
        }
      });
    }

    function setControlsLocked(locked) {
      document.querySelectorAll("#modal-body input, #modal-body button[data-cmp-preset]").forEach(function (el) {
        el.disabled = locked;
      });
      var runBtn = document.getElementById("cmp-btn-run");
      if (runBtn) {
        runBtn.disabled = locked;
        runBtn.textContent = locked ? "جاري الضغط..." : "🗜 ضغط الـ PDF الآن";
      }
      var cancelBtn = document.getElementById("cmp-btn-cancel");
      if (cancelBtn) {
        cancelBtn.disabled = false;
        cancelBtn.textContent = locked ? "إيقاف الضغط" : "إلغاء";
      }
    }

    function setProgressUi(pct, stageTxt) {
      var box = document.getElementById("cmp-progress-box");
      var fill = document.getElementById("cmp-prog-fill");
      var pctEl = document.getElementById("cmp-prog-pct");
      var stgEl = document.getElementById("cmp-prog-stage");
      if (!box || !fill || !pctEl || !stgEl) return;
      var clamped = Math.max(0, Math.min(100, parseInt(pct || 0, 10) || 0));
      box.classList.remove("hidden");
      fill.style.width = clamped + "%";
      pctEl.textContent = clamped + "%";
      if (stageTxt) stgEl.textContent = stageTxt;
    }

    function collectCfg() {
      return {
        target_dpi: Math.max(72, Math.min(600, parseFloat(document.getElementById("cmp-dpi").value || "200") || 200)),
        jpeg_quality: Math.max(35, Math.min(98, parseInt(document.getElementById("cmp-quality").value || "84", 10) || 84)),
        preserve_cmyk: document.getElementById("cmp-keep-cmyk").checked,
        subset_fonts: document.getElementById("cmp-subset-fonts").checked,
        clean_metadata: document.getElementById("cmp-clean-meta").checked,
        convert_gray: document.getElementById("cmp-gray").checked,
        create_new: document.getElementById("cmp-new-doc").checked
      };
    }

    var timer = null;
    function refreshEstimate() {
      if (!document.getElementById("cmp-dpi")) return;
      document.querySelectorAll("[data-cmp-preset]").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-cmp-preset") === activePreset);
      });
      document.getElementById("cmp-quality-lbl").textContent = document.getElementById("cmp-quality").value + "%";
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (!document.getElementById("cmp-dpi")) return;
        ctx.api("POST", "/api/docs/" + doc.doc_id + "/preview/compress", collectCfg()).then(function (res) {
          if (!res.ok || !document.getElementById("cmp-orig-size")) return;
          var p = res.preview;
          document.getElementById("cmp-orig-size").textContent = fmtBytes(p.orig_bytes);
          document.getElementById("cmp-imgs-info").textContent =
            p.images_total + " صورة" + (p.images_total > 0 ? (" • " + Math.round(p.max_dpi) + " DPI") : " (فيكتور فقط)");
          document.getElementById("cmp-est-size").textContent =
            fmtBytes(p.estimated_bytes) + " (توفير ~" + p.estimated_saved_pct + "%)";
          var noteEl = document.getElementById("cmp-status-note");
          if (noteEl && !activeJobId) {
            noteEl.style.color = "var(--text-muted)";
            noteEl.textContent = p.images_total === 0
              ? "الملف فيكتور بدون صور نقطية كبيرة — سيتم ضغط الخطوط والبنية بأمان."
              : ("صور أعلى من الدقة المستهدفة: " + p.images_over_dpi + " من " + p.images_total);
          }
        }).catch(function (err) {
          var noteEl = document.getElementById("cmp-status-note");
          if (noteEl) {
            noteEl.style.color = "#fca5a5";
            noteEl.textContent = "تعذر تحليل الملف: " + ((err && err.message) || String(err));
          }
        });
      }, 65);
    }

    document.querySelectorAll("[data-cmp-preset]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = this.getAttribute("data-cmp-preset");
        var p = presetMap[key];
        if (!p) return;
        activePreset = key;
        document.getElementById("cmp-dpi").value = String(p.dpi);
        document.getElementById("cmp-quality").value = String(p.quality);
        refreshEstimate();
      });
    });

    document.getElementById("cmp-dpi").addEventListener("input", function () {
      activePreset = "";
      refreshEstimate();
    });
    document.getElementById("cmp-quality").addEventListener("input", function () {
      activePreset = "";
      refreshEstimate();
    });
    document.getElementById("cmp-btn-cancel").addEventListener("click", function () {
      clearTimeout(timer);
      if (activeJobId) {
        var jid = activeJobId;
        this.disabled = true;
        setProgressUi(parseInt((document.getElementById("cmp-prog-pct") || {}).textContent || "0", 10), "جاري إيقاف العملية...");
        ctx.api("POST", "/api/jobs/" + jid + "/cancel", {}).catch(function () {});
        return;
      }
      ctx.closeModal();
    });

    function schedulePoll(jobId) {
      clearTimeout(pollTimer);
      pollTimer = setTimeout(function () {
        if (!document.getElementById("cmp-progress-box")) {
          if (activeJobId) {
            ctx.api("POST", "/api/jobs/" + activeJobId + "/cancel", {}).catch(function () {});
            activeJobId = null;
          }
          return;
        }
        ctx.api("GET", "/api/jobs/" + jobId).then(function (res) {
          if (!document.getElementById("cmp-progress-box")) return;
          var job = res.job || {};
          setProgressUi(job.percent, job.stage);

          if (job.status === "done") {
            activeJobId = null;
            setProgressUi(100, "اكتمل الضغط بنجاح!");
            var r = job.result || {};
            var m = r.meta || {};
            var selectId = doc.doc_id;
            if (r.created_docs && r.created_docs.length > 0) {
              selectId = r.created_docs[r.created_docs.length - 1].doc_id;
            } else if (r.updated_doc) {
              selectId = r.updated_doc.doc_id;
            }
            var finishSync = ctx.syncDocs ? ctx.syncDocs(selectId) : Promise.resolve();
            finishSync.then(function () {
              ctx.closeModal();
              ctx.showToast(
                "تم ضغط الـ PDF: من " + fmtBytes(m.orig_bytes) + " إلى " + fmtBytes(m.new_bytes) + " (توفير " + (m.saved_pct || 0) + "%)",
                "ok"
              );
            });
          } else if (job.status === "cancelled") {
            activeJobId = null;
            setControlsLocked(false);
            var noteEl = document.getElementById("cmp-status-note");
            if (noteEl) {
              noteEl.style.color = "var(--text-muted)";
              noteEl.textContent = "تم إيقاف عملية الضغط.";
            }
          } else if (job.status === "error") {
            activeJobId = null;
            setControlsLocked(false);
            var errMsg = job.error || "حدث خطأ غير متوقع أثناء الضغط.";
            var noteErr = document.getElementById("cmp-status-note");
            if (noteErr) {
              noteErr.style.color = "#fca5a5";
              noteErr.textContent = errMsg;
            }
            ctx.showToast("تعذر ضغط الملف: " + errMsg, "err");
          } else {
            schedulePoll(jobId);
          }
        }).catch(function (err) {
          activeJobId = null;
          setControlsLocked(false);
          var msg = (err && err.message) || String(err);
          var noteErr = document.getElementById("cmp-status-note");
          if (noteErr) {
            noteErr.style.color = "#fca5a5";
            noteErr.textContent = msg;
          }
          ctx.showToast("تعذر متابعة حالة الضغط: " + msg, "err");
        });
      }, 150);
    }

    document.getElementById("cmp-btn-run").addEventListener("click", function () {
      clearTimeout(timer);
      if (activeJobId) return;
      var noteEl = document.getElementById("cmp-status-note");
      if (noteEl) {
        noteEl.style.color = "var(--text-muted)";
        noteEl.textContent = "جاري التنفيذ...";
      }
      setControlsLocked(true);
      setProgressUi(1, "جاري بدء عملية الضغط...");
      ctx.api("POST", "/api/docs/" + doc.doc_id + "/ops/compress-start", collectCfg()).then(function (res) {
        if (!document.getElementById("cmp-progress-box")) return;
        activeJobId = res.job_id;
        schedulePoll(activeJobId);
      }).catch(function (err) {
        activeJobId = null;
        setControlsLocked(false);
        var msg = (err && err.message) || String(err);
        if (noteEl) {
          noteEl.style.color = "#fca5a5";
          noteEl.textContent = msg;
        }
        ctx.showToast("تعذر بدء الضغط: " + msg, "err");
      });
    });

    refreshEstimate();
  }

  global.StudioWizards = {
    openBookletWizard: openBookletWizard,
    openGridWizard: openGridWizard,
    openSlidesWizard: openSlidesWizard,
    openResizePlaceWizard: openResizePlaceWizard,
    openCompressWizard: openCompressWizard,
    openTrimShiftWizard: openTrimShiftWizard,
    openInsertWizard: openInsertWizard,
    openBleedWizard: openBleedWizard,
    openPageToolsWizard: openPageToolsWizard,
    openSplitPartsWizard: openSplitPartsWizard,
    openMergeSplitWizard: openMergeSplitWizard,
    openSheetManagerWizard: openSheetManagerWizard,
    openPrintDialog: openPrintDialog
  };
})(window);
