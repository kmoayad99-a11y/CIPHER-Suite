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
    busy: false,
    cachedPython: null,
    hostLoaded: false,
    workerProc: null,
    workerReady: false,
    workerBuf: "",
    workerSeq: 1,
    workerPending: {},
    workerStartPromise: null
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
    var btns = document.querySelectorAll(".btn-primary");
    for (var i = 0; i < btns.length; i++) {
      btns[i].disabled = busy;
    }
  }

  function getExtensionRoot() {
    if (window.__adobe_cep__ && typeof window.__adobe_cep__.getSystemPath === "function") {
      try {
        var sysPath = window.__adobe_cep__.getSystemPath("extension");
        if (sysPath) return sysPath.replace(/^file:\/\/\//, "");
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
    var hostPath = path.join(getExtensionRoot(), "jsx", "host.jsx").replace(/\\/g, "/");
    var probe = 'try { if (typeof PhotoFixHost === "undefined") { $.evalFile("' + hostPath + '"); } (typeof PhotoFixHost !== "undefined") ? "ready" : "ERR:Host not defined"; } catch (e) { "ERR:" + e.message + (e.line ? " (line " + e.line + ")" : ""); }';
    return evalScriptRaw(probe).then(function (res) {
      if (res !== "ready") {
        throw new Error("تعذر تحميل سكربت إليستريتور: " + (res || "استجابة فارغة"));
      }
      state.hostLoaded = true;
      return res;
    });
  }

  function callHost(fnName, payloadObj) {
    return ensureHostLoaded().then(function () {
      var callExpr;
      if (payloadObj === undefined) {
        callExpr = "PhotoFixHost." + fnName + "()";
      } else {
        var encoded = encodeURIComponent(JSON.stringify(payloadObj));
        callExpr = 'PhotoFixHost.' + fnName + '("' + encoded + '")';
      }
      return evalScriptRaw(callExpr).then(function (raw) {
        if (!raw) return { ok: false, error: "استجابة فارغة من إليستريتور." };
        try {
          return JSON.parse(raw);
        } catch (e) {
          return { ok: false, error: "استجابة غير صالحة: " + raw };
        }
      });
    });
  }

  function resolvePythonBin() {
    if (state.cachedPython) return Promise.resolve(state.cachedPython);
    var localPy312 = path.join(process.env.LOCALAPPDATA || "", "Programs", "Python", "Python312", "python.exe");
    var candidates = [
      "C:\\Users\\Dell\\AppData\\Local\\Programs\\Python\\Python312\\python.exe",
      localPy312,
      "python",
      "py"
    ];

    function tryNext(idx) {
      if (idx >= candidates.length) {
        return Promise.reject(new Error("تعذر العثور على Python 3 مع Pillow و OpenCV."));
      }
      var bin = candidates[idx];
      if (!bin) return tryNext(idx + 1);
      if (bin.indexOf("\\") !== -1 && !fs.existsSync(bin)) {
        return tryNext(idx + 1);
      }
      return new Promise(function (resolve) {
        var args = bin === "py" ? ["-3", "-c", "import PIL,cv2,numpy,skimage;print('OK')"] : ["-c", "import PIL,cv2,numpy,skimage;print('OK')"];
        childProcess.execFile(bin, args, { windowsHide: true, timeout: 6000 }, function (err, stdout) {
          if (!err && stdout && stdout.indexOf("OK") !== -1) {
            state.cachedPython = bin;
            resolve(bin);
          } else {
            resolve(tryNext(idx + 1));
          }
        });
      });
    }

    return tryNext(0);
  }

  function createJobDir() {
    var root = path.join(os.tmpdir(), "photofix_tools");
    var jobDir = path.join(root, "job_" + Date.now() + "_" + Math.floor(Math.random() * 10000));
    fs.mkdirSync(jobDir, { recursive: true });
    return jobDir;
  }

  function cleanupDir(dirPath) {
    if (!dirPath || !fs) return;
    try { fs.rmSync(dirPath, { recursive: true, force: true }); } catch (e) {}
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
      try { pending[keys[i]].reject(new Error(errMsg || "توقف محرك الذكاء الاصطناعي.")); } catch (e2) {}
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
        var enginePath = path.join(getExtensionRoot(), "python", "photo_engine.py");
        var args = [];
        if (pyBin === "py") args.push("-3");
        args.push("-u", enginePath, "--worker");

        var env = Object.assign({}, process.env, { PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" });
        var proc = childProcess.spawn(pyBin, args, { windowsHide: true, env: env, stdio: ["pipe", "pipe", "pipe"] });
        state.workerProc = proc;
        state.workerBuf = "";
        state.workerReady = false;

        var readyResolved = false;
        var readyTimer = setTimeout(function () {
          if (!readyResolved) {
            readyResolved = true;
            resetWarmWorker("انتهت مهلة تجهيز محرك الذكاء الاصطناعي.");
            reject(new Error("worker_timeout"));
          }
        }, 15000);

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
              var resObj = msg.result || { ok: false, error: "استجابة فارغة من المحرك." };
              if (!resObj.ok) {
                slot.reject(new Error(resObj.error || "فشلت معالجة الصورة."));
              } else {
                slot.resolve({ data: resObj, outPath: slot.outPath });
              }
            }
          }
        });

        proc.on("error", function (err) {
          clearTimeout(readyTimer);
          resetWarmWorker(err.message);
          if (!readyResolved) {
            readyResolved = true;
            reject(err);
          }
        });

        proc.on("exit", function () {
          clearTimeout(readyTimer);
          resetWarmWorker("انقطع الاتصال بمحرك المعالجة.");
          if (!readyResolved) {
            readyResolved = true;
            reject(new Error("worker_exited"));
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
      var enginePath = path.join(getExtensionRoot(), "python", "photo_engine.py");
      var cfgPath = path.join(jobDir, "config.json");
      var outPath = path.join(jobDir, "result.json");

      fs.mkdirSync(jobDir, { recursive: true });
      fs.writeFileSync(cfgPath, JSON.stringify(configObj, null, 2), "utf8");

      var args = [];
      if (pyBin === "py") args.push("-3");
      args.push(enginePath, "--config", cfgPath, "--out", outPath);

      var env = Object.assign({}, process.env, { PYTHONIOENCODING: "utf-8" });
      return new Promise(function (resolve, reject) {
        childProcess.execFile(
          pyBin,
          args,
          { windowsHide: true, maxBuffer: 50 * 1024 * 1024, env: env },
          function (err, stdout, stderr) {
            if (fs.existsSync(outPath)) {
              try {
                var parsed = JSON.parse(fs.readFileSync(outPath, "utf8"));
                if (!parsed.ok) {
                  reject(new Error(parsed.error || "فشلت معالجة الصورة."));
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
        state.workerPending[reqId] = { resolve: resolve, reject: reject, outPath: outPath };
        try {
          proc.stdin.write(JSON.stringify({ id: reqId, config: configObj, out_path: outPath }) + "\n");
        } catch (wErr) {
          delete state.workerPending[reqId];
          resetWarmWorker(wErr.message);
          reject(wErr);
        }
      });
    }).catch(function () {
      return runPythonEngineOneShot(jobDir, configObj);
    });
  }

  function renderDpiBadge(pxW, pxH, wPt, hPt) {
    var badge = $("dpi-badge");
    if (!pxW || !pxH || !wPt || !hPt || wPt <= 0 || hPt <= 0) {
      badge.textContent = "غير متاح";
      badge.className = "dpi-pill";
      return null;
    }
    var dpiX = pxW / (wPt / 72.0);
    var dpiY = pxH / (hPt / 72.0);
    var dpi = Math.round(Math.min(dpiX, dpiY));
    if (dpi >= 250) {
      badge.textContent = dpi + " DPI • ممتاز للطباعة";
      badge.className = "dpi-pill dpi-good";
    } else if (dpi >= 150) {
      badge.textContent = dpi + " DPI • مقبول (يُفضّل 2x)";
      badge.className = "dpi-pill dpi-warn";
    } else {
      badge.textContent = dpi + " DPI • ضعيف (يحتاج تنقية)";
      badge.className = "dpi-pill dpi-bad";
    }
    return dpi;
  }

  function refreshSelection() {
    return callHost("getSelectionInfo").then(function (info) {
      var selEl = $("selection-status");
      var badge = $("dpi-badge");
      if (!info || !info.ok) {
        selEl.textContent = "تعذر قراءة التحديد";
        selEl.className = "sel-text";
        badge.textContent = "—";
        badge.className = "dpi-pill";
        return info;
      }
      state.selInfo = info;
      if (!info.hasDoc) {
        selEl.textContent = "لا يوجد مستند مفتوح";
        selEl.className = "sel-text";
        badge.textContent = "—";
        badge.className = "dpi-pill";
      } else if (!info.hasSelection) {
        selEl.textContent = info.docName + " — حدد صورة للبدء";
        selEl.className = "sel-text";
        badge.textContent = "حدد صورة";
        badge.className = "dpi-pill";
      } else if (!info.isRasterSingle) {
        selEl.textContent = "محدد: " + info.selectionCount + " عنصر (يرجى تحديد صورة واحدة)";
        selEl.className = "sel-text";
        badge.textContent = "عنصر غير صورة";
        badge.className = "dpi-pill";
      } else {
        selEl.textContent = "صورة: " + info.selWcm + " × " + info.selHcm + " سم" + (info.inIsolationMode ? " ⚠ وضع العزل" : "");
        selEl.className = "sel-text has-sel";
        if (info.pixelW && info.pixelH) {
          renderDpiBadge(info.pixelW, info.pixelH, info.selWpt, info.selHpt);
        } else if (info.isDirectFile && info.directFilePath && fs && fs.existsSync(info.directFilePath)) {
          var inspDir = createJobDir();
          runPythonEngine(inspDir, { mode: "inspect", image_path: info.directFilePath })
            .then(function (insp) {
              if (insp && insp.data) {
                renderDpiBadge(insp.data.width, insp.data.height, info.selWpt, info.selHpt);
              }
            })
            .catch(function () {
              badge.textContent = "صورة مرتبطة";
              badge.className = "dpi-pill";
            })
            .finally(function () {
              cleanupDir(inspDir);
            });
        } else {
          badge.textContent = "تقدير جاهز عند التنقية";
          badge.className = "dpi-pill";
        }
      }
      return info;
    }).catch(function () {
      $("selection-status").textContent = "بانتظار إليستريتور...";
    });
  }

  function syncConditionalPanels() {
    var dMode = $("d-mode").value;
    $("d-ink-wrap").classList.toggle("hidden", dMode !== "signature_transparent");
    var isVec = $("d-vectorize").checked;
    $("d-smooth-wrap").classList.toggle("hidden", !isVec);
  }

  function runEnhance() {
    if (state.busy) return;
    setBusy(true);
    setStatus("جاري تجهيز الصورة للتنقية...", "loading");

    var preset = $("e-preset").value;
    var upscale = readInt("e-upscale", 2, 1);
    var dejpeg = readInt("e-dejpeg", 5, 0);
    var sharpen = readInt("e-sharpen", 5, 0);
    var colorBoost = readInt("e-color-boost", 3, 0);
    var replaceOrig = $("e-replace").checked;

    var jobDir = createJobDir();
    var outPng = path.join(jobDir, "enhanced.png");

    refreshSelection().then(function (info) {
      if (!info || !info.ok || !info.hasDoc || !info.hasSelection || !info.isRasterSingle) {
        throw new Error("الرجاء تحديد صورة واحدة في إليستريتور أولاً.");
      }
      setStatus("جاري تصدير الصورة للمعالجة...", "loading");
      return callHost("exportSelectedImage", { maxPx: 2400, tempDir: jobDir }).then(function (exp) {
        if (!exp || !exp.ok) throw new Error((exp && exp.error) || "فشل تصدير الصورة.");
        setStatus("جاري إزالة التغبيش وترميم التفاصيل ورفع الدقة بالذكاء الاصطناعي " + upscale + "x...", "loading");
        return runPythonEngine(jobDir, {
          mode: "enhance",
          image_path: exp.pngPath,
          output_path: outPng,
          preset: preset,
          upscale: upscale,
          dejpeg: dejpeg,
          sharpen: sharpen,
          color_boost: colorBoost
        }).then(function (pyRes) {
          setStatus("جاري إدراج الصورة المنقّاة داخل إليستريتور...", "loading");
          return callHost("placeProcessedImage", {
            imagePath: pyRes.data.output_path,
            bounds: exp.bounds,
            replaceOriginal: replaceOrig
          }).then(function (plRes) {
            if (!plRes || !plRes.ok) throw new Error((plRes && plRes.error) || "فشل إدراج الصورة.");
            var beforeDpi = Math.round(Math.min(pyRes.data.orig_width / (exp.wPt / 72.0), pyRes.data.orig_height / (exp.hPt / 72.0)));
            var afterDpi = Math.round(Math.min(pyRes.data.new_width / (exp.wPt / 72.0), pyRes.data.new_height / (exp.hPt / 72.0)));
            var faceNote = (pyRes.data.faces_restored && pyRes.data.faces_restored > 0)
              ? (" • ترميم الوجه (" + pyRes.data.faces_restored + ")")
              : "";
            setStatus(
              "تمت التنقية بنجاح! الدقة: " +
              pyRes.data.orig_width + "×" + pyRes.data.orig_height + " (" + beforeDpi + " DPI) ⟵ " +
              pyRes.data.new_width + "×" + pyRes.data.new_height + " (" + afterDpi + " DPI)" + faceNote,
              "success"
            );
            return refreshSelection();
          });
        });
      });
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      cleanupDir(jobDir);
      setBusy(false);
    });
  }

  function runCleanDoc() {
    if (state.busy) return;
    setBusy(true);
    setStatus("جاري سحب الظلال وتنظيف الصورة...", "loading");

    var docMode = $("d-mode").value;
    var inkColor = $("d-ink-color").value;
    var bias = readInt("d-bias", 0);
    var smoothness = readInt("d-smoothness", 3, 0);
    var autoDeskew = $("d-deskew").checked;
    var autoTrim = $("d-trim").checked;
    var vectorize = $("d-vectorize").checked;
    var replaceOrig = $("d-replace").checked;

    var jobDir = createJobDir();
    var outPng = path.join(jobDir, "cleaned_doc.png");

    refreshSelection().then(function (info) {
      if (!info || !info.ok || !info.hasDoc || !info.hasSelection || !info.isRasterSingle) {
        throw new Error("الرجاء تحديد صورة الورقة أو التوقيع أولاً.");
      }
      return callHost("exportSelectedImage", { maxPx: 2400, tempDir: jobDir }).then(function (exp) {
        if (!exp || !exp.ok) throw new Error((exp && exp.error) || "فشل تصدير الصورة.");
        return runPythonEngine(jobDir, {
          mode: "clean_doc",
          image_path: exp.pngPath,
          output_path: outPng,
          doc_mode: docMode,
          ink_color: inkColor,
          threshold_bias: bias,
          auto_deskew: autoDeskew,
          auto_trim: autoTrim,
          vectorize: vectorize,
          smoothness: smoothness
        }).then(function (pyRes) {
          var resData = pyRes.data;
          if (vectorize && resData.vector_paths && resData.vector_paths.length > 0) {
            setStatus("جاري رسم المسارات الفيكتور داخل إليستريتور...", "loading");
            return callHost("drawVectorizedArtwork", {
              jsonPath: pyRes.outPath,
              bounds: exp.bounds,
              normBounds: resData.norm_bounds,
              inkColor: (docMode === "signature_transparent") ? inkColor : "black",
              hideOriginal: replaceOrig,
              layerName: "Vector_Clean"
            }).then(function (vecRes) {
              if (!vecRes || !vecRes.ok) throw new Error((vecRes && vecRes.error) || "فشل رسم الفيكتور.");
              setStatus("تم تحويل التوقيع/الشكل إلى " + vecRes.pathCount + " مسار فيكتور في " + vecRes.layerName, "success");
              return refreshSelection();
            });
          }
          setStatus("جاري إدراج الصورة المنظّفة...", "loading");
          return callHost("placeProcessedImage", {
            imagePath: resData.output_path,
            bounds: exp.bounds,
            normBounds: autoTrim ? resData.norm_bounds : null,
            replaceOriginal: replaceOrig
          }).then(function (plRes) {
            if (!plRes || !plRes.ok) throw new Error((plRes && plRes.error) || "فشل إدراج النتيجة.");
            var skewNote = (resData.deskew_angle && Math.abs(resData.deskew_angle) >= 0.4)
              ? " (تم تصحيح الميلان " + resData.deskew_angle + "°)"
              : "";
            setStatus("تم تنظيف الصورة بنجاح!" + skewNote, "success");
            return refreshSelection();
          });
        });
      });
    }).catch(function (err) {
      setStatus(err.message || String(err), "error");
    }).finally(function () {
      cleanupDir(jobDir);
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
      });
    }
  }

  function initBindings() {
    $("btn-refresh").addEventListener("click", refreshSelection);

    var scaleChips = document.querySelectorAll("#e-scale-chips .chip");
    for (var i = 0; i < scaleChips.length; i++) {
      scaleChips[i].addEventListener("click", function () {
        $("e-upscale").value = this.getAttribute("data-scale");
        for (var j = 0; j < scaleChips.length; j++) {
          scaleChips[j].classList.toggle("active", scaleChips[j] === this);
        }
      });
    }

    $("e-dejpeg").addEventListener("input", function () { $("e-dejpeg-val").textContent = this.value; });
    $("e-sharpen").addEventListener("input", function () { $("e-sharpen-val").textContent = this.value; });
    $("e-color-boost").addEventListener("input", function () { $("e-color-val").textContent = this.value; });
    $("e-preset").addEventListener("change", function () {
      var presets = {
        photo:       { dejpeg: 5, sharpen: 5, color: 3 },
        graphic:     { dejpeg: 4, sharpen: 7, color: 2 },
        print_boost: { dejpeg: 5, sharpen: 6, color: 7 }
      };
      var p = presets[this.value];
      if (p) {
        $("e-dejpeg").value = String(p.dejpeg);
        $("e-dejpeg-val").textContent = String(p.dejpeg);
        $("e-sharpen").value = String(p.sharpen);
        $("e-sharpen-val").textContent = String(p.sharpen);
        $("e-color-boost").value = String(p.color);
        $("e-color-val").textContent = String(p.color);
      }
    });
    $("d-bias").addEventListener("input", function () { $("d-bias-val").textContent = this.value; });
    $("d-smoothness").addEventListener("input", function () { $("d-smooth-val").textContent = this.value; });

    $("d-mode").addEventListener("change", syncConditionalPanels);
    $("d-vectorize").addEventListener("change", syncConditionalPanels);

    $("btn-run-enhance").addEventListener("click", runEnhance);
    $("btn-run-doc").addEventListener("click", runCleanDoc);

    window.addEventListener("focus", refreshSelection);
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTabs();
    initBindings();
    syncConditionalPanels();
    refreshSelection();
    // Pre-warm AI engine in background so the first click runs with zero cold-load wait!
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
