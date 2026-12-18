// Pure ES3 ExtendScript host for Easy Bulk Names (Adobe Illustrator CEP Panel)
// Do NOT use ES6 syntax (let, const, arrow functions, template literals, JSON, Array.map, String.trim).

var BulkNamesHost = (function () {
    // ---------- ES3 Utilities & JSON ----------

    function trimStr(s) {
        if (s === null || s === undefined) return "";
        return String(s).replace(/^\s+|\s+$/g, "");
    }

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
                if ((tn === "Layer" || tn === "GroupItem") && cur.groupItems && cur.pathItems) {
                    break;
                }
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

    function checkArtboardLimit(doc, countToAdd) {
        if (countToAdd > 0 && (doc.artboards.length + countToAdd) > 100) {
            return "لا يمكن إنشاء " + countToAdd + " صفحة جديدة لأن الحد الأقصى في إليستريتور هو 100 صفحة (الحالي: " + doc.artboards.length + "). استخدم تصدير PDF/PNG لطباعة أي عدد حتى 1000+ اسم.";
        }
        return null;
    }

    function computeNewArtboardsAnchor(doc) {
        var maxRight = null;
        var topY = null;
        for (var i = 0; i < doc.artboards.length; i++) {
            var r = doc.artboards[i].artboardRect;
            if (maxRight === null || r[2] > maxRight) maxRight = r[2];
            if (topY === null || r[1] > topY) topY = r[1];
        }
        if (maxRight === null) return [0, 841.8898];
        return [maxRight + 40, topY];
    }

    function getTrueBounds(item) {
        if (!item) return [0, 0, 0, 0];
        if (item.typename === "GroupItem") {
            var children = item.pageItems;
            if (children && children.length > 0) {
                var minL = null, maxT = null, maxR = null, minB = null;
                for (var i = 0; i < children.length; i++) {
                    var child = children[i];
                    try { if (child.guides) continue; } catch (e) {}
                    var b = getTrueBounds(child);
                    if (minL === null) {
                        minL = b[0]; maxT = b[1]; maxR = b[2]; minB = b[3];
                    } else {
                        if (b[0] < minL) minL = b[0];
                        if (b[1] > maxT) maxT = b[1];
                        if (b[2] > maxR) maxR = b[2];
                        if (b[3] < minB) minB = b[3];
                    }
                }
                if (minL !== null) return [minL, maxT, maxR, minB];
            }
        }
        var gb = item.geometricBounds;
        return [gb[0], gb[1], gb[2], gb[3]];
    }

    function itemIntersectsRect(item, rect) {
        try {
            if (item.hidden || item.locked) return false;
        } catch (e) {}
        var b = getTrueBounds(item);
        return b[2] >= rect[0] - 1 && b[0] <= rect[2] + 1 && b[1] >= rect[3] - 1 && b[3] <= rect[1] + 1;
    }

    function collectTextFramesFromList(items, outList) {
        if (!items) return;
        for (var i = 0; i < items.length; i++) {
            var it = items[i];
            try {
                if (it.hidden || it.locked) continue;
            } catch (e) {}
            if (it.typename === "TextFrame") {
                outList.push(it);
            } else if (it.typename === "GroupItem") {
                collectTextFramesFromList(it.pageItems, outList);
            }
        }
    }

    function collectActiveArtboardTopItems(doc, abRect) {
        var topItems = [];
        for (var li = doc.layers.length - 1; li >= 0; li--) {
            var lyr = doc.layers[li];
            try {
                if (!lyr.visible || lyr.locked) continue;
            } catch (e) {}
            var items = lyr.pageItems;
            for (var pi = items.length - 1; pi >= 0; pi--) {
                var item = items[pi];
                // Top-level item directly owned by this layer (not nested inside a GroupItem)
                try {
                    if (item.parent !== lyr) continue;
                } catch (eP) {}
                if (itemIntersectsRect(item, abRect)) {
                    topItems.push(item);
                }
            }
        }
        return topItems;
    }

    function replaceAllStr(str, findStr, repStr) {
        return String(str).split(findStr).join(repStr);
    }

    function hasInlineTokens(contents) {
        var s = String(contents || "");
        var tokens = ["{\u0627\u0644\u0627\u0633\u0645}", "{\u0627\u0633\u0645}", "{\u0631\u0642\u0645}", "{\u0627\u0644\u0631\u0642\u0645}", "{SERIAL}"];
        for (var i = 0; i < tokens.length; i++) {
            if (s.indexOf(tokens[i]) !== -1) return true;
        }
        for (var k = 1; k <= 10; k++) {
            if (s.indexOf("{" + k + "}") !== -1 || s.indexOf("{\u0627\u0644\u0639\u0645\u0648\u062f" + k + "}") !== -1) {
                return true;
            }
        }
        return false;
    }

    function detectTagInfo(tf) {
        var rawName = "";
        var contents = "";
        try { rawName = String(tf.name || ""); } catch (e1) {}
        try { contents = String(tf.contents || ""); } catch (e2) {}

        var namedMatch = /^\{\{(COL\d+|SERIAL)\}\}$/.exec(rawName);
        if (namedMatch) {
            return { tag: namedMatch[1], mode: "full", preview: contents.substr(0, 28) };
        }

        // Fallback inline token detection inside tf.contents (ES3-safe non-regex check)
        if (hasInlineTokens(contents)) {
            return { tag: "INLINE", mode: "token", preview: contents.substr(0, 28) };
        }
        return null;
    }

    function getJustificationKind(tf) {
        try {
            var j = tf.textRange.paragraphAttributes.justification;
            if (typeof Justification !== "undefined") {
                if (j === Justification.RIGHT || j === Justification.FULLJUSTIFYLASTLINERIGHT) return "right";
                if (j === Justification.LEFT || j === Justification.FULLJUSTIFYLASTLINELEFT) return "left";
            }
        } catch (e) {}
        return "center";
    }

    function readFontSize(tf) {
        try {
            var sz = parseFloat(tf.textRange.characterAttributes.size);
            if (!isNaN(sz) && sz > 0) return sz;
        } catch (e) {}
        return 12.0;
    }

    function readLineCount(tf) {
        try {
            if (tf.lines && typeof tf.lines.length === "number") return tf.lines.length;
        } catch (e) {}
        return 1;
    }

    function snapshotBoundFrames(topItems) {
        var allTfs = [];
        collectTextFramesFromList(topItems, allTfs);
        var bound = [];
        for (var i = 0; i < allTfs.length; i++) {
            var tf = allTfs[i];
            var tagInfo = detectTagInfo(tf);
            if (!tagInfo) continue;
            var b = getTrueBounds(tf);
            bound.push({
                tf: tf,
                tag: tagInfo.tag,
                mode: tagInfo.mode,
                origContents: String(tf.contents || ""),
                origFontSize: readFontSize(tf),
                origLineCount: Math.max(1, readLineCount(tf)),
                origW: Math.max(4, b[2] - b[0]),
                origL: b[0],
                origT: b[1],
                origR: b[2],
                origB: b[3],
                origCx: (b[0] + b[2]) / 2.0,
                origCy: (b[1] + b[3]) / 2.0,
                just: getJustificationKind(tf)
            });
        }
        return bound;
    }

    function substituteInlineTokens(templateText, rowObj) {
        var cols = rowObj.cols || [];
        var serialVal = (rowObj.serial !== undefined && rowObj.serial !== null) ? String(rowObj.serial) : "";
        var out = String(templateText);
        var col1Val = cols.length > 0 ? String(cols[0]) : "";
        out = replaceAllStr(out, "{\u0627\u0644\u0627\u0633\u0645}", col1Val);
        out = replaceAllStr(out, "{\u0627\u0633\u0645}", col1Val);
        out = replaceAllStr(out, "{\u0631\u0642\u0645}", serialVal);
        out = replaceAllStr(out, "{\u0627\u0644\u0631\u0642\u0645}", serialVal);
        out = replaceAllStr(out, "{SERIAL}", serialVal);
        for (var k = 1; k <= 10; k++) {
            var val = (k - 1 < cols.length) ? String(cols[k - 1]) : "";
            out = replaceAllStr(out, "{\u0627\u0644\u0639\u0645\u0648\u062f" + k + "}", val);
            out = replaceAllStr(out, "{" + k + "}", val);
        }
        return out;
    }

    function applyRowToBoundFrames(boundFrames, rowObj, autoFit, minScalePct) {
        var cols = rowObj.cols || [];
        var serialVal = (rowObj.serial !== undefined && rowObj.serial !== null) ? String(rowObj.serial) : "";
        var minScale = Math.max(0.2, Math.min(1.0, (parseFloat(minScalePct) || 60.0) / 100.0));

        for (var i = 0; i < boundFrames.length; i++) {
            var meta = boundFrames[i];
            var tf = meta.tf;
            var newText = meta.origContents;
            if (meta.mode === "full") {
                if (meta.tag === "SERIAL") {
                    newText = serialVal;
                } else {
                    var colMatch = /^COL(\d+)$/.exec(meta.tag);
                    if (colMatch) {
                        var cIdx = parseInt(colMatch[1], 10) - 1;
                        newText = (cIdx >= 0 && cIdx < cols.length) ? String(cols[cIdx]) : "";
                    }
                }
            } else {
                newText = substituteInlineTokens(meta.origContents, rowObj);
            }

            tf.contents = newText;

            // Reset to original baseline font size before fitting
            try { tf.textRange.characterAttributes.size = meta.origFontSize; } catch (eSz0) {}

            if (autoFit) {
                var minFontSize = meta.origFontSize * minScale;
                for (var pass = 0; pass < 3; pass++) {
                    var curSize = readFontSize(tf);
                    var bNow = getTrueBounds(tf);
                    var curW = Math.max(1, bNow[2] - bNow[0]);
                    var curLines = readLineCount(tf);

                    if (curW > meta.origW * 1.03) {
                        var ratioW = meta.origW / curW;
                        var nextSzW = Math.max(minFontSize, curSize * ratioW);
                        if (nextSzW < curSize - 0.1) {
                            try { tf.textRange.characterAttributes.size = nextSzW; } catch (eSz1) {}
                            continue;
                        }
                    } else if (curLines > meta.origLineCount && curLines > 1) {
                        var ratioL = Math.max(0.65, meta.origLineCount / curLines);
                        var nextSzL = Math.max(minFontSize, curSize * ratioL);
                        if (nextSzL < curSize - 0.1) {
                            try { tf.textRange.characterAttributes.size = nextSzL; } catch (eSz2) {}
                            continue;
                        }
                    }
                    break;
                }
            }

            // Re-align position relative to baseline anchor so font scaling stays centered on design
            var bAfter = getTrueBounds(tf);
            var dx = 0;
            if (meta.just === "right") dx = meta.origR - bAfter[2];
            else if (meta.just === "left") dx = meta.origL - bAfter[0];
            else dx = meta.origCx - ((bAfter[0] + bAfter[2]) / 2.0);
            var dy = meta.origCy - ((bAfter[1] + bAfter[3]) / 2.0);
            if (Math.abs(dx) > 0.05 || Math.abs(dy) > 0.05) {
                tf.translate(dx, dy);
            }
        }
    }

    function restoreTemplateFrames(boundFrames) {
        for (var i = 0; i < boundFrames.length; i++) {
            var meta = boundFrames[i];
            try {
                meta.tf.contents = meta.origContents;
                meta.tf.textRange.characterAttributes.size = meta.origFontSize;
                var bAfter = getTrueBounds(meta.tf);
                var dx = meta.origCx - ((bAfter[0] + bAfter[2]) / 2.0);
                var dy = meta.origCy - ((bAfter[1] + bAfter[3]) / 2.0);
                if (Math.abs(dx) > 0.05 || Math.abs(dy) > 0.05) {
                    meta.tf.translate(dx, dy);
                }
            } catch (e) {}
        }
    }

    function sanitizeFilePart(s, fallback) {
        var cleaned = trimStr(s).replace(/[\\\/:*?"<>|]/g, "_").replace(/\s+/g, "_");
        if (!cleaned) return fallback;
        return cleaned.substr(0, 48);
    }

    function makeUniqueName(rawName, usedMap) {
        var key = String(rawName);
        if (!usedMap.hasOwnProperty(key)) {
            usedMap[key] = 1;
            return key;
        }
        usedMap[key] += 1;
        return key + "_" + usedMap[key];
    }

    function createScratchDoc(doc, wPt, hPt) {
        var cs = doc.documentColorSpace;
        try {
            return app.documents.add(cs, wPt, hPt);
        } catch (e) {
            var preset = new DocumentPreset();
            preset.width = wPt;
            preset.height = hPt;
            preset.colorMode = cs;
            return app.documents.addDocument("Print", preset);
        }
    }

    // ---------- Public API ----------

    function getDocumentFields() {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: true, hasDoc: false });
            }
            var doc = app.activeDocument;
            var abIdx = doc.artboards.getActiveArtboardIndex();
            var ab = doc.artboards[abIdx];
            var abRect = ab.artboardRect;
            var sel = doc.selection || [];

            var selTextCount = 0;
            var selTextPreview = "";
            var selTfs = [];
            collectTextFramesFromList(sel, selTfs);
            selTextCount = selTfs.length;
            if (selTextCount > 0) {
                selTextPreview = trimStr(String(selTfs[0].contents || "")).substr(0, 32);
            }

            var topItems = collectActiveArtboardTopItems(doc, abRect);
            var bound = snapshotBoundFrames(topItems);
            var fields = [];
            for (var i = 0; i < bound.length; i++) {
                fields.push({
                    index: i,
                    name: bound[i].tf.name || "",
                    tag: bound[i].tag,
                    preview: trimStr(bound[i].origContents).substr(0, 24),
                    fontSize: Math.round(bound[i].origFontSize * 10) / 10,
                    widthPt: Math.round(bound[i].origW)
                });
            }

            return toJSON({
                ok: true,
                hasDoc: true,
                docName: doc.name,
                activeArtboardName: ab.name,
                artboardCount: doc.artboards.length,
                selectedTextCount: selTextCount,
                selectedTextPreview: selTextPreview,
                fields: fields,
                inIsolationMode: isInIsolationMode(doc)
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function bindSelectedTextToTag(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            var cfg = decodeArg(argEncoded);
            var tag = String(cfg.tag || "COL1");

            var selTfs = [];
            collectTextFramesFromList(sel, selTfs);
            if (selTfs.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد مربع النص داخل التصميم أولاً." });
            }

            var fullTag = "{{" + tag + "}}";
            for (var i = 0; i < selTfs.length; i++) {
                selTfs[i].name = fullTag;
            }
            try { app.redraw(); } catch (eR) {}

            return toJSON({
                ok: true,
                boundCount: selTfs.length,
                tag: tag,
                preview: trimStr(String(selTfs[0].contents || "")).substr(0, 28)
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function unbindAllTags() {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var allTfs = [];
            for (var i = 0; i < doc.layers.length; i++) {
                collectTextFramesFromList(doc.layers[i].pageItems, allTfs);
            }
            var cleared = 0;
            for (var j = 0; j < allTfs.length; j++) {
                if (/^\{\{(COL\d+|SERIAL)\}\}$/.test(String(allTfs[j].name || ""))) {
                    allTfs[j].name = "";
                    cleared += 1;
                }
            }
            return toJSON({ ok: true, cleared: cleared });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function pickExportFolder() {
        try {
            var chosen = Folder.selectDialog("اختر مجلد حفظ الملفات المولّدة");
            if (!chosen) return toJSON({ ok: true, cancelled: true });
            return toJSON({ ok: true, cancelled: false, folderPath: chosen.fsName.replace(/\\/g, "/") });
        } catch (e) {
            return toJSON({ ok: false, error: e.message });
        }
    }

    function runBulkMerge(argEncoded) {
        var prevInteraction = app.userInteractionLevel;
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var cfg = decodeArg(argEncoded);
            var job = fromJSON(readUtf8File(cfg.jobJsonPath));
            var rows = (job && job.rows) ? job.rows : [];
            if (rows.length === 0) {
                return toJSON({ ok: false, error: "لا توجد أسماء أو أرقام لتوليدها." });
            }

            var outputMode = job.outputMode || "artboards";
            var autoFit = (job.autoFit !== false);
            var minScalePct = parseFloat(job.minScalePct);
            if (isNaN(minScalePct) || minScalePct < 20) minScalePct = 60.0;
            var pngDpi = parseFloat(job.pngDpi);
            if (isNaN(pngDpi) || pngDpi < 72) pngDpi = 200.0;

            var activeAbIdx = doc.artboards.getActiveArtboardIndex();
            var abRect = doc.artboards[activeAbIdx].artboardRect;
            var abW = abRect[2] - abRect[0];
            var abH = abRect[1] - abRect[3];

            var topItems = collectActiveArtboardTopItems(doc, abRect);
            if (topItems.length === 0) {
                return toJSON({ ok: false, error: "لا توجد عناصر ظاهرة على الصفحة الحالية." });
            }
            var tmplBound = snapshotBoundFrames(topItems);
            if (tmplBound.length === 0) {
                return toJSON({ ok: false, error: "لم يتم العثور على أي نص مربوط — حدد مربع النص في التصميم واضغط «ربط النص المحدد» أولاً." });
            }

            if (outputMode === "artboards") {
                var abLimitErr = checkArtboardLimit(doc, rows.length);
                if (abLimitErr) return toJSON({ ok: false, error: abLimitErr });

                var anchor = computeNewArtboardsAnchor(doc);
                var abGap = 30;
                var maxCols = 4;
                var created = 0;

                for (var r = 0; r < rows.length; r++) {
                    var row = rows[r];
                    var col = r % maxCols;
                    var rowIdx = Math.floor(r / maxCols);
                    var abL = anchor[0] + col * (abW + abGap);
                    var abT = anchor[1] - rowIdx * (abH + abGap);
                    var newAb;
                    try {
                        newAb = doc.artboards.add([abL, abT, abL + abW, abT - abH]);
                    } catch (eAb) {
                        if (isInIsolationMode(doc)) {
                            return toJSON({ ok: false, error: "أنت داخل وضع العزل (Isolation Mode) — اضغط Esc أولاً للخروج من العزل." });
                        }
                        throw eAb;
                    }
                    newAb.name = sanitizeFilePart(row.fileName || ("Item_" + (r + 1)), "Item_" + (r + 1));

                    var dx = abL - abRect[0];
                    var dy = abT - abRect[1];
                    var dupTop = [];
                    for (var ti = 0; ti < topItems.length; ti++) {
                        var src = topItems[ti];
                        var dup = src.duplicate(src.parent, ElementPlacement.PLACEATEND);
                        dup.translate(dx, dy);
                        dupTop.push(dup);
                    }
                    var rowBound = snapshotBoundFrames(dupTop);
                    applyRowToBoundFrames(rowBound, row, autoFit, minScalePct);
                    created += 1;
                }
                try { app.redraw(); } catch (eR1) {}
                return toJSON({ ok: true, count: created, outputMode: outputMode });
            }

            if (outputMode === "layers") {
                var anyFallback = false;
                var refItem = topItems[0];
                for (var li = 0; li < rows.length; li++) {
                    var lRow = rows[li];
                    var lName = sanitizeFilePart(lRow.fileName || ("Item_" + (li + 1)), "Item_" + (li + 1));
                    var wres = getWritableContainer(doc, lName, false, refItem);
                    if (wres.isFallback) anyFallback = true;

                    var lDupTop = [];
                    for (var lti = 0; lti < topItems.length; lti++) {
                        lDupTop.push(topItems[lti].duplicate(wres.container, ElementPlacement.PLACEATEND));
                    }
                    var lBound = snapshotBoundFrames(lDupTop);
                    applyRowToBoundFrames(lBound, lRow, autoFit, minScalePct);
                }
                try { app.redraw(); } catch (eR2) {}
                return toJSON({ ok: true, count: rows.length, outputMode: outputMode, usedIsolationFallback: anyFallback });
            }

            if (outputMode === "export_pdf_files" || outputMode === "export_png_files") {
                var exportDir = String(job.exportDir || "");
                if (!exportDir) {
                    return toJSON({ ok: false, error: "الرجاء اختيار مجلد لحفظ الملفات." });
                }
                var outFolder = new Folder(exportDir);
                if (!outFolder.exists) outFolder.create();

                app.userInteractionLevel = UserInteractionLevel.DONTDISPLAYALERTS;
                var scratch = createScratchDoc(doc, abW, abH);
                var exportedCount = 0;
                var usedNames = {};

                try {
                    try { app.activeDocument = scratch; } catch (eAct) {}
                    var scratchAb = scratch.artboards[0].artboardRect;
                    var scratchLayer = scratch.layers[0];
                    unlockLayer(scratchLayer);

                    var sTop = [];
                    for (var si = 0; si < topItems.length; si++) {
                        sTop.push(topItems[si].duplicate(scratchLayer, ElementPlacement.PLACEATEND));
                    }
                    // Normalize duplicate offset relative to active artboard inside scratch document
                    var sdx = scratchAb[0] - abRect[0];
                    var sdy = scratchAb[1] - abRect[1];
                    for (var sj = 0; sj < sTop.length; sj++) {
                        sTop[sj].translate(sdx, sdy);
                    }

                    // If cross-doc duplicate shifted items globally in some Illustrator builds, align using combined delta
                    var firstTfOrig = tmplBound[0];
                    var sBound = snapshotBoundFrames(sTop);
                    if (sBound.length > 0) {
                        var expectedL = firstTfOrig.origL + sdx;
                        var expectedT = firstTfOrig.origT + sdy;
                        var fixDx = expectedL - sBound[0].origL;
                        var fixDy = expectedT - sBound[0].origT;
                        if (Math.abs(fixDx) > 0.5 || Math.abs(fixDy) > 0.5) {
                            for (var fk = 0; fk < sTop.length; fk++) sTop[fk].translate(fixDx, fixDy);
                            sBound = snapshotBoundFrames(sTop);
                        }
                    }

                    for (var ri = 0; ri < rows.length; ri++) {
                        var eRow = rows[ri];
                        applyRowToBoundFrames(sBound, eRow, autoFit, minScalePct);

                        var baseName = makeUniqueName(sanitizeFilePart(eRow.fileName || ("Item_" + (ri + 1)), "Item_" + (ri + 1)), usedNames);
                        if (outputMode === "export_pdf_files") {
                            var pdfFile = new File(exportDir.replace(/\\/g, "/") + "/" + baseName + ".pdf");
                            var pdfOpts = new PDFSaveOptions();
                            pdfOpts.compatibility = PDFCompatibility.ACROBAT5;
                            pdfOpts.preserveEditability = false;
                            pdfOpts.generateThumbnails = false;
                            scratch.saveAs(pdfFile, pdfOpts);
                        } else {
                            var pngFile = new File(exportDir.replace(/\\/g, "/") + "/" + baseName + ".png");
                            var pngOpts = new ExportOptionsPNG24();
                            pngOpts.transparency = true;
                            pngOpts.artBoardClipping = true;
                            pngOpts.antiAliasing = true;
                            var scalePct = (pngDpi / 72.0) * 100.0;
                            pngOpts.horizontalScale = scalePct;
                            pngOpts.verticalScale = scalePct;
                            scratch.exportFile(pngFile, ExportType.PNG24, pngOpts);
                        }
                        exportedCount += 1;
                        restoreTemplateFrames(sBound);
                    }
                } finally {
                    try { scratch.close(SaveOptions.DONOTSAVECHANGES); } catch (eClose) {}
                    try { app.activeDocument = doc; } catch (eRest) {}
                }

                return toJSON({ ok: true, count: exportedCount, outputMode: outputMode, exportDir: exportDir });
            }

            return toJSON({ ok: false, error: "طريقة إخراج غير معروفة: " + outputMode });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        } finally {
            app.userInteractionLevel = prevInteraction;
        }
    }

    return {
        getDocumentFields: getDocumentFields,
        bindSelectedTextToTag: bindSelectedTextToTag,
        unbindAllTags: unbindAllTags,
        pickExportFolder: pickExportFolder,
        runBulkMerge: runBulkMerge
    };
})();
