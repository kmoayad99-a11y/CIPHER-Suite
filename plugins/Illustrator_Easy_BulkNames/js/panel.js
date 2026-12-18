(function () {
  "use strict";

  var nodeRequire = (typeof require !== "undefined")
    ? require
    : (window.cep_node && typeof window.cep_node.require === "function" ? window.cep_node.require : null);

  var fs = nodeRequire ? nodeRequire("fs") : null;
  var path = nodeRequire ? nodeRequire("path") : null;
  var os = nodeRequire ? nodeRequire("os") : null;

  var state = {
    docInfo: null,
    busy: false,
    hostLoaded: false
  };

  function $(id) {
    return document.getElementById(id);
  }

  function readInt(id, fallback, minVal) {
    var el = $(id);
    var v = el ? parseInt(el.value, 10) : NaN;
    if (isNaN(v)) return fallback;
    if (minVal !== undefined && v < minVal) return minVal;
    return v;
  }

  function setStatus(message, kind) {
    var bar = $("status-bar");
    bar.textContent = message;
    bar.className = "status-bar status-" + (kind || "idle");
  }

  function setBusy(busy) {
    state.busy = busy;
    var btns = document.querySelectorAll(".btn-primary, .btn-secondary");
    for (var i = 0; i < btns.length; i++) {
      btns[i].disabled = busy;
    }
  }

  function getExtensionRoot() {
    if (window.__adobe_cep__ && typeof window.__adobe_cep__.getSystemPath === "function") {
      try {
        var sysPath = window.__adobe_cep__.getSystemPath("extension");
        if (sysPath) {
          var clean = sysPath.replace(/^file:\/\//i, "");
          if (/^\/[A-Za-z]:/.test(clean)) clean = clean.slice(1);
          try { clean = decodeURIComponent(clean); } catch (eDec) {}
          return clean;
        }
      } catch (e) {}
    }
    if (typeof __dirname !== "undefined") {
      return path.resolve(__dirname, "..");
    }
    return process.cwd();
  }

  function evalScriptRaw(script) {
    return new Promise(function (resolve, reject) {
      if (!window.__adobe_cep__ || typeof window.__adobe_cep__.evalScript !== "function") {
        reject(new Error("بيئة CEP غير متوفرة."));
        return;
      }
      window.__adobe_cep__.evalScript(script, function (res) {
        if (res === "EvalScript error.") {
          reject(new Error("خطأ في تنفيذ أمر إليستريتور (EvalScript error)."));
          return;
        }
        resolve(res);
      });
    });
  }

  function ensureHostLoaded() {
    if (state.hostLoaded) return Promise.resolve("ready");
    var hostPath = path.join(getExtensionRoot(), "jsx", "host.jsx").replace(/\\/g, "/").replace(/"/g, '\\"');
    var probe = 'try { if (typeof BulkNamesHost === "undefined") { $.evalFile("' + hostPath + '"); } (typeof BulkNamesHost !== "undefined") ? "ready" : "ERR:Host not defined"; } catch (e) { "ERR:" + e.message + (e.line ? " (line " + e.line + ")" : ""); }';
    return evalScriptRaw(probe).then(function (res) {
      if (res !== "ready") {
        throw new Error("تعذر تحميل سكربت إليستريتور: " + (res || "استجابة فارغة"));
      }
      state.hostLoaded = true;
      return res;
    });
  }

  function callHost(fnName, payloadObj, isRetry) {
    return ensureHostLoaded().then(function () {
      var callExpr;
      if (payloadObj === undefined) {
        callExpr = "BulkNamesHost." + fnName + "()";
      } else {
        var encoded = encodeURIComponent(JSON.stringify(payloadObj));
        callExpr = 'BulkNamesHost.' + fnName + '("' + encoded + '")';
      }
      return evalScriptRaw(callExpr).then(function (raw) {
        if (!raw) return { ok: false, error: "استجابة فارغة من إليستريتور." };
        try {
          return JSON.parse(raw);
        } catch (e) {
          return { ok: false, error: "استجابة غير صالحة: " + raw };
        }
      });
    }).catch(function (err) {
      if (!isRetry && err && String(err.message || err).indexOf("EvalScript") !== -1) {
        state.hostLoaded = false;
        return callHost(fnName, payloadObj, true);
      }
      throw err;
    });
  }

  function splitCsvLine(line, delim) {
    if (delim !== ",") {
      return line.split(delim).map(function (c) { return c.trim(); });
    }
    var cells = [];
    var cur = "";
    var inQuotes = false;
    for (var i = 0; i < line.length; i++) {
      var ch = line.charAt(i);
      if (ch === '"') {
        if (inQuotes && line.charAt(i + 1) === '"') {
          cur += '"';
          i += 1;
        } else {
          inQuotes = !inQuotes;
        }
      } else if (ch === "," && !inQuotes) {
        cells.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    cells.push(cur.trim());
    return cells;
  }

  function detectDelimiter(lines) {
    var candidates = ["\t", "|", ";", ","];
    var sample = lines.slice(0, Math.min(8, lines.length));
    for (var ci = 0; ci < candidates.length; ci++) {
      var d = candidates[ci];
      var hitLines = 0;
      for (var li = 0; li < sample.length; li++) {
        if (sample[li].indexOf(d) !== -1) hitLines += 1;
      }
      if (hitLines >= Math.max(1, Math.floor(sample.length * 0.5))) {
        return d;
      }
    }
    return null;
  }

  function parseBulkText(rawText, skipHeader) {
    var rawLines = String(rawText || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
    var lines = [];
    for (var i = 0; i < rawLines.length; i++) {
      var trimmed = rawLines[i].trim();
      if (trimmed.length > 0) lines.push(trimmed);
    }
    if (skipHeader && lines.length > 0) {
      lines.shift();
    }
    if (lines.length === 0) {
      return { rows: [], colCount: 1 };
    }
    var delim = detectDelimiter(lines);
    var rows = [];
    var maxCols = 1;
    for (var r = 0; r < lines.length; r++) {
      var cols = delim ? splitCsvLine(lines[r], delim) : [lines[r]];
      if (cols.length > maxCols) maxCols = cols.length;
      rows.push(cols);
    }
    return { rows: rows, colCount: maxCols };
  }

  function toArabicIndic(str) {
    var map = ["٠", "١", "٢", "٣", "٤", "٥", "٦", "٧", "٨", "٩"];
    return String(str).replace(/\d/g, function (d) { return map[parseInt(d, 10)]; });
  }

  function buildSerialList() {
    var start = readInt("n-start", 1);
    var end = readInt("n-end", 30);
    var step = Math.max(1, readInt("n-step", 1, 1));
    var padLen = Math.max(1, Math.min(8, readInt("n-pad", 3, 1)));
    var prefix = $("n-prefix").value || "";
    var suffix = $("n-suffix").value || "";
    var useArabic = $("n-arabic-digits").checked;

    var out = [];
    var dir = start <= end ? step : -step;
    var safetyMax = 2000;
    for (var val = start; (dir > 0 ? val <= end : val >= end) && out.length < safetyMax; val += dir) {
      var absStr = String(Math.abs(val));
      while (absStr.length < padLen) absStr = "0" + absStr;
      var numStr = (val < 0 ? "-" : "") + absStr;
      if (useArabic) numStr = toArabicIndic(numStr);
      out.push(prefix + numStr + suffix);
    }
    return out;
  }

  function updateNamesPreview() {
    var parsed = parseBulkText($("b-data").value, $("b-skip-header").checked);
    $("b-stats").textContent = parsed.rows.length + " سطر • " + parsed.colCount + " عمود";

    var wrap = $("b-preview-wrap");
    var tbl = $("b-preview-table");
    if (parsed.rows.length === 0) {
      wrap.classList.add("hidden");
      tbl.innerHTML = "";
      return;
    }
    wrap.classList.remove("hidden");

    var html = "<thead><tr>";
    var showCols = Math.min(4, parsed.colCount);
    for (var c = 0; c < showCols; c++) {
      html += "<th>عمود " + (c + 1) + "</th>";
    }
    html += "</tr></thead><tbody>";
    var previewRows = Math.min(3, parsed.rows.length);
    for (var r = 0; r < previewRows; r++) {
      html += "<tr>";
      for (var c2 = 0; c2 < showCols; c2++) {
        var val = (parsed.rows[r][c2] !== undefined) ? parsed.rows[r][c2] : "";
        var safe = val.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        html += "<td>" + safe + "</td>";
      }
      html += "</tr>";
    }
    html += "</tbody>";
    tbl.innerHTML = html;
  }

  function updateSerialPreview() {
    var list = buildSerialList();
    var el = $("n-preview");
    if (list.length === 0) {
      el.textContent = "—";
      return;
    }
    if (list.length <= 5) {
      el.textContent = list.join("  ,  ") + " (" + list.length + ")";
    } else {
      el.textContent = list.slice(0, 3).join(" , ") + "  ...  " + list[list.length - 1] + " (" + list.length + " رقم)";
    }
  }

  function renderBoundFields(fields) {
    var box = $("b-bound-fields");
    if (!fields || fields.length === 0) {
      box.innerHTML = '<span class="field-pill muted">حدد نصاً في التصميم واضغط «ربط النص المحدد» (أو اكتب {الاسم} بداخله)</span>';
      return;
    }
    var html = "";
    for (var i = 0; i < fields.length; i++) {
      var f = fields[i];
      var safePrev = (f.preview || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      html += '<span class="field-pill">' + f.tag + (safePrev ? " («" + safePrev + "»)" : "") + "</span>";
    }
    box.innerHTML = html;
  }

  function refreshFields() {
    return callHost("getDocumentFields").then(function (info) {
      var selEl = $("selection-status");
      if (!info || !info.ok) {
        selEl.textContent = "تعذر الاتصال بإليستريتور";
        selEl.className = "sel-text";
        return info;
      }
      state.docInfo = info;
      if (!info.hasDoc) {
        selEl.textContent = "لا يوجد مستند مفتوح";
        selEl.className = "sel-text";
        renderBoundFields([]);
      } else if (info.selectedTextCount > 0) {
        selEl.textContent = "نص محدد: «" + (info.selectedTextPreview || "نص") + "» • الحقول المربوطة: " + info.fields.length;
        selEl.className = "sel-text has-sel";
        renderBoundFields(info.fields);
      } else {
        selEl.textContent = info.docName + " (" + info.activeArtboardName + ") • الحقول المربوطة: " + info.fields.length;
        selEl.className = "sel-text" + (info.fields.length > 0 ? " has-sel" : "");
        renderBoundFields(info.fields);
      }
      return info;
    }).catch(function () {
      $("selection-status").textContent = "بانتظار إليستريتور...";
    });
  }

  function syncConditionalPanels() {
    var mode = $("b-output-mode").value;
    var isExport = (mode === "export_pdf_files" || mode === "export_png_files");
    $("b-export-dir-wrap").classList.toggle("hidden", !isExport);
    $("b-pngdpi-wrap").classList.toggle("hidden", mode !== "export_png_files");
    $("b-minscale-wrap").classList.toggle("hidden", !$("b-autofit").checked);
  }

  function bindSelectedText(tagOverride) {
    if (state.busy) return;
    var tag = tagOverride || $("b-bind-tag").value;
    setBusy(true);
    setStatus("جاري ربط النص المحدد...", "loading");
    callHost("bindSelectedTextToTag", { tag: tag }).then(function (res) {
      if (!res || !res.ok) throw new Error((res && res.error) || "فشل الربط.");
      setStatus("تم ربط «" + (res.preview || "النص") + "» بالحقل " + res.tag + " بنجاح!", "success");
      return refreshFields();
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function executeJob(rows) {
    if (!rows || rows.length === 0) {
      setStatus("الرجاء إدخال قائمة أسماء أو نطاق أرقام أولاً.", "error");
      return;
    }

    var outputMode = $("b-output-mode").value;
    var exportDir = ($("b-export-dir").value || "").trim();
    if ((outputMode === "export_pdf_files" || outputMode === "export_png_files") && !exportDir) {
      setStatus("الرجاء اختيار مجلد لحفظ الملفات أولاً.", "error");
      return;
    }

    setBusy(true);
    setStatus("جاري توليد " + rows.length + " نسخة...", "loading");

    var jobDir = path.join(os.tmpdir(), "bulknames_tools");
    fs.mkdirSync(jobDir, { recursive: true });
    var jobJsonPath = path.join(jobDir, "job_" + Date.now() + ".json");

    var payload = {
      rows: rows,
      outputMode: outputMode,
      autoFit: $("b-autofit").checked,
      minScalePct: readInt("b-min-scale", 60, 20),
      exportDir: exportDir,
      pngDpi: readInt("b-png-dpi", 200, 72)
    };
    fs.writeFileSync(jobJsonPath, JSON.stringify(payload), "utf8");

    callHost("runBulkMerge", { jobJsonPath: jobJsonPath }).then(function (res) {
      if (!res || !res.ok) throw new Error((res && res.error) || "فشل توليد النسخ.");
      var modeLabel = outputMode === "artboards"
        ? "صفحة"
        : (outputMode === "layers" ? "لير" : (outputMode === "export_pdf_files" ? "ملف PDF" : "صورة PNG"));
      setStatus("تم توليد " + res.count + " " + modeLabel + " بنجاح!", "success");
      return refreshFields();
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      try { fs.rmSync(jobJsonPath, { force: true }); } catch (e) {}
      setBusy(false);
    });
  }

  function runNamesJob() {
    if (state.busy) return;
    var parsed = parseBulkText($("b-data").value, $("b-skip-header").checked);
    var numPrefix = $("b-num-prefix").checked;
    var padDigits = Math.max(2, String(parsed.rows.length).length);
    var rows = [];
    for (var i = 0; i < parsed.rows.length; i++) {
      var cols = parsed.rows[i];
      var baseName = cols[0] || ("Item_" + (i + 1));
      var numStr = String(i + 1);
      while (numStr.length < padDigits) numStr = "0" + numStr;
      rows.push({
        cols: cols,
        serial: numStr,
        fileName: numPrefix ? (numStr + "_" + baseName) : baseName
      });
    }
    executeJob(rows);
  }

  function runSerialJob() {
    if (state.busy) return;
    var list = buildSerialList();
    var rows = [];
    for (var i = 0; i < list.length; i++) {
      rows.push({
        cols: [list[i]],
        serial: list[i],
        fileName: list[i]
      });
    }
    executeJob(rows);
  }

  function handleFileImport(fileObj) {
    if (!fileObj || !fs) return;
    try {
      var buf = fs.readFileSync(fileObj.path || "");
      var text = "";
      if (buf.length >= 2 && buf[0] === 0xFF && buf[1] === 0xFE) {
        text = buf.slice(2).toString("utf16le");
      } else {
        text = buf.toString("utf8").replace(/^\uFEFF/, "");
        // Detect replacement character indicating legacy Windows-1256 Arabic ANSI CSV
        if (text.indexOf("\uFFFD") !== -1 && typeof TextDecoder !== "undefined") {
          try {
            text = new TextDecoder("windows-1256").decode(buf);
          } catch (eDec) {}
        }
      }
      $("b-data").value = text;
      updateNamesPreview();
      setStatus("تم استيراد الملف بنجاح.", "success");
    } catch (err) {
      setStatus("تعذر قراءة الملف: " + err.message, "error");
    }
  }

  function initTabs() {
    var tabBtns = document.querySelectorAll(".tab-btn");
    for (var i = 0; i < tabBtns.length; i++) {
      tabBtns[i].addEventListener("click", function () {
        var target = this.getAttribute("data-tab");
        for (var j = 0; j < tabBtns.length; j++) tabBtns[j].classList.toggle("active", tabBtns[j] === this);
        var panels = document.querySelectorAll(".tab-panel");
        for (var k = 0; k < panels.length; k++) panels[k].classList.toggle("active", panels[k].id === "tab-" + target);
        if (target === "serial") {
          $("b-bind-tag").value = "SERIAL";
        }
      });
    }
  }

  function initBindings() {
    $("btn-refresh").addEventListener("click", refreshFields);
    $("b-data").addEventListener("input", updateNamesPreview);
    $("b-skip-header").addEventListener("change", updateNamesPreview);

    var serialInputs = ["n-start", "n-end", "n-step", "n-pad", "n-prefix", "n-suffix", "n-arabic-digits"];
    for (var i = 0; i < serialInputs.length; i++) {
      $(serialInputs[i]).addEventListener("input", updateSerialPreview);
      $(serialInputs[i]).addEventListener("change", updateSerialPreview);
    }

    $("btn-import-file").addEventListener("click", function () { $("b-file-input").click(); });
    $("b-file-input").addEventListener("change", function () {
      if (this.files && this.files.length > 0) handleFileImport(this.files[0]);
      this.value = "";
    });
    $("btn-clear-data").addEventListener("click", function () {
      $("b-data").value = "";
      updateNamesPreview();
    });

    $("btn-bind").addEventListener("click", function () { bindSelectedText(null); });
    $("btn-unbind").addEventListener("click", function () {
      callHost("unbindAllTags").then(function () {
        setStatus("تم إلغاء ربط النصوص.", "success");
        return refreshFields();
      });
    });

    $("btn-pick-folder").addEventListener("click", function () {
      callHost("pickExportFolder").then(function (res) {
        if (res && res.ok && !res.cancelled && res.folderPath) {
          $("b-export-dir").value = res.folderPath;
        }
      });
    });

    $("b-output-mode").addEventListener("change", syncConditionalPanels);
    $("b-autofit").addEventListener("change", syncConditionalPanels);

    $("btn-run-names").addEventListener("click", runNamesJob);
    $("btn-run-serial").addEventListener("click", runSerialJob);

    window.addEventListener("focus", refreshFields);
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTabs();
    initBindings();
    syncConditionalPanels();
    updateNamesPreview();
    updateSerialPreview();
    refreshFields();
  });
})();
