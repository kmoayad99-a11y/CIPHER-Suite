(function () {
  "use strict";

  var nodeRequire = (typeof require !== "undefined")
    ? require
    : (window.cep_node && typeof window.cep_node.require === "function" ? window.cep_node.require : null);

  var fs = nodeRequire ? nodeRequire("fs") : null;
  var path = nodeRequire ? nodeRequire("path") : null;
  var os = nodeRequire ? nodeRequire("os") : null;
  var childProcess = nodeRequire ? nodeRequire("child_process") : null;

  var state = {
    selInfo: null,
    aspectRatio: 1.0,
    busy: false,
    cachedPython: null,
    prevOffsetBeforeFillBlack: null,
    contourActionMode: "contour",
    hostLoaded: false,
    workerProc: null,
    workerReady: false,
    workerBuf: "",
    workerStderrTail: "",
    workerSeq: 1,
    workerPending: {},
    workerStartPromise: null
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
    var btns = document.querySelectorAll(".btn-primary, .btn-mini");
    for (var i = 0; i < btns.length; i++) {
      btns[i].disabled = busy;
    }
  }

  function isLinkLocked(btnId) {
    var btn = $(btnId);
    return btn ? btn.classList.contains("active") : false;
  }

  function toggleLinkButton(btnId, onLockFn) {
    var btn = $(btnId);
    if (!btn) return;
    var nowActive = !btn.classList.contains("active");
    btn.classList.toggle("active", nowActive);
    btn.setAttribute("aria-pressed", nowActive ? "true" : "false");
    if (nowActive && typeof onLockFn === "function") {
      onLockFn();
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
    var probe = 'try { if (typeof PrintShopHost === "undefined") { $.evalFile("' + hostPath + '"); } (typeof PrintShopHost !== "undefined") ? "ready" : "ERR:Host not defined"; } catch (e) { "ERR:" + e.message + (e.line ? " (line " + e.line + ")" : ""); }';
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
        callExpr = "PrintShopHost." + fnName + "()";
      } else {
        var encoded = encodeURIComponent(JSON.stringify(payloadObj));
        callExpr = 'PrintShopHost.' + fnName + '("' + encoded + '")';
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

  function buildPythonCandidates() {
    var local = process.env.LOCALAPPDATA || "";
    var prog = process.env.ProgramFiles || "C:\\Program Files";
    var raw = [];
    var vers = ["312", "311", "313", "310"];
    for (var i = 0; i < vers.length; i++) {
      if (local) raw.push(path.join(local, "Programs", "Python", "Python" + vers[i], "python.exe"));
      raw.push(path.join(prog, "Python" + vers[i], "python.exe"));
      raw.push("C:\\Python" + vers[i] + "\\python.exe");
    }
    raw.push("python", "py");
    var seen = {};
    var out = [];
    for (var j = 0; j < raw.length; j++) {
      var c = raw[j];
      if (!c) continue;
      var k = c.toLowerCase();
      if (seen[k]) continue;
      if (c.indexOf("\\") !== -1 && (!fs || !fs.existsSync(c))) continue;
      seen[k] = true;
      out.push(c);
    }
    return out;
  }

  function resolvePythonBin() {
    if (state.cachedPython) return Promise.resolve(state.cachedPython);
    var candidates = buildPythonCandidates();

    function probeAll(importCode) {
      function tryNext(idx) {
        if (idx >= candidates.length) return Promise.resolve(null);
        var bin = candidates[idx];
        return new Promise(function (resolve) {
          var args = bin === "py" ? ["-3", "-c", importCode] : ["-c", importCode];
          childProcess.execFile(bin, args, { windowsHide: true, timeout: 20000 }, function (err, stdout) {
            if (!err && stdout && stdout.indexOf("OK") !== -1) {
              resolve(bin);
            } else {
              resolve(tryNext(idx + 1));
            }
          });
        });
      }
      return tryNext(0);
    }

    // Prefer a Python that has full AI dependencies (rembg + onnxruntime) over a bare Python
    return probeAll("import PIL,cv2,numpy,skimage,scipy,rembg,onnxruntime;print('OK')").then(function (bin) {
      if (bin) {
        state.cachedPython = bin;
        return bin;
      }
      return probeAll("import PIL,cv2,numpy,skimage,scipy;print('OK')").then(function (fb) {
        if (fb) {
          state.cachedPython = fb;
          return fb;
        }
        throw new Error("تعذر العثور على Python 3 مع مكتبات Pillow/OpenCV/rembg.");
      });
    });
  }

  function resetWarmWorker(errMsg) {
    var pending = state.workerPending;
    state.workerPending = {};
    state.workerReady = false;
    state.workerStartPromise = null;
    if (state.workerProc) {
      try { state.workerProc.kill(); } catch (e) {}
      state.workerProc = null;
    }
    var keys = Object.keys(pending);
    for (var i = 0; i < keys.length; i++) {
      var slot = pending[keys[i]];
      if (slot && slot.timer) clearTimeout(slot.timer);
      var err = new Error(errMsg || "توقف محرك الذكاء الاصطناعي.");
      err._workerTransport = true;
      try { slot.reject(err); } catch (e2) {}
    }
  }

  function ensureWarmWorker() {
    if (state.workerProc && state.workerReady) {
      return Promise.resolve(state.workerProc);
    }
    if (state.workerStartPromise) {
      return state.workerStartPromise;
    }
    state.workerStartPromise = resolvePythonBin().then(function (pyBin) {
      return new Promise(function (resolve, reject) {
        var enginePath = path.join(getExtensionRoot(), "python", "image_engine.py");
        var args = [];
        if (pyBin === "py") args.push("-3");
        args.push("-u", enginePath, "--worker");

        var env = Object.assign({}, process.env, {
          PYTHONIOENCODING: "utf-8",
          PYTHONUNBUFFERED: "1",
          ORT_LOG_SEVERITY_LEVEL: "3"
        });
        var proc = childProcess.spawn(pyBin, args, { windowsHide: true, env: env, stdio: ["pipe", "pipe", "pipe"] });
        state.workerProc = proc;
        state.workerBuf = "";
        state.workerStderrTail = "";
        state.workerReady = false;

        var readyResolved = false;
        var readyTimer = setTimeout(function () {
          if (!readyResolved) {
            readyResolved = true;
            resetWarmWorker("انتهت مهلة تجهيز محرك الذكاء الاصطناعي.");
            var tErr = new Error("worker_timeout");
            tErr._workerTransport = true;
            reject(tErr);
          }
        }, 30000);

        // Drain stderr so C++/ONNX/rembg logs can never fill the Windows pipe buffer and deadlock
        if (proc.stderr) {
          proc.stderr.setEncoding("utf8");
          proc.stderr.on("data", function (chunk) {
            state.workerStderrTail = (state.workerStderrTail + chunk).slice(-2048);
          });
        }

        proc.stdout.setEncoding("utf8");
        proc.stdout.on("data", function (chunk) {
          state.workerBuf += chunk;
          var nlIdx;
          while ((nlIdx = state.workerBuf.indexOf("\n")) !== -1) {
            var line = state.workerBuf.slice(0, nlIdx).trim();
            state.workerBuf = state.workerBuf.slice(nlIdx + 1);
            if (!line) continue;
            var msg;
            try { msg = JSON.parse(line); } catch (eP) { continue; }
            if (msg.ready && !readyResolved) {
              readyResolved = true;
              clearTimeout(readyTimer);
              state.workerReady = true;
              resolve(proc);
              continue;
            }
            if (msg.id && state.workerPending[msg.id]) {
              var slot = state.workerPending[msg.id];
              delete state.workerPending[msg.id];
              if (slot.timer) clearTimeout(slot.timer);
              var resObj = msg.result || { ok: false, error: "استجابة فارغة من المحرك." };
              if (!resObj.ok) {
                slot.reject(new Error(resObj.error || "فشل معالجة الصورة."));
              } else {
                slot.resolve({ data: resObj, outPath: slot.outPath });
              }
            }
          }
        });

        proc.on("error", function (err) {
          clearTimeout(readyTimer);
          if (err && err.code === "ENOENT") state.cachedPython = null;
          resetWarmWorker(err.message);
          if (!readyResolved) {
            readyResolved = true;
            err._workerTransport = true;
            reject(err);
          }
        });

        proc.on("exit", function () {
          clearTimeout(readyTimer);
          if (state.workerProc === proc) {
            resetWarmWorker("انقطع الاتصال بمحرك المعالجة.");
          }
          if (!readyResolved) {
            readyResolved = true;
            var xErr = new Error("worker_exited");
            xErr._workerTransport = true;
            reject(xErr);
          }
        });
      });
    }).catch(function (err) {
      state.workerStartPromise = null;
      throw err;
    });
    return state.workerStartPromise;
  }

  function runPythonEngineOneShot(jobDir, configObj) {
    return resolvePythonBin().then(function (pyBin) {
      var enginePath = path.join(getExtensionRoot(), "python", "image_engine.py");
      var cfgPath = path.join(jobDir, "config.json");
      var outPath = path.join(jobDir, "result.json");

      fs.mkdirSync(jobDir, { recursive: true });
      fs.writeFileSync(cfgPath, JSON.stringify(configObj, null, 2), "utf8");

      var args = [];
      if (pyBin === "py") args.push("-3");
      args.push(enginePath, "--config", cfgPath, "--out", outPath);

      var env = Object.assign({}, process.env, {
        PYTHONIOENCODING: "utf-8",
        ORT_LOG_SEVERITY_LEVEL: "3"
      });

      return new Promise(function (resolve, reject) {
        childProcess.execFile(
          pyBin,
          args,
          { windowsHide: true, maxBuffer: 50 * 1024 * 1024, timeout: 240000, env: env },
          function (err, stdout, stderr) {
            if (fs.existsSync(outPath)) {
              try {
                var parsed = JSON.parse(fs.readFileSync(outPath, "utf8"));
                if (!parsed.ok) {
                  reject(new Error(parsed.error || "فشل معالجة الصورة."));
                  return;
                }
                resolve({ data: parsed, outPath: outPath });
                return;
              } catch (parseErr) {
                reject(new Error("تعذر قراءة مخرجات Python: " + parseErr.message));
                return;
              }
            }
            if (err) {
              reject(new Error((stderr || stdout || err.message || "خطأ في Python").trim()));
              return;
            }
            reject(new Error("لم يتم إنشاء ملف النتائج من Python."));
          }
        );
      });
    });
  }

  function runPythonEngine(jobDir, configObj) {
    fs.mkdirSync(jobDir, { recursive: true });
    var outPath = path.join(jobDir, "result.json");
    if (!childProcess || typeof childProcess.spawn !== "function") {
      return runPythonEngineOneShot(jobDir, configObj);
    }
    return ensureWarmWorker().then(function (proc) {
      return new Promise(function (resolve, reject) {
        var reqId = "r_" + (state.workerSeq++);
        var timer = setTimeout(function () {
          if (state.workerPending[reqId]) {
            delete state.workerPending[reqId];
            resetWarmWorker("انتهت مهلة معالجة الصورة — أُعيد تشغيل المحرك.");
            reject(new Error("انتهت مهلة معالجة الصورة (4 دقائق) — حاول مرة أخرى."));
          }
        }, 240000);
        state.workerPending[reqId] = { resolve: resolve, reject: reject, outPath: outPath, timer: timer };
        try {
          proc.stdin.write(JSON.stringify({ id: reqId, config: configObj, out_path: outPath }) + "\n");
        } catch (wErr) {
          clearTimeout(timer);
          delete state.workerPending[reqId];
          resetWarmWorker(wErr.message);
          wErr._workerTransport = true;
          reject(wErr);
        }
      });
    }).catch(function (err) {
      if (err && err._workerTransport) {
        return runPythonEngineOneShot(jobDir, configObj);
      }
      throw err;
    });
  }

  function createJobDir() {
    var root = path.join(os.tmpdir(), "printshop_tools");
    var jobDir = path.join(root, "job_" + Date.now() + "_" + Math.floor(Math.random() * 10000));
    fs.mkdirSync(jobDir, { recursive: true });
    return jobDir;
  }

  function cleanupDir(dirPath) {
    if (!dirPath || !fs) return;
    try {
      fs.rmSync(dirPath, { recursive: true, force: true });
    } catch (e) {}
  }

  // ---------- Selection Status & UI Sync ----------

  function refreshSelection() {
    return callHost("getSelectionInfo").then(function (info) {
      var selEl = $("selection-status");
      if (!info || !info.ok) {
        selEl.textContent = "تعذر قراءة التحديد";
        selEl.className = "sel-text";
        return info;
      }
      state.selInfo = info;
      if (!info.hasDoc) {
        selEl.textContent = "لا يوجد مستند مفتوح";
        selEl.className = "sel-text";
        $("btn-q-fix").classList.remove("needs-fix");
      } else if (!info.hasSelection) {
        selEl.textContent = info.docName + " — حدد عنصراً للبدء" + (info.inIsolationMode ? " ⚠ وضع العزل" : "");
        selEl.className = "sel-text";
        $("btn-q-fix").classList.remove("needs-fix");
      } else {
        selEl.textContent = "محدد: " + info.selectionCount + " عنصر (" + info.selWcm + " × " + info.selHcm + " سم)" + (info.inIsolationMode ? " ⚠ وضع العزل" : "");
        selEl.className = "sel-text has-sel";
        $("btn-q-fix").classList.toggle("needs-fix", Boolean(info.isDistorted));
        if (info.selWcm > 0 && info.selHcm > 0) {
          state.aspectRatio = info.selWcm / info.selHcm;
          if (document.activeElement !== $("q-w")) $("q-w").value = info.selWcm;
          if (document.activeElement !== $("q-h")) $("q-h").value = info.selHcm;
          if ($("i-size-mode").value === "current") {
            $("i-item-w").value = info.selWcm;
            $("i-item-h").value = info.selHcm;
          }
        }
      }
      updateImposePreview();
      return info;
    }).catch(function () {
      $("selection-status").textContent = "بانتظار إليستريتور...";
    });
  }

  function syncConditionalPanels() {
    var isBgOnly = (state.contourActionMode === "bg_only");
    var btnModeContour = $("c-mode-contour");
    var btnModeBgOnly = $("c-mode-bgonly");
    if (btnModeContour) btnModeContour.classList.toggle("active", !isBgOnly);
    if (btnModeBgOnly) btnModeBgOnly.classList.toggle("active", isBgOnly);

    var bgSel = $("c-bg-mode");
    if (bgSel) {
      var noneOpt = bgSel.querySelector('option[value="none"]');
      if (noneOpt) noneOpt.disabled = isBgOnly;
      if (isBgOnly && bgSel.value === "none") bgSel.value = "ai";
    }
    var cBgMode = bgSel ? bgSel.value : "ai";

    if ($("c-offset-wrap")) $("c-offset-wrap").classList.toggle("hidden", isBgOnly);
    if ($("c-contour-quick-checks")) $("c-contour-quick-checks").classList.toggle("hidden", isBgOnly || cBgMode === "none");
    if ($("c-adv-drawer")) $("c-adv-drawer").classList.toggle("hidden", isBgOnly);
    if ($("c-mode-hint")) {
      $("c-mode-hint").textContent = isBgOnly
        ? "يمسح الخلفية بدقة فائقة ويترك الصورة شفافة بدون رسم أي حدود (يدعم صورة أو عدة صور معاً)."
        : "ارسم خط قص فيكتور سلس حول الستيكر مع عزل تلقائي بالذكاء الاصطناعي.";
    }

    $("c-tolerance-wrap").classList.toggle("hidden", cBgMode !== "white");
    $("c-delete-bg-wrap").classList.toggle("hidden", cBgMode === "none");
    var fillBlack = $("c-fill-black") ? $("c-fill-black").checked : false;
    $("c-color").disabled = fillBlack;
    $("c-weight").disabled = fillBlack;
    if (isBgOnly) {
      $("btn-run-contour").textContent = "✨ مسح الخلفية فقط (بدون حدود)";
    } else {
      $("btn-run-contour").textContent = fillBlack ? "رسم قالب قص أسود مصمت" : "✂️ رسم حدود القص";
    }

    var sMode = $("s-output-mode").value;
    $("s-page-settings").classList.toggle("hidden", sMode === "layers_only");
    $("s-fit-page-wrap").classList.toggle("hidden", sMode === "layers_only" || $("s-page-preset").value === "auto_fit");
    $("s-custom-page-row").classList.toggle("hidden", sMode === "layers_only" || $("s-page-preset").value !== "custom");
    $("s-tolerance-wrap").classList.toggle("hidden", $("s-bg-mode").value !== "white");

    var gMode = $("i-grid-mode").value;
    var autoFitPerPage = (gMode === "pack_multi") && $("i-auto-fit-per-page") && $("i-auto-fit-per-page").checked;

    $("i-custom-sheet-row").classList.toggle("hidden", $("i-sheet-preset").value !== "custom");
    if ($("i-size-mode-wrap")) {
      $("i-size-mode-wrap").classList.toggle("hidden", autoFitPerPage);
    }
    $("i-custom-item-row").classList.toggle("hidden", autoFitPerPage || $("i-size-mode").value !== "custom");

    $("i-custom-grid-row").classList.toggle("hidden", gMode !== "custom_grid");
    $("i-fixed-count-row").classList.toggle("hidden", gMode !== "fixed_count");
    if ($("i-multi-pack-row")) {
      $("i-multi-pack-row").classList.toggle("hidden", gMode !== "pack_multi");
    }
    if ($("i-per-page-wrap")) {
      $("i-per-page-wrap").classList.toggle("hidden", !autoFitPerPage);
    }
    if ($("i-multi-fill-mode-wrap")) {
      $("i-multi-fill-mode-wrap").classList.toggle("hidden", autoFitPerPage);
    }
    if ($("i-copies-each-wrap") && $("i-multi-fill-mode")) {
      $("i-copies-each-wrap").classList.toggle("hidden", gMode !== "pack_multi" || (!autoFitPerPage && $("i-multi-fill-mode").value !== "copies_each"));
    }

    var cropsEnabled = $("i-enable-crops").checked;
    var cropStyle = $("i-crop-style").value;
    $("i-crop-options-box").classList.toggle("hidden", !cropsEnabled);
    $("i-mark-options-row").classList.toggle("hidden", !cropsEnabled || cropStyle === "plotter_reg");
    $("btn-run-impose").textContent = cropsEnabled ? "رصّ التصميم + رسم علامات القص" : "رصّ التصميم فقط (بدون خطوط قص)";
  }

  // ---------- Live Miniature SVG Preview for Tool 3 ----------

  function getPreviewSheetCm() {
    var preset = $("i-sheet-preset").value;
    if (preset === "A4_P") return [21.0, 29.7];
    if (preset === "A4_L") return [29.7, 21.0];
    if (preset === "SHEET_P") return [33.0, 48.3];
    if (preset === "SHEET_L") return [48.3, 33.0];
    if (preset === "A3_P") return [29.7, 42.0];
    if (preset === "A3_L") return [42.0, 29.7];
    if (preset === "SRA3_P") return [32.0, 45.0];
    if (preset === "SRA3_L") return [45.0, 32.0];
    if (preset === "current" && state.selInfo && state.selInfo.artboard) {
      return [state.selInfo.artboard.wCm || 21.0, state.selInfo.artboard.hCm || 29.7];
    }
    if (preset === "custom") {
      return [readFloat("i-sheet-w", 21, 2), readFloat("i-sheet-h", 29.7, 2)];
    }
    return [21.0, 29.7];
  }

  function getPreviewItemCm() {
    if ($("i-size-mode").value === "custom") {
      return [readFloat("i-item-w", 5, 0.5), readFloat("i-item-h", 5, 0.5)];
    }
    if (state.selInfo && state.selInfo.hasSelection && state.selInfo.selWcm > 0 && state.selInfo.selHcm > 0) {
      return [state.selInfo.selWcm, state.selInfo.selHcm];
    }
    return [8.5, 5.5];
  }

  function packPreviewMaxRects(pieces, availW, availH, gap, allowRotate, fastMode) {
    var binW = availW + gap, binH = availH + gap, eps = 0.005;
    for (var vi = 0; vi < pieces.length; vi++) {
      var vp = pieces[vi];
      if (!(vp.w <= availW + eps && vp.h <= availH + eps) && !(allowRotate && vp.h <= availW + eps && vp.w <= availH + eps)) {
        return { ok: false };
      }
    }
    function intersects(a, b) {
      return !(b.x >= a.x + a.w - 1e-4 || b.x + b.w <= a.x + 1e-4 || b.y >= a.y + a.h - 1e-4 || b.y + b.h <= a.y + 1e-4);
    }
    function contains(a, b) {
      return a.x >= b.x - 1e-4 && a.y >= b.y - 1e-4 && a.x + a.w <= b.x + b.w + 1e-4 && a.y + a.h <= b.y + b.h + 1e-4;
    }
    function splitFree(freeList, occ) {
      var next = [];
      for (var i = 0; i < freeList.length; i++) {
        var fr = freeList[i];
        if (!intersects(fr, occ)) { next.push(fr); continue; }
        if (occ.x > fr.x + 0.001) next.push({ x: fr.x, y: fr.y, w: occ.x - fr.x, h: fr.h });
        if (occ.x + occ.w < fr.x + fr.w - 0.001) next.push({ x: occ.x + occ.w, y: fr.y, w: (fr.x + fr.w) - (occ.x + occ.w), h: fr.h });
        if (occ.y > fr.y + 0.001) next.push({ x: fr.x, y: fr.y, w: fr.w, h: occ.y - fr.y });
        if (occ.y + occ.h < fr.y + fr.h - 0.001) next.push({ x: fr.x, y: occ.y + occ.h, w: fr.w, h: (fr.y + fr.h) - (occ.y + occ.h) });
      }
      var pruned = [];
      for (var a = 0; a < next.length; a++) {
        var sub = false;
        for (var b2 = 0; b2 < next.length; b2++) {
          if (a === b2) continue;
          if (contains(next[a], next[b2]) && (!contains(next[b2], next[a]) || b2 < a)) { sub = true; break; }
        }
        if (!sub) pruned.push(next[a]);
      }
      return pruned;
    }
    function runStrat(mode, fitRule, rotAllowed) {
      var sorted = pieces.slice(0);
      sorted.sort(function (a, b) {
        if (mode === 0) {
          var ad = (b.w * b.h) - (a.w * a.h);
          if (Math.abs(ad) > 0.02) return ad;
          var md = Math.max(b.w, b.h) - Math.max(a.w, a.h);
          if (Math.abs(md) > 0.02) return md;
          return a.unitIdx - b.unitIdx;
        }
        if (mode === 1) {
          var mD = Math.max(b.w, b.h) - Math.max(a.w, a.h);
          if (Math.abs(mD) > 0.02) return mD;
          var aD = (b.w * b.h) - (a.w * a.h);
          if (Math.abs(aD) > 0.02) return aD;
          return a.unitIdx - b.unitIdx;
        }
        if (mode === 2) {
          var pD = (b.w + b.h) - (a.w + a.h);
          if (Math.abs(pD) > 0.02) return pD;
          return a.unitIdx - b.unitIdx;
        }
        var hD = b.h - a.h;
        if (Math.abs(hD) > 0.02) return hD;
        var wD = b.w - a.w;
        if (Math.abs(wD) > 0.02) return wD;
        return a.unitIdx - b.unitIdx;
      });
      var sheets = [];
      function isBetter(cand, best) {
        if (!best) return true;
        if (fitRule === 0) {
          if (cand.ss < best.ss - 1e-4) return true;
          if (cand.ss > best.ss + 1e-4) return false;
          if (cand.ls < best.ls - 1e-4) return true;
          if (cand.ls > best.ls + 1e-4) return false;
        } else if (fitRule === 1) {
          if (cand.ls < best.ls - 1e-4) return true;
          if (cand.ls > best.ls + 1e-4) return false;
          if (cand.ss < best.ss - 1e-4) return true;
          if (cand.ss > best.ss + 1e-4) return false;
        } else if (fitRule === 2) {
          if (cand.af < best.af - 1e-3) return true;
          if (cand.af > best.af + 1e-3) return false;
          if (cand.ss < best.ss - 1e-4) return true;
          if (cand.ss > best.ss + 1e-4) return false;
        } else {
          var ct = cand.y + cand.h, bt = best.y + best.h;
          if (ct < bt - 1e-4) return true;
          if (ct > bt + 1e-4) return false;
          return cand.x < best.x - 1e-4;
        }
        if (cand.y < best.y - 1e-4) return true;
        if (cand.y > best.y + 1e-4) return false;
        return cand.x < best.x - 1e-4;
      }
      function tryPlace(sh, pc) {
        var best = null;
        for (var i = 0; i < sh.free.length; i++) {
          var fr = sh.free[i];
          var frArea = fr.w * fr.h;
          if (pc.w + gap <= fr.w + eps && pc.h + gap <= fr.h + eps) {
            var lh0 = Math.abs(fr.w - (pc.w + gap)), lv0 = Math.abs(fr.h - (pc.h + gap));
            var af0 = frArea - (pc.w + gap) * (pc.h + gap);
            var c0 = { x: fr.x, y: fr.y, w: pc.w, h: pc.h, rotated: false, ss: Math.min(lh0, lv0), ls: Math.max(lh0, lv0), af: af0 };
            if (isBetter(c0, best)) best = c0;
          }
          if (rotAllowed && Math.abs(pc.w - pc.h) > 0.05 && pc.h + gap <= fr.w + eps && pc.w + gap <= fr.h + eps) {
            var lh9 = Math.abs(fr.w - (pc.h + gap)), lv9 = Math.abs(fr.h - (pc.w + gap));
            var af9 = frArea - (pc.h + gap) * (pc.w + gap);
            var c9 = { x: fr.x, y: fr.y, w: pc.h, h: pc.w, rotated: true, ss: Math.min(lh9, lv9), ls: Math.max(lh9, lv9), af: af9 };
            if (isBetter(c9, best)) best = c9;
          }
        }
        if (!best) return false;
        sh.placed.push({ x: best.x, y: best.y, w: best.w, h: best.h, unitIdx: pc.unitIdx, rotated: best.rotated });
        sh.free = splitFree(sh.free, { x: best.x, y: best.y, w: best.w + gap, h: best.h + gap });
        return true;
      }
      for (var pi = 0; pi < sorted.length; pi++) {
        var pc = sorted[pi], placed = false;
        for (var si = 0; si < sheets.length; si++) {
          if (tryPlace(sheets[si], pc)) { placed = true; break; }
        }
        if (!placed) {
          var ns = { free: [{ x: 0, y: 0, w: binW, h: binH }], placed: [] };
          if (!tryPlace(ns, pc)) return null;
          sheets.push(ns);
        }
      }
      var areaScore = 0, rotCnt = 0;
      for (var s2 = 0; s2 < sheets.length; s2++) {
        var mw = 0, mh = 0;
        for (var p2 = 0; p2 < sheets[s2].placed.length; p2++) {
          var q = sheets[s2].placed[p2];
          if (q.x + q.w > mw) mw = q.x + q.w;
          if (q.y + q.h > mh) mh = q.y + q.h;
          if (q.rotated) rotCnt += 1;
        }
        areaScore += mw * mh;
      }
      return { sheets: sheets, score: areaScore, rotCnt: rotCnt };
    }
    var bestPack = null;
    var rotModes = allowRotate ? (fastMode ? [true] : [false, true]) : [false];
    var sortModes = fastMode ? [0, 1] : [0, 1, 2, 3];
    var fitRules = fastMode ? [0, 2, 3] : [0, 1, 2, 3];
    for (var rm = 0; rm < rotModes.length; rm++) {
      for (var mi = 0; mi < sortModes.length; mi++) {
        for (var fri = 0; fri < fitRules.length; fri++) {
          var cand = runStrat(sortModes[mi], fitRules[fri], rotModes[rm]);
          if (cand && (
            !bestPack ||
            cand.sheets.length < bestPack.sheets.length ||
            (cand.sheets.length === bestPack.sheets.length && cand.score < bestPack.score - 0.05) ||
            (cand.sheets.length === bestPack.sheets.length && Math.abs(cand.score - bestPack.score) <= 0.05 && cand.rotCnt < bestPack.rotCnt)
          )) {
            bestPack = cand;
          }
        }
      }
    }
    return bestPack ? { ok: true, sheets: bestPack.sheets } : { ok: false };
  }

  function packPreviewAutoFitPerPage(allPieces, perPageCount, availW, availH, gap, allowRotate) {
    if (!allPieces || allPieces.length === 0) return { ok: false };
    var perPage = Math.max(1, perPageCount || 4);

    function normBase(ow, oh) {
      var ar = Math.max(0.05, ow) / Math.max(0.05, oh);
      var bw = Math.sqrt(ar), bh = 1.0 / bw;
      if (bw > 1.65) { var kw = 1.65 / bw; bw *= kw; bh *= kw; }
      else if (bh > 1.65) { var kh = 1.65 / bh; bw *= kh; bh *= kh; }
      return { baseW: bw, baseH: bh };
    }
    var normed = [];
    for (var ni = 0; ni < allPieces.length; ni++) {
      var nb = normBase(allPieces[ni].w, allPieces[ni].h);
      normed.push({ w: allPieces[ni].w, h: allPieces[ni].h, baseW: nb.baseW, baseH: nb.baseH, unitIdx: allPieces[ni].unitIdx });
    }
    function buildScaled(chunk, sc) {
      var out = [];
      for (var i = 0; i < chunk.length; i++) {
        var p = chunk[i];
        var f = (p.baseW * sc) / p.w;
        out.push({ w: p.w * f, h: p.h * f, unitIdx: p.unitIdx });
      }
      return out;
    }
    function solveMax(chunk, rot, maxCap) {
      var sumA = 0, hi = 1e6;
      for (var i = 0; i < chunk.length; i++) {
        var p = chunk[i];
        sumA += p.baseW * p.baseH;
        var s0 = Math.min(availW / p.baseW, availH / p.baseH);
        var sm = rot ? Math.max(s0, Math.min(availW / p.baseH, availH / p.baseW)) : s0;
        if (sm < hi) hi = sm;
      }
      var hiA = Math.sqrt((availW * availH) / Math.max(1e-6, sumA));
      if (hiA < hi) hi = hiA;
      if (maxCap && maxCap > 0 && maxCap < hi) hi = maxCap;
      if (hi <= 0.02) return null;
      var lo = 0.02, bestS = 0;
      var top = packPreviewMaxRects(buildScaled(chunk, hi), availW, availH, gap, rot, true);
      if (top.ok && top.sheets.length === 1) {
        bestS = hi;
      } else {
        for (var it = 0; it < 14; it++) {
          var mid = (lo + hi) * 0.5;
          var r = packPreviewMaxRects(buildScaled(chunk, mid), availW, availH, gap, rot, true);
          if (r.ok && r.sheets.length === 1) { bestS = mid; lo = mid; }
          else { hi = mid; }
        }
      }
      if (bestS <= 0) return null;
      var safeS = bestS * 0.998;
      var pol = packPreviewMaxRects(buildScaled(chunk, safeS), availW, availH, gap, rot, false);
      if (!pol.ok || pol.sheets.length !== 1) pol = packPreviewMaxRects(buildScaled(chunk, bestS * 0.99), availW, availH, gap, rot, false);
      if (!pol.ok || pol.sheets.length !== 1) return null;
      return { scale: safeS, sheet: pol.sheets[0] };
    }
    function fitChunk(chunk, maxCap) {
      var nr = solveMax(chunk, false, maxCap);
      if (!allowRotate) return nr;
      var wr = solveMax(chunk, true, maxCap);
      if (wr && (!nr || wr.scale > nr.scale * 1.05)) return wr;
      return nr || wr;
    }

    // For live SVG preview, only need full layout of Sheet 1 + exact page count!
    var numSheets = Math.ceil(normed.length / perPage);
    var firstChunk = normed.slice(0, Math.min(perPage, normed.length));
    var firstFit;
    if (firstChunk.length === perPage) {
      firstFit = fitChunk(firstChunk, 0);
    } else {
      var vChunk = [];
      for (var vk = 0; vk < perPage; vk++) vChunk.push(firstChunk[vk % firstChunk.length]);
      var vFit = fitChunk(vChunk, 0);
      firstFit = fitChunk(firstChunk, vFit ? vFit.scale : 0);
    }
    if (!firstFit || !firstFit.sheet) return { ok: false };
    var fakeSheets = [firstFit.sheet];
    for (var s = 1; s < numSheets; s++) fakeSheets.push({ placed: [] });
    return { ok: true, sheets: fakeSheets };
  }

  function detectPreviewPlotterTemplate(sheetW, sheetH) {
    var s = Math.min(sheetW, sheetH), l = Math.max(sheetW, sheetH);
    if (Math.abs(s - 21.0) <= 1.5 && Math.abs(l - 29.7) <= 1.5) return "A4";
    if (Math.abs(s - 33.0) <= 1.8 && Math.abs(l - 48.3) <= 2.2) return "SHEET";
    return "CUSTOM";
  }

  function appendPlotterPreviewSvg(parts, sx0, sy0, swPx, shPx, scale) {
    var ins = Math.max(3.5, Math.min(10, 1.0 * scale));
    var arm = Math.max(4.5, Math.min(14, 1.4 * scale));
    var lX = sx0 + ins, rX = sx0 + swPx - ins;
    var tY = sy0 + ins, bY = sy0 + shPx - ins;
    // 4 corner L-marks (matching A4 die cut & sheet die cut templates)
    parts.push('<polyline points="' + lX.toFixed(2) + ',' + (tY + arm).toFixed(2) + ' ' + lX.toFixed(2) + ',' + tY.toFixed(2) + ' ' + (lX + arm).toFixed(2) + ',' + tY.toFixed(2) + '" fill="none" stroke="#111827" stroke-width="1.1" />');
    parts.push('<polyline points="' + (rX - arm).toFixed(2) + ',' + tY.toFixed(2) + ' ' + rX.toFixed(2) + ',' + tY.toFixed(2) + ' ' + rX.toFixed(2) + ',' + (tY + arm).toFixed(2) + '" fill="none" stroke="#111827" stroke-width="1.1" />');
    parts.push('<polyline points="' + lX.toFixed(2) + ',' + (bY - arm).toFixed(2) + ' ' + lX.toFixed(2) + ',' + bY.toFixed(2) + ' ' + (lX + arm).toFixed(2) + ',' + bY.toFixed(2) + '" fill="none" stroke="#111827" stroke-width="1.1" />');
    parts.push('<polyline points="' + (rX - arm).toFixed(2) + ',' + bY.toFixed(2) + ' ' + rX.toFixed(2) + ',' + bY.toFixed(2) + ' ' + rX.toFixed(2) + ',' + (bY - arm).toFixed(2) + '" fill="none" stroke="#111827" stroke-width="1.1" />');
    // 2 bottom-right optical sensor orientation dashes
    parts.push('<line x1="' + (rX - arm - 4.2).toFixed(2) + '" y1="' + bY.toFixed(2) + '" x2="' + (rX - arm - 2.9).toFixed(2) + '" y2="' + bY.toFixed(2) + '" stroke="#111827" stroke-width="1.1" />');
    parts.push('<line x1="' + (rX - arm - 2.2).toFixed(2) + '" y1="' + bY.toFixed(2) + '" x2="' + (rX - arm - 0.9).toFixed(2) + '" y2="' + bY.toFixed(2) + '" stroke="#111827" stroke-width="1.1" />');
  }

  function updateImposePreview() {
    var svg = $("impose-preview-svg");
    var summaryEl = $("impose-preview-summary");
    if (!svg || !summaryEl) return;

    var sheet = getPreviewSheetCm();
    var sheetW = sheet[0], sheetH = sheet[1];
    var marginCm = readFloat("i-margin", 0, 0) / 10.0;
    var gapCm = readFloat("i-gap", 0, 0) / 10.0;
    var gridMode = $("i-grid-mode").value;
    var autoRot = $("i-auto-rotate").checked;
    var cropStyle = $("i-enable-crops").checked ? $("i-crop-style").value : "none";
    var plotterTpl = (cropStyle === "plotter_reg") ? detectPreviewPlotterTemplate(sheetW, sheetH) : "";
    if (cropStyle === "plotter_reg") {
      marginCm = Math.max(marginCm, 1.3);
    }

    var availW = Math.max(0.5, sheetW - 2 * marginCm);
    var availH = Math.max(0.5, sheetH - 2 * marginCm);

    var vw = 220, vh = 170, pad = 12;
    var scale = Math.min((vw - 2 * pad) / sheetW, (vh - 2 * pad) / sheetH);
    var swPx = sheetW * scale;
    var shPx = sheetH * scale;
    var sx0 = (vw - swPx) / 2;
    var sy0 = (vh - shPx) / 2;

    if (gridMode === "pack_multi") {
      var clusterOn = $("i-cluster-overlap") ? $("i-cluster-overlap").checked : true;
      var rawBoxes = [];
      if (state.selInfo && state.selInfo.hasSelection) {
        var srcList = clusterOn ? (state.selInfo.itemBoxes || []) : (state.selInfo.rawItemBoxes || []);
        for (var bi = 0; bi < srcList.length; bi++) {
          if (srcList[bi].wCm > 0 && srcList[bi].hCm > 0) {
            rawBoxes.push({ w: srcList[bi].wCm, h: srcList[bi].hCm, unitIdx: bi });
          }
        }
      }
      if (rawBoxes.length === 0) {
        rawBoxes = [
          { w: 6.0, h: 6.0, unitIdx: 0 },
          { w: 5.0, h: 8.0, unitIdx: 1 },
          { w: 8.0, h: 5.0, unitIdx: 2 },
          { w: 6.0, h: 6.0, unitIdx: 3 },
          { w: 4.5, h: 7.0, unitIdx: 4 },
          { w: 7.5, h: 4.5, unitIdx: 5 }
        ];
      }
      var autoFitPerPage = $("i-auto-fit-per-page") ? $("i-auto-fit-per-page").checked : false;
      var perPageCount = readInt("i-per-page-count", 4, 1);
      var sizeMode = $("i-size-mode").value;
      var lockAspect = isLinkLocked("i-link-aspect");
      var customW = readFloat("i-item-w", 5, 0.5);
      var customH = readFloat("i-item-h", 5, 0.5);
      var units = [];
      var totalArea = 0;
      for (var ui = 0; ui < rawBoxes.length; ui++) {
        var uw = rawBoxes[ui].w, uh = rawBoxes[ui].h;
        if (!autoFitPerPage && sizeMode === "custom") {
          if (lockAspect) {
            var fs = Math.min(customW / uw, customH / uh);
            uw = uw * fs; uh = uh * fs;
          } else {
            uw = customW; uh = customH;
          }
        }
        units.push({ w: uw, h: uh, unitIdx: ui });
        totalArea += uw * uh;
      }

      var fillMode = $("i-multi-fill-mode") ? $("i-multi-fill-mode").value : "copies_each";
      var copiesEach = readInt("i-copies-each", 1, 1);
      function mkList(rounds) {
        var arr = [];
        for (var r = 0; r < rounds; r++) {
          for (var j = 0; j < units.length; j++) arr.push(units[j]);
        }
        return arr;
      }
      var packed = null;
      if (autoFitPerPage) {
        packed = packPreviewAutoFitPerPage(mkList(Math.min(copiesEach, 40)), perPageCount, availW, availH, gapCm, autoRot);
        if (!packed.ok) {
          summaryEl.textContent = "تعذر ضبط المقاسات";
          svg.innerHTML = '<text x="110" y="88" text-anchor="middle" fill="#fca5a5" font-size="11">قلّل العدد أو الهوامش</text>';
          return;
        }
      } else if (fillMode === "fill_sheet") {
        var one = packPreviewMaxRects(mkList(1), availW, availH, gapCm, autoRot);
        if (!one.ok) {
          summaryEl.textContent = "المقاس لا يسع الورقة";
          svg.innerHTML = '<text x="110" y="88" text-anchor="middle" fill="#fca5a5" font-size="11">أحد الستيكرات أكبر من الورقة</text>';
          return;
        }
        if (one.sheets.length > 1) {
          packed = one;
          copiesEach = 1;
        } else {
          var hi = Math.min(80, Math.max(2, Math.floor((availW * availH) / Math.max(0.1, totalArea)) + 2));
          var lo = 1, bestP = one, bestR = 1;
          while (lo <= hi) {
            var mid = Math.floor((lo + hi) / 2);
            var pr = packPreviewMaxRects(mkList(mid), availW, availH, gapCm, autoRot);
            if (pr.ok && pr.sheets.length === 1) { bestP = pr; bestR = mid; lo = mid + 1; }
            else { hi = mid - 1; }
          }
          packed = bestP;
          copiesEach = bestR;
        }
      } else {
        packed = packPreviewMaxRects(mkList(Math.min(copiesEach, 40)), availW, availH, gapCm, autoRot);
        if (!packed.ok) {
          summaryEl.textContent = "المقاس لا يسع الورقة";
          svg.innerHTML = '<text x="110" y="88" text-anchor="middle" fill="#fca5a5" font-size="11">أحد الستيكرات أكبر من الورقة</text>';
          return;
        }
      }

      var totalPlaced = units.length * copiesEach;
      var numSh = packed.sheets.length;
      var metaTxt;
      if (autoFitPerPage) {
        metaTxt = perPageCount + " ستيكر/صفحة • " + totalPlaced + " قطعة";
      } else {
        metaTxt = units.length + " ستيكر × " + copiesEach + " (" + totalPlaced + " قطعة";
      }
      if (numSh > 1) metaTxt += " • " + numSh + " ورقات";
      if (!autoFitPerPage) metaTxt += ")";
      if (plotterTpl) metaTxt += " • قالب " + (plotterTpl === "CUSTOM" ? "مخصص" : plotterTpl);
      summaryEl.textContent = metaTxt;

      var firstPlaced = packed.sheets[0].placed;
      var usedW = 0, usedH = 0;
      for (var k0 = 0; k0 < firstPlaced.length; k0++) {
        if (firstPlaced[k0].x + firstPlaced[k0].w > usedW) usedW = firstPlaced[k0].x + firstPlaced[k0].w;
        if (firstPlaced[k0].y + firstPlaced[k0].h > usedH) usedH = firstPlaced[k0].y + firstPlaced[k0].h;
      }
      var gx0 = sx0 + (swPx - usedW * scale) / 2;
      var gy0 = sy0 + (shPx - usedH * scale) / 2;

      var palette = ["#dbeafe", "#fce7f3", "#dcfce7", "#fef3c7", "#ede9fe", "#ffedd5", "#cffafe", "#f3e8ff"];
      var mParts = [];
      mParts.push('<rect x="' + sx0.toFixed(1) + '" y="' + sy0.toFixed(1) + '" width="' + swPx.toFixed(1) + '" height="' + shPx.toFixed(1) + '" fill="#f8fafc" rx="2" />');
      var mXs = [], mYs = [];
      function pushUniqM(arr, v) {
        for (var ii = 0; ii < arr.length; ii++) { if (Math.abs(arr[ii] - v) < 0.25) return; }
        arr.push(v);
      }
      for (var k1 = 0; k1 < firstPlaced.length; k1++) {
        var pl = firstPlaced[k1];
        var px = gx0 + pl.x * scale, py = gy0 + pl.y * scale;
        var pw = Math.max(1.5, pl.w * scale), ph = Math.max(1.5, pl.h * scale);
        var col = palette[pl.unitIdx % palette.length];
        mParts.push('<rect x="' + px.toFixed(2) + '" y="' + py.toFixed(2) + '" width="' + pw.toFixed(2) + '" height="' + ph.toFixed(2) + '" fill="' + col + '" stroke="#94a3b8" stroke-width="0.6" />');
        pushUniqM(mXs, px); pushUniqM(mXs, px + pw);
        pushUniqM(mYs, py); pushUniqM(mYs, py + ph);
        if (cropStyle === "per_item") {
          var tO = 1.8, tL = 3.5;
          mParts.push('<line x1="' + (px - tO) + '" y1="' + py + '" x2="' + (px - tO - tL) + '" y2="' + py + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + px + '" y1="' + (py - tO) + '" x2="' + px + '" y2="' + (py - tO - tL) + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + (px + pw + tO) + '" y1="' + py + '" x2="' + (px + pw + tO + tL) + '" y2="' + py + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + (px + pw) + '" y1="' + (py - tO) + '" x2="' + (px + pw) + '" y2="' + (py - tO - tL) + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + (px - tO) + '" y1="' + (py + ph) + '" x2="' + (px - tO - tL) + '" y2="' + (py + ph) + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + px + '" y1="' + (py + ph + tO) + '" x2="' + px + '" y2="' + (py + ph + tO + tL) + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + (px + pw + tO) + '" y1="' + (py + ph) + '" x2="' + (px + pw + tO + tL) + '" y2="' + (py + ph) + '" stroke="#111827" stroke-width="0.7" />');
          mParts.push('<line x1="' + (px + pw) + '" y1="' + (py + ph + tO) + '" x2="' + (px + pw) + '" y2="' + (py + ph + tO + tL) + '" stroke="#111827" stroke-width="0.7" />');
        }
      }
      if (cropStyle === "guillotine" && mXs.length > 0 && mYs.length > 0) {
        var mnX = Math.min.apply(null, mXs), mxX = Math.max.apply(null, mXs);
        var mnY = Math.min.apply(null, mYs), mxY = Math.max.apply(null, mYs);
        var mOff = 2.0, mLen = 4.5;
        for (var xi2 = 0; xi2 < mXs.length; xi2++) {
          var tx2 = mXs[xi2].toFixed(2);
          mParts.push('<line x1="' + tx2 + '" y1="' + (mnY - mOff).toFixed(2) + '" x2="' + tx2 + '" y2="' + (mnY - mOff - mLen).toFixed(2) + '" stroke="#111827" stroke-width="0.8" />');
          mParts.push('<line x1="' + tx2 + '" y1="' + (mxY + mOff).toFixed(2) + '" x2="' + tx2 + '" y2="' + (mxY + mOff + mLen).toFixed(2) + '" stroke="#111827" stroke-width="0.8" />');
        }
        for (var yi2 = 0; yi2 < mYs.length; yi2++) {
          var ty2 = mYs[yi2].toFixed(2);
          mParts.push('<line x1="' + (mnX - mOff).toFixed(2) + '" y1="' + ty2 + '" x2="' + (mnX - mOff - mLen).toFixed(2) + '" y2="' + ty2 + '" stroke="#111827" stroke-width="0.8" />');
          mParts.push('<line x1="' + (mxX + mOff).toFixed(2) + '" y1="' + ty2 + '" x2="' + (mxX + mOff + mLen).toFixed(2) + '" y2="' + ty2 + '" stroke="#111827" stroke-width="0.8" />');
        }
      } else if (cropStyle === "plotter_reg") {
        appendPlotterPreviewSvg(mParts, sx0, sy0, swPx, shPx, scale);
      }
      svg.innerHTML = mParts.join("");
      return;
    }

    var item = getPreviewItemCm();
    var itemW = item[0], itemH = item[1];

    function fit1D(dim, avail, gap) {
      if (dim <= 0 || dim > avail + 0.005) return 0;
      return Math.floor((avail + gap + 0.005) / (dim + gap));
    }

    var cols = 1, rows = 1, rotated = false, onSheet = 1, sheets = 1;
    if (gridMode === "custom_grid") {
      cols = readInt("i-cols", 1, 1);
      rows = readInt("i-rows", 1, 1);
      onSheet = cols * rows;
    } else {
      var c0 = fit1D(itemW, availW, gapCm), r0 = fit1D(itemH, availH, gapCm);
      var n0 = c0 * r0;
      cols = c0; rows = r0;
      if (autoRot) {
        var c90 = fit1D(itemH, availW, gapCm), r90 = fit1D(itemW, availH, gapCm);
        if (c90 * r90 > n0) {
          cols = c90; rows = r90; rotated = true;
        }
      }
      var perSheet = Math.max(0, cols * rows);
      if (gridMode === "fixed_count" && perSheet > 0) {
        var req = readInt("i-fixed-count", 1, 1);
        sheets = Math.ceil(req / perSheet);
        onSheet = Math.min(perSheet, req);
      } else {
        onSheet = perSheet;
      }
    }

    var cellW = rotated ? itemH : itemW;
    var cellH = rotated ? itemW : itemH;

    if (cols < 1 || rows < 1) {
      summaryEl.textContent = "المقاس لا يسع الورقة";
      svg.innerHTML = '<text x="110" y="88" text-anchor="middle" fill="#fca5a5" font-size="11">المقاس أكبر من الورقة</text>';
      return;
    }

    var meta = cols + " × " + rows + " (" + onSheet + " قطعة";
    if (sheets > 1) meta += " × " + sheets + " ورقات";
    meta += ")";
    if (rotated) meta += " ↻90°";
    if (plotterTpl) meta += " • قالب " + (plotterTpl === "CUSTOM" ? "مخصص" : plotterTpl);
    summaryEl.textContent = meta;

    var parts = [];
    parts.push('<rect x="' + sx0.toFixed(1) + '" y="' + sy0.toFixed(1) + '" width="' + swPx.toFixed(1) + '" height="' + shPx.toFixed(1) + '" fill="#f8fafc" rx="2" />');

    var gridW = cols * cellW + (cols - 1) * gapCm;
    var gridH = rows * cellH + (rows - 1) * gapCm;
    var gx0 = sx0 + (swPx - gridW * scale) / 2;
    var gy0 = sy0 + (shPx - gridH * scale) / 2;
    var cwPx = cellW * scale;
    var chPx = cellH * scale;
    var gapPx = gapCm * scale;

    var xsSet = [];
    var ysSet = [];
    function pushUnique(arr, v) {
      for (var i = 0; i < arr.length; i++) {
        if (Math.abs(arr[i] - v) < 0.25) return;
      }
      arr.push(v);
    }

    var drawn = 0;
    for (var r = 0; r < rows; r++) {
      for (var c = 0; c < cols; c++) {
        if (drawn >= onSheet) break;
        var x = gx0 + c * (cwPx + gapPx);
        var y = gy0 + r * (chPx + gapPx);
        parts.push('<rect x="' + x.toFixed(2) + '" y="' + y.toFixed(2) + '" width="' + Math.max(1.5, cwPx).toFixed(2) + '" height="' + Math.max(1.5, chPx).toFixed(2) + '" fill="#e7ded8" stroke="#cbd5e1" stroke-width="0.6" />');
        pushUnique(xsSet, x);
        pushUnique(xsSet, x + cwPx);
        pushUnique(ysSet, y);
        pushUnique(ysSet, y + chPx);
        if (cropStyle === "per_item") {
          var tOff = 2, tLen = 4;
          parts.push('<line x1="' + (x - tOff) + '" y1="' + y + '" x2="' + (x - tOff - tLen) + '" y2="' + y + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + x + '" y1="' + (y - tOff) + '" x2="' + x + '" y2="' + (y - tOff - tLen) + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + (x + cwPx + tOff) + '" y1="' + y + '" x2="' + (x + cwPx + tOff + tLen) + '" y2="' + y + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + (x + cwPx) + '" y1="' + (y - tOff) + '" x2="' + (x + cwPx) + '" y2="' + (y - tOff - tLen) + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + (x - tOff) + '" y1="' + (y + chPx) + '" x2="' + (x - tOff - tLen) + '" y2="' + (y + chPx) + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + x + '" y1="' + (y + chPx + tOff) + '" x2="' + x + '" y2="' + (y + chPx + tOff + tLen) + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + (x + cwPx + tOff) + '" y1="' + (y + chPx) + '" x2="' + (x + cwPx + tOff + tLen) + '" y2="' + (y + chPx) + '" stroke="#111827" stroke-width="0.8" />');
          parts.push('<line x1="' + (x + cwPx) + '" y1="' + (y + chPx + tOff) + '" x2="' + (x + cwPx) + '" y2="' + (y + chPx + tOff + tLen) + '" stroke="#111827" stroke-width="0.8" />');
        }
        drawn += 1;
      }
    }

    if (cropStyle === "guillotine" && xsSet.length > 0 && ysSet.length > 0) {
      var minX = Math.min.apply(null, xsSet);
      var maxX = Math.max.apply(null, xsSet);
      var minY = Math.min.apply(null, ysSet);
      var maxY = Math.max.apply(null, ysSet);
      var markOffVal = readFloat("i-mark-off", 2, 0);
      var markLenVal = readFloat("i-mark-len", 5, 1);
      var off = markOffVal === 0 ? 0 : Math.max(1.2, Math.min(5, markOffVal * 0.1 * scale));
      var len = Math.max(3.5, Math.min(9, markLenVal * 0.1 * scale));

      for (var xi = 0; xi < xsSet.length; xi++) {
        var tx = xsSet[xi].toFixed(2);
        parts.push('<line x1="' + tx + '" y1="' + (minY - off).toFixed(2) + '" x2="' + tx + '" y2="' + (minY - off - len).toFixed(2) + '" stroke="#111827" stroke-width="0.9" />');
        parts.push('<line x1="' + tx + '" y1="' + (maxY + off).toFixed(2) + '" x2="' + tx + '" y2="' + (maxY + off + len).toFixed(2) + '" stroke="#111827" stroke-width="0.9" />');
      }
      for (var yi = 0; yi < ysSet.length; yi++) {
        var ty = ysSet[yi].toFixed(2);
        parts.push('<line x1="' + (minX - off).toFixed(2) + '" y1="' + ty + '" x2="' + (minX - off - len).toFixed(2) + '" y2="' + ty + '" stroke="#111827" stroke-width="0.9" />');
        parts.push('<line x1="' + (maxX + off).toFixed(2) + '" y1="' + ty + '" x2="' + (maxX + off + len).toFixed(2) + '" y2="' + ty + '" stroke="#111827" stroke-width="0.9" />');
      }
    } else if (cropStyle === "plotter_reg") {
      appendPlotterPreviewSvg(parts, sx0, sy0, swPx, shPx, scale);
    }

    svg.innerHTML = parts.join("");
  }

  // ---------- Tool Runners ----------

  function runRemoveBgOnly() {
    if (state.busy) return;
    setBusy(true);
    setStatus("جاري فحص الصور المحددة...", "loading");

    var bgMode = $("c-bg-mode").value;
    if (bgMode === "none") bgMode = "ai";
    var bgTolerance = readInt("c-tolerance", 16, 1);

    refreshSelection().then(function (info) {
      if (!info || !info.ok || !info.hasDoc || !info.hasSelection) {
        throw new Error("الرجاء تحديد صورة أو عدة صور في إليستريتور أولاً.");
      }

      var batchDir = createJobDir();
      setStatus("جاري تجهيز الصور المحددة لمسح الخلفية...", "loading");

      return callHost("exportSelectionBatchForAnalysis", {
        mode: "contour",
        perItem: true,
        clusterOverlap: false,
        layerName: "CutContour",
        offsetMm: 0,
        maxPx: 1800,
        tempDir: batchDir
      }).then(function (batchExp) {
        if (!batchExp || !batchExp.ok || !batchExp.exports || batchExp.exports.length === 0) {
          throw new Error((batchExp && batchExp.error) || "فشل تصدير الصور للمعالجة.");
        }

        var rasterExports = batchExp.exports.filter(function (e) {
          return !e.isPureVector && e.singleItemIndex >= 0;
        });
        if (rasterExports.length === 0) {
          throw new Error("العنصر المحدد هو فيكتور وليس صورة — حدد صورة (PNG/JPG) لمسح خلفيتها.");
        }

        var cutoutTasks = [];
        var chain = Promise.resolve();
        var lastEngine = "";

        rasterExports.forEach(function (exp, step) {
          chain = chain.then(function () {
            var itemJobDir = path.join(batchDir, "bg_" + step);
            var label = rasterExports.length > 1 ? (" (" + (step + 1) + "/" + rasterExports.length + ")") : "";
            var loadingMsg = (bgMode === "ai_hd")
              ? ("جاري مسح الخلفية بدقة مزدوجة (BiRefNet + BRIA)" + label + "...")
              : (bgMode === "ai"
                ? ("جاري مسح الخلفية بالذكاء الاصطناعي (BiRefNet)" + label + "...")
                : ("جاري إزالة الخلفية السادة" + label + "..."));
            setStatus(loadingMsg, "loading");

            var pyCfg = {
              mode: "remove_bg",
              image_path: exp.pngPath,
              bg_mode: bgMode,
              bg_tolerance: bgTolerance,
              matrix_angle_deg: Number(exp.matrixAngleDeg) || 0,
              save_cutout_path: path.join(itemJobDir, "cutout.png"),
              trim_to_subject: true
            };
            return runPythonEngine(itemJobDir, pyCfg).then(function (pyRes) {
              lastEngine = pyRes.data.bg_engine || lastEngine;
              if (pyRes.data.cutout_path && fs.existsSync(pyRes.data.cutout_path)) {
                cutoutTasks.push({
                  itemIndex: exp.singleItemIndex,
                  cutoutPath: pyRes.data.cutout_path,
                  bounds: exp.bounds,
                  cutoutNormBounds: pyRes.data.cutout_norm_bounds || null
                });
              }
            });
          });
        });

        var replacedCount = 0;
        return chain.then(function () {
          if (cutoutTasks.length === 0) {
            throw new Error("لم يتم إنتاج صورة مفرغة صالحة.");
          }
          cutoutTasks.sort(function (a, b) { return b.itemIndex - a.itemIndex; });
          var repChain = Promise.resolve();
          cutoutTasks.forEach(function (task, rStep) {
            repChain = repChain.then(function () {
              setStatus("جاري وضع الصورة بدون خلفية (" + (rStep + 1) + "/" + cutoutTasks.length + ")...", "loading");
              return callHost("replaceItemWithCutout", {
                itemIndex: task.itemIndex,
                cutoutPath: task.cutoutPath,
                bounds: task.bounds,
                cutoutNormBounds: task.cutoutNormBounds,
                selectAfter: (cutoutTasks.length === 1)
              }).then(function (repRes) {
                if (!repRes || !repRes.ok) {
                  throw new Error((repRes && repRes.error) || "فشل استبدال الصورة بدون خلفية.");
                }
                if (!repRes.skipped) replacedCount += 1;
              });
            });
          });
          return repChain;
        }).then(function () {
          return refreshSelection();
        }).then(function () {
          var engTag = lastEngine ? (" [" + lastEngine.replace("rembg:", "") + "]") : "";
          var fbWarn = (lastEngine === "grabcut")
            ? " — ⚠ تنبيه: تعذر تشغيل نموذج AI واستُخدم العزل الاحتياطي"
            : "";
          setStatus(
            "تم مسح الخلفية بنجاح لـ " + replacedCount + (replacedCount === 1 ? " صورة" : " صور") + " بدون رسم حدود!" + engTag + fbWarn,
            lastEngine === "grabcut" ? "error" : "success"
          );
        });
      }).finally(function () {
        cleanupDir(batchDir);
      });
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function runContour() {
    if (state.contourActionMode === "bg_only") {
      return runRemoveBgOnly();
    }
    if (state.busy) return;
    setBusy(true);
    setStatus("جاري فحص التحديد...", "loading");

    var offsetMm = readFloat("c-offset", 2.0);
    var smoothness = readInt("c-smoothness", 3, 0);
    var bgTolerance = readInt("c-tolerance", 16, 1);
    var bgMode = $("c-bg-mode").value;
    var multiMode = $("c-multi-mode").value || "separate";
    var mergeShapes = (multiMode !== "separate");
    var deleteBg = (bgMode !== "none") && $("c-delete-bg").checked;
    var fillBlack = $("c-fill-black") ? $("c-fill-black").checked : false;
    var includeHoles = $("c-holes").checked;
    var perItem = $("c-per-item").checked;
    var colorMode = $("c-color").value;
    var strokeWeightPt = readFloat("c-weight", 1.0, 0.05);
    var layerName = ($("c-layer").value || "CutContour").trim() || "CutContour";

    refreshSelection().then(function (info) {
      if (!info || !info.ok || !info.hasDoc || !info.hasSelection) {
        throw new Error("الرجاء تحديد ستيكر أو صورة في إليستريتور أولاً.");
      }

      var batchDir = createJobDir();
      setStatus("جاري تجهيز وتصدير الستيكرات المحددة للتحليل...", "loading");

      return callHost("exportSelectionBatchForAnalysis", {
        mode: "contour",
        perItem: perItem,
        clusterOverlap: true,
        layerName: layerName,
        offsetMm: offsetMm,
        maxPx: 1800,
        tempDir: batchDir
      }).then(function (batchExp) {
        if (!batchExp || !batchExp.ok || !batchExp.exports || batchExp.exports.length === 0) {
          throw new Error((batchExp && batchExp.error) || "فشل تصدير العناصر للتحليل.");
        }

        var exportsList = batchExp.exports;
        var drawEntries = [];
        var cutoutTasks = [];
        var usedGrabcutFallback = false;
        var chain = Promise.resolve();

        exportsList.forEach(function (exp, step) {
          chain = chain.then(function () {
            var itemJobDir = path.join(batchDir, "item_" + step);
            var label = exportsList.length > 1 ? (" (" + (step + 1) + "/" + exportsList.length + ")") : "";
            var loadingMsg;
            if (exp.isPureVector) {
              loadingMsg = "جاري تحليل حدود الفيكتور" + label + "...";
            } else if (bgMode === "ai_hd") {
              loadingMsg = "جاري العزل المزدوج فائق الدقة بالذكاء الاصطناعي" + label + "...";
            } else if (bgMode === "ai") {
              loadingMsg = "جاري عزل الخلفية وتحليل الحدود" + label + "...";
            } else {
              loadingMsg = "جاري تحليل الحدود" + label + "...";
            }
            setStatus(loadingMsg, "loading");

            var pyCfg = {
              mode: "contour",
              image_path: exp.pngPath,
              px_per_pt: exp.pxPerPt,
              w_pt: exp.wPt,
              h_pt: exp.hPt,
              offset_mm: offsetMm,
              smoothness: smoothness,
              bg_tolerance: bgTolerance,
              bg_mode: bgMode,
              include_holes: includeHoles,
              merge_mode: multiMode,
              merge_shapes: mergeShapes,
              is_pure_vector: Boolean(exp.isPureVector),
              matrix_angle_deg: Number(exp.matrixAngleDeg) || 0
            };
            if (deleteBg && !exp.isPureVector) {
              pyCfg.save_cutout_path = path.join(itemJobDir, "cutout.png");
            }
            return runPythonEngine(itemJobDir, pyCfg).then(function (pyRes) {
              if (pyRes.data && pyRes.data.bg_engine === "grabcut") {
                usedGrabcutFallback = true;
              }
              drawEntries.push({
                jsonPath: pyRes.outPath,
                bounds: exp.bounds
              });
              if (deleteBg && pyRes.data.cutout_path && fs.existsSync(pyRes.data.cutout_path) && exp.singleItemIndex >= 0) {
                cutoutTasks.push({
                  itemIndex: exp.singleItemIndex,
                  cutoutPath: pyRes.data.cutout_path,
                  bounds: exp.bounds,
                  cutoutNormBounds: pyRes.data.cutout_norm_bounds || null
                });
              }
            });
          });
        });

        var totalDrawn = 0;
        var stickerSuccess = 0;
        var replacedCount = 0;
        var skippedCount = 0;
        var usedFallback = false;

        return chain.then(function () {
          setStatus("جاري رسم حدود القص في إليستريتور...", "loading");
          return callHost("drawContoursBatch", {
            entries: drawEntries,
            layerName: layerName,
            colorMode: colorMode,
            strokeWidthPt: strokeWeightPt,
            fillBlack: fillBlack,
            selectResult: (fillBlack && !deleteBg)
          });
        }).then(function (drawRes) {
          if (!drawRes || !drawRes.ok) {
            throw new Error((drawRes && drawRes.error) || "فشل رسم حدود القص.");
          }
          totalDrawn = drawRes.pathCount || 0;
          stickerSuccess = drawRes.stickerCount || 0;
          if (drawRes.usedIsolationFallback) usedFallback = true;

          // Replace images with cutouts in descending selection index order so earlier indices never shift
          cutoutTasks.sort(function (a, b) { return b.itemIndex - a.itemIndex; });
          var repChain = Promise.resolve();
          cutoutTasks.forEach(function (task, rStep) {
            repChain = repChain.then(function () {
              setStatus("جاري استبدال الصورة بدون خلفية (" + (rStep + 1) + "/" + cutoutTasks.length + ")...", "loading");
              return callHost("replaceItemWithCutout", {
                itemIndex: task.itemIndex,
                cutoutPath: task.cutoutPath,
                bounds: task.bounds,
                cutoutNormBounds: task.cutoutNormBounds,
                selectAfter: (cutoutTasks.length === 1)
              }).then(function (repRes) {
                if (!repRes || !repRes.ok) {
                  throw new Error((repRes && repRes.error) || "فشل حذف الخلفية من الصورة.");
                }
                if (repRes.skipped) skippedCount += 1;
                else replacedCount += 1;
              });
            });
          });
          return repChain;
        }).then(function () {
          if (replacedCount > 0 || (fillBlack && totalDrawn > 0)) {
            return refreshSelection();
          }
        }).then(function () {
          var vecNote = (deleteBg && skippedCount > 0 && replacedCount === 0)
            ? " (ملاحظة: لم تُحذف الخلفية لأن العنصر فيكتور)"
            : "";
          var aiWarn = usedGrabcutFallback
            ? " — ⚠ تنبيه: تعذر تشغيل نموذج AI واستُخدم العزل الاحتياطي"
            : "";
          var stickerNote = exportsList.length > 1 ? (" لـ " + stickerSuccess + " ستيكر") : "";
          if (totalDrawn === 0) {
            setStatus("لم يتم العثور على حدود قابلة للرسم — تأكد من تحديد الصورة أو جرّب تعديل خيار عزل الخلفية." + aiWarn, "error");
          } else if (fillBlack) {
            var blackBase = (replacedCount > 0 ? "تم حذف الخلفية ورسم " : "تم رسم ") +
              "قالب قص أسود مصمت" + stickerNote + " (" + totalDrawn + " مسار) في لير " + layerName;
            if (usedFallback) {
              setStatus(blackBase + " (ملاحظة: أنت في وضع العزل — اضغط Esc للخروج)" + vecNote + aiWarn, usedGrabcutFallback ? "error" : "success");
            } else if (!deleteBg) {
              setStatus(blackBase + " — محددة وجاهزة للرصّ" + vecNote + aiWarn, usedGrabcutFallback ? "error" : "success");
            } else {
              setStatus(blackBase + vecNote + aiWarn, usedGrabcutFallback ? "error" : "success");
            }
          } else if (usedFallback) {
            setStatus(
              (replacedCount > 0 ? "تم حذف الخلفية ورسم " : "تم رسم ") +
              totalDrawn + " مسار" + stickerNote + " داخل مجموعة " + layerName + " (ملاحظة: أنت في وضع العزل — اضغط Esc للخروج)" + vecNote + aiWarn,
              usedGrabcutFallback ? "error" : "success"
            );
          } else if (replacedCount > 0) {
            setStatus("تم حذف الخلفية ورسم " + totalDrawn + " مسار قص" + stickerNote + " في لير " + layerName + aiWarn, usedGrabcutFallback ? "error" : "success");
          } else {
            setStatus("تم رسم " + totalDrawn + " مسار قص" + stickerNote + " في لير " + layerName + vecNote + aiWarn, usedGrabcutFallback ? "error" : "success");
          }
        });
      }).finally(function () {
        cleanupDir(batchDir);
      });
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function runSplit() {
    if (state.busy) return;
    setBusy(true);
    setStatus("جاري فحص التحديد...", "loading");

    var outputMode = $("s-output-mode").value;
    var pagePreset = $("s-page-preset").value;
    var customWcm = readFloat("s-custom-w", 21.0, 1);
    var customHcm = readFloat("s-custom-h", 29.7, 1);
    var marginCm = readFloat("s-margin", 1.0, 0);
    var mergeGapMm = readFloat("s-merge-gap", 2.5, 0);
    var sBgMode = $("s-bg-mode").value;
    var bgTolerance = readInt("s-tolerance", 28, 1);
    var fitToPage = $("s-fit-page").checked;
    var rtlOrder = $("s-rtl").checked;
    var hideOriginal = $("s-hide-orig").checked;

    refreshSelection().then(function (info) {
      if (!info || !info.ok || !info.hasDoc || !info.hasSelection) {
        throw new Error("الرجاء تحديد الصورة أو الأشكال المراد تقسيمها أولاً.");
      }

      if (!info.isRasterSingle) {
        setStatus("جاري تقسيم الأشكال الفيكتور...", "loading");
        return callHost("splitVectorSelection", {
          outputMode: outputMode,
          pagePreset: pagePreset,
          customWcm: customWcm,
          customHcm: customHcm,
          marginCm: marginCm,
          fitToPage: fitToPage,
          hideOriginal: hideOriginal,
          clusterNearby: true,
          mergeGapMm: mergeGapMm,
          rtlOrder: rtlOrder
        }).then(function (res) {
          if (!res || !res.ok) throw new Error((res && res.error) || "فشل تقسيم العناصر.");
          setStatus("تم فصل " + res.shapeCount + " شكل بنجاح!", "success");
        });
      }

      var jobDir = createJobDir();
      var cropsDir = path.join(jobDir, "crops");
      setStatus(
        (sBgMode === "ai" || sBgMode === "ai_hd")
          ? "جاري عزل الأشكال بالذكاء الاصطناعي واستخراجها..."
          : "جاري استخراج الأشكال من الصورة...",
        "loading"
      );

      return callHost("exportSelectionForAnalysis", {
        mode: "split",
        itemIndex: -1,
        offsetMm: 0,
        maxPx: 2600,
        tempDir: jobDir
      }).then(function (exp) {
        if (!exp || !exp.ok) {
          throw new Error((exp && exp.error) || "فشل تصدير الصورة للتحليل.");
        }
        return runPythonEngine(jobDir, {
          mode: "split",
          image_path: exp.pngPath,
          output_dir: cropsDir,
          px_per_pt: exp.pxPerPt,
          w_pt: exp.wPt,
          h_pt: exp.hPt,
          merge_gap_mm: mergeGapMm,
          bg_tolerance: bgTolerance,
          bg_mode: sBgMode,
          rtl_order: rtlOrder,
          matrix_angle_deg: Number(exp.matrixAngleDeg) || 0
        }).then(function (pyRes) {
          if (!pyRes.data.count) {
            throw new Error("لم يتم العثور على أشكال منفصلة داخل الصورة.");
          }
          var usedGrabcut = (pyRes.data.bg_engine === "grabcut");
          setStatus("جاري توزيع " + pyRes.data.count + " شكل في إليستريتور...", "loading");
          return callHost("applySplitRasterResults", {
            jsonPath: pyRes.outPath,
            origBounds: exp.bounds,
            outputMode: outputMode,
            pagePreset: pagePreset,
            customWcm: customWcm,
            customHcm: customHcm,
            marginCm: marginCm,
            fitToPage: fitToPage,
            hideOriginal: hideOriginal
          }).then(function (applyRes) {
            if (!applyRes || !applyRes.ok) {
              throw new Error((applyRes && applyRes.error) || "فشل إنشاء الصفحات/الليرات.");
            }
            var warn = usedGrabcut ? " — ⚠ تنبيه: تعذر تشغيل نموذج AI واستُخدم العزل الاحتياطي" : "";
            setStatus("تم فصل وتوزيع " + applyRes.shapeCount + " شكل بنجاح!" + warn, usedGrabcut ? "error" : "success");
          });
        });
      }).finally(function () {
        cleanupDir(jobDir);
      });
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function runQuickResize() {
    if (state.busy) return;
    var w = parseFloat($("q-w").value);
    var h = parseFloat($("q-h").value);
    if (isNaN(w) || isNaN(h) || w <= 0 || h <= 0) {
      setStatus("الرجاء إدخال العرض والارتفاع بالسنتيمتر.", "error");
      return;
    }
    setBusy(true);
    setStatus("جاري تعديل المقاس...", "loading");
    callHost("resizeSelection", { widthCm: w, heightCm: h }).then(function (res) {
      if (!res || !res.ok) throw new Error((res && res.error) || "فشل تعديل المقاس.");
      setStatus("تم ضبط المقاس إلى " + res.newWcm + " × " + res.newHcm + " سم", "success");
      return refreshSelection();
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function runFixProportions() {
    if (state.busy) return;
    setBusy(true);
    setStatus("جاري تنسيق المقاس واستعادة التناسق...", "loading");
    callHost("fixSelectionProportions").then(function (res) {
      if (!res || !res.ok) throw new Error((res && res.error) || "فشل تنسيق المقاس.");
      if (res.mode === "unstretch") {
        setStatus("تم إصلاح التمدّد واستعادة التناسق الأصلي (" + res.newWcm + " × " + res.newHcm + " سم)", "success");
      } else if (res.mode === "equalize") {
        setStatus("تم تنسيق أبعاد الشكل إلى " + res.newWcm + " × " + res.newHcm + " سم", "success");
      } else if (res.mode === "mixed") {
        setStatus("تم تنسيق أبعاد العناصر إلى " + res.newWcm + " × " + res.newHcm + " سم", "success");
      } else {
        setStatus("المقاسات متناسقة بالفعل (" + res.newWcm + " × " + res.newHcm + " سم)", "success");
      }
      return refreshSelection();
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  function runImpose() {
    if (state.busy) return;
    setBusy(true);
    var cropsEnabled = $("i-enable-crops").checked;
    var cropStyle = cropsEnabled ? $("i-crop-style").value : "none";
    setStatus(cropsEnabled ? "جاري رصّ القطع ورسم علامات القص..." : "جاري رصّ القطع...", "loading");

    var gapVal = readFloat("i-gap", 0, 0);

    var payload = {
      sheetPreset: $("i-sheet-preset").value,
      customSheetWcm: readFloat("i-sheet-w", 21, 2),
      customSheetHcm: readFloat("i-sheet-h", 29.7, 2),
      sizeMode: $("i-size-mode").value,
      customItemWcm: readFloat("i-item-w", 5, 0.5),
      customItemHcm: readFloat("i-item-h", 5, 0.5),
      lockAspect: isLinkLocked("i-link-aspect"),
      gridMode: $("i-grid-mode").value,
      fixedCount: readInt("i-fixed-count", 12, 1),
      autoFitPerPage: $("i-auto-fit-per-page") ? $("i-auto-fit-per-page").checked : false,
      perPageCount: readInt("i-per-page-count", 4, 1),
      multiFillMode: $("i-multi-fill-mode") ? $("i-multi-fill-mode").value : "copies_each",
      copiesEach: readInt("i-copies-each", 1, 1),
      clusterOverlap: $("i-cluster-overlap") ? $("i-cluster-overlap").checked : true,
      customCols: readInt("i-cols", 2, 1),
      customRows: readInt("i-rows", 3, 1),
      autoRotate90: $("i-auto-rotate").checked,
      sheetMarginMm: readFloat("i-margin", 0, 0),
      gapXmm: gapVal,
      gapYmm: gapVal,
      cropStyle: cropStyle,
      markLengthMm: readFloat("i-mark-len", 5, 1),
      markOffsetMm: readFloat("i-mark-off", 2, 0),
      markWeightPt: readFloat("i-mark-weight", 0.5, 0.1),
      createNewArtboard: $("i-new-artboard").checked
    };

    callHost("imposeGridWithCropMarks", payload).then(function (res) {
      if (!res || !res.ok) {
        throw new Error((res && res.error) || "فشل رصّ التصميم.");
      }
      var msg;
      if (res.packMulti) {
        if (res.autoFitPerPage) {
          msg = "تم رصّ " + res.placedCount + " ستيكر (" + res.perPageCount + " في كل صفحة • مقاسات متناسقة تلقائياً)";
        } else {
          msg = "تم رصّ " + res.placedCount + " ستيكر (" + res.stickerUnits + " أشكال × " + res.copiesEach + ")";
        }
      } else {
        msg = "تم رصّ " + res.placedCount + " نسخة (" + res.cols + "×" + res.rows + ")";
      }
      if (res.numSheets > 1) msg += " على " + res.numSheets + " ورقات";
      if (res.cropStyle === "plotter_reg" && res.plotterTemplate) {
        var tplLbl = res.plotterTemplate === "CUSTOM" ? "مخصص" : res.plotterTemplate;
        msg += " + قالب قص المكينة (" + tplLbl + ")";
      } else if (res.markCount > 0) {
        msg += " + " + res.markCount + " علامة قص";
      }
      setStatus(msg, "success");
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      setBusy(false);
    });
  }

  // ---------- Event Wiring ----------

  function initTabs() {
    var tabBtns = document.querySelectorAll(".tab-btn");
    for (var i = 0; i < tabBtns.length; i++) {
      tabBtns[i].addEventListener("click", function () {
        var target = this.getAttribute("data-tab");
        for (var j = 0; j < tabBtns.length; j++) {
          tabBtns[j].classList.toggle("active", tabBtns[j] === this);
        }
        var panels = document.querySelectorAll(".tab-panel");
        for (var k = 0; k < panels.length; k++) {
          panels[k].classList.toggle("active", panels[k].id === "tab-" + target);
        }
        if (target === "impose") updateImposePreview();
      });
    }
  }

  function syncChipsForInput(targetId) {
    var input = $(targetId);
    if (!input) return;
    var numVal = parseFloat(input.value);
    var siblings = document.querySelectorAll('.chip[data-target="' + targetId + '"]');
    for (var j = 0; j < siblings.length; j++) {
      var chipVal = parseFloat(siblings[j].getAttribute("data-val"));
      var match = (!isNaN(numVal) && !isNaN(chipVal) && Math.abs(numVal - chipVal) < 1e-6) || (siblings[j].getAttribute("data-val") === input.value);
      siblings[j].classList.toggle("active", match);
    }
  }

  function initChips() {
    var chips = document.querySelectorAll(".chip");
    var boundTargets = {};
    for (var i = 0; i < chips.length; i++) {
      var tid = chips[i].getAttribute("data-target");
      if (tid && !boundTargets[tid]) {
        boundTargets[tid] = true;
        var inp = $(tid);
        if (inp) {
          inp.addEventListener("input", (function (id) {
            return function () { syncChipsForInput(id); };
          })(tid));
        }
      }
      chips[i].addEventListener("click", function () {
        var targetId = this.getAttribute("data-target");
        var val = this.getAttribute("data-val");
        var input = $(targetId);
        if (input) {
          input.value = val;
          input.dispatchEvent(new Event("input"));
        }
        syncChipsForInput(targetId);
      });
    }
  }

  function initBindings() {
    $("btn-refresh").addEventListener("click", function () {
      refreshSelection();
    });

    $("c-smoothness").addEventListener("input", function () {
      $("c-smoothness-val").textContent = this.value;
    });
    $("c-tolerance").addEventListener("input", function () {
      $("c-tolerance-val").textContent = this.value;
    });
    $("s-tolerance").addEventListener("input", function () {
      $("s-tolerance-val").textContent = this.value;
    });

    var condIds = ["c-fill-black", "c-bg-mode", "s-bg-mode", "s-output-mode", "s-page-preset", "i-sheet-preset", "i-size-mode", "i-grid-mode", "i-auto-fit-per-page", "i-multi-fill-mode", "i-enable-crops", "i-crop-style"];
    for (var i = 0; i < condIds.length; i++) {
      $(condIds[i]).addEventListener("change", function () {
        syncConditionalPanels();
        updateImposePreview();
      });
    }

    $("c-fill-black").addEventListener("change", function () {
      var offEl = $("c-offset");
      if (!offEl) return;
      if (this.checked) {
        var curOff = offEl.value;
        if (parseFloat(curOff) !== 0) {
          state.prevOffsetBeforeFillBlack = curOff;
        }
        offEl.value = "0";
        syncChipsForInput("c-offset");
      } else {
        if (parseFloat(offEl.value) === 0 && state.prevOffsetBeforeFillBlack !== null) {
          offEl.value = state.prevOffsetBeforeFillBlack;
          syncChipsForInput("c-offset");
        }
        state.prevOffsetBeforeFillBlack = null;
      }
    });

    $("q-link").addEventListener("click", function () {
      toggleLinkButton("q-link", function () {
        if (state.aspectRatio > 0) {
          var w = parseFloat($("q-w").value);
          if (!isNaN(w) && w > 0) {
            $("q-h").value = (Math.round((w / state.aspectRatio) * 100) / 100);
          }
        }
      });
    });

    $("q-w").addEventListener("input", function () {
      if (isLinkLocked("q-link") && state.aspectRatio > 0) {
        var w = parseFloat(this.value);
        if (!isNaN(w) && w > 0) {
          $("q-h").value = (Math.round((w / state.aspectRatio) * 100) / 100);
        }
      }
    });
    $("q-h").addEventListener("input", function () {
      if (isLinkLocked("q-link") && state.aspectRatio > 0) {
        var h = parseFloat(this.value);
        if (!isNaN(h) && h > 0) {
          $("q-w").value = (Math.round((h * state.aspectRatio) * 100) / 100);
        }
      }
    });
    $("q-w").addEventListener("keydown", function (e) { if (e.key === "Enter") runQuickResize(); });
    $("q-h").addEventListener("keydown", function (e) { if (e.key === "Enter") runQuickResize(); });
    $("btn-q-apply").addEventListener("click", runQuickResize);
    $("btn-q-fix").addEventListener("click", runFixProportions);

    $("i-link-aspect").addEventListener("click", function () {
      toggleLinkButton("i-link-aspect", function () {
        if (state.aspectRatio > 0) {
          var w = parseFloat($("i-item-w").value);
          if (!isNaN(w) && w > 0) {
            $("i-item-h").value = (Math.round((w / state.aspectRatio) * 100) / 100);
            updateImposePreview();
          }
        }
      });
    });

    $("i-item-w").addEventListener("input", function () {
      if (isLinkLocked("i-link-aspect") && state.aspectRatio > 0) {
        var w = parseFloat(this.value);
        if (!isNaN(w) && w > 0) {
          $("i-item-h").value = (Math.round((w / state.aspectRatio) * 100) / 100);
        }
      }
      updateImposePreview();
    });
    $("i-item-h").addEventListener("input", function () {
      if (isLinkLocked("i-link-aspect") && state.aspectRatio > 0) {
        var h = parseFloat(this.value);
        if (!isNaN(h) && h > 0) {
          $("i-item-w").value = (Math.round((h * state.aspectRatio) * 100) / 100);
        }
      }
      updateImposePreview();
    });

    var previewInputs = [
      "i-sheet-w", "i-sheet-h", "i-cols", "i-rows", "i-fixed-count",
      "i-per-page-count", "i-copies-each", "i-cluster-overlap",
      "i-gap", "i-margin", "i-mark-len", "i-mark-off", "i-auto-rotate"
    ];
    for (var p = 0; p < previewInputs.length; p++) {
      var el = $(previewInputs[p]);
      el.addEventListener("input", updateImposePreview);
      el.addEventListener("change", updateImposePreview);
    }

    if ($("c-mode-contour")) {
      $("c-mode-contour").addEventListener("click", function () {
        state.contourActionMode = "contour";
        syncConditionalPanels();
      });
    }
    if ($("c-mode-bgonly")) {
      $("c-mode-bgonly").addEventListener("click", function () {
        state.contourActionMode = "bg_only";
        syncConditionalPanels();
      });
    }

    $("btn-run-contour").addEventListener("click", runContour);
    $("btn-run-split").addEventListener("click", runSplit);
    $("btn-run-impose").addEventListener("click", runImpose);

    window.addEventListener("focus", function () {
      refreshSelection();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTabs();
    initChips();
    initBindings();
    syncConditionalPanels();
    updateImposePreview();
    refreshSelection();
    // Pre-warm AI engine in background so first CutContour / Remove-BG click runs immediately!
    if (childProcess && typeof childProcess.spawn === "function") {
      ensureWarmWorker().catch(function () {});
    }
  });

  window.addEventListener("beforeunload", function () {
    if (state.workerProc) {
      try { state.workerProc.stdin.write("__EXIT__\n"); } catch (e) {}
      try { state.workerProc.kill(); } catch (e2) {}
      state.workerProc = null;
    }
  });
})();
