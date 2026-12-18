// Pure ES3 ExtendScript host for Vector QR & Barcode (Adobe Illustrator CEP Panel)
// Do NOT use ES6 syntax (let, const, arrow functions, template literals, JSON, Array.map, String.trim).

var QrBarcodeHost = (function () {
    var PT_PER_CM = 28.3464567;
    var PT_PER_MM = 2.83464567;

    // ---------- ES3 Utilities & JSON ----------

    function isArray(v) {
        return v !== null && typeof v === "object" && (v instanceof Array || (typeof v.length === "number" && typeof v.splice === "function"));
    }

    function escapeJsonString(str) {
        var s = String(str);
        var out = '"';
        for (var i = 0; i < s.length; i++) {
            var ch = s.charAt(i);
            var code = s.charCodeAt(i);
            if (ch === '"') out += '\\"';
            else if (ch === '\\') out += '\\\\';
            else if (ch === '\b') out += '\\b';
            else if (ch === '\f') out += '\\f';
            else if (ch === '\n') out += '\\n';
            else if (ch === '\r') out += '\\r';
            else if (ch === '\t') out += '\\t';
            else if (code < 32) {
                var hex = code.toString(16);
                while (hex.length < 4) hex = "0" + hex;
                out += "\\u" + hex;
            } else {
                out += ch;
            }
        }
        return out + '"';
    }

    function toJSON(val) {
        if (val === null || val === undefined) return "null";
        var t = typeof val;
        if (t === "number") return isFinite(val) ? String(val) : "null";
        if (t === "boolean") return val ? "true" : "false";
        if (t === "string") return escapeJsonString(val);
        if (isArray(val)) {
            var arrParts = [];
            for (var i = 0; i < val.length; i++) arrParts.push(toJSON(val[i]));
            return "[" + arrParts.join(",") + "]";
        }
        if (t === "object") {
            var objParts = [];
            for (var k in val) {
                if (val.hasOwnProperty(k) && typeof val[k] !== "function" && val[k] !== undefined) {
                    objParts.push(escapeJsonString(k) + ":" + toJSON(val[k]));
                }
            }
            return "{" + objParts.join(",") + "}";
        }
        return "null";
    }

    function fromJSON(str) {
        var text = String(str);
        var at = 0;
        var ch = text.charAt(at);

        function next(c) {
            if (c && c !== ch) throw new Error("Expected '" + c + "' instead of '" + ch + "'");
            at += 1;
            ch = text.charAt(at);
            return ch;
        }
        function white() {
            while (ch && ch <= " ") next();
        }
        function parseString() {
            var out = "";
            if (ch === '"') {
                while (next()) {
                    if (ch === '"') { next(); return out; }
                    if (ch === "\\") {
                        next();
                        if (ch === "u") {
                            var uffff = 0;
                            for (var i = 0; i < 4; i++) {
                                var hex = parseInt(next(), 16);
                                if (!isFinite(hex)) break;
                                uffff = uffff * 16 + hex;
                            }
                            out += String.fromCharCode(uffff);
                        } else if (ch === "b") out += "\b";
                        else if (ch === "f") out += "\f";
                        else if (ch === "n") out += "\n";
                        else if (ch === "r") out += "\r";
                        else if (ch === "t") out += "\t";
                        else out += ch;
                    } else {
                        out += ch;
                    }
                }
            }
            throw new Error("Bad JSON string");
        }
        function parseNumber() {
            var s = "";
            if (ch === "-") { s = "-"; next("-"); }
            while (ch >= "0" && ch <= "9") { s += ch; next(); }
            if (ch === ".") { s += "."; while (next() && ch >= "0" && ch <= "9") s += ch; }
            if (ch === "e" || ch === "E") {
                s += ch; next();
                if (ch === "-" || ch === "+") { s += ch; next(); }
                while (ch >= "0" && ch <= "9") { s += ch; next(); }
            }
            var n = +s;
            if (!isFinite(n)) throw new Error("Bad JSON number");
            return n;
        }
        function parseWord() {
            if (ch === "t") { next("t"); next("r"); next("u"); next("e"); return true; }
            if (ch === "f") { next("f"); next("a"); next("l"); next("s"); next("e"); return false; }
            if (ch === "n") { next("n"); next("u"); next("l"); next("l"); return null; }
            throw new Error("Unexpected token '" + ch + "'");
        }
        function parseArray() {
            var arr = [];
            if (ch === "[") {
                next("["); white();
                if (ch === "]") { next("]"); return arr; }
                while (ch) {
                    arr.push(parseValue()); white();
                    if (ch === "]") { next("]"); return arr; }
                    next(","); white();
                }
            }
            throw new Error("Bad JSON array");
        }
        function parseObject() {
            var obj = {};
            if (ch === "{") {
                next("{"); white();
                if (ch === "}") { next("}"); return obj; }
                while (ch) {
                    var key = parseString(); white(); next(":");
                    obj[key] = parseValue(); white();
                    if (ch === "}") { next("}"); return obj; }
                    next(","); white();
                }
            }
            throw new Error("Bad JSON object");
        }
        function parseValue() {
            white();
            if (ch === "{") return parseObject();
            if (ch === "[") return parseArray();
            if (ch === '"') return parseString();
            if (ch === "-" || (ch >= "0" && ch <= "9")) return parseNumber();
            return parseWord();
        }
        return parseValue();
    }

    function readUtf8File(filePath) {
        var f = new File(filePath);
        if (!f.exists) throw new Error("File not found: " + filePath);
        f.encoding = "UTF-8";
        if (!f.open("r")) throw new Error("Cannot open file: " + filePath);
        var txt = f.read();
        f.close();
        return txt;
    }

    function decodeArg(argEncoded) {
        if (!argEncoded) return {};
        return fromJSON(decodeURIComponent(String(argEncoded)));
    }

    // ---------- Illustrator DOM Helpers ----------

    function unlockLayer(layer) {
        if (!layer) return;
        try { layer.locked = false; } catch (e1) {}
        try { layer.visible = true; } catch (e2) {}
    }

    function isInIsolationMode(doc) {
        try {
            if (!doc || !doc.layers) return false;
            for (var i = 0; i < doc.layers.length; i++) {
                if (doc.layers[i].name === "Isolation Mode") return true;
            }
        } catch (e) {}
        return false;
    }

    function findWritableParent(doc, refItem) {
        var cur = null;
        try { cur = refItem ? refItem.parent : null; } catch (e0) { cur = null; }
        while (cur) {
            try {
                var tn = cur.typename;
                if (tn === "Document") { cur = null; break; }
                if (tn === "CompoundPathItem" || (tn === "GroupItem" && cur.clipped)) {
                    cur = cur.parent;
                    continue;
                }
                if ((tn === "Layer" || tn === "GroupItem") && cur.groupItems && cur.pathItems) break;
                cur = cur.parent;
            } catch (e1) {
                cur = null;
                break;
            }
        }
        if (!cur) {
            try { cur = doc.activeLayer; } catch (e2) {}
            if (!cur && doc.layers && doc.layers.length > 0) cur = doc.layers[0];
        }
        unlockLayer(cur);
        return cur;
    }

    function getWritableContainer(doc, name, moveToTop, refItem) {
        if (!isInIsolationMode(doc)) {
            try {
                var target = null;
                try { target = doc.layers.getByName(name); }
                catch (eGet) {
                    target = doc.layers.add();
                    target.name = name;
                }
                unlockLayer(target);
                if (moveToTop) {
                    try { target.zOrder(ZOrderMethod.BRINGTOFRONT); } catch (eZ) {}
                }
                return { container: target, isFallback: false, name: target.name };
            } catch (eLayer) {}
        }

        var parent = findWritableParent(doc, refItem);
        var grp = parent.groupItems.add();
        grp.name = name;
        unlockLayer(grp);
        return { container: grp, isFallback: true, name: name };
    }

    function hexToRgbTuple(hexStr) {
        var s = String(hexStr || "#000000").replace(/^#/, "");
        if (s.length === 3) {
            s = s.charAt(0) + s.charAt(0) + s.charAt(1) + s.charAt(1) + s.charAt(2) + s.charAt(2);
        }
        var n = parseInt(s, 16);
        if (isNaN(n)) return [0, 0, 0];
        return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }

    function makeDocColor(doc, colorMode, customHex) {
        var isCmyk = (doc.documentColorSpace === DocumentColorSpace.CMYK);
        if (colorMode === "white") {
            if (isCmyk) {
                var cw = new CMYKColor();
                cw.cyan = 0; cw.magenta = 0; cw.yellow = 0; cw.black = 0;
                return cw;
            }
            var rw = new RGBColor();
            rw.red = 255; rw.green = 255; rw.blue = 255;
            return rw;
        }
        if (colorMode === "custom" && customHex) {
            var rgb = hexToRgbTuple(customHex);
            if (isCmyk) {
                var r1 = rgb[0] / 255.0, g1 = rgb[1] / 255.0, b1 = rgb[2] / 255.0;
                var k = 1.0 - Math.max(r1, Math.max(g1, b1));
                var cc = new CMYKColor();
                if (k >= 0.999) {
                    cc.cyan = 0; cc.magenta = 0; cc.yellow = 0; cc.black = 100;
                } else {
                    cc.cyan = Math.round(((1 - r1 - k) / (1 - k)) * 100);
                    cc.magenta = Math.round(((1 - g1 - k) / (1 - k)) * 100);
                    cc.yellow = Math.round(((1 - b1 - k) / (1 - k)) * 100);
                    cc.black = Math.round(k * 100);
                }
                return cc;
            }
            var rc = new RGBColor();
            rc.red = rgb[0]; rc.green = rgb[1]; rc.blue = rgb[2];
            return rc;
        }
        // Pure print black K=100% in CMYK or 0,0,0 in RGB
        if (isCmyk) {
            var cb = new CMYKColor();
            cb.cyan = 0; cb.magenta = 0; cb.yellow = 0; cb.black = 100;
            return cb;
        }
        var rb = new RGBColor();
        rb.red = 0; rb.green = 0; rb.blue = 0;
        return rb;
    }

    // ---------- Public API ----------

    function getCanvasInfo() {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: true, hasDoc: false });
            }
            var doc = app.activeDocument;
            var abIdx = doc.artboards.getActiveArtboardIndex();
            var r = doc.artboards[abIdx].artboardRect;
            return toJSON({
                ok: true,
                hasDoc: true,
                docName: doc.name,
                colorSpace: doc.documentColorSpace === DocumentColorSpace.CMYK ? "CMYK" : "RGB",
                artboardName: doc.artboards[abIdx].name,
                artboardRect: [r[0], r[1], r[2], r[3]],
                artboardCenter: [(r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0],
                inIsolationMode: isInIsolationMode(doc)
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function renderSingleQrGroup(container, doc, spec, L, T, sizePt, fgColor, whiteColor, colorMode, groupName, labelText, showLabel) {
        var qrGroup = container.groupItems.add();
        qrGroup.name = groupName || "QR_Code";

        var shapeCount = 0;
        if (spec.addWhiteBg !== false) {
            var bgRect = qrGroup.pathItems.rectangle(T, L, sizePt, sizePt);
            bgRect.name = "QR_Background";
            bgRect.filled = true;
            bgRect.fillColor = whiteColor;
            bgRect.stroked = false;
            shapeCount += 1;
        }

        var rects = spec.rects || [];
        for (var i = 0; i < rects.length; i++) {
            var rr = rects[i];
            var p = qrGroup.pathItems.rectangle(T - rr.y * sizePt, L + rr.x * sizePt, rr.w * sizePt, rr.h * sizePt);
            p.filled = true;
            p.fillColor = fgColor;
            p.stroked = false;
            shapeCount += 1;
        }

        var circles = spec.circles || [];
        for (var c = 0; c < circles.length; c++) {
            var cc = circles[c];
            var dPt = cc.r * 2.0 * sizePt;
            var ell = qrGroup.pathItems.ellipse(T - (cc.cy - cc.r) * sizePt, L + (cc.cx - cc.r) * sizePt, dPt, dPt);
            ell.filled = true;
            ell.fillColor = fgColor;
            ell.stroked = false;
            shapeCount += 1;
        }

        var rRects = spec.roundedRects || [];
        for (var ri = 0; ri < rRects.length; ri++) {
            var rd = rRects[ri];
            var radPt = rd.rx * sizePt;
            var rp = qrGroup.pathItems.roundedRectangle(
                T - rd.y * sizePt,
                L + rd.x * sizePt,
                rd.w * sizePt,
                rd.h * sizePt,
                radPt,
                radPt
            );
            rp.filled = true;
            rp.fillColor = fgColor;
            rp.stroked = false;
            shapeCount += 1;
        }

        if (spec.logoBox) {
            var lb = spec.logoBox;
            var guideBox = qrGroup.pathItems.rectangle(
                T - lb.y * sizePt,
                L + lb.x * sizePt,
                lb.w * sizePt,
                lb.h * sizePt
            );
            guideBox.name = "Logo_Safe_Area";
            guideBox.filled = false;
            guideBox.stroked = true;
            guideBox.strokeWidth = 0.5;
            guideBox.strokeColor = fgColor;
            try { guideBox.guides = true; } catch (eG) {}
        }

        if (spec.playBadge && spec.playBadge.tri && spec.playBadge.tri.length >= 3) {
            var pb = spec.playBadge;
            var badgeDiam = pb.r * 2.0 * sizePt;
            var badgeBg = qrGroup.pathItems.ellipse(
                T - (pb.cy - pb.r) * sizePt,
                L + (pb.cx - pb.r) * sizePt,
                badgeDiam,
                badgeDiam
            );
            badgeBg.name = "Play_Badge_BG";
            badgeBg.filled = true;
            badgeBg.fillColor = fgColor;
            badgeBg.stroked = false;
            shapeCount += 1;

            var triPath = qrGroup.pathItems.add();
            var triCoords = [];
            for (var ti = 0; ti < pb.tri.length; ti++) {
                triCoords.push([L + pb.tri[ti][0] * sizePt, T - pb.tri[ti][1] * sizePt]);
            }
            triPath.name = "Play_Icon";
            triPath.setEntirePath(triCoords);
            triPath.closed = true;
            triPath.stroked = false;
            triPath.filled = true;
            triPath.fillColor = (colorMode === "white") ? makeDocColor(doc, "k100", null) : whiteColor;
            shapeCount += 1;
        }

        if (showLabel && labelText) {
            var tf = qrGroup.textFrames.add();
            tf.name = "QR_Label";
            tf.contents = String(labelText);
            var lblSize = Math.max(7.0, Math.min(11.0, sizePt * 0.11));
            try {
                tf.textRange.characterAttributes.size = lblSize;
                tf.textRange.characterAttributes.fillColor = fgColor;
                if (typeof Justification !== "undefined") {
                    tf.textRange.paragraphAttributes.justification = Justification.CENTER;
                }
            } catch (eTxt) {}
            try {
                tf.position = [L + sizePt / 2.0, T - sizePt - 11.0];
                var tb = tf.geometricBounds;
                var tCx = (tb[0] + tb[2]) / 2.0;
                tf.translate((L + sizePt / 2.0) - tCx, 0);
            } catch (ePos) {}
        }

        return shapeCount;
    }

    function drawVectorQR(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح في إليستريتور." });
            }
            var doc = app.activeDocument;
            var cfg = decodeArg(argEncoded);
            var spec = cfg.specJsonPath ? fromJSON(readUtf8File(cfg.specJsonPath)) : cfg.spec;
            if (!spec || !spec.ok) {
                return toJSON({ ok: false, error: (spec && spec.error) ? spec.error : "بيانات QR غير صالحة." });
            }

            var sizeCm = parseFloat(cfg.sizeCm);
            if (isNaN(sizeCm) || sizeCm <= 0) sizeCm = 4.0;
            var sizePt = sizeCm * PT_PER_CM;

            var abIdx = doc.artboards.getActiveArtboardIndex();
            var abRect = doc.artboards[abIdx].artboardRect;
            var abCx = (abRect[0] + abRect[2]) / 2.0;
            var abCy = (abRect[1] + abRect[3]) / 2.0;
            var L = abCx - sizePt / 2.0;
            var T = abCy + sizePt / 2.0;

            var refItem = (doc.selection && doc.selection.length > 0) ? doc.selection[0] : null;
            var target = getWritableContainer(doc, cfg.layerName || "QR_Codes", true, refItem);
            var colorMode = cfg.colorMode || "k100";
            var fgColor = makeDocColor(doc, colorMode, cfg.customHex);
            var whiteColor = makeDocColor(doc, "white", null);

            var shapeCount = renderSingleQrGroup(
                target.container, doc, spec, L, T, sizePt,
                fgColor, whiteColor, colorMode, "QR_Code",
                cfg.label || "", Boolean(cfg.showLabel)
            );

            try { app.redraw(); } catch (eR) {}
            return toJSON({
                ok: true,
                shapeCount: shapeCount,
                layerName: target.name,
                usedIsolationFallback: target.isFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function drawVectorQrBatch(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح في إليستريتور." });
            }
            var doc = app.activeDocument;
            var cfg = decodeArg(argEncoded);
            var job = cfg.jobJsonPath ? fromJSON(readUtf8File(cfg.jobJsonPath)) : cfg;
            var items = (job && job.items) ? job.items : [];
            if (items.length === 0) {
                return toJSON({ ok: false, error: "لا توجد رموز QR صالحة للرسم." });
            }

            var sizeCm = parseFloat(job.sizeCm);
            if (isNaN(sizeCm) || sizeCm <= 0) sizeCm = 3.5;
            var sizePt = sizeCm * PT_PER_CM;
            var showLabel = (job.showLabel === true);

            var abIdx = doc.artboards.getActiveArtboardIndex();
            var abRect = doc.artboards[abIdx].artboardRect;
            var abCx = (abRect[0] + abRect[2]) / 2.0;
            var abCy = (abRect[1] + abRect[3]) / 2.0;

            var refItem = (doc.selection && doc.selection.length > 0) ? doc.selection[0] : null;
            var target = getWritableContainer(doc, job.layerName || "Video_QR", true, refItem);
            var colorMode = job.colorMode || "k100";
            var fgColor = makeDocColor(doc, colorMode, job.customHex);
            var whiteColor = makeDocColor(doc, "white", null);

            var cols = Math.min(3, items.length);
            var rows = Math.ceil(items.length / cols);
            var gapX = 20.0;
            var gapY = showLabel ? 32.0 : 20.0;
            var cellH = sizePt + (showLabel ? 16.0 : 0.0);
            var gridW = cols * sizePt + (cols - 1) * gapX;
            var gridH = rows * cellH + (rows - 1) * gapY;
            var startX = abCx - gridW / 2.0;
            var startY = abCy + gridH / 2.0;

            var totalShapes = 0;
            for (var i = 0; i < items.length; i++) {
                var it = items[i];
                var colIdx = i % cols;
                var rowIdx = Math.floor(i / cols);
                var L = startX + colIdx * (sizePt + gapX);
                var T = startY - rowIdx * (cellH + gapY);
                var grpName = String(it.name || ("Video_QR_" + (i + 1)));
                totalShapes += renderSingleQrGroup(
                    target.container, doc, it.spec, L, T, sizePt,
                    fgColor, whiteColor, colorMode, grpName,
                    it.label || "", showLabel
                );
            }

            try { app.redraw(); } catch (eR) {}
            return toJSON({
                ok: true,
                drawnCount: items.length,
                shapeCount: totalShapes,
                layerName: target.name,
                usedIsolationFallback: target.isFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function toWesternDigits(str) {
        var s = String(str === null || str === undefined ? "" : str);
        var out = "";
        for (var i = 0; i < s.length; i++) {
            var c = s.charCodeAt(i);
            if (c >= 0x0660 && c <= 0x0669) {
                out += String.fromCharCode(48 + (c - 0x0660));
            } else if (c >= 0x06F0 && c <= 0x06F9) {
                out += String.fromCharCode(48 + (c - 0x06F0));
            } else {
                out += s.charAt(i);
            }
        }
        return out;
    }

    function pickLatinBarcodeFont() {
        // Strictly Latin-only fonts (zero Arabic-Indic U+0660..U+0669 glyphs!) so Illustrator ME's
        // Hindi-Digits / Arabic-Language preference can NEVER turn English 0-9 into Arabic numerals!
        var preferred = [
            "OCRB", "OCR-B", "OCRBStd", "OCRB10PitchBT-Regular",
            "Consolas", "Consolas-Regular",
            "LucidaConsole",
            "MyriadPro-Regular", "MyriadPro-Semibold",
            "Verdana", "TrebuchetMS", "Bahnschrift",
            "Roboto-Regular", "Inter-Regular", "OpenSans-Regular",
            "Helvetica"
        ];
        for (var i = 0; i < preferred.length; i++) {
            try {
                var f = app.textFonts.getByName(preferred[i]);
                if (f) return f;
            } catch (eF) {}
        }
        return null;
    }

    function drawVectorBarcodes(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح في إليستريتور." });
            }
            var doc = app.activeDocument;
            var cfg = decodeArg(argEncoded);
            var job = cfg.jobJsonPath ? fromJSON(readUtf8File(cfg.jobJsonPath)) : cfg;
            var items = (job && job.items) ? job.items : [];
            if (items.length === 0) {
                return toJSON({ ok: false, error: "لا توجد باركودات صالحة للرسم." });
            }

            var widthCm = parseFloat(job.widthCm);
            if (isNaN(widthCm) || widthCm <= 0) widthCm = 3.8;
            var heightCm = parseFloat(job.heightCm);
            if (isNaN(heightCm) || heightCm <= 0) heightCm = 2.0;
            var showText = (job.showText !== false);
            var addWhiteBg = (job.addWhiteBg !== false);

            var widthPt = widthCm * PT_PER_CM;
            var heightPt = heightCm * PT_PER_CM;
            var latinFont = showText ? pickLatinBarcodeFont() : null;

            var abIdx = doc.artboards.getActiveArtboardIndex();
            var abRect = doc.artboards[abIdx].artboardRect;
            var abCx = (abRect[0] + abRect[2]) / 2.0;
            var abCy = (abRect[1] + abRect[3]) / 2.0;

            var refItem = (doc.selection && doc.selection.length > 0) ? doc.selection[0] : null;
            var target = getWritableContainer(doc, job.layerName || "Barcodes", true, refItem);
            var fgColor = makeDocColor(doc, job.colorMode || "k100", job.customHex);
            var whiteColor = makeDocColor(doc, "white", null);

            var cols = Math.min(3, items.length);
            var rows = Math.ceil(items.length / cols);
            var gapPt = 16.0;
            var gridW = cols * widthPt + (cols - 1) * gapPt;
            var gridH = rows * heightPt + (rows - 1) * gapPt;
            var startX = abCx - gridW / 2.0;
            var startY = abCy + gridH / 2.0;

            var drawnCount = 0;
            for (var i = 0; i < items.length; i++) {
                var spec = items[i];
                var westernCode = toWesternDigits(spec.code || "");
                var colIdx = i % cols;
                var rowIdx = Math.floor(i / cols);
                var L = startX + colIdx * (widthPt + gapPt);
                var T = startY - rowIdx * (heightPt + gapPt);

                var grp = target.container.groupItems.add();
                grp.name = "Barcode_" + String(westernCode || (i + 1));

                if (addWhiteBg) {
                    var bg = grp.pathItems.rectangle(T, L, widthPt, heightPt);
                    bg.name = "Barcode_BG";
                    bg.filled = true;
                    bg.fillColor = whiteColor;
                    bg.stroked = false;
                }

                // Exact Width x Height geometry:
                // - With white background: full box = exact widthPt x heightPt (bars + quiet zones + text inside)
                // - Without white background: bars span exact widthPt and bars+text span exact heightPt!
                var qzMod = addWhiteBg ? 9 : 0;
                var totalWithQz = spec.totalModules + 2 * qzMod;
                var modW = widthPt / totalWithQz;
                var barPadY = addWhiteBg ? Math.min(4.0, heightPt * 0.07) : 0.0;
                var labelH = showText ? Math.max(7.0, Math.min(16.0, heightPt * 0.24)) : 0.0;
                var barTop = T - barPadY;
                var shortH = Math.max(6.0, heightPt - barPadY * 2 - labelH);
                var tallH = Math.max(shortH, heightPt - barPadY * 2 - labelH * 0.42);

                var bars = spec.bars || [];
                for (var b = 0; b < bars.length; b++) {
                    var bar = bars[b];
                    var bx = L + (qzMod + bar.x) * modW;
                    var bw = bar.w * modW;
                    var bh = bar.tall ? tallH : shortH;
                    var bp = grp.pathItems.rectangle(barTop, bx, bw, bh);
                    bp.filled = true;
                    bp.fillColor = fgColor;
                    bp.stroked = false;
                }

                if (showText) {
                    var tf = grp.textFrames.add();
                    tf.name = "Barcode_Text";
                    tf.contents = westernCode;
                    var fontSize = Math.max(5.5, Math.min(14.0, labelH * 0.86));
                    // IMPORTANT (Illustrator 28.x C++ DOM bug): NEVER cache both
                    // tf.textRange.characterAttributes and tf.textRange.paragraphAttributes
                    // in variables at the same time — accessing paragraphAttributes invalidates
                    // the cached characterAttributes wrapper and crashes Illustrator on write!
                    try {
                        if (latinFont) {
                            tf.textRange.characterAttributes.textFont = latinFont;
                        }
                        tf.textRange.characterAttributes.size = fontSize;
                        tf.textRange.characterAttributes.fillColor = fgColor;
                        if (typeof LanguageType !== "undefined" && LanguageType.ENGLISH !== undefined) {
                            try { tf.textRange.characterAttributes.language = LanguageType.ENGLISH; } catch (eLang) {}
                        }
                        if (typeof Direction !== "undefined" && Direction.LEFTTORIGHT !== undefined) {
                            try { tf.textRange.characterAttributes.direction = Direction.LEFTTORIGHT; } catch (eD1) {}
                            try { tf.textRange.paragraphAttributes.direction = Direction.LEFTTORIGHT; } catch (eD2) {}
                        }
                        if (typeof ComposerEngine !== "undefined" && ComposerEngine.latinCJKComposer !== undefined) {
                            try { tf.textRange.paragraphAttributes.composerEngine = ComposerEngine.latinCJKComposer; } catch (eCE) {}
                        }
                        if (typeof Justification !== "undefined") {
                            tf.textRange.paragraphAttributes.justification = Justification.CENTER;
                        }
                    } catch (eTxt) {}

                    // Fit text cleanly inside exact widthPt x heightPt bounds (never overflows!)
                    try {
                        var maxTxtW = addWhiteBg ? (widthPt - 2.0 * qzMod * modW) : widthPt;
                        if (maxTxtW < widthPt * 0.55) maxTxtW = widthPt * 0.88;
                        var tb0 = tf.geometricBounds;
                        var curTxtW = tb0[2] - tb0[0];
                        if (curTxtW > maxTxtW && curTxtW > 1.0) {
                            var scaleRatio = maxTxtW / curTxtW;
                            tf.textRange.characterAttributes.size = Math.max(4.5, fontSize * scaleRatio);
                        }
                        var targetBottom = T - heightPt + (addWhiteBg ? barPadY * 0.65 : 0.0);
                        tf.position = [L + widthPt / 2.0, targetBottom + labelH];
                        var tb = tf.geometricBounds;
                        var tCx = (tb[0] + tb[2]) / 2.0;
                        var dx = (L + widthPt / 2.0) - tCx;
                        var dy = targetBottom - tb[3];
                        tf.translate(dx, dy);
                    } catch (ePos) {}
                }
                drawnCount += 1;
            }

            try { app.redraw(); } catch (eR) {}
            return toJSON({
                ok: true,
                drawnCount: drawnCount,
                layerName: target.name,
                usedIsolationFallback: target.isFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    return {
        getCanvasInfo: getCanvasInfo,
        drawVectorQR: drawVectorQR,
        drawVectorQrBatch: drawVectorQrBatch,
        drawVectorBarcodes: drawVectorBarcodes
    };
})();
