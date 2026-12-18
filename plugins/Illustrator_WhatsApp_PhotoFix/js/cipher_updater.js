/* Automatic GitHub updater for CIPHER Adobe Illustrator CEP plugins.
 * Runs silently inside CEP (Node.js enabled). Verifies SHA-256 before applying updates.
 */
(function () {
  "use strict";
  if (typeof window === "undefined" || !window.__adobe_cep__ || typeof require !== "function") return;

  var fs, path, https, http, crypto, os, cp;
  try {
    fs = require("fs");
    path = require("path");
    https = require("https");
    http = require("http");
    crypto = require("crypto");
    os = require("os");
    cp = require("child_process");
  } catch (e) {
    return;
  }

  function parseVer(v) {
    return String(v || "0").trim().replace(/^v/i, "").split(".").map(function (n) {
      var x = parseInt(n, 10);
      return isNaN(x) ? 0 : x;
    }).concat([0, 0, 0]).slice(0, 3);
  }

  function isNewer(remote, local) {
    var a = parseVer(remote), b = parseVer(local);
    for (var i = 0; i < 3; i++) {
      if (a[i] !== b[i]) return a[i] > b[i];
    }
    return false;
  }

  function getExtDir() {
    var raw = window.__adobe_cep__.getSystemPath("extension") || "";
    raw = raw.replace(/^file:\/\//i, "");
    if (/^\/[A-Za-z]:/.test(raw)) raw = raw.slice(1);
    return decodeURIComponent(raw).replace(/\//g, path.sep);
  }

  function httpGet(url, redirects, cb) {
    if (redirects > 5) return cb(new Error("Too many redirects"));
    var mod = url.indexOf("https://") === 0 ? https : http;
    var req = mod.get(url, { headers: { "User-Agent": "CIPHER-CEP-Updater/1.0" }, timeout: 15000 }, function (res) {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        res.resume();
        return httpGet(res.headers.location, redirects + 1, cb);
      }
      if (res.statusCode !== 200) {
        res.resume();
        return cb(new Error("HTTP " + res.statusCode));
      }
      cb(null, res);
    });
    req.on("error", cb);
    req.on("timeout", function () { req.destroy(new Error("Timeout")); });
  }

  function fetchJson(url, cb) {
    httpGet(url, 0, function (err, res) {
      if (err) return cb(err);
      var chunks = [];
      res.on("data", function (c) { chunks.push(c); });
      res.on("end", function () {
        try { cb(null, JSON.parse(Buffer.concat(chunks).toString("utf8"))); }
        catch (e) { cb(e); }
      });
    });
  }

  function downloadFile(url, dest, cb) {
    httpGet(url, 0, function (err, res) {
      if (err) return cb(err);
      var hash = crypto.createHash("sha256");
      var out = fs.createWriteStream(dest);
      res.on("data", function (c) { hash.update(c); });
      res.pipe(out);
      out.on("finish", function () { out.close(function () { cb(null, hash.digest("hex").toLowerCase()); }); });
      out.on("error", cb);
    });
  }

  function copyTree(src, dst) {
    if (!fs.existsSync(dst)) fs.mkdirSync(dst, { recursive: true });
    fs.readdirSync(src, { withFileTypes: true }).forEach(function (ent) {
      var s = path.join(src, ent.name);
      var d = path.join(dst, ent.name);
      if (ent.isDirectory()) copyTree(s, d);
      else fs.copyFileSync(s, d);
    });
  }

  function showUpdatedBanner(extDir, newVer) {
    if (!document.body || document.getElementById("cipher-upd-banner")) return;
    var bar = document.createElement("div");
    bar.id = "cipher-upd-banner";
    bar.setAttribute("dir", "rtl");
    bar.style.cssText =
      "position:fixed;top:0;left:0;right:0;z-index:99999;background:#0f766e;color:#fff;" +
      "font-family:'Segoe UI',Tahoma,sans-serif;font-size:12px;padding:7px 10px;" +
      "display:flex;align-items:center;justify-content:space-between;gap:8px;box-shadow:0 2px 8px rgba(0,0,0,.35);";
    bar.innerHTML =
      '<span>✨ تم تحديث الإضافة تلقائياً إلى الإصدار <b>v' + newVer + '</b></span>' +
      '<button id="cipher-upd-reload" type="button" style="background:#fff;color:#0f766e;border:none;' +
      'border-radius:4px;padding:3px 10px;font-weight:700;cursor:pointer;font-size:11px;">إعادة تحميل</button>';
    document.body.appendChild(bar);
    var btn = document.getElementById("cipher-upd-reload");
    if (btn) {
      btn.addEventListener("click", function () {
        try {
          var jsxPath = path.join(extDir, "jsx", "host.jsx").replace(/\\/g, "\\\\");
          window.__adobe_cep__.evalScript('$.evalFile("' + jsxPath + '");', function () {
            window.location.reload();
          });
        } catch (e) {
          window.location.reload();
        }
      });
    }
  }

  function checkForUpdate() {
    var extDir = getExtDir();
    if (!extDir || !fs.existsSync(extDir)) return;
    if (fs.existsSync(path.join(extDir, ".no_autoupdate"))) return;

    var cfgPath = path.join(extDir, "update_config.json");
    if (!fs.existsSync(cfgPath)) return;
    var cfg;
    try { cfg = JSON.parse(fs.readFileSync(cfgPath, "utf8")); } catch (e) { return; }
    if (!cfg.repo || !cfg.id || !cfg.version || cfg.repo.indexOf("OWNER/") === 0) return;

    var url = "https://raw.githubusercontent.com/" + cfg.repo.replace(/^\/+|\/+$/g, "") + "/main/manifest.json?t=" + Date.now();
    fetchJson(url, function (err, manifest) {
      if (err || !manifest || !manifest.items) return;
      var entry = manifest.items[cfg.id];
      if (!entry || !entry.version || !entry.update_url) return;
      if (!isNewer(entry.version, cfg.version)) return;

      var tmpRoot = path.join(os.tmpdir(), "cipher_cep_upd_" + cfg.id + "_" + Date.now());
      var zipPath = path.join(tmpRoot, "update.zip");
      var stageDir = path.join(tmpRoot, "payload");
      try { fs.mkdirSync(tmpRoot, { recursive: true }); } catch (e) { return; }

      downloadFile(entry.update_url, zipPath, function (dErr, sha) {
        if (dErr || (entry.sha256 && sha !== String(entry.sha256).toLowerCase())) {
          try { fs.rmSync(tmpRoot, { recursive: true, force: true }); } catch (e) {}
          return;
        }
        var ps = "Expand-Archive -Path '" + zipPath.replace(/'/g, "''") + "' -DestinationPath '" + stageDir.replace(/'/g, "''") + "' -Force";
        cp.execFile("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], { windowsHide: true }, function (xErr) {
          try {
            if (!xErr && fs.existsSync(path.join(stageDir, "index.html"))) {
              copyTree(stageDir, extDir);
              showUpdatedBanner(extDir, entry.version);
            }
          } catch (e) {}
          try { fs.rmSync(tmpRoot, { recursive: true, force: true }); } catch (e) {}
        });
      });
    });
  }

  setTimeout(checkForUpdate, 2500);
})();
