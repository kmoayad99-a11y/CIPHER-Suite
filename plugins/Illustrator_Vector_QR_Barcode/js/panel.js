(function () {
  "use strict";

  var Core = window.QrBarcodeCore;
  var nodeRequire = (typeof require !== "undefined")
    ? require
    : (window.cep_node && typeof window.cep_node.require === "function" ? window.cep_node.require : null);

  var fs = nodeRequire ? nodeRequire("fs") : null;
  var path = nodeRequire ? nodeRequire("path") : null;
  var os = nodeRequire ? nodeRequire("os") : null;

  var VideoUploader = (typeof window !== "undefined" && window.VideoUploader) ? window.VideoUploader : null;
  var lastUploaderLoadErr = "";

  var state = {
    busy: false,
    hostLoaded: false,
    videoFiles: [],
    nextVideoId: 1
  };

  function $(id) {
    return document.getElementById(id);
  }

  function readFloat(id, fallback, minVal) {
    var el = $(id);
    var v = el ? parseFloat(el.value) : NaN;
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
      if (path) return path.resolve(__dirname, "..");
    }
    return process.cwd();
  }

  function resolveVideoUploader() {
    if (VideoUploader) return VideoUploader;
    if (typeof window !== "undefined" && window.VideoUploader) {
      VideoUploader = window.VideoUploader;
      return VideoUploader;
    }
    if (!nodeRequire || !path) return null;
    var candidates = [];
    try {
      candidates.push(path.join(getExtensionRoot(), "js", "video_uploader.js"));
    } catch (eRoot) {}
    if (typeof __dirname !== "undefined") {
      candidates.push(path.join(__dirname, "js", "video_uploader.js"));
      candidates.push(path.join(__dirname, "video_uploader.js"));
    }
    for (var i = 0; i < candidates.length; i++) {
      var cand = candidates[i];
      if (!cand) continue;
      try {
        VideoUploader = nodeRequire(cand);
        if (VideoUploader) {
          lastUploaderLoadErr = "";
          return VideoUploader;
        }
      } catch (eLoad) {
        lastUploaderLoadErr = eLoad && eLoad.message ? eLoad.message : String(eLoad);
      }
    }
    return null;
  }

  function removeFileSafe(filePath) {
    if (!filePath || !fs) return;
    try {
      if (typeof fs.unlinkSync === "function") {
        fs.unlinkSync(filePath);
        return;
      }
    } catch (eUnlink) {}
    try {
      if (typeof fs.rmSync === "function") {
        fs.rmSync(filePath, { force: true });
      }
    } catch (eRm) {}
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
    var probe = 'try { if (typeof QrBarcodeHost === "undefined") { $.evalFile("' + hostPath + '"); } (typeof QrBarcodeHost !== "undefined") ? "ready" : "ERR:Host not defined"; } catch (e) { "ERR:" + e.message + (e.line ? " (line " + e.line + ")" : ""); }';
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
        callExpr = "QrBarcodeHost." + fnName + "()";
      } else {
        var encoded = encodeURIComponent(JSON.stringify(payloadObj));
        callExpr = 'QrBarcodeHost.' + fnName + '("' + encoded + '")';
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

  function refreshCanvas() {
    return callHost("getCanvasInfo").then(function (info) {
      var el = $("canvas-status");
      if (!info || !info.ok) {
        el.textContent = "تعذر قراءة المستند";
        el.className = "sel-text";
        return info;
      }
      if (!info.hasDoc) {
        el.textContent = "لا يوجد مستند مفتوح في إليستريتور";
        el.className = "sel-text";
      } else {
        el.textContent = info.docName + " • " + info.colorSpace + (info.inIsolationMode ? " ⚠ وضع العزل" : "");
        el.className = "sel-text has-sel";
      }
      return info;
    }).catch(function () {
      $("canvas-status").textContent = "بانتظار إليستريتور...";
    });
  }

  function syncConditionalPanels() {
    var preset = $("q-preset").value;
    var groups = ["url", "whatsapp", "wifi", "vcard", "location", "text"];
    for (var i = 0; i < groups.length; i++) {
      $("q-fields-" + groups[i]).classList.toggle("hidden", groups[i] !== preset);
    }
    $("q-custom-color-wrap").classList.toggle("hidden", $("q-color-mode").value !== "custom");
    $("v-custom-color-wrap").classList.toggle("hidden", $("v-color-mode").value !== "custom");
    $("v-cloudinary-wrap").classList.toggle("hidden", $("v-host").value !== "cloudinary");
  }

  function getActiveQrPayload() {
    var preset = $("q-preset").value;
    if (preset === "url") return ($("q-url").value || "").trim();
    if (preset === "whatsapp") return Core.buildWhatsAppUrl($("q-wa-phone").value, $("q-wa-msg").value);
    if (preset === "wifi") return Core.buildWifiPayload($("q-wifi-ssid").value, $("q-wifi-pass").value, $("q-wifi-auth").value);
    if (preset === "vcard") {
      return Core.buildVCardPayload({
        name: $("q-vc-name").value,
        phone: $("q-vc-phone").value,
        org: $("q-vc-org").value,
        email: $("q-vc-email").value
      });
    }
    if (preset === "location") return Core.buildLocationUrl($("q-loc").value);
    return ($("q-raw-text").value || "").trim();
  }

  function buildCurrentQrSpec() {
    var payload = getActiveQrPayload();
    if (!payload) return { ok: false, error: "أدخل البيانات لعرض المعاينة." };
    return Core.buildQrVectorSpec(payload, {
      dotStyle: $("q-dot-style").value,
      ecLevel: $("q-ec").value,
      addWhiteBg: $("q-white-bg").checked,
      logoCutout: $("q-logo-cutout").checked
    });
  }

  function getPreviewColors() {
    var mode = $("q-color-mode").value;
    var whiteBg = $("q-white-bg").checked;
    var fg = mode === "white" ? "#ffffff" : (mode === "custom" ? $("q-custom-hex").value : "#000000");
    var bg = whiteBg ? "#ffffff" : (mode === "white" ? "#1e293b" : "#f8fafc");
    return { fg: fg, bg: bg };
  }

  function renderQrSpecToSvgParts(spec, colors, viewW, labelText, showLabel) {
    var parts = ['<rect x="0" y="0" width="' + viewW + '" height="' + viewW + '" fill="' + colors.bg + '" />'];
    for (var i = 0; i < spec.rects.length; i++) {
      var r = spec.rects[i];
      parts.push('<rect x="' + (r.x * viewW).toFixed(3) + '" y="' + (r.y * viewW).toFixed(3) + '" width="' + (r.w * viewW).toFixed(3) + '" height="' + (r.h * viewW).toFixed(3) + '" fill="' + colors.fg + '" />');
    }
    for (var c = 0; c < spec.circles.length; c++) {
      var cc = spec.circles[c];
      parts.push('<circle cx="' + (cc.cx * viewW).toFixed(3) + '" cy="' + (cc.cy * viewW).toFixed(3) + '" r="' + (cc.r * viewW).toFixed(3) + '" fill="' + colors.fg + '" />');
    }
    for (var ri = 0; ri < spec.roundedRects.length; ri++) {
      var rd = spec.roundedRects[ri];
      var rx = (rd.rx * viewW).toFixed(3);
      parts.push('<rect x="' + (rd.x * viewW).toFixed(3) + '" y="' + (rd.y * viewW).toFixed(3) + '" width="' + (rd.w * viewW).toFixed(3) + '" height="' + (rd.h * viewW).toFixed(3) + '" rx="' + rx + '" ry="' + rx + '" fill="' + colors.fg + '" />');
    }
    if (spec.logoBox) {
      var lb = spec.logoBox;
      parts.push('<rect x="' + (lb.x * viewW).toFixed(3) + '" y="' + (lb.y * viewW).toFixed(3) + '" width="' + (lb.w * viewW).toFixed(3) + '" height="' + (lb.h * viewW).toFixed(3) + '" fill="none" stroke="#3b82f6" stroke-dasharray="2,2" stroke-width="0.9" />');
    }
    if (spec.playBadge && spec.playBadge.tri) {
      var pb = spec.playBadge;
      var triColor = (colors.fg === "#ffffff") ? "#000000" : "#ffffff";
      parts.push('<circle cx="' + (pb.cx * viewW).toFixed(3) + '" cy="' + (pb.cy * viewW).toFixed(3) + '" r="' + (pb.r * viewW).toFixed(3) + '" fill="' + colors.fg + '" />');
      var ptsStr = spec.playBadge.tri.map(function (pt) {
        return (pt[0] * viewW).toFixed(3) + "," + (pt[1] * viewW).toFixed(3);
      }).join(" ");
      parts.push('<polygon points="' + ptsStr + '" fill="' + triColor + '" />');
    }
    if (showLabel && labelText) {
      var safeLbl = String(labelText).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      parts.push('<text x="' + (viewW / 2) + '" y="' + (viewW + 9.5) + '" text-anchor="middle" fill="#e5e7eb" font-size="6.8">' + safeLbl + "</text>");
    }
    return parts.join("");
  }

  function updateQrPreview() {
    var svg = $("q-preview-svg");
    var meta = $("q-preview-meta");
    var spec = buildCurrentQrSpec();
    if (!spec || !spec.ok) {
      meta.textContent = "—";
      svg.innerHTML = '<rect x="0" y="0" width="100" height="100" fill="#262626" rx="4"/><text x="50" y="53" text-anchor="middle" fill="#a6a6a6" font-size="8">أدخل البيانات</text>';
      return;
    }

    meta.textContent = "V" + spec.version + " (" + spec.size + "×" + spec.size + ") • EC:" + spec.ecLevel;
    var colors = getPreviewColors();
    svg.innerHTML = renderQrSpecToSvgParts(spec, colors, 100, "", false);
  }

  // ---------- Video-to-QR Queue, Upload & Preview ----------

  function formatBytesMB(bytes) {
    if (!bytes || bytes <= 0) return "0 MB";
    return (bytes / (1024 * 1024)).toFixed(bytes >= 10 * 1024 * 1024 ? 1 : 2) + " MB";
  }

  function escapeHtml(s) {
    return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function renderVideoQueue() {
    var listEl = $("v-list");
    var headerEl = $("v-queue-header");
    var countEl = $("v-queue-count");
    var files = state.videoFiles;
    headerEl.classList.toggle("hidden", files.length === 0);
    countEl.textContent = files.length + " فيديو جاهز بالصف";

    if (files.length === 0) {
      listEl.innerHTML = "";
      return;
    }

    var html = [];
    for (var i = 0; i < files.length; i++) {
      var item = files[i];
      var pillClass = "v-pill-idle";
      var pillText = "بانتظار الرفع";
      if (item.status === "uploading") {
        pillClass = "v-pill-up";
        pillText = "جاري الرفع " + (item.progress || 0) + "%";
      } else if (item.status === "uploaded") {
        pillClass = "v-pill-ok";
        pillText = "تم الرفع ✓";
      } else if (item.status === "error") {
        pillClass = "v-pill-err";
        pillText = "فشل";
      }
      html.push(
        '<div class="video-item" data-id="' + item.id + '">' +
          '<div class="video-meta">' +
            '<div class="video-name" title="' + escapeHtml(item.filePath || item.name) + '">' + escapeHtml(item.name) + "</div>" +
            '<div class="video-size">' + formatBytesMB(item.sizeBytes) + (item.error ? " — " + escapeHtml(item.error) : "") + "</div>" +
          "</div>" +
          '<span class="v-pill ' + pillClass + '">' + pillText + "</span>" +
          '<button type="button" class="btn-remove" data-remove-id="' + item.id + '" title="إزالة">×</button>' +
        "</div>"
      );
    }
    listEl.innerHTML = html.join("");

    var rmBtns = listEl.querySelectorAll("[data-remove-id]");
    for (var r = 0; r < rmBtns.length; r++) {
      rmBtns[r].addEventListener("click", function () {
        if (state.busy) return;
        var rid = parseInt(this.getAttribute("data-remove-id"), 10);
        state.videoFiles = state.videoFiles.filter(function (f) { return f.id !== rid; });
        renderVideoQueue();
        updateVideoPreview();
      });
    }
  }

  function pushVideoQueueItem(filePath, baseName, sizeBytes, fileObj, dedupeKey) {
    if (!dedupeKey) return false;
    if (state.videoFiles.some(function (x) { return (x.dedupeKey || x.filePath) === dedupeKey; })) {
      return false;
    }
    var safeName = baseName || "video.mp4";
    var stem = safeName.replace(/\.[^.]+$/, "");
    state.videoFiles.push({
      id: state.nextVideoId++,
      dedupeKey: dedupeKey,
      filePath: filePath || "",
      fileObj: fileObj || null,
      name: safeName,
      label: stem,
      sizeBytes: sizeBytes || 0,
      uploadedUrl: null,
      hostUsed: null,
      status: "idle",
      progress: 0,
      error: ""
    });
    return true;
  }

  function addVideoFilePaths(paths) {
    if (!paths || paths.length === 0) return;
    var added = 0;
    for (var i = 0; i < paths.length; i++) {
      var p = paths[i];
      if (!p) continue;
      var baseName = path ? path.basename(p) : p;
      var sizeBytes = 0;
      if (fs && fs.existsSync(p)) {
        try { sizeBytes = fs.statSync(p).size; } catch (eS) {}
      }
      if (pushVideoQueueItem(p, baseName, sizeBytes, null, p)) {
        added += 1;
      }
    }
    if (added > 0) {
      renderVideoQueue();
      updateVideoPreview();
    }
  }

  function addVideoFileList(fileList) {
    if (!fileList || fileList.length === 0) return;
    var added = 0;
    for (var i = 0; i < fileList.length; i++) {
      var f = fileList[i];
      var realPath = (f.path && fs && fs.existsSync(f.path)) ? f.path : "";
      var baseName = realPath && path ? path.basename(realPath) : (f.name || "video.mp4");
      var sizeBytes = f.size || 0;
      if (!sizeBytes && realPath && fs) {
        try { sizeBytes = fs.statSync(realPath).size; } catch (eS) {}
      }
      var dedupeKey = realPath || (baseName + ":" + sizeBytes);
      if (pushVideoQueueItem(realPath, baseName, sizeBytes, f, dedupeKey)) {
        added += 1;
      }
    }
    if (added > 0) {
      renderVideoQueue();
      updateVideoPreview();
    }
  }

  function openNativeVideoPicker() {
    if (window.cep && window.cep.fs && typeof window.cep.fs.showOpenDialogEx === "function") {
      try {
        var res = window.cep.fs.showOpenDialogEx(
          true,
          false,
          "اختر ملف فيديو أو أكثر",
          "",
          ["mp4", "mov", "m4v", "webm", "mkv", "avi"],
          "ملفات الفيديو"
        );
        if (res && res.err === 0) {
          if (res.data && res.data.length > 0) {
            addVideoFilePaths(res.data);
          }
          return;
        }
      } catch (eDlg) {}
    }
    $("v-file-input").click();
  }

  function parseReadyVideoLines() {
    var raw = ($("v-urls").value || "").split(/\r?\n/);
    var out = [];
    for (var i = 0; i < raw.length; i++) {
      var line = raw[i].trim();
      if (!line) continue;
      out.push({ lineNum: i + 1, raw: line, parsed: Core.normalizeVideoUrl(line) });
    }
    return out;
  }

  function getVideoPreviewColors() {
    var mode = $("v-color-mode").value;
    var whiteBg = $("v-white-bg").checked;
    var fg = mode === "white" ? "#ffffff" : (mode === "custom" ? $("v-custom-hex").value : "#000000");
    var bg = whiteBg ? "#ffffff" : (mode === "white" ? "#1e293b" : "#f8fafc");
    return { fg: fg, bg: bg };
  }

  function updateVideoPreview() {
    var svg = $("v-preview-svg");
    var meta = $("v-preview-meta");
    if (!svg || !meta) return;

    var playIcon = $("v-play-icon").checked;
    var showLabel = $("v-show-label").checked;
    svg.setAttribute("viewBox", showLabel ? "0 0 100 113" : "0 0 100 100");

    var sampleUrl = "https://youtu.be/dQw4w9WgXcQ";
    var sampleLabel = "عرض الفيديو";
    var totalCount = state.videoFiles.length;

    var readyLines = parseReadyVideoLines();
    var validUrlEntry = null;
    for (var i = 0; i < readyLines.length; i++) {
      if (readyLines[i].parsed.ok) {
        validUrlEntry = readyLines[i].parsed;
        break;
      }
    }
    totalCount += readyLines.length;

    var uploadedEntry = null;
    for (var j = 0; j < state.videoFiles.length; j++) {
      if (state.videoFiles[j].uploadedUrl) {
        uploadedEntry = state.videoFiles[j];
        break;
      }
    }

    if (uploadedEntry) {
      sampleUrl = uploadedEntry.uploadedUrl;
      sampleLabel = uploadedEntry.label;
    } else if (validUrlEntry) {
      sampleUrl = validUrlEntry.url;
      sampleLabel = validUrlEntry.label;
    } else if (state.videoFiles.length > 0) {
      sampleLabel = state.videoFiles[0].label;
      sampleUrl = "https://files.catbox.moe/preview.mp4";
    }

    var spec = Core.buildQrVectorSpec(sampleUrl, {
      dotStyle: $("v-dot-style").value,
      ecLevel: playIcon ? "H" : "M",
      addWhiteBg: $("v-white-bg").checked,
      centerIcon: playIcon ? "play" : null
    });
    if (!spec || !spec.ok) {
      meta.textContent = "—";
      return;
    }

    var countNote = totalCount > 1 ? (" • " + totalCount + " فيديو") : "";
    meta.textContent = "V" + spec.version + " • EC:" + spec.ecLevel + (playIcon ? " ▶" : "") + countNote;
    svg.innerHTML = renderQrSpecToSvgParts(spec, getVideoPreviewColors(), 100, sampleLabel, showLabel);
  }

  function updateUploadedLinksBox(entries) {
    var wrap = $("v-links-wrap");
    var out = $("v-links-out");
    if (!entries || entries.length === 0) {
      wrap.classList.add("hidden");
      out.value = "";
      return;
    }
    out.value = entries.map(function (e) {
      return e.label ? (e.label + " | " + e.url) : e.url;
    }).join("\n");
    wrap.classList.remove("hidden");
  }

  function runDrawVideoQRs() {
    if (state.busy) return;
    var urlLines = parseReadyVideoLines();
    for (var u = 0; u < urlLines.length; u++) {
      if (!urlLines[u].parsed.ok) {
        setStatus("السطر " + urlLines[u].lineNum + ": " + urlLines[u].parsed.error, "error");
        return;
      }
    }

    if (state.videoFiles.length === 0 && urlLines.length === 0) {
      setStatus("اختر فيديو من جهازك أو الصق رابط فيديو أولاً.", "error");
      return;
    }

    var host = $("v-host").value;
    var cloudName = ($("v-cloud-name").value || "").trim();
    var cloudPreset = ($("v-cloud-preset").value || "").trim();

    var uploader = resolveVideoUploader();
    if (state.videoFiles.length > 0) {
      if (!uploader) {
        setStatus("وحدة رفع الفيديو غير متوفرة في بيئة Node الحالية" + (lastUploaderLoadErr ? (": " + lastUploaderLoadErr) : "."), "error");
        return;
      }
      if (host === "cloudinary" && (!cloudName || !cloudPreset)) {
        setStatus("الرجاء إدخال Cloud Name و Upload Preset لحساب Cloudinary أولاً.", "error");
        return;
      }
      try {
        if (typeof localStorage !== "undefined") {
          localStorage.setItem("qrbarcode_cloud_name", cloudName);
          localStorage.setItem("qrbarcode_cloud_preset", cloudPreset);
        }
      } catch (eLS) {}
    }

    var playIcon = $("v-play-icon").checked;
    var showLabel = $("v-show-label").checked;
    var dotStyle = $("v-dot-style").value;
    var whiteBg = $("v-white-bg").checked;
    var sizeCm = readFloat("v-size-cm", 3.5, 1.0);
    var colorMode = $("v-color-mode").value;
    var customHex = $("v-custom-hex").value;

    setBusy(true);
    var finalVideos = [];
    var chain = Promise.resolve();

    state.videoFiles.forEach(function (vItem, idx) {
      chain = chain.then(function () {
        if (vItem.uploadedUrl && vItem.hostUsed === host) {
          vItem.status = "uploaded";
          finalVideos.push({ url: vItem.uploadedUrl, label: vItem.label, name: vItem.label });
          return;
        }
        vItem.status = "uploading";
        vItem.progress = 0;
        vItem.error = "";
        renderVideoQueue();
        setStatus("جاري رفع الفيديو (" + (idx + 1) + "/" + state.videoFiles.length + "): " + vItem.name + " (0%)", "loading");

        return uploader.uploadVideoFile(
          vItem.filePath,
          {
            host: host,
            cloudName: cloudName,
            uploadPreset: cloudPreset,
            fileObj: vItem.fileObj || null,
            fileName: vItem.name
          },
          function (prog) {
            vItem.progress = prog.percent;
            setStatus(
              "جاري رفع الفيديو (" + (idx + 1) + "/" + state.videoFiles.length + "): " + vItem.name + " (" + prog.percent + "%)",
              "loading"
            );
            renderVideoQueue();
          }
        ).then(function (upRes) {
          vItem.status = "uploaded";
          vItem.progress = 100;
          vItem.uploadedUrl = upRes.url;
          vItem.hostUsed = host;
          renderVideoQueue();
          finalVideos.push({ url: upRes.url, label: vItem.label, name: vItem.label });
        }).catch(function (upErr) {
          vItem.status = "error";
          vItem.error = upErr.message || String(upErr);
          renderVideoQueue();
          throw upErr;
        });
      });
    });

    chain.then(function () {
      for (var k = 0; k < urlLines.length; k++) {
        var p = urlLines[k].parsed;
        finalVideos.push({ url: p.url, label: p.label, name: p.label });
      }

      updateUploadedLinksBox(finalVideos);
      updateVideoPreview();
      setStatus("جاري رسم " + finalVideos.length + " رمز QR فيديو فيكتور داخل إليستريتور...", "loading");

      var batchItems = [];
      for (var bi = 0; bi < finalVideos.length; bi++) {
        var fv = finalVideos[bi];
        var spec = Core.buildQrVectorSpec(fv.url, {
          dotStyle: dotStyle,
          ecLevel: playIcon ? "H" : "M",
          addWhiteBg: whiteBg,
          centerIcon: playIcon ? "play" : null
        });
        if (!spec || !spec.ok) {
          throw new Error((spec && spec.error) || ("تعذر توليد QR للرابط: " + fv.url));
        }
        batchItems.push({
          name: "Video_QR_" + (bi + 1),
          label: fv.label,
          spec: spec
        });
      }

      var jobDir = path.join(os.tmpdir(), "qrbarcode_tools");
      fs.mkdirSync(jobDir, { recursive: true });
      var jobPath = path.join(jobDir, "vqr_" + Date.now() + ".json");
      fs.writeFileSync(jobPath, JSON.stringify({
        items: batchItems,
        sizeCm: sizeCm,
        colorMode: colorMode,
        customHex: customHex,
        showLabel: showLabel,
        layerName: "Video_QR"
      }), "utf8");

      return callHost("drawVectorQrBatch", { jobJsonPath: jobPath }).then(function (res) {
        removeFileSafe(jobPath);
        if (!res || !res.ok) throw new Error((res && res.error) || "فشل رسم QR الفيديو.");
        setStatus("تم رفع ورسم " + res.drawnCount + " رمز QR فيديو فيكتور في " + res.layerName + "!", "success");
        return refreshCanvas();
      }, function (err) {
        removeFileSafe(jobPath);
        throw err;
      });
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function getBarcodeDimsCm() {
    var unit = $("b-unit") ? $("b-unit").value : "cm";
    var rawW = readFloat("b-w-cm", unit === "mm" ? 38 : 3.8, unit === "mm" ? 5 : 0.5);
    var rawH = readFloat("b-h-cm", unit === "mm" ? 20 : 2.0, unit === "mm" ? 5 : 0.5);
    var wCm = unit === "mm" ? (rawW / 10.0) : rawW;
    var hCm = unit === "mm" ? (rawH / 10.0) : rawH;
    wCm = Math.max(0.5, Math.min(100, wCm));
    hCm = Math.max(0.5, Math.min(100, hCm));
    return {
      unit: unit,
      rawW: rawW,
      rawH: rawH,
      wCm: wCm,
      hCm: hCm,
      label: unit === "mm"
        ? (Math.round(wCm * 10) + " × " + Math.round(hCm * 10) + " مم")
        : (Number(wCm.toFixed(2)) + " × " + Number(hCm.toFixed(2)) + " سم")
    };
  }

  function updateBarcodePreview() {
    var svg = $("b-preview-svg");
    var meta = $("b-preview-meta");
    var fmt = $("b-format").value;
    var dims = getBarcodeDimsCm();
    var lines = ($("b-codes").value || "").split(/\r?\n/).map(function (s) { return s.trim(); }).filter(function (s) { return s.length > 0; });
    if (lines.length === 0) {
      meta.textContent = fmt + " • " + dims.label;
      svg.setAttribute("viewBox", "0 0 220 90");
      svg.innerHTML = '<text x="110" y="48" text-anchor="middle" fill="#a6a6a6" font-size="10">أدخل رقم الباركود</text>';
      return;
    }

    var spec = Core.encodeBarcode(fmt, lines[0]);
    if (!spec.ok) {
      meta.textContent = "خطأ بالإدخال";
      svg.setAttribute("viewBox", "0 0 220 90");
      svg.innerHTML = '<rect x="0" y="0" width="220" height="90" fill="#262626" rx="4"/><text x="110" y="48" text-anchor="middle" fill="#fca5a5" font-size="9">' + spec.error + "</text>";
      return;
    }

    meta.textContent = spec.format + " • " + dims.label + (lines.length > 1 ? (" • " + lines.length + " باركود") : "");
    var showText = $("b-show-text").checked;
    var whiteBg = $("b-white-bg").checked;

    // Reflect exact chosen Width : Height ratio visually inside the preview box!
    var ratio = dims.wCm / Math.max(0.2, dims.hCm);
    var clampedRatio = Math.max(0.65, Math.min(4.2, ratio));
    var vbW = 220;
    var vbH = Math.round(vbW / clampedRatio);
    svg.setAttribute("viewBox", "0 0 " + vbW + " " + vbH);

    var parts = ['<rect x="0" y="0" width="' + vbW + '" height="' + vbH + '" fill="' + (whiteBg ? "#ffffff" : "#f1f5f9") + '" />'];

    var qz = whiteBg ? 9 : 0;
    var total = spec.totalModules + 2 * qz;
    var scaleX = vbW / total;
    var padY = whiteBg ? Math.min(7, vbH * 0.08) : 2;
    var labelH = showText ? Math.max(12, Math.min(20, vbH * 0.23)) : 0;
    var shortH = Math.max(10, vbH - padY * 2 - labelH);
    var tallH = Math.max(shortH, vbH - padY * 2 - labelH * 0.42);

    for (var i = 0; i < spec.bars.length; i++) {
      var b = spec.bars[i];
      parts.push('<rect x="' + ((qz + b.x) * scaleX).toFixed(2) + '" y="' + padY.toFixed(1) + '" width="' + (b.w * scaleX).toFixed(2) + '" height="' + (b.tall ? tallH : shortH).toFixed(1) + '" fill="#000000" />');
    }
    if (showText) {
      var westernCode = Core.toWesternDigits ? Core.toWesternDigits(spec.code) : spec.code;
      var safeCode = String(westernCode).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      var fz = Math.max(8, Math.min(13, labelH * 0.78));
      var ty = vbH - (whiteBg ? padY * 0.55 : 2);
      parts.push('<text x="' + (vbW / 2) + '" y="' + ty.toFixed(1) + '" text-anchor="middle" direction="ltr" unicode-bidi="bidi-override" fill="#000000" font-size="' + fz.toFixed(1) + '" font-family="Consolas, \'Courier New\', monospace">' + safeCode + "</text>");
    }
    svg.innerHTML = parts.join("");
  }

  function runDrawQR() {
    if (state.busy) return;
    var spec = buildCurrentQrSpec();
    if (!spec || !spec.ok) {
      setStatus((spec && spec.error) || "البيانات غير صالحة.", "error");
      return;
    }

    setBusy(true);
    setStatus("جاري رسم QR الفيكتور داخل إليستريتور...", "loading");

    var jobDir = path.join(os.tmpdir(), "qrbarcode_tools");
    fs.mkdirSync(jobDir, { recursive: true });
    var specPath = path.join(jobDir, "qr_" + Date.now() + ".json");
    fs.writeFileSync(specPath, JSON.stringify(spec), "utf8");

    callHost("drawVectorQR", {
      specJsonPath: specPath,
      sizeCm: readFloat("q-size-cm", 3.5, 0.5),
      colorMode: $("q-color-mode").value,
      customHex: $("q-custom-hex").value,
      layerName: "QR_Codes"
    }).then(function (res) {
      if (!res || !res.ok) throw new Error((res && res.error) || "فشل رسم QR Code.");
      setStatus("تم رسم QR فيكتور (" + res.shapeCount + " عنصر) في " + res.layerName + "!", "success");
      return refreshCanvas();
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      removeFileSafe(specPath);
      setBusy(false);
    });
  }

  function runDrawBarcodes() {
    if (state.busy) return;
    var fmt = $("b-format").value;
    var lines = ($("b-codes").value || "").split(/\r?\n/).map(function (s) { return s.trim(); }).filter(function (s) { return s.length > 0; });
    if (lines.length === 0) {
      setStatus("الرجاء إدخال كود باركود واحد على الأقل.", "error");
      return;
    }

    var specs = [];
    for (var i = 0; i < lines.length; i++) {
      var enc = Core.encodeBarcode(fmt, lines[i]);
      if (!enc.ok) {
        setStatus("السطر " + (i + 1) + " («" + lines[i] + "»): " + enc.error, "error");
        return;
      }
      specs.push(enc);
    }

    var dims = getBarcodeDimsCm();
    setBusy(true);
    setStatus("جاري رسم " + specs.length + " باركود فيكتور (" + dims.label + ")...", "loading");

    var jobDir = path.join(os.tmpdir(), "qrbarcode_tools");
    fs.mkdirSync(jobDir, { recursive: true });
    var jobPath = path.join(jobDir, "bc_" + Date.now() + ".json");
    fs.writeFileSync(jobPath, JSON.stringify({
      items: specs,
      widthCm: dims.wCm,
      heightCm: dims.hCm,
      showText: $("b-show-text").checked,
      addWhiteBg: $("b-white-bg").checked,
      colorMode: "k100",
      layerName: "Barcodes"
    }), "utf8");

    callHost("drawVectorBarcodes", { jobJsonPath: jobPath }).then(function (res) {
      if (!res || !res.ok) throw new Error((res && res.error) || "فشل رسم الباركود.");
      setStatus("تم رسم " + res.drawnCount + " باركود فيكتور (" + dims.label + ") بأرقام إنجليزية!", "success");
      return refreshCanvas();
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      removeFileSafe(jobPath);
      setBusy(false);
    });
  }

  function initTabs() {
    var tabBtns = document.querySelectorAll(".tab-btn");
    for (var i = 0; i < tabBtns.length; i++) {
      tabBtns[i].addEventListener("click", function () {
        var target = this.getAttribute("data-tab");
        for (var j = 0; j < tabBtns.length; j++) tabBtns[j].classList.toggle("active", tabBtns[j] === this);
        var panels = document.querySelectorAll(".tab-panel");
        for (var k = 0; k < panels.length; k++) panels[k].classList.toggle("active", panels[k].id === "tab-" + target);
        if (target === "barcode") updateBarcodePreview();
        else if (target === "video") updateVideoPreview();
        else updateQrPreview();
      });
    }
  }

  function initChips() {
    var chips = document.querySelectorAll(".chip[data-target]");
    for (var i = 0; i < chips.length; i++) {
      chips[i].addEventListener("click", function () {
        var targetId = this.getAttribute("data-target");
        var val = this.getAttribute("data-val");
        $(targetId).value = val;
        var siblings = document.querySelectorAll('.chip[data-target="' + targetId + '"]');
        for (var j = 0; j < siblings.length; j++) siblings[j].classList.toggle("active", siblings[j] === this);
      });
    }

    var bcChips = document.querySelectorAll(".bc-size-chip");
    for (var k = 0; k < bcChips.length; k++) {
      bcChips[k].addEventListener("click", function () {
        var bw = parseFloat(this.getAttribute("data-bw")) || 3.8;
        var bh = parseFloat(this.getAttribute("data-bh")) || 2.0;
        var unit = $("b-unit") ? $("b-unit").value : "cm";
        $("b-w-cm").value = unit === "mm" ? Math.round(bw * 10) : bw;
        $("b-h-cm").value = unit === "mm" ? Math.round(bh * 10) : bh;
        for (var m = 0; m < bcChips.length; m++) bcChips[m].classList.toggle("active", bcChips[m] === this);
        updateBarcodePreview();
      });
    }
  }

  function initBindings() {
    $("btn-refresh").addEventListener("click", refreshCanvas);

    var qrLiveIds = [
      "q-preset", "q-url", "q-wa-phone", "q-wa-msg", "q-wifi-ssid", "q-wifi-auth",
      "q-wifi-pass", "q-vc-name", "q-vc-phone", "q-vc-org", "q-vc-email", "q-loc",
      "q-raw-text", "q-dot-style", "q-ec", "q-color-mode", "q-custom-hex",
      "q-white-bg", "q-logo-cutout"
    ];
    for (var i = 0; i < qrLiveIds.length; i++) {
      $(qrLiveIds[i]).addEventListener("input", function () {
        syncConditionalPanels();
        updateQrPreview();
      });
      $(qrLiveIds[i]).addEventListener("change", function () {
        syncConditionalPanels();
        updateQrPreview();
      });
    }

    var bcLiveIds = ["b-format", "b-codes", "b-w-cm", "b-h-cm", "b-show-text", "b-white-bg"];
    for (var j = 0; j < bcLiveIds.length; j++) {
      $(bcLiveIds[j]).addEventListener("input", updateBarcodePreview);
      $(bcLiveIds[j]).addEventListener("change", updateBarcodePreview);
    }

    // Barcode Unit switcher (cm <-> mm) with live value & label conversion
    var prevBcUnit = $("b-unit") ? $("b-unit").value : "cm";
    if ($("b-unit")) {
      $("b-unit").addEventListener("change", function () {
        var nextUnit = this.value;
        if (nextUnit === prevBcUnit) return;
        var wEl = $("b-w-cm");
        var hEl = $("b-h-cm");
        var curW = parseFloat(wEl.value);
        var curH = parseFloat(hEl.value);
        if (nextUnit === "mm") {
          if (!isNaN(curW)) wEl.value = Math.round(curW * 10);
          if (!isNaN(curH)) hEl.value = Math.round(curH * 10);
          wEl.min = "5"; wEl.max = "1000"; wEl.step = "1";
          hEl.min = "5"; hEl.max = "1000"; hEl.step = "1";
          if ($("b-w-label")) $("b-w-label").textContent = "العرض (مم)";
          if ($("b-h-label")) $("b-h-label").textContent = "الطول / الارتفاع (مم)";
        } else {
          if (!isNaN(curW)) wEl.value = Number((curW / 10).toFixed(2));
          if (!isNaN(curH)) hEl.value = Number((curH / 10).toFixed(2));
          wEl.min = "0.5"; wEl.max = "100"; wEl.step = "0.1";
          hEl.min = "0.5"; hEl.max = "100"; hEl.step = "0.1";
          if ($("b-w-label")) $("b-w-label").textContent = "العرض (سم)";
          if ($("b-h-label")) $("b-h-label").textContent = "الطول / الارتفاع (سم)";
        }
        var chips = document.querySelectorAll(".bc-size-chip");
        for (var ci = 0; ci < chips.length; ci++) {
          var bw = parseFloat(chips[ci].getAttribute("data-bw")) || 3.8;
          var bh = parseFloat(chips[ci].getAttribute("data-bh")) || 2.0;
          chips[ci].textContent = nextUnit === "mm" ? (Math.round(bw * 10) + "×" + Math.round(bh * 10)) : (bw + "×" + bh);
        }
        prevBcUnit = nextUnit;
        updateBarcodePreview();
      });
    }

    var vidLiveIds = ["v-urls", "v-host", "v-dot-style", "v-color-mode", "v-custom-hex", "v-play-icon", "v-show-label", "v-white-bg"];
    for (var v = 0; v < vidLiveIds.length; v++) {
      $(vidLiveIds[v]).addEventListener("input", function () {
        syncConditionalPanels();
        updateVideoPreview();
      });
      $(vidLiveIds[v]).addEventListener("change", function () {
        syncConditionalPanels();
        updateVideoPreview();
      });
    }

    // Restore persisted Cloudinary settings if saved previously
    try {
      if (typeof localStorage !== "undefined") {
        var savedCloud = localStorage.getItem("qrbarcode_cloud_name");
        var savedPreset = localStorage.getItem("qrbarcode_cloud_preset");
        if (savedCloud) $("v-cloud-name").value = savedCloud;
        if (savedPreset) $("v-cloud-preset").value = savedPreset;
      }
    } catch (eLS) {}

    // Prevent browser navigation on missed drops anywhere in CEP panel
    window.addEventListener("dragover", function (e) { e.preventDefault(); });
    window.addEventListener("drop", function (e) { e.preventDefault(); });

    var dz = $("v-dropzone");
    dz.addEventListener("dragover", function (e) {
      e.preventDefault();
      e.stopPropagation();
      dz.classList.add("drag-over");
    });
    dz.addEventListener("dragleave", function () {
      dz.classList.remove("drag-over");
    });
    dz.addEventListener("drop", function (e) {
      e.preventDefault();
      e.stopPropagation();
      dz.classList.remove("drag-over");
      if (!state.busy && e.dataTransfer && e.dataTransfer.files) {
        addVideoFileList(e.dataTransfer.files);
      }
    });
    dz.addEventListener("click", function (e) {
      if (e.target && e.target.id === "btn-v-pick") return;
      if (!state.busy) openNativeVideoPicker();
    });
    $("btn-v-pick").addEventListener("click", function () {
      if (!state.busy) openNativeVideoPicker();
    });
    $("v-file-input").addEventListener("change", function () {
      if (this.files && this.files.length > 0) addVideoFileList(this.files);
      this.value = "";
    });
    $("btn-v-clear").addEventListener("click", function () {
      if (state.busy) return;
      state.videoFiles = [];
      renderVideoQueue();
      updateVideoPreview();
    });
    $("btn-v-copy-links").addEventListener("click", function () {
      var out = $("v-links-out");
      if (!out.value) return;
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        navigator.clipboard.writeText(out.value).then(function () {
          setStatus("تم نسخ روابط الفيديوهات إلى الحافظة.", "success");
        }).catch(function () {
          out.select();
          try { document.execCommand("copy"); } catch (eC) {}
          setStatus("تم نسخ روابط الفيديوهات.", "success");
        });
      } else {
        out.select();
        try { document.execCommand("copy"); } catch (eC2) {}
        setStatus("تم نسخ روابط الفيديوهات.", "success");
      }
    });

    $("btn-draw-qr").addEventListener("click", runDrawQR);
    $("btn-draw-video-qr").addEventListener("click", runDrawVideoQRs);
    $("btn-draw-barcode").addEventListener("click", runDrawBarcodes);

    window.addEventListener("focus", refreshCanvas);
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTabs();
    initChips();
    initBindings();
    syncConditionalPanels();
    updateQrPreview();
    updateVideoPreview();
    updateBarcodePreview();
    refreshCanvas();
  });
})();
