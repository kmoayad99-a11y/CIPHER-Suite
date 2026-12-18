(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module && typeof module.exports === "object") {
    module.exports = api;
  }
  if (root) {
    root.VideoUploader = api;
  }
})(typeof self !== "undefined" ? self : (typeof global !== "undefined" ? global : this), function () {
  "use strict";

  var nodeRequire = (typeof require === "function")
    ? require
    : (typeof window !== "undefined" && window.cep_node && typeof window.cep_node.require === "function"
      ? window.cep_node.require
      : null);

  function reqMod(name) {
    if (!nodeRequire) return null;
    try {
      return nodeRequire(name);
    } catch (e) {
      return null;
    }
  }

  var fs = reqMod("fs");
  var path = reqMod("path");
  var http = reqMod("http");
  var https = reqMod("https");
  var urlMod = reqMod("url");

  var MAX_SIZES = {
    catbox: 200 * 1024 * 1024,
    cloudinary: 100 * 1024 * 1024
  };

  var ALLOWED_VIDEO_EXTS = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/x-m4v",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo"
  };

  function getExtLower(fileNameOrPath) {
    var s = String(fileNameOrPath || "");
    if (path && typeof path.extname === "function") {
      return path.extname(s).toLowerCase();
    }
    var idx = s.lastIndexOf(".");
    return idx >= 0 ? s.slice(idx).toLowerCase() : "";
  }

  function getBaseName(fileNameOrPath) {
    var s = String(fileNameOrPath || "video.mp4");
    if (path && typeof path.basename === "function") {
      return path.basename(s);
    }
    var parts = s.split(/[\\/]/);
    return parts[parts.length - 1] || "video.mp4";
  }

  function sanitizeUploadFilename(originalPath) {
    var base = getBaseName(originalPath || "video.mp4");
    var ext = getExtLower(base);
    var stemRaw = ext && base.length > ext.length ? base.slice(0, base.length - ext.length) : base;
    if (!ALLOWED_VIDEO_EXTS[ext]) ext = ".mp4";
    var asciiStem = stemRaw
      .replace(/[^A-Za-z0-9._-]+/g, "_")
      .replace(/^_+|_+$/g, "");
    if (!asciiStem) asciiStem = "clip";
    if (asciiStem.length > 40) asciiStem = asciiStem.slice(0, 40);
    return "video_" + asciiStem + ext;
  }

  function getMimeType(filePath) {
    var ext = getExtLower(filePath);
    return ALLOWED_VIDEO_EXTS[ext] || "video/mp4";
  }

  function parseEndpointUrl(endpointUrl) {
    var UrlCtor = (typeof URL === "function") ? URL : (urlMod && urlMod.URL);
    if (UrlCtor) {
      var u = new UrlCtor(endpointUrl);
      return {
        protocol: u.protocol,
        hostname: u.hostname,
        port: u.port,
        path: (u.pathname || "/") + (u.search || "")
      };
    }
    if (urlMod && typeof urlMod.parse === "function") {
      var parsed = urlMod.parse(endpointUrl);
      if (!parsed || !parsed.protocol || !parsed.hostname) {
        throw new Error("Invalid URL");
      }
      return {
        protocol: parsed.protocol,
        hostname: parsed.hostname,
        port: parsed.port,
        path: parsed.path || "/"
      };
    }
    throw new Error("URL parser unavailable");
  }

  function readBlobSliceAsBuffer(blobSlice) {
    return new Promise(function (resolve, reject) {
      if (blobSlice && typeof blobSlice.arrayBuffer === "function") {
        blobSlice.arrayBuffer().then(function (ab) {
          resolve(Buffer.from(new Uint8Array(ab)));
        }).catch(reject);
        return;
      }
      if (typeof FileReader !== "undefined") {
        var reader = new FileReader();
        reader.onload = function () {
          resolve(Buffer.from(new Uint8Array(reader.result)));
        };
        reader.onerror = function () {
          reject(reader.error || new Error("تعذر قراءة جزء الفيديو."));
        };
        reader.readAsArrayBuffer(blobSlice);
        return;
      }
      reject(new Error("تعذر قراءة ملف الفيديو من المتصفح."));
    });
  }

  function buildMultipartEnvelope(boundary, fields, fileFieldName, uploadFileName, mimeType) {
    var parts = [];
    for (var i = 0; i < fields.length; i++) {
      parts.push(
        "--" + boundary + "\r\n" +
        'Content-Disposition: form-data; name="' + fields[i].name + '"\r\n\r\n' +
        fields[i].value + "\r\n"
      );
    }
    parts.push(
      "--" + boundary + "\r\n" +
      'Content-Disposition: form-data; name="' + fileFieldName + '"; filename="' + uploadFileName + '"\r\n' +
      "Content-Type: " + mimeType + "\r\n\r\n"
    );
    var preamble = Buffer.from(parts.join(""), "utf8");
    var epilogue = Buffer.from("\r\n--" + boundary + "--\r\n", "utf8");
    return { preamble: preamble, epilogue: epilogue };
  }

  function uploadVideoFile(filePath, opts, onProgress) {
    var cfg = opts || {};
    var host = cfg.host || "catbox";

    return new Promise(function (resolve, reject) {
      if (!http || !https) {
        reject(new Error("وحدة الشبكة (http/https) غير متوفرة في بيئة Node الحالية."));
        return;
      }

      var hasDiskFile = Boolean(filePath && fs && fs.existsSync(filePath));
      var fileObj = (!hasDiskFile && cfg.fileObj && typeof cfg.fileObj.size === "number") ? cfg.fileObj : null;
      var totalSize = 0;
      var effectiveName = "";

      if (hasDiskFile) {
        var stat;
        try {
          stat = fs.statSync(filePath);
        } catch (eStat) {
          reject(new Error("تعذر قراءة معلومات الفيديو: " + eStat.message));
          return;
        }
        if (!stat.isFile() || stat.size <= 0) {
          reject(new Error("ملف الفيديو فارغ أو غير صالح."));
          return;
        }
        totalSize = stat.size;
        effectiveName = filePath;
      } else if (fileObj) {
        if (fileObj.size <= 0 || typeof fileObj.slice !== "function") {
          reject(new Error("ملف الفيديو فارغ أو غير صالح."));
          return;
        }
        totalSize = fileObj.size;
        effectiveName = cfg.fileName || fileObj.name || filePath || "video.mp4";
      } else {
        reject(new Error("ملف الفيديو غير موجود: " + (cfg.fileName || filePath || "")));
        return;
      }

      var maxBytes = MAX_SIZES[host] || MAX_SIZES.catbox;
      if (totalSize > maxBytes) {
        var maxMb = Math.round(maxBytes / (1024 * 1024));
        reject(new Error("حجم الفيديو أكبر من الحد المسموح (" + maxMb + " ميجابايت)."));
        return;
      }

      var endpointUrl = cfg.endpointUrl || "";
      var fields = [];
      var fileFieldName = "fileToUpload";

      if (host === "cloudinary") {
        var cloudName = String(cfg.cloudName || "").trim();
        var uploadPreset = String(cfg.uploadPreset || "").trim();
        if (!cloudName || !uploadPreset) {
          reject(new Error("الرجاء إدخال Cloud Name و Upload Preset لحساب Cloudinary أولاً."));
          return;
        }
        if (!endpointUrl) {
          endpointUrl = "https://api.cloudinary.com/v1_1/" + encodeURIComponent(cloudName) + "/video/upload";
        }
        fields.push({ name: "upload_preset", value: uploadPreset });
        fileFieldName = "file";
      } else {
        if (!endpointUrl) {
          endpointUrl = "https://catbox.moe/user/api.php";
        }
        fields.push({ name: "reqtype", value: "fileupload" });
        fileFieldName = "fileToUpload";
      }

      var parsedEndpoint;
      try {
        parsedEndpoint = parseEndpointUrl(endpointUrl);
      } catch (eUrl) {
        reject(new Error("رابط خدمة الرفع غير صالح: " + endpointUrl));
        return;
      }

      var boundary = "----PrintShopQRVideo" + Date.now() + Math.floor(Math.random() * 100000);
      var uploadName = sanitizeUploadFilename(effectiveName);
      var mime = getMimeType(effectiveName);
      var env = buildMultipartEnvelope(boundary, fields, fileFieldName, uploadName, mime);
      var totalContentLength = env.preamble.length + totalSize + env.epilogue.length;

      var transport = parsedEndpoint.protocol === "http:" ? http : https;
      var port = parsedEndpoint.port ? parseInt(parsedEndpoint.port, 10) : (parsedEndpoint.protocol === "http:" ? 80 : 443);

      var reqOpts = {
        protocol: parsedEndpoint.protocol,
        hostname: parsedEndpoint.hostname,
        port: port,
        path: parsedEndpoint.path,
        method: "POST",
        headers: {
          "Content-Type": "multipart/form-data; boundary=" + boundary,
          "Content-Length": totalContentLength,
          "User-Agent": "VectorQRVideoUploader/1.0"
        },
        timeout: 180000
      };

      var activeStream = null;
      var settled = false;
      function fail(msg) {
        if (settled) return;
        settled = true;
        if (activeStream) {
          try { activeStream.destroy(); } catch (eD0) {}
        }
        reject(new Error(msg));
      }

      function emitProgress(sentBytes, pct) {
        if (typeof onProgress === "function") {
          try { onProgress({ sentBytes: sentBytes, totalBytes: totalSize, percent: pct }); } catch (eP) {}
        }
      }

      var req = transport.request(reqOpts, function (res) {
        var chunks = [];
        res.on("data", function (chunk) { chunks.push(chunk); });
        res.on("end", function () {
          if (settled) return;
          var body = Buffer.concat(chunks).toString("utf8").trim();
          if (res.statusCode < 200 || res.statusCode >= 300) {
            fail("فشل رفع الفيديو (HTTP " + res.statusCode + "): " + body.slice(0, 180));
            return;
          }
          if (host === "cloudinary") {
            try {
              var json = JSON.parse(body);
              var finalUrl = json.secure_url || json.url;
              if (!finalUrl) {
                fail((json.error && json.error.message) ? json.error.message : "لم يُرجع Cloudinary رابطاً صالحاً.");
                return;
              }
              settled = true;
              resolve({ ok: true, url: finalUrl, host: host, sizeBytes: totalSize });
            } catch (eJson) {
              fail("استجابة غير صالحة من Cloudinary: " + body.slice(0, 140));
            }
            return;
          }

          if (!/^https?:\/\/\S+$/i.test(body)) {
            fail("رفض الخادم رفع الفيديو: " + body.slice(0, 160));
            return;
          }
          settled = true;
          resolve({ ok: true, url: body, host: host, sizeBytes: totalSize });
        });
      });

      req.on("timeout", function () {
        try { req.destroy(); } catch (eD) {}
        fail("انتهت مهلة رفع الفيديو — تحقق من سرعة الاتصال وحاول مرة أخرى.");
      });

      req.on("error", function (err) {
        fail("تعذر الاتصال بخدمة رفع الفيديو: " + (err && err.message ? err.message : String(err)));
      });

      emitProgress(0, 0);
      req.write(env.preamble);

      if (hasDiskFile) {
        var sentBytes = 0;
        var rs = fs.createReadStream(filePath, { highWaterMark: 256 * 1024 });
        activeStream = rs;
        rs.on("data", function (chunk) {
          if (settled) return;
          sentBytes += chunk.length;
          emitProgress(sentBytes, Math.min(99, Math.round((sentBytes / totalSize) * 100)));
          var canContinue = req.write(chunk);
          if (!canContinue) {
            rs.pause();
            req.once("drain", function () {
              if (!settled) rs.resume();
            });
          }
        });

        rs.on("error", function (rsErr) {
          try { req.destroy(); } catch (eD) {}
          fail("فشلت قراءة ملف الفيديو: " + rsErr.message);
        });

        rs.on("end", function () {
          if (settled) return;
          emitProgress(totalSize, 100);
          req.end(env.epilogue);
        });
      } else {
        var CHUNK_SIZE = 2 * 1024 * 1024;
        var offset = 0;
        function pumpNextSlice() {
          if (settled) return;
          if (offset >= totalSize) {
            emitProgress(totalSize, 100);
            req.end(env.epilogue);
            return;
          }
          var endOff = Math.min(totalSize, offset + CHUNK_SIZE);
          var blobSlice = fileObj.slice(offset, endOff);
          readBlobSliceAsBuffer(blobSlice).then(function (buf) {
            if (settled) return;
            offset = endOff;
            emitProgress(offset, Math.min(99, Math.round((offset / totalSize) * 100)));
            var canContinue = req.write(buf);
            if (canContinue) {
              pumpNextSlice();
            } else {
              req.once("drain", function () {
                if (!settled) pumpNextSlice();
              });
            }
          }).catch(function (sliceErr) {
            try { req.destroy(); } catch (eD) {}
            fail("فشلت قراءة ملف الفيديو: " + (sliceErr && sliceErr.message ? sliceErr.message : String(sliceErr)));
          });
        }
        pumpNextSlice();
      }
    });
  }

  return {
    uploadVideoFile: uploadVideoFile,
    sanitizeUploadFilename: sanitizeUploadFilename,
    MAX_SIZES: MAX_SIZES
  };
});
