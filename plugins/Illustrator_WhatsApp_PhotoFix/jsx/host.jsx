// Pure ES3 ExtendScript host for WhatsApp Photo Fix (Adobe Illustrator CEP Panel)
// Do NOT use ES6 syntax (let, const, arrow functions, template literals, JSON, Array.map, String.trim).

var PhotoFixHost = (function () {
    var PT_PER_CM = 28.3464567;

    // ---------- ES3 JSON & File Helpers ----------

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
        var grp = null;
        try {
            for (var i = 0; i < parent.groupItems.length; i++) {
                if (parent.groupItems[i].name === name) {
                    grp = parent.groupItems[i];
                    break;
                }
            }
        } catch (eFind) {}
        if (!grp) {
            grp = parent.groupItems.add();
            grp.name = name;
        }
        unlockLayer(grp);
        if (moveToTop) {
            try { grp.move(parent, ElementPlacement.PLACEATBEGINNING); } catch (eMove) {}
        }
        return { container: grp, isFallback: true, name: name };
    }

    function findClipPath(group) {
        var items = group.pageItems;
        for (var i = 0; i < items.length; i++) {
            var it = items[i];
            try {
                if (it.typename === "PathItem" && it.clipping) return it;
                if (it.typename === "CompoundPathItem") {
                    for (var j = 0; j < it.pathItems.length; j++) {
                        if (it.pathItems[j].clipping) return it;
                    }
                }
            } catch (e) {}
        }
        return null;
    }

    function getTrueBounds(item) {
        if (!item) return [0, 0, 0, 0];
        if (item.typename === "GroupItem") {
            if (item.clipped) {
                var clip = findClipPath(item);
                if (clip) {
                    var cb = clip.geometricBounds;
                    return [cb[0], cb[1], cb[2], cb[3]];
                }
            }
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

    function translateToGeomTopLeft(item, targetLeft, targetTop) {
        var b = getTrueBounds(item);
        item.translate(targetLeft - b[0], targetTop - b[1]);
    }

    function scanGroupRasterStats(item, stats) {
        if (!item) return;
        var tn = item.typename;
        if (tn === "PlacedItem" || tn === "RasterItem") {
            stats.rasters += 1;
            return;
        }
        if (tn === "PathItem" || tn === "CompoundPathItem" || tn === "TextFrame") {
            stats.vectors += 1;
            return;
        }
        if (tn === "GroupItem") {
            try {
                var children = item.pageItems;
                for (var i = 0; i < children.length; i++) scanGroupRasterStats(children[i], stats);
            } catch (e) {}
        }
    }

    function isRasterLikeItem(item) {
        if (!item) return false;
        var tn = item.typename;
        if (tn === "PlacedItem" || tn === "RasterItem") return true;
        if (tn === "GroupItem") {
            var stats = { rasters: 0, vectors: 0 };
            try {
                var children = item.pageItems;
                for (var i = 0; i < children.length; i++) scanGroupRasterStats(children[i], stats);
                if (item.clipped === true) return stats.rasters > 0;
                return stats.rasters > 0 && stats.vectors === 0;
            } catch (e) {
                return false;
            }
        }
        return false;
    }

    function countRastersInItem(item, holder) {
        if (!item) return;
        var tn = item.typename;
        if (tn === "RasterItem") {
            holder.count += 1;
            holder.raster = item;
            return;
        }
        if (tn === "PlacedItem") {
            holder.other += 1;
            return;
        }
        if (tn === "GroupItem") {
            try {
                var children = item.pageItems;
                for (var i = 0; i < children.length; i++) {
                    countRastersInItem(children[i], holder);
                }
            } catch (e) {}
        }
    }

    function findInnerRasterItem(item) {
        if (!item) return null;
        if (item.typename === "RasterItem") return item;
        if (item.typename === "GroupItem" && item.clipped === true) {
            var holder = { count: 0, other: 0, raster: null };
            countRastersInItem(item, holder);
            if (holder.count === 1 && holder.other === 0) return holder.raster;
        }
        return null;
    }

    function isDirectRasterPlacedItem(item) {
        if (!item || item.typename !== "PlacedItem") return false;
        try {
            if (!item.file || !item.file.exists) return false;
            var fname = String(item.file.name).toLowerCase();
            if (!/\.(png|jpg|jpeg|webp|bmp|tif|tiff)$/.test(fname)) return false;
            var m = item.matrix;
            if (!m) return false;
            return Math.abs(m.mValueB) < 0.001 && Math.abs(m.mValueC) < 0.001 && m.mValueA > 0;
        } catch (e) {
            return false;
        }
    }

    function createScratchDocument(docW, docH) {
        try {
            return app.documents.add(DocumentColorSpace.RGB, docW, docH);
        } catch (e) {
            var preset = new DocumentPreset();
            preset.width = docW;
            preset.height = docH;
            preset.colorMode = DocumentColorSpace.RGB;
            return app.documents.addDocument("Print", preset);
        }
    }

    function makeFillColor(doc, inkColor) {
        if (doc.documentColorSpace === DocumentColorSpace.CMYK) {
            var c = new CMYKColor();
            if (inkColor === "stamp_blue") {
                c.cyan = 92; c.magenta = 72; c.yellow = 0; c.black = 0;
            } else {
                c.cyan = 0; c.magenta = 0; c.yellow = 0; c.black = 100;
            }
            return c;
        }
        var r = new RGBColor();
        if (inkColor === "stamp_blue") {
            r.red = 18; r.green = 52; r.blue = 168;
        } else {
            r.red = 0; r.green = 0; r.blue = 0;
        }
        return r;
    }

    function mapBoundsWithNorm(fullBounds, normBounds) {
        var L = fullBounds[0], T = fullBounds[1], R = fullBounds[2], B = fullBounds[3];
        if (!normBounds || normBounds.length !== 4) return [L, T, R, B];
        var W = R - L;
        var H = T - B;
        var nL = L + normBounds[0] * W;
        var nT = T - normBounds[1] * H;
        var nR = L + normBounds[2] * W;
        var nB = T - normBounds[3] * H;
        if ((nR - nL) > 0.5 && (nT - nB) > 0.5) return [nL, nT, nR, nB];
        return [L, T, R, B];
    }

    // ---------- Public API Methods ----------

    function getSelectionInfo() {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: true, hasDoc: false });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            var selCount = sel.length;
            var selWpt = 0, selHpt = 0;
            var isRasterSingle = (selCount === 1) && isRasterLikeItem(sel[0]);
            var isDirectFile = false;
            var directFilePath = null;
            var pixelW = null;
            var pixelH = null;

            if (selCount > 0) {
                var sb = getTrueBounds(sel[0]);
                if (selCount > 1) {
                    var minL = sb[0], maxT = sb[1], maxR = sb[2], minB = sb[3];
                    for (var i = 1; i < selCount; i++) {
                        var b = getTrueBounds(sel[i]);
                        if (b[0] < minL) minL = b[0];
                        if (b[1] > maxT) maxT = b[1];
                        if (b[2] > maxR) maxR = b[2];
                        if (b[3] < minB) minB = b[3];
                    }
                    sb = [minL, maxT, maxR, minB];
                }
                selWpt = sb[2] - sb[0];
                selHpt = sb[1] - sb[3];

                if (selCount === 1 && isDirectRasterPlacedItem(sel[0])) {
                    isDirectFile = true;
                    directFilePath = sel[0].file.fsName.replace(/\\/g, "/");
                }
                // Try reading embedded RasterItem (or clipped single RasterItem) pixel dimensions
                if (selCount === 1) {
                    var innerRaster = findInnerRasterItem(sel[0]);
                    if (innerRaster) {
                        try {
                            var m = innerRaster.matrix;
                            if (m) {
                                var sx = Math.sqrt(m.mValueA * m.mValueA + m.mValueB * m.mValueB);
                                var sy = Math.sqrt(m.mValueC * m.mValueC + m.mValueD * m.mValueD);
                                if (sx > 0 && sy > 0 && selWpt > 0 && selHpt > 0) {
                                    pixelW = Math.round(selWpt / sx);
                                    pixelH = Math.round(selHpt / sy);
                                }
                            }
                        } catch (eR) {}
                    }
                }
            }

            return toJSON({
                ok: true,
                hasDoc: true,
                docName: doc.name,
                colorSpace: doc.documentColorSpace === DocumentColorSpace.CMYK ? "CMYK" : "RGB",
                selectionCount: selCount,
                hasSelection: selCount > 0,
                isRasterSingle: isRasterSingle,
                isDirectFile: isDirectFile,
                directFilePath: directFilePath,
                selWpt: selWpt,
                selHpt: selHpt,
                selWcm: Math.round((selWpt / PT_PER_CM) * 100) / 100,
                selHcm: Math.round((selHpt / PT_PER_CM) * 100) / 100,
                pixelW: pixelW,
                pixelH: pixelH,
                inIsolationMode: isInIsolationMode(doc)
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function exportSelectedImage(argEncoded) {
        var prevInteraction = app.userInteractionLevel;
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح في إليستريتور." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length !== 1) {
                return toJSON({ ok: false, error: "الرجاء تحديد صورة واحدة فقط في إليستريتور." });
            }
            var item = sel[0];
            var cfg = decodeArg(argEncoded);
            var maxPx = parseInt(cfg.maxPx, 10) || 2400;
            var tempDir = cfg.tempDir || Folder.temp.fsName;

            if (isDirectRasterPlacedItem(item)) {
                var db = getTrueBounds(item);
                return toJSON({
                    ok: true,
                    pngPath: item.file.fsName.replace(/\\/g, "/"),
                    bounds: db,
                    wPt: db[2] - db[0],
                    hPt: db[1] - db[3],
                    isDirectFile: true
                });
            }

            var b = getTrueBounds(item);
            var L = b[0], T = b[1], R = b[2], B = b[3];
            var w = R - L;
            var h = T - B;
            if (w <= 0 || h <= 0) {
                return toJSON({ ok: false, error: "الصورة المحددة ليس لها أبعاد صالحة." });
            }

            app.userInteractionLevel = UserInteractionLevel.DONTDISPLAYALERTS;
            var tmpDoc = createScratchDocument(w, h);
            var outPath = tempDir.replace(/\\/g, "/") + "/source_" + (new Date().getTime()) + ".png";
            try {
                try { app.activeDocument = tmpDoc; } catch (eAct) {}
                var abRect = tmpDoc.artboards[0].artboardRect;
                var abW = abRect[2] - abRect[0];
                var abH = abRect[1] - abRect[3];
                var tmpLayer = tmpDoc.layers[0];
                unlockLayer(tmpLayer);

                var dup = item.duplicate(tmpLayer, ElementPlacement.PLACEATEND);
                var dupB = getTrueBounds(dup);
                dup.translate(abRect[0] - dupB[0], abRect[1] - dupB[1]);

                var scale = Math.min(416.67, Math.max(100, (maxPx / Math.max(abW, abH)) * 100));
                var useAntiAlias = true;
                var expRaster = findInnerRasterItem(item);
                if (expRaster) {
                    try {
                        var mExp = expRaster.matrix;
                        if (mExp) {
                            var sxExp = Math.sqrt(mExp.mValueA * mExp.mValueA + mExp.mValueB * mExp.mValueB);
                            var syExp = Math.sqrt(mExp.mValueC * mExp.mValueC + mExp.mValueD * mExp.mValueD);
                            if (sxExp > 0 && syExp > 0) {
                                var nativeScale = 100.0 / Math.min(sxExp, syExp);
                                var maxCapScale = (maxPx / Math.max(abW, abH)) * 100.0;
                                scale = Math.max(10.0, Math.min(416.67, Math.min(nativeScale, maxCapScale)));
                                if (item.typename === "RasterItem" && Math.abs(mExp.mValueB) < 0.001 && Math.abs(mExp.mValueC) < 0.001) {
                                    useAntiAlias = false;
                                }
                            }
                        }
                    } catch (eMat) {}
                }

                var outFile = new File(outPath);
                if (outFile.parent && !outFile.parent.exists) outFile.parent.create();

                var pngOpts = new ExportOptionsPNG24();
                pngOpts.transparency = true;
                pngOpts.artBoardClipping = true;
                pngOpts.antiAliasing = useAntiAlias;
                pngOpts.horizontalScale = scale;
                pngOpts.verticalScale = scale;

                tmpDoc.exportFile(outFile, ExportType.PNG24, pngOpts);
            } finally {
                try { tmpDoc.close(SaveOptions.DONOTSAVECHANGES); } catch (eClose) {}
                try { app.activeDocument = doc; } catch (eRestore) {}
            }

            return toJSON({
                ok: true,
                pngPath: outPath,
                bounds: b,
                wPt: w,
                hPt: h,
                exportScale: scale,
                antiAliasing: useAntiAlias,
                isDirectFile: false
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        } finally {
            app.userInteractionLevel = prevInteraction;
        }
    }

    function placeProcessedImage(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد عنصر محدد." });
            }
            var cfg = decodeArg(argEncoded);
            if (!cfg.imagePath) {
                return toJSON({ ok: false, error: "مسار الصورة الناتجة غير موجود." });
            }
            var imgFile = new File(cfg.imagePath);
            if (!imgFile.exists) {
                return toJSON({ ok: false, error: "الصورة المعالجة غير موجودة: " + cfg.imagePath });
            }

            var targetItem = sel[0];
            var replaceOriginal = (cfg.replaceOriginal !== false);
            var baseBounds = cfg.bounds || getTrueBounds(targetItem);
            var origW = baseBounds[2] - baseBounds[0];

            var parent = null;
            try {
                if (targetItem.parent && targetItem.parent.placedItems) parent = targetItem.parent;
            } catch (eP) {}
            if (!parent) parent = findWritableParent(doc, targetItem);
            unlockLayer(parent);
            try { targetItem.locked = false; } catch (eU) {}

            var placeBounds = mapBoundsWithNorm(baseBounds, cfg.normBounds);
            var L = placeBounds[0], T = placeBounds[1], R = placeBounds[2], B = placeBounds[3];
            var targetW = R - L;
            var targetH = T - B;
            if (!replaceOriginal) {
                L += (origW + 18.0);
                R = L + targetW;
            }

            var fresh = parent.placedItems.add();
            fresh.file = imgFile;
            var fb = getTrueBounds(fresh);
            var fw = fb[2] - fb[0];
            var fh = fb[1] - fb[3];
            if (fw > 0 && fh > 0 && targetW > 0 && targetH > 0) {
                fresh.resize((targetW / fw) * 100.0, (targetH / fh) * 100.0, true, true, true, true, 100, Transformation.CENTER);
            }
            translateToGeomTopLeft(fresh, L, T);

            try { fresh.move(targetItem, ElementPlacement.PLACEBEFORE); } catch (eMove) {}
            try { fresh.selected = true; } catch (eSel) {}
            var embeddedItem = null;
            try { embeddedItem = fresh.embed(); } catch (eEmbed) {}
            if (embeddedItem) {
                try { embeddedItem.selected = true; } catch (eSel2) {}
            }

            if (replaceOriginal) {
                try { targetItem.selected = false; } catch (eDS) {}
                try { targetItem.remove(); } catch (eRm) {
                    try { targetItem.hidden = true; } catch (eHide) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({ ok: true, placedBounds: [L, T, R, B], replaced: replaceOriginal });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function drawVectorizedArtwork(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            var cfg = decodeArg(argEncoded);
            var data = fromJSON(readUtf8File(cfg.jsonPath));
            if (!data || !data.ok) {
                return toJSON({ ok: false, error: (data && data.error) ? data.error : "فشل قراءة مسارات الفيكتور." });
            }

            var vecPaths = data.vector_paths || [];
            if (vecPaths.length === 0) {
                return toJSON({ ok: true, pathCount: 0, usedIsolationFallback: false });
            }

            var targetBounds = mapBoundsWithNorm(cfg.bounds, data.norm_bounds || cfg.normBounds);
            var L = targetBounds[0], T = targetBounds[1], R = targetBounds[2], B = targetBounds[3];
            var W = R - L;
            var H = T - B;

            var refItem = sel.length > 0 ? sel[0] : null;
            var target = getWritableContainer(doc, cfg.layerName || "Vector_Clean", true, refItem);
            var container = target.container;
            var fillColor = makeFillColor(doc, cfg.inkColor || "black");

            var groups = {};
            var groupOrder = [];
            for (var i = 0; i < vecPaths.length; i++) {
                var vp = vecPaths[i];
                var gid = (vp.groupId !== undefined && vp.groupId !== null) ? String(vp.groupId) : ("s_" + i);
                if (!groups.hasOwnProperty(gid)) {
                    groups[gid] = [];
                    groupOrder.push(gid);
                }
                groups[gid].push(vp);
            }

            var drawnCount = 0;
            for (var g = 0; g < groupOrder.length; g++) {
                var list = groups[groupOrder[g]];
                if (list.length > 1) {
                    var comp = container.compoundPathItems.add();
                    for (var k = 0; k < list.length; k++) {
                        var sp = comp.pathItems.add();
                        var coords = [];
                        for (var c = 0; c < list[k].points.length; c++) {
                            var pt = list[k].points[c];
                            coords.push([L + pt[0] * W, T - pt[1] * H]);
                        }
                        sp.setEntirePath(coords);
                        sp.closed = true;
                        sp.stroked = false;
                        sp.filled = true;
                        sp.fillColor = fillColor;
                        drawnCount += 1;
                    }
                } else {
                    var single = container.pathItems.add();
                    var sCoords = [];
                    for (var sc = 0; sc < list[0].points.length; sc++) {
                        var spt = list[0].points[sc];
                        sCoords.push([L + spt[0] * W, T - spt[1] * H]);
                    }
                    single.setEntirePath(sCoords);
                    single.closed = true;
                    single.stroked = false;
                    single.filled = true;
                    single.fillColor = fillColor;
                    drawnCount += 1;
                }
            }

            if (cfg.hideOriginal && sel.length > 0) {
                for (var h = 0; h < sel.length; h++) {
                    try { sel[h].hidden = true; } catch (eH) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({
                ok: true,
                pathCount: drawnCount,
                layerName: target.name,
                usedIsolationFallback: target.isFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    return {
        getSelectionInfo: getSelectionInfo,
        exportSelectedImage: exportSelectedImage,
        placeProcessedImage: placeProcessedImage,
        drawVectorizedArtwork: drawVectorizedArtwork
    };
})();
