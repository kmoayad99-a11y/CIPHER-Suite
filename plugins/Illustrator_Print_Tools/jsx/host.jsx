// Pure ES3 ExtendScript host for PrintShop Tools (Adobe Illustrator CEP Panel)
// Do NOT use ES6 syntax (let, const, arrow functions, template literals, JSON, Array.map, String.trim).

var PrintShopHost = (function () {
    var PT_PER_MM = 2.83464567;
    var PT_PER_CM = 28.3464567;

    // ---------- ES3 String & JSON Utilities ----------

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
            for (var i = 0; i < val.length; i++) {
                arrParts.push(toJSON(val[i]));
            }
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
            if (c && c !== ch) {
                throw new Error("Expected '" + c + "' instead of '" + ch + "'");
            }
            at += 1;
            ch = text.charAt(at);
            return ch;
        }

        function white() {
            while (ch && ch <= " ") {
                next();
            }
        }

        function parseString() {
            var out = "";
            if (ch === '"') {
                while (next()) {
                    if (ch === '"') {
                        next();
                        return out;
                    }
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
            if (ch === "-") {
                s = "-";
                next("-");
            }
            while (ch >= "0" && ch <= "9") {
                s += ch;
                next();
            }
            if (ch === ".") {
                s += ".";
                while (next() && ch >= "0" && ch <= "9") {
                    s += ch;
                }
            }
            if (ch === "e" || ch === "E") {
                s += ch;
                next();
                if (ch === "-" || ch === "+") {
                    s += ch;
                    next();
                }
                while (ch >= "0" && ch <= "9") {
                    s += ch;
                    next();
                }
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
                next("[");
                white();
                if (ch === "]") {
                    next("]");
                    return arr;
                }
                while (ch) {
                    arr.push(parseValue());
                    white();
                    if (ch === "]") {
                        next("]");
                        return arr;
                    }
                    next(",");
                    white();
                }
            }
            throw new Error("Bad JSON array");
        }

        function parseObject() {
            var obj = {};
            if (ch === "{") {
                next("{");
                white();
                if (ch === "}") {
                    next("}");
                    return obj;
                }
                while (ch) {
                    var key = parseString();
                    white();
                    next(":");
                    obj[key] = parseValue();
                    white();
                    if (ch === "}") {
                        next("}");
                        return obj;
                    }
                    next(",");
                    white();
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
        if (!f.exists) {
            throw new Error("File not found: " + filePath);
        }
        f.encoding = "UTF-8";
        if (!f.open("r")) {
            throw new Error("Cannot open file for reading: " + filePath);
        }
        var content = f.read();
        f.close();
        return content;
    }

    function writeUtf8File(filePath, content) {
        var f = new File(filePath);
        if (f.parent && !f.parent.exists) {
            f.parent.create();
        }
        f.encoding = "UTF-8";
        if (!f.open("w")) {
            throw new Error("Cannot open file for writing: " + filePath);
        }
        f.write(content);
        f.close();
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
                if (tn === "Document") {
                    cur = null;
                    break;
                }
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
                try {
                    target = doc.layers.getByName(name);
                } catch (eGet) {
                    target = doc.layers.add();
                    target.name = name;
                }
                unlockLayer(target);
                if (moveToTop) {
                    try { target.zOrder(ZOrderMethod.BRINGTOFRONT); } catch (eZ) {}
                }
                return { container: target, isFallback: false, name: target.name };
            } catch (eLayer) {
                // Fall back to a GroupItem when Illustrator blocks adding a layer (e.g. Isolation Mode)
            }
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

    function getOrCreateLayer(doc, name, moveToTop) {
        return getWritableContainer(doc, name, moveToTop, null).container;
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
                    try {
                        if (child.guides) continue;
                    } catch (e) {}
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

    function getSelectionBounds(items) {
        var minL = null, maxT = null, maxR = null, minB = null;
        for (var i = 0; i < items.length; i++) {
            var b = getTrueBounds(items[i]);
            if (minL === null) {
                minL = b[0]; maxT = b[1]; maxR = b[2]; minB = b[3];
            } else {
                if (b[0] < minL) minL = b[0];
                if (b[1] > maxT) maxT = b[1];
                if (b[2] > maxR) maxR = b[2];
                if (b[3] < minB) minB = b[3];
            }
        }
        if (minL === null) return [0, 0, 0, 0];
        return [minL, maxT, maxR, minB];
    }

    function translateToGeomTopLeft(item, targetLeft, targetTop) {
        var b = getTrueBounds(item);
        item.translate(targetLeft - b[0], targetTop - b[1]);
    }

    function translateItemsByDelta(items, dx, dy) {
        for (var i = 0; i < items.length; i++) {
            items[i].translate(dx, dy);
        }
    }

    function createBlackColor(doc) {
        if (doc.documentColorSpace === DocumentColorSpace.CMYK) {
            var c = new CMYKColor();
            c.cyan = 0; c.magenta = 0; c.yellow = 0; c.black = 100;
            return c;
        }
        var r = new RGBColor();
        r.red = 0; r.green = 0; r.blue = 0;
        return r;
    }

    function createRedColor(doc) {
        if (doc.documentColorSpace === DocumentColorSpace.CMYK) {
            var c = new CMYKColor();
            c.cyan = 0; c.magenta = 100; c.yellow = 100; c.black = 0;
            return c;
        }
        var r = new RGBColor();
        r.red = 220; r.green = 38; r.blue = 38;
        return r;
    }

    function getOrCreateCutContourSpot(doc) {
        var spot = null;
        try {
            spot = doc.spots.getByName("CutContour");
        } catch (e) {
            spot = doc.spots.add();
            spot.name = "CutContour";
            try { spot.colorType = ColorModel.SPOT; } catch (e2) {}
            if (doc.documentColorSpace === DocumentColorSpace.CMYK) {
                var c = new CMYKColor();
                c.cyan = 0; c.magenta = 100; c.yellow = 0; c.black = 0;
                spot.color = c;
            } else {
                var r = new RGBColor();
                r.red = 236; r.green = 0; r.blue = 140;
                spot.color = r;
            }
        }
        var sc = new SpotColor();
        sc.spot = spot;
        sc.tint = 100;
        return sc;
    }

    function getMatrixScales(item) {
        try {
            var m = item.matrix;
            if (!m) return null;
            var scaleX = Math.sqrt(m.mValueA * m.mValueA + m.mValueB * m.mValueB);
            var scaleY = Math.sqrt(m.mValueC * m.mValueC + m.mValueD * m.mValueD);
            var angleDeg = (Math.abs(m.mValueB) < 0.0001 && Math.abs(m.mValueC) < 0.0001)
                ? 0
                : (Math.atan2(m.mValueB, m.mValueA) * 180 / Math.PI);
            return { scaleX: scaleX, scaleY: scaleY, angleDeg: angleDeg };
        } catch (e) {
            return null;
        }
    }

    function findDistortedMatrixInfo(item) {
        if (!item) return null;
        var tn = item.typename;
        if (tn === "PlacedItem" || tn === "RasterItem" || tn === "TextFrame") {
            var ms = getMatrixScales(item);
            if (!ms || ms.scaleX <= 0 || ms.scaleY <= 0) return null;
            var diffRatio = Math.abs(ms.scaleX - ms.scaleY) / Math.max(ms.scaleX, ms.scaleY);
            return {
                scaleX: ms.scaleX,
                scaleY: ms.scaleY,
                angleDeg: ms.angleDeg,
                distorted: diffRatio > 0.005
            };
        }
        if (tn === "GroupItem") {
            var nonDistortedFound = null;
            try {
                var children = item.pageItems;
                for (var i = 0; i < children.length; i++) {
                    var info = findDistortedMatrixInfo(children[i]);
                    if (info) {
                        if (info.distorted) return info;
                        nonDistortedFound = info;
                    }
                }
            } catch (e) {}
            return nonDistortedFound;
        }
        return null;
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
                for (var i = 0; i < children.length; i++) {
                    scanGroupRasterStats(children[i], stats);
                }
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
                for (var i = 0; i < children.length; i++) {
                    scanGroupRasterStats(children[i], stats);
                }
                if (item.clipped === true) {
                    return stats.rasters > 0;
                }
                return stats.rasters > 0 && stats.vectors === 0;
            } catch (e) {
                return false;
            }
        }
        return false;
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

    function areAllPureVectors(items) {
        if (!items || items.length === 0) return false;
        for (var i = 0; i < items.length; i++) {
            if (isRasterLikeItem(items[i])) return false;
        }
        return true;
    }

    function boundsOverlapFraction(bu, bv) {
        var interW = Math.min(bu[2], bv[2]) - Math.max(bu[0], bv[0]);
        var interH = Math.min(bu[1], bv[1]) - Math.max(bu[3], bv[3]);
        if (interW <= 0 || interH <= 0) return 0;
        var interArea = interW * interH;
        var areaU = Math.max(0.01, (bu[2] - bu[0]) * (bu[1] - bu[3]));
        var areaV = Math.max(0.01, (bv[2] - bv[0]) * (bv[1] - bv[3]));
        var minArea = Math.min(areaU, areaV);
        return interArea / minArea;
    }

    function orderClustersReadingRTL(clusters) {
        if (!clusters || clusters.length === 0) return [];
        var heights = [];
        for (var hi = 0; hi < clusters.length; hi++) {
            var hb = clusters[hi].bounds;
            clusters[hi].wPt = Math.max(0.1, hb[2] - hb[0]);
            clusters[hi].hPt = Math.max(0.1, hb[1] - hb[3]);
            heights.push(clusters[hi].hPt);
        }
        heights.sort(function (a, b2) { return a - b2; });
        var medH = heights.length > 0 ? heights[Math.floor(heights.length / 2)] : 10;
        var rowThresh = Math.max(10, 0.5 * medH);

        clusters.sort(function (a, b2) {
            var cyA = (a.bounds[1] + a.bounds[3]) / 2;
            var cyB = (b2.bounds[1] + b2.bounds[3]) / 2;
            return cyB - cyA;
        });

        var rows = [];
        for (var r = 0; r < clusters.length; r++) {
            var c = clusters[r];
            var cy = (c.bounds[1] + c.bounds[3]) / 2;
            if (rows.length === 0) {
                rows.push([c]);
            } else {
                var sumCy = 0;
                for (var k = 0; k < rows[rows.length - 1].length; k++) {
                    var rb = rows[rows.length - 1][k].bounds;
                    sumCy += (rb[1] + rb[3]) / 2;
                }
                var rowCy = sumCy / rows[rows.length - 1].length;
                if (Math.abs(cy - rowCy) <= rowThresh) {
                    rows[rows.length - 1].push(c);
                } else {
                    rows.push([c]);
                }
            }
        }

        var ordered = [];
        for (var ri = 0; ri < rows.length; ri++) {
            rows[ri].sort(function (a, b2) {
                var cxA = (a.bounds[0] + a.bounds[2]) / 2;
                var cxB = (b2.bounds[0] + b2.bounds[2]) / 2;
                return cxB - cxA;
            });
            for (var rj = 0; rj < rows[ri].length; rj++) {
                ordered.push(rows[ri][rj]);
            }
        }
        return ordered;
    }

    function buildClustersFromParents(items, boundsList, parent) {
        var n = items.length;
        function findRoot(x) {
            while (parent[x] !== x) {
                parent[x] = parent[parent[x]];
                x = parent[x];
            }
            return x;
        }
        var clusterMap = {};
        var clusters = [];
        for (var idx = 0; idx < n; idx++) {
            var root = findRoot(idx);
            var key = String(root);
            if (!clusterMap.hasOwnProperty(key)) {
                clusterMap[key] = { items: [], itemIndices: [], bounds: null };
                clusters.push(clusterMap[key]);
            }
            var cl = clusterMap[key];
            cl.items.push(items[idx]);
            cl.itemIndices.push(idx);
            var ib = boundsList[idx];
            if (!cl.bounds) {
                cl.bounds = [ib[0], ib[1], ib[2], ib[3]];
            } else {
                if (ib[0] < cl.bounds[0]) cl.bounds[0] = ib[0];
                if (ib[1] > cl.bounds[1]) cl.bounds[1] = ib[1];
                if (ib[2] > cl.bounds[2]) cl.bounds[2] = ib[2];
                if (ib[3] < cl.bounds[3]) cl.bounds[3] = ib[3];
            }
        }
        return orderClustersReadingRTL(clusters);
    }

    function clusterStickerUnitsForPacking(items) {
        var n = items ? items.length : 0;
        if (n === 0) return [];
        var boundsList = [];
        var isRaster = [];
        var isGroup = [];
        var rasterIdxs = [];
        for (var b = 0; b < n; b++) {
            boundsList.push(getTrueBounds(items[b]));
            var rFlag = isRasterLikeItem(items[b]);
            isRaster.push(rFlag);
            isGroup.push(items[b] && items[b].typename === "GroupItem");
            if (rFlag) rasterIdxs.push(b);
        }

        var parent = [];
        for (var p = 0; p < n; p++) parent.push(p);

        function findRoot(x) {
            while (parent[x] !== x) {
                parent[x] = parent[parent[x]];
                x = parent[x];
            }
            return x;
        }
        function unionNodes(a, bIdx) {
            var ra = findRoot(a);
            var rb = findRoot(bIdx);
            if (ra !== rb) parent[rb] = ra;
        }

        // Track which non-raster items got attached to a raster so a vector/CutContour
        // can NEVER bridge two separate raster stickers together.
        var attachedToRaster = [];
        for (var ar = 0; ar < n; ar++) attachedToRaster.push(false);

        if (rasterIdxs.length > 0) {
            for (var vi = 0; vi < n; vi++) {
                if (isRaster[vi]) continue;
                var bv = boundsList[vi];
                var bestR = -1;
                var bestFrac = 0;
                var bestDist = 1e18;
                var vCx = (bv[0] + bv[2]) / 2;
                var vCy = (bv[1] + bv[3]) / 2;
                for (var ri = 0; ri < rasterIdxs.length; ri++) {
                    var rIdx = rasterIdxs[ri];
                    var br = boundsList[rIdx];
                    var frac = boundsOverlapFraction(bv, br);
                    if (frac >= 0.35) {
                        var rCx = (br[0] + br[2]) / 2;
                        var rCy = (br[1] + br[3]) / 2;
                        var dist = (vCx - rCx) * (vCx - rCx) + (vCy - rCy) * (vCy - rCy);
                        if (frac > bestFrac + 0.02 || (Math.abs(frac - bestFrac) <= 0.02 && dist < bestDist)) {
                            bestFrac = frac;
                            bestDist = dist;
                            bestR = rIdx;
                        }
                    }
                }
                if (bestR >= 0) {
                    unionNodes(bestR, vi);
                    attachedToRaster[vi] = true;
                }
            }
        }

        // Cluster remaining non-raster items ONLY when they genuinely overlap (never across rasters).
        for (var u = 0; u < n; u++) {
            if (isRaster[u] || attachedToRaster[u]) continue;
            var bu = boundsList[u];
            for (var v = u + 1; v < n; v++) {
                if (isRaster[v] || attachedToRaster[v]) continue;
                var bv2 = boundsList[v];
                var frac2 = boundsOverlapFraction(bu, bv2);
                var minReq = (isGroup[u] && isGroup[v]) ? 0.50 : 0.35;
                if (frac2 >= minReq) {
                    unionNodes(u, v);
                }
            }
        }

        return buildClustersFromParents(items, boundsList, parent);
    }

    function clusterOverlappingItems(items, gapPt) {
        var n = items ? items.length : 0;
        if (n === 0) return [];
        var tol = (gapPt === undefined || gapPt === null || isNaN(gapPt)) ? 0.5 : gapPt;

        var boundsList = [];
        for (var b = 0; b < n; b++) {
            boundsList.push(getTrueBounds(items[b]));
        }

        var parent = [];
        for (var p = 0; p < n; p++) parent.push(p);

        function findRoot(x) {
            while (parent[x] !== x) {
                parent[x] = parent[parent[x]];
                x = parent[x];
            }
            return x;
        }
        function unionNodes(a, bIdx) {
            var ra = findRoot(a);
            var rb = findRoot(bIdx);
            if (ra !== rb) parent[rb] = ra;
        }

        if (tol >= 0) {
            for (var u = 0; u < n; u++) {
                var bu = boundsList[u];
                for (var v = u + 1; v < n; v++) {
                    var bv = boundsList[v];
                    if (bu[0] - tol <= bv[2] && bu[2] + tol >= bv[0] &&
                        bu[3] - tol <= bv[1] && bu[1] + tol >= bv[3]) {
                        unionNodes(u, v);
                    }
                }
            }
        }

        return buildClustersFromParents(items, boundsList, parent);
    }

    function getItemRotationAngleDeg(item) {
        if (!item) return 0;
        var info = findDistortedMatrixInfo(item);
        if (info && !isNaN(info.angleDeg)) {
            return Math.round(info.angleDeg * 100) / 100;
        }
        var ms = getMatrixScales(item);
        if (ms && !isNaN(ms.angleDeg)) {
            return Math.round(ms.angleDeg * 100) / 100;
        }
        return 0;
    }

    function isItemOnLayerNamed(item, targetLayerName) {
        if (!item || !targetLayerName) return false;
        try {
            if (item.layer && item.layer.name) {
                return String(item.layer.name).toLowerCase() === String(targetLayerName).toLowerCase();
            }
        } catch (e) {}
        return false;
    }

    function getSelectionTypeSummary(items) {
        var counts = {
            PlacedItem: 0,
            RasterItem: 0,
            GroupItem: 0,
            PathItem: 0,
            CompoundPathItem: 0,
            TextFrame: 0,
            Other: 0
        };
        for (var i = 0; i < items.length; i++) {
            var tn = items[i].typename;
            if (counts.hasOwnProperty(tn)) counts[tn] += 1;
            else counts.Other += 1;
        }
        return counts;
    }

    function getPageSizePt(preset, customWcm, customHcm, fallbackWpt, fallbackHpt) {
        if (preset === "A4" || preset === "A4_P") return [21.0 * PT_PER_CM, 29.7 * PT_PER_CM];
        if (preset === "A4_L") return [29.7 * PT_PER_CM, 21.0 * PT_PER_CM];
        if (preset === "SHEET" || preset === "SHEET_P") return [935.28, 1368.96];
        if (preset === "SHEET_L") return [1368.96, 935.28];
        if (preset === "A5") return [14.8 * PT_PER_CM, 21.0 * PT_PER_CM];
        if (preset === "A3_P") return [29.7 * PT_PER_CM, 42.0 * PT_PER_CM];
        if (preset === "A3_L") return [42.0 * PT_PER_CM, 29.7 * PT_PER_CM];
        if (preset === "SRA3_P") return [32.0 * PT_PER_CM, 45.0 * PT_PER_CM];
        if (preset === "SRA3_L") return [45.0 * PT_PER_CM, 32.0 * PT_PER_CM];
        if (preset === "custom") {
            var cw = parseFloat(customWcm) || 21.0;
            var ch = parseFloat(customHcm) || 29.7;
            return [Math.max(1, cw) * PT_PER_CM, Math.max(1, ch) * PT_PER_CM];
        }
        return [fallbackWpt, fallbackHpt];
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

    function checkArtboardLimit(doc, countToAdd) {
        if (countToAdd > 0 && (doc.artboards.length + countToAdd) > 100) {
            return "لا يمكن إنشاء " + countToAdd + " صفحة جديدة لأن الحد الأقصى في إليستريتور هو 100 صفحة (الحالي: " + doc.artboards.length + ").";
        }
        return null;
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

    // ---------- Public API Methods ----------

    function getSelectionInfo() {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: true, hasDoc: false });
            }
            var doc = app.activeDocument;
            var abIdx = doc.artboards.getActiveArtboardIndex();
            var ab = doc.artboards[abIdx];
            var abRect = ab.artboardRect;
            var abWpt = abRect[2] - abRect[0];
            var abHpt = abRect[1] - abRect[3];

            var sel = doc.selection || [];
            var selCount = sel.length;
            var selWpt = 0, selHpt = 0;
            if (selCount > 0) {
                var sb = getSelectionBounds(sel);
                selWpt = sb[2] - sb[0];
                selHpt = sb[1] - sb[3];
            }

            var isRasterSingle = (selCount === 1) && isRasterLikeItem(sel[0]);
            var isPureVector = areAllPureVectors(sel);
            var isDistorted = false;
            for (var di = 0; di < selCount; di++) {
                var dInfo = findDistortedMatrixInfo(sel[di]);
                if (dInfo && dInfo.distorted) {
                    isDistorted = true;
                    break;
                }
            }

            var itemBoxes = [];
            var rawItemBoxes = [];
            var stickerCount = selCount;
            if (selCount > 0) {
                var clusters = (selCount > 1) ? clusterStickerUnitsForPacking(sel) : null;
                if (clusters) {
                    stickerCount = clusters.length;
                    var maxBoxCap = Math.min(clusters.length, 60);
                    for (var ci = 0; ci < maxBoxCap; ci++) {
                        itemBoxes.push({
                            wCm: Math.round((clusters[ci].wPt / PT_PER_CM) * 100) / 100,
                            hCm: Math.round((clusters[ci].hPt / PT_PER_CM) * 100) / 100
                        });
                    }
                } else {
                    stickerCount = 1;
                    itemBoxes.push({
                        wCm: Math.round((selWpt / PT_PER_CM) * 100) / 100,
                        hCm: Math.round((selHpt / PT_PER_CM) * 100) / 100
                    });
                }
                var maxRawCap = Math.min(selCount, 60);
                for (var ri = 0; ri < maxRawCap; ri++) {
                    var rbItem = getTrueBounds(sel[ri]);
                    rawItemBoxes.push({
                        wCm: Math.round(((rbItem[2] - rbItem[0]) / PT_PER_CM) * 100) / 100,
                        hCm: Math.round(((rbItem[1] - rbItem[3]) / PT_PER_CM) * 100) / 100
                    });
                }
            }

            return toJSON({
                ok: true,
                hasDoc: true,
                docName: doc.name,
                colorSpace: doc.documentColorSpace === DocumentColorSpace.CMYK ? "CMYK" : "RGB",
                artboard: {
                    index: abIdx,
                    name: ab.name,
                    wCm: Math.round((abWpt / PT_PER_CM) * 100) / 100,
                    hCm: Math.round((abHpt / PT_PER_CM) * 100) / 100,
                    wPt: abWpt,
                    hPt: abHpt
                },
                selectionCount: selCount,
                stickerCount: stickerCount,
                itemBoxes: itemBoxes,
                rawItemBoxes: rawItemBoxes,
                hasSelection: selCount > 0,
                selWcm: Math.round((selWpt / PT_PER_CM) * 100) / 100,
                selHcm: Math.round((selHpt / PT_PER_CM) * 100) / 100,
                selWpt: selWpt,
                selHpt: selHpt,
                summary: getSelectionTypeSummary(sel),
                isRasterSingle: isRasterSingle,
                isPureVector: isPureVector,
                canDirectFileSplit: (selCount === 1) && isDirectRasterPlacedItem(sel[0]),
                inIsolationMode: isInIsolationMode(doc),
                isDistorted: isDistorted
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function exportTargetsGroupToPng(doc, targets, mode, offsetMm, maxPx, tempDir, tagSuffix) {
        var matrixAngleDeg = (targets && targets.length === 1) ? getItemRotationAngleDeg(targets[0]) : 0;
        if ((mode === "split" || mode === "contour") && targets.length === 1 && isDirectRasterPlacedItem(targets[0])) {
            var directBounds = getTrueBounds(targets[0]);
            return {
                ok: true,
                pngPath: targets[0].file.fsName.replace(/\\/g, "/"),
                bounds: directBounds,
                origBounds: directBounds,
                wPt: directBounds[2] - directBounds[0],
                hPt: directBounds[1] - directBounds[3],
                pxPerPt: 0,
                isDirectFile: true,
                isPureVector: false,
                matrixAngleDeg: matrixAngleDeg
            };
        }

        var origBounds = getSelectionBounds(targets);
        var L = origBounds[0], T = origBounds[1], R = origBounds[2], B = origBounds[3];
        var w = R - L;
        var h = T - B;
        if (w <= 0 || h <= 0) {
            return { ok: false, error: "العنصر المحدد ليس له أبعاد صالحة." };
        }

        var padPt = (mode === "contour") ? Math.max(Math.abs(offsetMm) * PT_PER_MM + 14, 14) : 6;
        var docW = w + 2 * padPt;
        var docH = h + 2 * padPt;

        var tmpDoc = createScratchDocument(docW, docH);
        var outBounds = [L - padPt, T + padPt, R + padPt, B - padPt];
        var abW = docW;
        var abH = docH;
        var scale = 100;
        var outPath = tempDir.replace(/\\/g, "/") + "/analysis_export_" + (tagSuffix || "") + (new Date().getTime()) + ".png";
        try {
            try { app.activeDocument = tmpDoc; } catch (eAct) {}
            var abRect = tmpDoc.artboards[0].artboardRect;
            abW = abRect[2] - abRect[0];
            abH = abRect[1] - abRect[3];
            outBounds = [L - padPt, T + padPt, (L - padPt) + abW, (T + padPt) - abH];
            var tmpLayer = tmpDoc.layers[0];
            unlockLayer(tmpLayer);

            var dups = [];
            for (var j = 0; j < targets.length; j++) {
                dups.push(targets[j].duplicate(tmpLayer, ElementPlacement.PLACEATEND));
            }

            var dupBounds = getSelectionBounds(dups);
            if ((dupBounds[2] - dupBounds[0]) <= 0 || (dupBounds[1] - dupBounds[3]) <= 0) {
                dupBounds = origBounds;
            }
            var dx = (abRect[0] + padPt) - dupBounds[0];
            var dy = (abRect[1] - padPt) - dupBounds[1];
            translateItemsByDelta(dups, dx, dy);

            scale = Math.min(416.67, Math.max(100, (maxPx / Math.max(abW, abH)) * 100));
            var outFile = new File(outPath);
            if (outFile.parent && !outFile.parent.exists) outFile.parent.create();

            var pngOpts = new ExportOptionsPNG24();
            pngOpts.transparency = true;
            pngOpts.artBoardClipping = true;
            pngOpts.antiAliasing = true;
            pngOpts.horizontalScale = scale;
            pngOpts.verticalScale = scale;

            tmpDoc.exportFile(outFile, ExportType.PNG24, pngOpts);
        } finally {
            try { tmpDoc.close(SaveOptions.DONOTSAVECHANGES); } catch (eClose) {}
            try { app.activeDocument = doc; } catch (eRestore) {}
        }

        return {
            ok: true,
            pngPath: outPath,
            bounds: outBounds,
            origBounds: origBounds,
            wPt: abW,
            hPt: abH,
            pxPerPt: scale / 100.0,
            isDirectFile: false,
            isPureVector: areAllPureVectors(targets),
            matrixAngleDeg: matrixAngleDeg
        };
    }

    function exportSelectionForAnalysis(argEncoded) {
        var prevInteraction = app.userInteractionLevel;
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح في إليستريتور." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد الشكل أو الصورة أولاً." });
            }

            var mode = cfg.mode || "contour";
            var itemIndex = (cfg.itemIndex !== undefined && cfg.itemIndex !== null) ? parseInt(cfg.itemIndex, 10) : -1;
            var offsetMm = parseFloat(cfg.offsetMm);
            if (isNaN(offsetMm)) offsetMm = 2.0;
            var maxPx = parseInt(cfg.maxPx, 10) || 2200;
            var tempDir = cfg.tempDir || Folder.temp.fsName;

            var targets = [];
            if (mode === "contour" && itemIndex >= 0) {
                if (itemIndex >= sel.length) {
                    return toJSON({ ok: false, error: "فهرس العنصر خارج النطاق." });
                }
                targets.push(sel[itemIndex]);
            } else {
                for (var i = 0; i < sel.length; i++) targets.push(sel[i]);
            }

            app.userInteractionLevel = UserInteractionLevel.DONTDISPLAYALERTS;
            var res = exportTargetsGroupToPng(doc, targets, mode, offsetMm, maxPx, tempDir, "");
            return toJSON(res);
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        } finally {
            app.userInteractionLevel = prevInteraction;
        }
    }

    function exportSelectionBatchForAnalysis(argEncoded) {
        var prevInteraction = app.userInteractionLevel;
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح في إليستريتور." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد الشكل أو الصورة أولاً." });
            }

            var mode = cfg.mode || "contour";
            var perItem = (cfg.perItem !== false);
            var clusterOverlap = (cfg.clusterOverlap !== false);
            var layerName = cfg.layerName || "CutContour";
            var offsetMm = parseFloat(cfg.offsetMm);
            if (isNaN(offsetMm)) offsetMm = 2.0;
            var maxPx = parseInt(cfg.maxPx, 10) || 2600;
            var tempDir = cfg.tempDir || Folder.temp.fsName;

            var srcEntries = [];
            var nonCutEntries = [];
            for (var s = 0; s < sel.length; s++) {
                var ent = { item: sel[s], origIdx: s };
                srcEntries.push(ent);
                if (!isItemOnLayerNamed(sel[s], layerName)) {
                    nonCutEntries.push(ent);
                }
            }
            if (nonCutEntries.length > 0 && nonCutEntries.length < srcEntries.length) {
                srcEntries = nonCutEntries;
            }

            var groups = [];
            if (perItem && srcEntries.length > 1) {
                // NEVER merge separate PlacedItem, RasterItem, or GroupItem stickers with each other!
                // Each photo/group is always its own independent sticker; only cluster overlapping bare vectors.
                var bareVecEntries = [];
                for (var i = 0; i < srcEntries.length; i++) {
                    var it = srcEntries[i].item;
                    var tn = it ? it.typename : "";
                    if (tn === "PlacedItem" || tn === "RasterItem" || tn === "GroupItem" || isRasterLikeItem(it)) {
                        groups.push({
                            items: [it],
                            itemIndices: [srcEntries[i].origIdx],
                            bounds: getTrueBounds(it)
                        });
                    } else {
                        bareVecEntries.push(srcEntries[i]);
                    }
                }
                if (bareVecEntries.length > 0) {
                    if (clusterOverlap && bareVecEntries.length > 1) {
                        var vecItems = [];
                        for (var vi = 0; vi < bareVecEntries.length; vi++) vecItems.push(bareVecEntries[vi].item);
                        var vecClusters = clusterStickerUnitsForPacking(vecItems);
                        for (var vc = 0; vc < vecClusters.length; vc++) {
                            var mappedIdxs = [];
                            for (var vm = 0; vm < vecClusters[vc].itemIndices.length; vm++) {
                                mappedIdxs.push(bareVecEntries[vecClusters[vc].itemIndices[vm]].origIdx);
                            }
                            groups.push({
                                items: vecClusters[vc].items,
                                itemIndices: mappedIdxs,
                                bounds: vecClusters[vc].bounds
                            });
                        }
                    } else {
                        for (var vj = 0; vj < bareVecEntries.length; vj++) {
                            groups.push({
                                items: [bareVecEntries[vj].item],
                                itemIndices: [bareVecEntries[vj].origIdx],
                                bounds: getTrueBounds(bareVecEntries[vj].item)
                            });
                        }
                    }
                }
                groups = orderClustersReadingRTL(groups);
            } else {
                var allItems = [];
                var allIdxs = [];
                for (var j = 0; j < srcEntries.length; j++) {
                    allItems.push(srcEntries[j].item);
                    allIdxs.push(srcEntries[j].origIdx);
                }
                groups.push({ items: allItems, itemIndices: allIdxs });
            }

            app.userInteractionLevel = UserInteractionLevel.DONTDISPLAYALERTS;
            var exports = [];
            for (var gi = 0; gi < groups.length; gi++) {
                var g = groups[gi];
                var expRes = exportTargetsGroupToPng(doc, g.items, mode, offsetMm, maxPx, tempDir, "g" + gi + "_");
                if (!expRes || !expRes.ok) {
                    return toJSON({ ok: false, error: (expRes && expRes.error) || ("فشل تصدير العنصر رقم " + (gi + 1)) });
                }
                expRes.groupIndex = gi;
                expRes.itemIndices = g.itemIndices;
                expRes.singleItemIndex = (g.itemIndices.length === 1) ? g.itemIndices[0] : -1;
                exports.push(expRes);
            }

            return toJSON({
                ok: true,
                count: exports.length,
                exports: exports
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        } finally {
            app.userInteractionLevel = prevInteraction;
        }
    }

    function applyStrokeStyle(pathItem, colorMode, strokeColor, strokeWidthPt, fillBlack, fillColor) {
        pathItem.closed = true;
        if (fillBlack) {
            pathItem.filled = true;
            pathItem.fillColor = fillColor;
            pathItem.stroked = false;
            try { pathItem.evenOdd = true; } catch (eEo) {}
            return;
        }
        pathItem.filled = false;
        pathItem.stroked = true;
        pathItem.strokeWidth = strokeWidthPt;
        pathItem.strokeColor = strokeColor;
        try { pathItem.strokeJoin = StrokeJoin.ROUNDENDJOIN; } catch (e1) {}
        try { pathItem.strokeCap = StrokeCap.ROUNDENDCAP; } catch (e2) {}
        if (colorMode === "cutcontour") {
            try { pathItem.strokeOverprint = true; } catch (e3) {}
        }
    }

    function populatePathPoints(pathItem, points, L, T, W, H) {
        for (var i = 0; i < points.length; i++) {
            var pt = points[i];
            var pp = pathItem.pathPoints.add();
            pp.anchor = [L + pt.anchor[0] * W, T - pt.anchor[1] * H];
            pp.leftDirection = [L + pt.left[0] * W, T - pt.left[1] * H];
            pp.rightDirection = [L + pt.right[0] * W, T - pt.right[1] * H];
            pp.pointType = pt.smooth ? PointType.SMOOTH : PointType.CORNER;
        }
    }

    function drawContourPathsIntoLayer(targetLayer, data, bounds, colorMode, strokeColor, strokeWidthPt, fillBlack, blackFillColor, createdItems) {
        var L = bounds[0], T = bounds[1], R = bounds[2], B = bounds[3];
        var W = R - L;
        var H = T - B;
        var paths = data.paths || [];
        var groups = {};
        var groupOrder = [];
        for (var i = 0; i < paths.length; i++) {
            var p = paths[i];
            var gid = (p.groupId !== undefined && p.groupId !== null) ? String(p.groupId) : ("single_" + i);
            if (!groups.hasOwnProperty(gid)) {
                groups[gid] = [];
                groupOrder.push(gid);
            }
            groups[gid].push(p);
        }

        var drawnCount = 0;
        for (var g = 0; g < groupOrder.length; g++) {
            var list = groups[groupOrder[g]];
            if (list.length > 1) {
                var comp = targetLayer.compoundPathItems.add();
                for (var k = 0; k < list.length; k++) {
                    var subPath = comp.pathItems.add();
                    populatePathPoints(subPath, list[k].points, L, T, W, H);
                    applyStrokeStyle(subPath, colorMode, strokeColor, strokeWidthPt, fillBlack, blackFillColor);
                    drawnCount += 1;
                }
                createdItems.push(comp);
            } else {
                var singlePath = targetLayer.pathItems.add();
                populatePathPoints(singlePath, list[0].points, L, T, W, H);
                applyStrokeStyle(singlePath, colorMode, strokeColor, strokeWidthPt, fillBlack, blackFillColor);
                drawnCount += 1;
                createdItems.push(singlePath);
            }
        }
        return drawnCount;
    }

    function drawContours(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var jsonStr = readUtf8File(cfg.jsonPath);
            var data = fromJSON(jsonStr);
            if (!data || !data.ok) {
                return toJSON({ ok: false, error: (data && data.error) ? data.error : "تعذر قراءة نتائج الحدود." });
            }

            var layerName = cfg.layerName || "CutContour";
            var colorMode = cfg.colorMode || "black";
            var strokeWidthPt = parseFloat(cfg.strokeWidthPt);
            if (isNaN(strokeWidthPt) || strokeWidthPt <= 0) strokeWidthPt = 1.0;
            var fillBlack = Boolean(cfg.fillBlack);
            var selectResult = Boolean(cfg.selectResult);

            var refItem = (doc.selection && doc.selection.length > 0) ? doc.selection[0] : null;
            var target = getWritableContainer(doc, layerName, true, refItem);
            var targetLayer = target.container;
            var strokeColor;
            if (colorMode === "cutcontour") strokeColor = getOrCreateCutContourSpot(doc);
            else if (colorMode === "red") strokeColor = createRedColor(doc);
            else strokeColor = createBlackColor(doc);
            var blackFillColor = fillBlack ? createBlackColor(doc) : null;

            var createdItems = [];
            var drawnCount = drawContourPathsIntoLayer(
                targetLayer, data, cfg.bounds, colorMode, strokeColor, strokeWidthPt, fillBlack, blackFillColor, createdItems
            );

            if (selectResult && createdItems.length > 0) {
                try {
                    doc.selection = createdItems;
                } catch (eSel) {
                    try {
                        doc.selection = null;
                        for (var si = 0; si < createdItems.length; si++) {
                            createdItems[si].selected = true;
                        }
                    } catch (eSel2) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({
                ok: true,
                pathCount: drawnCount,
                itemCount: createdItems.length,
                fillBlack: fillBlack,
                layerName: layerName,
                usedIsolationFallback: target.isFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function drawContoursBatch(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var entries = cfg.entries || [];
            if (entries.length === 0) {
                return toJSON({ ok: true, pathCount: 0, itemCount: 0, stickerCount: 0, layerName: cfg.layerName || "CutContour" });
            }

            var layerName = cfg.layerName || "CutContour";
            var colorMode = cfg.colorMode || "black";
            var strokeWidthPt = parseFloat(cfg.strokeWidthPt);
            if (isNaN(strokeWidthPt) || strokeWidthPt <= 0) strokeWidthPt = 1.0;
            var fillBlack = Boolean(cfg.fillBlack);
            var selectResult = Boolean(cfg.selectResult);

            var refItem = (doc.selection && doc.selection.length > 0) ? doc.selection[0] : null;
            var target = getWritableContainer(doc, layerName, true, refItem);
            var targetLayer = target.container;
            var strokeColor;
            if (colorMode === "cutcontour") strokeColor = getOrCreateCutContourSpot(doc);
            else if (colorMode === "red") strokeColor = createRedColor(doc);
            else strokeColor = createBlackColor(doc);
            var blackFillColor = fillBlack ? createBlackColor(doc) : null;

            var totalDrawn = 0;
            var stickerSuccess = 0;
            var createdItems = [];
            for (var ei = 0; ei < entries.length; ei++) {
                var ent = entries[ei];
                if (!ent || !ent.jsonPath || !ent.bounds) continue;
                var data = fromJSON(readUtf8File(ent.jsonPath));
                if (!data || !data.ok) continue;
                var cnt = drawContourPathsIntoLayer(
                    targetLayer, data, ent.bounds, colorMode, strokeColor, strokeWidthPt, fillBlack, blackFillColor, createdItems
                );
                if (cnt > 0) {
                    totalDrawn += cnt;
                    stickerSuccess += 1;
                }
            }

            if (selectResult && createdItems.length > 0) {
                try {
                    doc.selection = createdItems;
                } catch (eSel) {
                    try {
                        doc.selection = null;
                        for (var si = 0; si < createdItems.length; si++) {
                            createdItems[si].selected = true;
                        }
                    } catch (eSel2) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({
                ok: true,
                pathCount: totalDrawn,
                itemCount: createdItems.length,
                stickerCount: stickerSuccess,
                fillBlack: fillBlack,
                layerName: layerName,
                usedIsolationFallback: target.isFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function applySplitRasterResults(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            var data = fromJSON(readUtf8File(cfg.jsonPath));
            if (!data || !data.ok) {
                return toJSON({ ok: false, error: (data && data.error) ? data.error : "فشل تحليل تقسيم الصورة." });
            }

            var shapes = data.shapes || [];
            if (shapes.length === 0) {
                return toJSON({ ok: false, error: "لم يتم العثور على أشكال منفصلة داخل الصورة." });
            }

            var origBounds = cfg.origBounds;
            var origL = origBounds[0], origT = origBounds[1], origR = origBounds[2], origB = origBounds[3];
            var origW = origR - origL;
            var origH = origT - origB;

            var outputMode = cfg.outputMode || "artboards_and_layers";
            var pagePreset = cfg.pagePreset || "A4";
            var customWcm = parseFloat(cfg.customWcm) || 21.0;
            var customHcm = parseFloat(cfg.customHcm) || 29.7;
            var marginCm = parseFloat(cfg.marginCm);
            if (isNaN(marginCm) || marginCm < 0) marginCm = 1.0;
            var marginPt = marginCm * PT_PER_CM;
            var fitToPage = (cfg.fitToPage !== false);
            var hideOriginal = (cfg.hideOriginal !== false);

            var baseLayer = doc.activeLayer;
            unlockLayer(baseLayer);
            var refItem = (sel && sel.length > 0) ? sel[0] : null;
            var anyFallback = false;

            if (outputMode !== "layers_only") {
                var abLimitErr = checkArtboardLimit(doc, shapes.length);
                if (abLimitErr) return toJSON({ ok: false, error: abLimitErr });
            }

            var anchor = computeNewArtboardsAnchor(doc);
            var curX = anchor[0];
            var curY = anchor[1];
            var rowMaxH = 0;
            var colCount = 0;
            var maxCols = 4;
            var abGap = 30;
            var createdArtboards = 0;
            var createdLayers = 0;

            for (var i = 0; i < shapes.length; i++) {
                var sh = shapes[i];
                var nb = sh.norm_bounds;
                var shW = Math.max(1, (nb[2] - nb[0]) * origW);
                var shH = Math.max(1, (nb[3] - nb[1]) * origH);
                var shL = origL + nb[0] * origW;
                var shT = origT - nb[1] * origH;

                var targetLayer = baseLayer;
                if (outputMode === "layers_only" || outputMode === "artboards_and_layers") {
                    var wres = getWritableContainer(doc, "Shape_" + (i + 1), false, refItem);
                    targetLayer = wres.container;
                    if (wres.isFallback) anyFallback = true;
                    createdLayers += 1;
                }

                var placed = targetLayer.placedItems.add();
                placed.file = new File(sh.file);

                var pBounds = getTrueBounds(placed);
                var pw = pBounds[2] - pBounds[0];
                var ph = pBounds[1] - pBounds[3];
                if (pw > 0 && ph > 0) {
                    placed.resize((shW / pw) * 100, (shH / ph) * 100, true, true, true, true, 100, Transformation.CENTER);
                }

                if (outputMode === "layers_only") {
                    translateToGeomTopLeft(placed, shL, shT);
                } else {
                    var abSize;
                    if (pagePreset === "auto_fit") {
                        abSize = [shW + 2 * marginPt, shH + 2 * marginPt];
                    } else {
                        abSize = getPageSizePt(pagePreset, customWcm, customHcm, shW + 2 * marginPt, shH + 2 * marginPt);
                    }
                    var abW = abSize[0];
                    var abH = abSize[1];

                    if (colCount >= maxCols) {
                        colCount = 0;
                        curX = anchor[0];
                        curY -= (rowMaxH + abGap);
                        rowMaxH = 0;
                    }

                    var abL = curX;
                    var abT = curY;
                    var abR = abL + abW;
                    var abB = abT - abH;
                    var newAb;
                    try {
                        newAb = doc.artboards.add([abL, abT, abR, abB]);
                    } catch (eAb) {
                        if (isInIsolationMode(doc)) {
                            return toJSON({ ok: false, error: "أنت داخل وضع العزل (Isolation Mode) — اضغط مفتاح Esc في إليستريتور للخروج من العزل ثم أعد المحاولة." });
                        }
                        throw eAb;
                    }
                    newAb.name = "Shape_" + (i + 1);
                    createdArtboards += 1;

                    curX += abW + abGap;
                    if (abH > rowMaxH) rowMaxH = abH;
                    colCount += 1;

                    var targetW = shW;
                    var targetH = shH;
                    if (fitToPage && pagePreset !== "auto_fit") {
                        var availW = Math.max(10, abW - 2 * marginPt);
                        var availH = Math.max(10, abH - 2 * marginPt);
                        var fitScale = Math.min(availW / shW, availH / shH);
                        placed.resize(fitScale * 100, fitScale * 100, true, true, true, true, 100, Transformation.CENTER);
                        targetW = shW * fitScale;
                        targetH = shH * fitScale;
                    }

                    var abCx = (abL + abR) / 2;
                    var abCy = (abT + abB) / 2;
                    translateToGeomTopLeft(placed, abCx - targetW / 2, abCy + targetH / 2);
                }

                try { placed.embed(); } catch (eEmbed) {}
            }

            if (hideOriginal && sel.length > 0) {
                for (var s = 0; s < sel.length; s++) {
                    try { sel[s].hidden = true; } catch (eHide) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({
                ok: true,
                shapeCount: shapes.length,
                createdArtboards: createdArtboards,
                createdLayers: createdLayers,
                usedIsolationFallback: anyFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function splitVectorSelection(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد الأشكال المراد تقسيمها." });
            }

            var outputMode = cfg.outputMode || "artboards_and_layers";
            var pagePreset = cfg.pagePreset || "A4";
            var customWcm = parseFloat(cfg.customWcm) || 21.0;
            var customHcm = parseFloat(cfg.customHcm) || 29.7;
            var marginCm = parseFloat(cfg.marginCm);
            if (isNaN(marginCm) || marginCm < 0) marginCm = 1.0;
            var marginPt = marginCm * PT_PER_CM;
            var fitToPage = (cfg.fitToPage !== false);
            var hideOriginal = (cfg.hideOriginal !== false);
            var clusterNearby = (cfg.clusterNearby !== false);
            var mergeGapMm = parseFloat(cfg.mergeGapMm);
            if (isNaN(mergeGapMm) || mergeGapMm < 0) mergeGapMm = 2.5;
            var mergeGapPt = mergeGapMm * PT_PER_MM;
            var rtlOrder = (cfg.rtlOrder !== false);

            var items = [];
            if (sel.length === 1 && sel[0].typename === "GroupItem" && !sel[0].clipped) {
                var children = sel[0].pageItems;
                for (var i = 0; i < children.length; i++) items.push(children[i]);
            } else {
                for (var j = 0; j < sel.length; j++) items.push(sel[j]);
            }

            if (items.length === 0) {
                return toJSON({ ok: false, error: "لا توجد عناصر صالحة داخل التحديد." });
            }

            var boundsList = [];
            for (var b = 0; b < items.length; b++) {
                boundsList.push(getTrueBounds(items[b]));
            }

            var n = items.length;
            var parent = [];
            for (var p = 0; p < n; p++) parent.push(p);

            function findRoot(x) {
                while (parent[x] !== x) {
                    parent[x] = parent[parent[x]];
                    x = parent[x];
                }
                return x;
            }
            function unionNodes(a, b) {
                var ra = findRoot(a);
                var rb = findRoot(b);
                if (ra !== rb) parent[rb] = ra;
            }

            if (clusterNearby) {
                for (var u = 0; u < n; u++) {
                    var bu = boundsList[u];
                    for (var v = u + 1; v < n; v++) {
                        var bv = boundsList[v];
                        if (bu[0] - mergeGapPt <= bv[2] && bu[2] + mergeGapPt >= bv[0] &&
                            bu[3] - mergeGapPt <= bv[1] && bu[1] + mergeGapPt >= bv[3]) {
                            unionNodes(u, v);
                        }
                    }
                }
            }

            var clusterMap = {};
            var clusters = [];
            for (var idx = 0; idx < n; idx++) {
                var root = findRoot(idx);
                var key = String(root);
                if (!clusterMap.hasOwnProperty(key)) {
                    clusterMap[key] = { items: [], bounds: null };
                    clusters.push(clusterMap[key]);
                }
                var cl = clusterMap[key];
                cl.items.push(items[idx]);
                var ib = boundsList[idx];
                if (!cl.bounds) {
                    cl.bounds = [ib[0], ib[1], ib[2], ib[3]];
                } else {
                    if (ib[0] < cl.bounds[0]) cl.bounds[0] = ib[0];
                    if (ib[1] > cl.bounds[1]) cl.bounds[1] = ib[1];
                    if (ib[2] > cl.bounds[2]) cl.bounds[2] = ib[2];
                    if (ib[3] < cl.bounds[3]) cl.bounds[3] = ib[3];
                }
            }

            // Reading order sort (top-to-bottom rows, RTL/LTR within row)
            var heights = [];
            for (var hi = 0; hi < clusters.length; hi++) {
                heights.push(clusters[hi].bounds[1] - clusters[hi].bounds[3]);
            }
            heights.sort(function (a, b) { return a - b; });
            var medH = heights.length > 0 ? heights[Math.floor(heights.length / 2)] : 10;
            var rowThresh = Math.max(10, 0.5 * medH);

            clusters.sort(function (a, b) {
                var cyA = (a.bounds[1] + a.bounds[3]) / 2;
                var cyB = (b.bounds[1] + b.bounds[3]) / 2;
                return cyB - cyA; // Y increases upward in Illustrator, so top row has larger cy
            });

            var rows = [];
            for (var r = 0; r < clusters.length; r++) {
                var c = clusters[r];
                var cy = (c.bounds[1] + c.bounds[3]) / 2;
                if (rows.length === 0) {
                    rows.push([c]);
                } else {
                    var sumCy = 0;
                    for (var k = 0; k < rows[rows.length - 1].length; k++) {
                        var rb = rows[rows.length - 1][k].bounds;
                        sumCy += (rb[1] + rb[3]) / 2;
                    }
                    var rowCy = sumCy / rows[rows.length - 1].length;
                    if (Math.abs(cy - rowCy) <= rowThresh) {
                        rows[rows.length - 1].push(c);
                    } else {
                        rows.push([c]);
                    }
                }
            }

            var ordered = [];
            for (var ri = 0; ri < rows.length; ri++) {
                rows[ri].sort(function (a, b) {
                    var cxA = (a.bounds[0] + a.bounds[2]) / 2;
                    var cxB = (b.bounds[0] + b.bounds[2]) / 2;
                    return rtlOrder ? (cxB - cxA) : (cxA - cxB);
                });
                for (var rj = 0; rj < rows[ri].length; rj++) {
                    ordered.push(rows[ri][rj]);
                }
            }

            var baseLayer = doc.activeLayer;
            unlockLayer(baseLayer);
            var refItem = (sel && sel.length > 0) ? sel[0] : null;
            var anyFallback = false;

            if (outputMode !== "layers_only") {
                var abLimitErr = checkArtboardLimit(doc, ordered.length);
                if (abLimitErr) return toJSON({ ok: false, error: abLimitErr });
            }

            var anchor = computeNewArtboardsAnchor(doc);
            var curX = anchor[0];
            var curY = anchor[1];
            var rowMaxH = 0;
            var colCount = 0;
            var maxCols = 4;
            var abGap = 30;
            var createdArtboards = 0;
            var createdLayers = 0;

            for (var ci = 0; ci < ordered.length; ci++) {
                var cluster = ordered[ci];
                var cb = cluster.bounds;
                var cW = Math.max(1, cb[2] - cb[0]);
                var cH = Math.max(1, cb[1] - cb[3]);

                var targetLayer = baseLayer;
                if (outputMode === "layers_only" || outputMode === "artboards_and_layers") {
                    var wres = getWritableContainer(doc, "Shape_" + (ci + 1), false, cluster.items[0] || refItem);
                    targetLayer = wres.container;
                    if (wres.isFallback) anyFallback = true;
                    createdLayers += 1;
                }

                if (outputMode === "layers_only") {
                    for (var mi = cluster.items.length - 1; mi >= 0; mi--) {
                        cluster.items[mi].move(targetLayer, ElementPlacement.PLACEATBEGINNING);
                    }
                } else {
                    var abSize;
                    if (pagePreset === "auto_fit") {
                        abSize = [cW + 2 * marginPt, cH + 2 * marginPt];
                    } else {
                        abSize = getPageSizePt(pagePreset, customWcm, customHcm, cW + 2 * marginPt, cH + 2 * marginPt);
                    }
                    var abW = abSize[0];
                    var abH = abSize[1];

                    if (colCount >= maxCols) {
                        colCount = 0;
                        curX = anchor[0];
                        curY -= (rowMaxH + abGap);
                        rowMaxH = 0;
                    }

                    var abL = curX;
                    var abT = curY;
                    var abR = abL + abW;
                    var abB = abT - abH;
                    var newAb;
                    try {
                        newAb = doc.artboards.add([abL, abT, abR, abB]);
                    } catch (eAb) {
                        if (isInIsolationMode(doc)) {
                            return toJSON({ ok: false, error: "أنت داخل وضع العزل (Isolation Mode) — اضغط مفتاح Esc في إليستريتور للخروج من العزل ثم أعد المحاولة." });
                        }
                        throw eAb;
                    }
                    newAb.name = "Shape_" + (ci + 1);
                    createdArtboards += 1;

                    curX += abW + abGap;
                    if (abH > rowMaxH) rowMaxH = abH;
                    colCount += 1;

                    var dups = [];
                    for (var di = 0; di < cluster.items.length; di++) {
                        dups.push(cluster.items[di].duplicate(targetLayer, ElementPlacement.PLACEATEND));
                    }

                    var fitScale = 1.0;
                    if (fitToPage && pagePreset !== "auto_fit") {
                        var availW = Math.max(10, abW - 2 * marginPt);
                        var availH = Math.max(10, abH - 2 * marginPt);
                        fitScale = Math.min(availW / cW, availH / cH);
                    }

                    var cCx = (cb[0] + cb[2]) / 2;
                    var cCy = (cb[1] + cb[3]) / 2;
                    if (Math.abs(fitScale - 1.0) > 0.0001) {
                        for (var si = 0; si < dups.length; si++) {
                            var dItem = dups[si];
                            var db = getTrueBounds(dItem);
                            var iCx = (db[0] + db[2]) / 2;
                            var iCy = (db[1] + db[3]) / 2;
                            dItem.resize(fitScale * 100, fitScale * 100, true, true, true, true, fitScale * 100, Transformation.CENTER);
                            var db2 = getTrueBounds(dItem);
                            var curCx = (db2[0] + db2[2]) / 2;
                            var curCy = (db2[1] + db2[3]) / 2;
                            var tgtCx = cCx + (iCx - cCx) * fitScale;
                            var tgtCy = cCy + (iCy - cCy) * fitScale;
                            dItem.translate(tgtCx - curCx, tgtCy - curCy);
                        }
                    }

                    var movedBounds = getSelectionBounds(dups);
                    var mCx = (movedBounds[0] + movedBounds[2]) / 2;
                    var mCy = (movedBounds[1] + movedBounds[3]) / 2;
                    var abCx = (abL + abR) / 2;
                    var abCy = (abT + abB) / 2;
                    translateItemsByDelta(dups, abCx - mCx, abCy - mCy);
                }
            }

            if (outputMode !== "layers_only" && hideOriginal) {
                for (var hi2 = 0; hi2 < sel.length; hi2++) {
                    try { sel[hi2].hidden = true; } catch (eHide) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({
                ok: true,
                shapeCount: ordered.length,
                createdArtboards: createdArtboards,
                createdLayers: createdLayers,
                usedIsolationFallback: anyFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    // ---------- Tool 3: Imposition + Crop Marks ----------

    function dedupeCoords(arr, tol) {
        var sorted = arr.slice(0);
        sorted.sort(function (a, b) { return a - b; });
        var out = [];
        for (var i = 0; i < sorted.length; i++) {
            if (out.length === 0 || Math.abs(sorted[i] - out[out.length - 1]) > tol) {
                out.push(sorted[i]);
            }
        }
        return out;
    }

    function addLineMark(layer, x1, y1, x2, y2, strokeColor, strokeWidthPt) {
        var line = layer.pathItems.add();
        line.setEntirePath([[x1, y1], [x2, y2]]);
        line.closed = false;
        line.filled = false;
        line.stroked = true;
        line.strokeWidth = strokeWidthPt;
        line.strokeColor = strokeColor;
        try { line.strokeCap = StrokeCap.BUTTENDCAP; } catch (e) {}
        return line;
    }

    function drawGuillotineMarks(cropLayer, colBounds, rowBounds, gridL, gridT, gridR, gridB, lenPt, offPt, weightPt, color) {
        var rawXs = [];
        for (var c = 0; c < colBounds.length; c++) {
            rawXs.push(colBounds[c][0]);
            rawXs.push(colBounds[c][1]);
        }
        var rawYs = [];
        for (var r = 0; r < rowBounds.length; r++) {
            rawYs.push(rowBounds[r][0]);
            rawYs.push(rowBounds[r][1]);
        }

        var xs = dedupeCoords(rawXs, 0.1);
        var ys = dedupeCoords(rawYs, 0.1);
        var count = 0;

        for (var xi = 0; xi < xs.length; xi++) {
            var x = xs[xi];
            // Top vertical tick
            addLineMark(cropLayer, x, gridT + offPt, x, gridT + offPt + lenPt, color, weightPt);
            // Bottom vertical tick
            addLineMark(cropLayer, x, gridB - offPt, x, gridB - offPt - lenPt, color, weightPt);
            count += 2;
        }
        for (var yi = 0; yi < ys.length; yi++) {
            var y = ys[yi];
            // Left horizontal tick
            addLineMark(cropLayer, gridL - offPt, y, gridL - offPt - lenPt, y, color, weightPt);
            // Right horizontal tick
            addLineMark(cropLayer, gridR + offPt, y, gridR + offPt + lenPt, y, color, weightPt);
            count += 2;
        }
        return count;
    }

    function drawPerItemMarks(cropLayer, cellRects, lenPt, offPt, weightPt, color) {
        var count = 0;
        for (var i = 0; i < cellRects.length; i++) {
            var cr = cellRects[i];
            var L = cr[0], T = cr[1], R = cr[2], B = cr[3];
            // Top-left
            addLineMark(cropLayer, L - offPt, T, L - offPt - lenPt, T, color, weightPt);
            addLineMark(cropLayer, L, T + offPt, L, T + offPt + lenPt, color, weightPt);
            // Top-right
            addLineMark(cropLayer, R + offPt, T, R + offPt + lenPt, T, color, weightPt);
            addLineMark(cropLayer, R, T + offPt, R, T + offPt + lenPt, color, weightPt);
            // Bottom-left
            addLineMark(cropLayer, L - offPt, B, L - offPt - lenPt, B, color, weightPt);
            addLineMark(cropLayer, L, B - offPt, L, B - offPt - lenPt, color, weightPt);
            // Bottom-right
            addLineMark(cropLayer, R + offPt, B, R + offPt + lenPt, B, color, weightPt);
            addLineMark(cropLayer, R, B - offPt, R, B - offPt - lenPt, color, weightPt);
            count += 8;
        }
        return count;
    }

    function detectPlotterTemplateName(abW, abH) {
        var shortCm = Math.min(abW, abH) / PT_PER_CM;
        var longCm = Math.max(abW, abH) / PT_PER_CM;
        if (Math.abs(shortCm - 21.0) <= 1.5 && Math.abs(longCm - 29.7) <= 1.5) {
            return "A4";
        }
        if (Math.abs(shortCm - 33.0) <= 1.8 && Math.abs(longCm - 48.3) <= 2.2) {
            return "SHEET";
        }
        return "CUSTOM";
    }

    function drawPlotterRegMarks(cropLayer, abRect, marginPt, color) {
        var abL = abRect[0], abT = abRect[1], abR = abRect[2], abB = abRect[3];
        var abW = abR - abL;
        var abH = abT - abB;
        var isLandscape = (abW > abH + 1.0);
        var tplName = detectPlotterTemplateName(abW, abH);
        var strokeW = 1.0;
        var lines = null;
        var refW = 0;
        var refH = 0;

        if (tplName === "A4") {
            // Exact optical registration template from user's "A4 die cut.pdf" (595.20 x 841.68 pt)
            refW = 595.2;
            refH = 841.68;
            lines = [
                [28.4074, 773.3704, 28.4074, 813.3704],
                [28.1852, 813.1111, 68.1852, 813.1111],
                [527.7778, 813.1481, 567.7778, 813.1481],
                [567.5185, 813.3704, 567.5185, 773.3704],
                [28.4074, 67.2222, 28.4074, 27.2222],
                [28.1852, 27.4815, 68.1852, 27.4815],
                [527.7778, 27.4444, 567.7778, 27.4444],
                [519.2222, 27.4444, 520.6662, 27.4444],
                [523.4815, 27.4444, 524.9255, 27.4444],
                [567.5185, 27.2222, 567.5185, 67.2222]
            ];
        } else if (tplName === "SHEET") {
            // Exact optical registration template from user's "sheet die cut.pdf" (935.28 x 1368.96 pt)
            refW = 935.28;
            refH = 1368.96;
            lines = [
                [907.3333, 1301.3704, 907.3333, 1340.3334],
                [867.8519, 1340.3334, 907.3329, 1340.3334],
                [28.5093, 1301.4259, 28.5093, 1340.3889],
                [67.9907, 1340.3889, 28.5097, 1340.3889],
                [28.6667, 66.8241, 28.6667, 27.8611],
                [68.1481, 27.8611, 28.6671, 27.8611],
                [907.2222, 66.8519, 907.2222, 27.8889],
                [867.7407, 27.8889, 907.2227, 27.8889],
                [863.4074, 27.8889, 864.7154, 27.8889],
                [859.2222, 27.8889, 860.5302, 27.8889]
            ];
        } else {
            // Custom sheet fallback matching the exact 10mm L-corner + bottom-right 2-dash optical style
            refW = isLandscape ? abH : abW;
            refH = isLandscape ? abW : abH;
            var ins = Math.min(28.5, Math.max(10.0, Math.min(refW, refH) * 0.05));
            var arm = Math.min(40.0, Math.max(14.0, Math.min(refW, refH) * 0.08));
            var rx = refW - ins;
            var ty = refH - ins;
            lines = [
                [ins, ty - arm, ins, ty],
                [ins, ty, ins + arm, ty],
                [rx - arm, ty, rx, ty],
                [rx, ty, rx, ty - arm],
                [ins, ins + arm, ins, ins],
                [ins, ins, ins + arm, ins],
                [rx - arm, ins, rx, ins],
                [rx - arm - 8.5, ins, rx - arm - 7.1, ins],
                [rx - arm - 4.3, ins, rx - arm - 2.9, ins],
                [rx, ins, rx, ins + arm]
            ];
        }

        // Center template 1:1 on the artboard (rotates 90 deg cleanly for landscape sheets)
        var tplW = isLandscape ? refH : refW;
        var tplH = isLandscape ? refW : refH;
        var offX = abL + (abW - tplW) / 2.0;
        var offY = abB + (abH - tplH) / 2.0;

        for (var i = 0; i < lines.length; i++) {
            var seg = lines[i];
            var x1, y1, x2, y2;
            if (isLandscape) {
                x1 = offX + seg[1];
                y1 = offY + (refW - seg[0]);
                x2 = offX + seg[3];
                y2 = offY + (refW - seg[2]);
            } else {
                x1 = offX + seg[0];
                y1 = offY + seg[1];
                x2 = offX + seg[2];
                y2 = offY + seg[3];
            }
            addLineMark(cropLayer, x1, y1, x2, y2, color, strokeW);
        }

        return lines.length;
    }

    function calcFitCount(itemDim, availDim, gap) {
        if (itemDim <= 0) return 0;
        if (itemDim > availDim + 0.05) return 0;
        return Math.floor((availDim + gap + 0.05) / (itemDim + gap));
    }

    function duplicateAndPlaceCell(doc, selItems, origCx, origCy, sx, sy, rotated90, cellL, cellT) {
        var dups = [];
        var isolated = isInIsolationMode(doc);
        for (var i = 0; i < selItems.length; i++) {
            var src = selItems[i];
            var targetLayer = isolated ? findWritableParent(doc, src) : src.layer;
            unlockLayer(targetLayer);
            var dup = src.duplicate(targetLayer, ElementPlacement.PLACEATEND);
            var db = getTrueBounds(dup);
            var itemCx = (db[0] + db[2]) / 2;
            var itemCy = (db[1] + db[3]) / 2;

            var relX = (itemCx - origCx) * (sx / 100.0);
            var relY = (itemCy - origCy) * (sy / 100.0);

            if (Math.abs(sx - 100) > 0.001 || Math.abs(sy - 100) > 0.001) {
                dup.resize(sx, sy, true, true, true, true, Math.min(sx, sy), Transformation.CENTER);
            }
            if (rotated90) {
                dup.rotate(90, true, true, true, true, Transformation.CENTER);
                var rx = -relY;
                var ry = relX;
                relX = rx;
                relY = ry;
            }

            var dbNow = getTrueBounds(dup);
            var curCx = (dbNow[0] + dbNow[2]) / 2;
            var curCy = (dbNow[1] + dbNow[3]) / 2;
            dup.translate((origCx + relX) - curCx, (origCy + relY) - curCy);
            dups.push(dup);
        }

        var combined = getSelectionBounds(dups);
        translateItemsByDelta(dups, cellL - combined[0], cellT - combined[1]);
        return combined;
    }

    function packPiecesMaxRects(pieces, availW, availH, gapX, gapY, allowRotate, fastMode) {
        var binW = availW + gapX;
        var binH = availH + gapY;
        var eps = 0.05;

        for (var vi = 0; vi < pieces.length; vi++) {
            var vp = pieces[vi];
            var vFits0 = (vp.w <= availW + eps && vp.h <= availH + eps);
            var vFits90 = allowRotate && (vp.h <= availW + eps && vp.w <= availH + eps);
            if (!vFits0 && !vFits90) {
                return { ok: false, error: "أحد الستيكرات المحددة أكبر من المساحة المتاحة في الورقة مع الهوامش الحالية." };
            }
        }

        function rectsIntersect(a, b) {
            return !(b.x >= a.x + a.w - 0.001 || b.x + b.w <= a.x + 0.001 ||
                     b.y >= a.y + a.h - 0.001 || b.y + b.h <= a.y + 0.001);
        }

        function isContainedIn(a, b) {
            return a.x >= b.x - 0.001 && a.y >= b.y - 0.001 &&
                   a.x + a.w <= b.x + b.w + 0.001 && a.y + a.h <= b.y + b.h + 0.001;
        }

        function splitFreeRects(freeList, occ) {
            var next = [];
            for (var i = 0; i < freeList.length; i++) {
                var fr = freeList[i];
                if (!rectsIntersect(fr, occ)) {
                    next.push(fr);
                    continue;
                }
                if (occ.x > fr.x + 0.01) {
                    next.push({ x: fr.x, y: fr.y, w: occ.x - fr.x, h: fr.h });
                }
                if (occ.x + occ.w < fr.x + fr.w - 0.01) {
                    next.push({ x: occ.x + occ.w, y: fr.y, w: (fr.x + fr.w) - (occ.x + occ.w), h: fr.h });
                }
                if (occ.y > fr.y + 0.01) {
                    next.push({ x: fr.x, y: fr.y, w: fr.w, h: occ.y - fr.y });
                }
                if (occ.y + occ.h < fr.y + fr.h - 0.01) {
                    next.push({ x: fr.x, y: occ.y + occ.h, w: fr.w, h: (fr.y + fr.h) - (occ.y + occ.h) });
                }
            }
            var pruned = [];
            for (var a = 0; a < next.length; a++) {
                var contained = false;
                for (var b2 = 0; b2 < next.length; b2++) {
                    if (a === b2) continue;
                    if (isContainedIn(next[a], next[b2])) {
                        if (!isContainedIn(next[b2], next[a]) || b2 < a) {
                            contained = true;
                            break;
                        }
                    }
                }
                if (!contained) pruned.push(next[a]);
            }
            return pruned;
        }

        function runOneStrategy(sortMode, fitRule, rotAllowed) {
            var sorted = pieces.slice(0);
            sorted.sort(function (a, b) {
                if (sortMode === 0) {
                    var areaDiff = (b.w * b.h) - (a.w * a.h);
                    if (Math.abs(areaDiff) > 0.25) return areaDiff;
                    var maxDiff = Math.max(b.w, b.h) - Math.max(a.w, a.h);
                    if (Math.abs(maxDiff) > 0.25) return maxDiff;
                    return a.unitIdx - b.unitIdx;
                }
                if (sortMode === 1) {
                    var mDiff = Math.max(b.w, b.h) - Math.max(a.w, a.h);
                    if (Math.abs(mDiff) > 0.25) return mDiff;
                    var aDiff = (b.w * b.h) - (a.w * a.h);
                    if (Math.abs(aDiff) > 0.25) return aDiff;
                    return a.unitIdx - b.unitIdx;
                }
                if (sortMode === 2) {
                    var perimDiff = (b.w + b.h) - (a.w + a.h);
                    if (Math.abs(perimDiff) > 0.25) return perimDiff;
                    var sDiff = Math.min(b.w, b.h) - Math.min(a.w, a.h);
                    if (Math.abs(sDiff) > 0.25) return sDiff;
                    return a.unitIdx - b.unitIdx;
                }
                var hDiff = b.h - a.h;
                if (Math.abs(hDiff) > 0.25) return hDiff;
                var wDiff = b.w - a.w;
                if (Math.abs(wDiff) > 0.25) return wDiff;
                return a.unitIdx - b.unitIdx;
            });

            var sheets = [];
            function isBetterFit(cand, best) {
                if (!best) return true;
                if (fitRule === 0) {
                    // Best Short Side Fit (BSSF)
                    if (cand.ss < best.ss - 0.01) return true;
                    if (cand.ss > best.ss + 0.01) return false;
                    if (cand.ls < best.ls - 0.01) return true;
                    if (cand.ls > best.ls + 0.01) return false;
                } else if (fitRule === 1) {
                    // Best Long Side Fit (BLSF)
                    if (cand.ls < best.ls - 0.01) return true;
                    if (cand.ls > best.ls + 0.01) return false;
                    if (cand.ss < best.ss - 0.01) return true;
                    if (cand.ss > best.ss + 0.01) return false;
                } else if (fitRule === 2) {
                    // Best Area Fit (BAF)
                    if (cand.af < best.af - 0.1) return true;
                    if (cand.af > best.af + 0.1) return false;
                    if (cand.ss < best.ss - 0.01) return true;
                    if (cand.ss > best.ss + 0.01) return false;
                } else {
                    // Bottom-Left (BL)
                    var cTop = cand.y + cand.h;
                    var bTop = best.y + best.h;
                    if (cTop < bTop - 0.01) return true;
                    if (cTop > bTop + 0.01) return false;
                    return cand.x < best.x - 0.01;
                }
                if (cand.y < best.y - 0.01) return true;
                if (cand.y > best.y + 0.01) return false;
                return cand.x < best.x - 0.01;
            }
            function tryPlaceInSheet(sh, piece) {
                var best = null;
                for (var i = 0; i < sh.freeRects.length; i++) {
                    var fr = sh.freeRects[i];
                    var frArea = fr.w * fr.h;
                    if (piece.w + gapX <= fr.w + eps && piece.h + gapY <= fr.h + eps) {
                        var lh0 = Math.abs(fr.w - (piece.w + gapX));
                        var lv0 = Math.abs(fr.h - (piece.h + gapY));
                        var af0 = frArea - (piece.w + gapX) * (piece.h + gapY);
                        var c0 = { x: fr.x, y: fr.y, w: piece.w, h: piece.h, rotated90: false, ss: Math.min(lh0, lv0), ls: Math.max(lh0, lv0), af: af0 };
                        if (isBetterFit(c0, best)) best = c0;
                    }
                    if (rotAllowed && Math.abs(piece.w - piece.h) > 0.5 &&
                        piece.h + gapX <= fr.w + eps && piece.w + gapY <= fr.h + eps) {
                        var lh9 = Math.abs(fr.w - (piece.h + gapX));
                        var lv9 = Math.abs(fr.h - (piece.w + gapY));
                        var af9 = frArea - (piece.h + gapX) * (piece.w + gapY);
                        var c9 = { x: fr.x, y: fr.y, w: piece.h, h: piece.w, rotated90: true, ss: Math.min(lh9, lv9), ls: Math.max(lh9, lv9), af: af9 };
                        if (isBetterFit(c9, best)) best = c9;
                    }
                }
                if (!best) return false;
                sh.placed.push({
                    piece: piece,
                    x: best.x,
                    y: best.y,
                    w: best.w,
                    h: best.h,
                    rotated90: best.rotated90
                });
                sh.freeRects = splitFreeRects(sh.freeRects, {
                    x: best.x,
                    y: best.y,
                    w: best.w + gapX,
                    h: best.h + gapY
                });
                return true;
            }

            for (var pi = 0; pi < sorted.length; pi++) {
                var pc = sorted[pi];
                var didPlace = false;
                for (var si = 0; si < sheets.length; si++) {
                    if (tryPlaceInSheet(sheets[si], pc)) {
                        didPlace = true;
                        break;
                    }
                }
                if (!didPlace) {
                    var newSheet = {
                        freeRects: [{ x: 0, y: 0, w: binW, h: binH }],
                        placed: []
                    };
                    if (!tryPlaceInSheet(newSheet, pc)) {
                        return null;
                    }
                    sheets.push(newSheet);
                }
            }

            var totalBboxArea = 0;
            var rotatedCount = 0;
            for (var s2 = 0; s2 < sheets.length; s2++) {
                var mxW = 0, mxH = 0;
                for (var p2 = 0; p2 < sheets[s2].placed.length; p2++) {
                    var pl2 = sheets[s2].placed[p2];
                    if (pl2.x + pl2.w > mxW) mxW = pl2.x + pl2.w;
                    if (pl2.y + pl2.h > mxH) mxH = pl2.y + pl2.h;
                    if (pl2.rotated90) rotatedCount += 1;
                }
                totalBboxArea += mxW * mxH;
            }
            return { sheets: sheets, scoreArea: totalBboxArea, rotatedCount: rotatedCount };
        }

        var bestPack = null;
        var rotModes = allowRotate ? (fastMode ? [true] : [false, true]) : [false];
        var sortModes = fastMode ? [0, 1] : [0, 1, 2, 3];
        var fitRules = fastMode ? [0, 2, 3] : [0, 1, 2, 3];
        for (var rm = 0; rm < rotModes.length; rm++) {
            for (var smi = 0; smi < sortModes.length; smi++) {
                for (var fri = 0; fri < fitRules.length; fri++) {
                    var cand = runOneStrategy(sortModes[smi], fitRules[fri], rotModes[rm]);
                    if (!cand) continue;
                    if (!bestPack ||
                        cand.sheets.length < bestPack.sheets.length ||
                        (cand.sheets.length === bestPack.sheets.length && cand.scoreArea < bestPack.scoreArea - 1.0) ||
                        (cand.sheets.length === bestPack.sheets.length && Math.abs(cand.scoreArea - bestPack.scoreArea) <= 1.0 && cand.rotatedCount < bestPack.rotatedCount)) {
                        bestPack = cand;
                    }
                }
            }
        }
        if (!bestPack) {
            return { ok: false, error: "تعذر رصّ أحد الستيكرات داخل الورقة." };
        }
        return { ok: true, sheets: bestPack.sheets };
    }

    function normalizePieceAspectBase(origW, origH) {
        var w = Math.max(0.1, origW);
        var h = Math.max(0.1, origH);
        var ar = w / h;
        var bw = Math.sqrt(ar);
        var bh = 1.0 / bw;
        // Gently clamp extreme skinny strips (>2.7:1) so they never crush normal shapes while preserving exact aspect ratio
        if (bw > 1.65) {
            var kw = 1.65 / bw;
            bw = bw * kw;
            bh = bh * kw;
        } else if (bh > 1.65) {
            var kh = 1.65 / bh;
            bw = bw * kh;
            bh = bh * kh;
        }
        return { baseW: bw, baseH: bh };
    }

    function packAutoFitPerPage(allPieces, perPageCount, availW, availH, gapX, gapY, allowRotate) {
        if (!allPieces || allPieces.length === 0) {
            return { ok: false, error: "لا توجد ستيكرات صالحة للرصّ." };
        }
        var perPage = Math.max(1, parseInt(perPageCount, 10) || 4);

        function buildScaledForScale(chunk, scaleVal) {
            var out = [];
            for (var i = 0; i < chunk.length; i++) {
                var p = chunk[i];
                var factor = (p.baseW * scaleVal) / p.origW;
                var tw = p.origW * factor;
                var th = p.origH * factor;
                var pct = factor * 100.0;
                out.push({
                    unitIdx: p.unitIdx,
                    srcItems: p.srcItems,
                    origCx: p.origCx,
                    origCy: p.origCy,
                    origW: p.origW,
                    origH: p.origH,
                    baseW: p.baseW,
                    baseH: p.baseH,
                    sx: pct,
                    sy: pct,
                    w: tw,
                    h: th
                });
            }
            return out;
        }

        function solveMaxScaleSingleSheet(chunk, allowRot, maxCap) {
            var sumBaseArea = 0;
            var hi = 1e9;
            for (var i = 0; i < chunk.length; i++) {
                var p = chunk[i];
                sumBaseArea += p.baseW * p.baseH;
                var s0 = Math.min(availW / p.baseW, availH / p.baseH);
                var sMax = s0;
                if (allowRot) {
                    var s90 = Math.min(availW / p.baseH, availH / p.baseW);
                    if (s90 > sMax) sMax = s90;
                }
                if (sMax < hi) hi = sMax;
            }
            var hiArea = Math.sqrt((availW * availH) / Math.max(1e-6, sumBaseArea));
            if (hiArea < hi) hi = hiArea;
            if (maxCap && maxCap > 0 && maxCap < hi) hi = maxCap;
            if (hi <= 0.05) return null;

            var lo = 0.05;
            var bestScale = 0;
            // Quick upper check first (useful when maxCap already fits!)
            var topTry = packPiecesMaxRects(buildScaledForScale(chunk, hi), availW, availH, gapX, gapY, allowRot, true);
            if (topTry.ok && topTry.sheets.length === 1) {
                bestScale = hi;
            } else {
                for (var iter = 0; iter < 15; iter++) {
                    var mid = (lo + hi) * 0.5;
                    var res = packPiecesMaxRects(buildScaledForScale(chunk, mid), availW, availH, gapX, gapY, allowRot, true);
                    if (res.ok && res.sheets.length === 1) {
                        bestScale = mid;
                        lo = mid;
                    } else {
                        hi = mid;
                    }
                }
            }
            if (bestScale <= 0) return null;
            // Final polish pass with full 16-strategy MaxRects for cleanest layout
            var safeScale = bestScale * 0.998;
            var polished = packPiecesMaxRects(buildScaledForScale(chunk, safeScale), availW, availH, gapX, gapY, allowRot, false);
            if (!polished.ok || polished.sheets.length !== 1) {
                polished = packPiecesMaxRects(buildScaledForScale(chunk, bestScale * 0.99), availW, availH, gapX, gapY, allowRot, false);
            }
            if (!polished.ok || polished.sheets.length !== 1) return null;
            return { scale: safeScale, sheet: polished.sheets[0] };
        }

        function fitChunkBest(chunk, maxCap) {
            var noRot = solveMaxScaleSingleSheet(chunk, false, maxCap);
            if (!allowRotate) return noRot;
            var withRot = solveMaxScaleSingleSheet(chunk, true, maxCap);
            // Keep shapes upright (landscape horizontal, portrait vertical) unless 90-deg rotation yields >5% larger size
            if (withRot && (!noRot || withRot.scale > noRot.scale * 1.05)) {
                return withRot;
            }
            return noRot || withRot;
        }

        var outSheets = [];
        var fullScales = [];
        for (var start = 0; start < allPieces.length; start += perPage) {
            var chunk = [];
            var end = Math.min(allPieces.length, start + perPage);
            for (var k = start; k < end; k++) chunk.push(allPieces[k]);

            var fit = null;
            if (chunk.length === perPage) {
                fit = fitChunkBest(chunk, 0);
                if (fit) fullScales.push(fit.scale);
            } else {
                var refScale = 0;
                if (fullScales.length > 0) {
                    var sumS = 0;
                    for (var fs = 0; fs < fullScales.length; fs++) sumS += fullScales[fs];
                    refScale = sumS / fullScales.length;
                } else {
                    var virtualChunk = [];
                    for (var vk = 0; vk < perPage; vk++) {
                        virtualChunk.push(chunk[vk % chunk.length]);
                    }
                    var vFit = fitChunkBest(virtualChunk, 0);
                    if (vFit) refScale = vFit.scale;
                }
                fit = fitChunkBest(chunk, refScale);
            }

            if (!fit || !fit.sheet) {
                return { ok: false, error: "تعذر ضبط مقاسات الستيكرات لعدد " + perPage + " في الصفحة مع الهوامش والمسافات الحالية." };
            }
            outSheets.push(fit.sheet);
        }

        return { ok: true, sheets: outSheets };
    }

    function imposeMultiStickersInternal(doc, sel, cfg, activeAb, activeRect, sheetPreset, sheetW, sheetH, marginPt, gapX, gapY) {
        var clusterOverlap = (cfg.clusterOverlap !== false);
        var srcSel = [];
        for (var s = 0; s < sel.length; s++) srcSel.push(sel[s]);

        var rawUnits = [];
        if (clusterOverlap && srcSel.length > 1) {
            rawUnits = clusterStickerUnitsForPacking(srcSel);
        } else {
            for (var u = 0; u < srcSel.length; u++) {
                var ub = getTrueBounds(srcSel[u]);
                rawUnits.push({
                    items: [srcSel[u]],
                    bounds: ub,
                    wPt: Math.max(0.1, ub[2] - ub[0]),
                    hPt: Math.max(0.1, ub[1] - ub[3])
                });
            }
        }
        if (rawUnits.length === 0) {
            return toJSON({ ok: false, error: "لا توجد ستيكرات صالحة للرصّ." });
        }

        var autoFitPerPage = (cfg.autoFitPerPage === true);
        var perPageCount = Math.max(1, parseInt(cfg.perPageCount, 10) || 4);
        var sizeMode = cfg.sizeMode || "current";
        var lockAspect = (cfg.lockAspect !== false);
        var customWpt = parseFloat(cfg.customItemWcm) * PT_PER_CM;
        var customHpt = parseFloat(cfg.customItemHcm) * PT_PER_CM;

        var units = [];
        var totalUnitArea = 0;
        for (var ui = 0; ui < rawUnits.length; ui++) {
            var ru = rawUnits[ui];
            var ob = ru.bounds;
            var ow = Math.max(0.1, ob[2] - ob[0]);
            var oh = Math.max(0.1, ob[1] - ob[3]);
            var targetW = ow;
            var targetH = oh;
            if (!autoFitPerPage && sizeMode === "custom" && !isNaN(customWpt) && customWpt > 0) {
                if (lockAspect) {
                    if (!isNaN(customHpt) && customHpt > 0) {
                        var fitS = Math.min(customWpt / ow, customHpt / oh);
                        targetW = ow * fitS;
                        targetH = oh * fitS;
                    } else {
                        targetW = customWpt;
                        targetH = oh * (customWpt / ow);
                    }
                } else {
                    targetW = customWpt;
                    if (!isNaN(customHpt) && customHpt > 0) targetH = customHpt;
                }
            }
            var normBase = normalizePieceAspectBase(ow, oh);
            units.push({
                unitIdx: ui,
                srcItems: ru.items,
                origCx: (ob[0] + ob[2]) / 2,
                origCy: (ob[1] + ob[3]) / 2,
                origW: ow,
                origH: oh,
                baseW: normBase.baseW,
                baseH: normBase.baseH,
                sx: (targetW / ow) * 100.0,
                sy: (targetH / oh) * 100.0,
                w: targetW,
                h: targetH
            });
            totalUnitArea += targetW * targetH;
        }

        var availW = Math.max(10, sheetW - 2 * marginPt);
        var availH = Math.max(10, sheetH - 2 * marginPt);
        var allowRotate = (cfg.autoRotate90 === true);
        var multiFillMode = cfg.multiFillMode || "copies_each";
        var copiesEach = Math.max(1, parseInt(cfg.copiesEach, 10) || 1);

        function buildPiecesList(rounds) {
            var list = [];
            for (var k = 0; k < rounds; k++) {
                for (var idx = 0; idx < units.length; idx++) {
                    list.push(units[idx]);
                }
            }
            return list;
        }

        var packedRes = null;
        if (autoFitPerPage) {
            packedRes = packAutoFitPerPage(buildPiecesList(copiesEach), perPageCount, availW, availH, gapX, gapY, allowRotate);
            if (!packedRes.ok) return toJSON(packedRes);
        } else if (multiFillMode === "fill_sheet") {
            var oneSet = packPiecesMaxRects(buildPiecesList(1), availW, availH, gapX, gapY, allowRotate);
            if (!oneSet.ok) return toJSON(oneSet);
            if (oneSet.sheets.length > 1) {
                packedRes = oneSet;
                copiesEach = 1;
            } else {
                var hi = Math.min(200, Math.max(2, Math.floor((availW * availH) / Math.max(1, totalUnitArea)) + 2));
                var lo = 1;
                var bestRes = oneSet;
                var bestRounds = 1;
                while (lo <= hi) {
                    var mid = Math.floor((lo + hi) / 2);
                    var probe = packPiecesMaxRects(buildPiecesList(mid), availW, availH, gapX, gapY, allowRotate);
                    if (probe.ok && probe.sheets.length === 1) {
                        bestRes = probe;
                        bestRounds = mid;
                        lo = mid + 1;
                    } else {
                        hi = mid - 1;
                    }
                }
                packedRes = bestRes;
                copiesEach = bestRounds;
            }
        } else {
            packedRes = packPiecesMaxRects(buildPiecesList(copiesEach), availW, availH, gapX, gapY, allowRotate);
            if (!packedRes.ok) return toJSON(packedRes);
        }

        var packedSheets = packedRes.sheets;
        var numSheets = packedSheets.length;
        var createNewArtboard = (cfg.createNewArtboard !== false);

        var cropStyle = cfg.cropStyle || "guillotine";
        var markLengthMm = parseFloat(cfg.markLengthMm);
        if (isNaN(markLengthMm) || markLengthMm <= 0) markLengthMm = 5.0;
        var markOffsetMm = parseFloat(cfg.markOffsetMm);
        if (isNaN(markOffsetMm) || markOffsetMm < 0) markOffsetMm = 2.0;
        var markWeightPt = parseFloat(cfg.markWeightPt);
        if (isNaN(markWeightPt) || markWeightPt <= 0) markWeightPt = 0.5;
        var lenPt = markLengthMm * PT_PER_MM;
        var offPt = markOffsetMm * PT_PER_MM;

        var artboardsToAdd = createNewArtboard ? numSheets : Math.max(0, numSheets - 1);
        var abLimitErr = checkArtboardLimit(doc, artboardsToAdd);
        if (abLimitErr) return toJSON({ ok: false, error: abLimitErr });

        var anchor = computeNewArtboardsAnchor(doc);
        var abGap = 30;
        var maxAbCols = 4;
        var sheetRects = [];

        for (var sIdx = 0; sIdx < numSheets; sIdx++) {
            var targetRect;
            if (sIdx === 0 && !createNewArtboard) {
                if (sheetPreset !== "current") {
                    var aCx = (activeRect[0] + activeRect[2]) / 2;
                    var aCy = (activeRect[1] + activeRect[3]) / 2;
                    activeAb.artboardRect = [aCx - sheetW / 2, aCy + sheetH / 2, aCx + sheetW / 2, aCy - sheetH / 2];
                }
                targetRect = activeAb.artboardRect;
            } else {
                var abIdx = createNewArtboard ? sIdx : (sIdx - 1);
                var abCol = abIdx % maxAbCols;
                var abRow = Math.floor(abIdx / maxAbCols);
                var abL = anchor[0] + abCol * (sheetW + abGap);
                var abT = anchor[1] - abRow * (sheetH + abGap);
                var abR = abL + sheetW;
                var abB = abT - sheetH;
                var addedAb;
                try {
                    addedAb = doc.artboards.add([abL, abT, abR, abB]);
                } catch (eAb) {
                    if (isInIsolationMode(doc)) {
                        return toJSON({ ok: false, error: "أنت داخل وضع العزل (Isolation Mode) — اضغط مفتاح Esc في إليستريتور للخروج من العزل ثم أعد المحاولة." });
                    }
                    throw eAb;
                }
                addedAb.name = "Print_Sheet_" + (sIdx + 1);
                targetRect = addedAb.artboardRect;
            }
            sheetRects.push([targetRect[0], targetRect[1], targetRect[2], targetRect[3]]);
        }

        var cropLayer = null;
        var blackColor = null;
        var usedFallback = false;
        if (cropStyle !== "none") {
            var cropTarget = getWritableContainer(doc, "CropMarks", true, srcSel[0]);
            cropLayer = cropTarget.container;
            usedFallback = cropTarget.isFallback;
            blackColor = createBlackColor(doc);
        }

        var placedTotal = 0;
        var markCount = 0;
        var anyRotated = false;

        for (var shIdx = 0; shIdx < numSheets; shIdx++) {
            var sRect = sheetRects[shIdx];
            var abCx = (sRect[0] + sRect[2]) / 2;
            var abCy = (sRect[1] + sRect[3]) / 2;
            var placedList = packedSheets[shIdx].placed;

            var usedW = 0;
            var usedH = 0;
            for (var p0 = 0; p0 < placedList.length; p0++) {
                var pl0 = placedList[p0];
                if (pl0.x + pl0.w > usedW) usedW = pl0.x + pl0.w;
                if (pl0.y + pl0.h > usedH) usedH = pl0.y + pl0.h;
            }

            var startX = abCx - usedW / 2;
            var startY = abCy + usedH / 2;

            var cellRects = [];
            var colBounds = [];
            var rowBounds = [];
            for (var p1 = 0; p1 < placedList.length; p1++) {
                var pl = placedList[p1];
                var pc = pl.piece;
                var cellL = startX + pl.x;
                var cellT = startY - pl.y;
                if (pl.rotated90) anyRotated = true;

                duplicateAndPlaceCell(doc, pc.srcItems, pc.origCx, pc.origCy, pc.sx, pc.sy, pl.rotated90, cellL, cellT);
                cellRects.push([cellL, cellT, cellL + pl.w, cellT - pl.h]);
                colBounds.push([cellL, cellL + pl.w]);
                rowBounds.push([cellT, cellT - pl.h]);
                placedTotal += 1;
            }

            if (cropStyle === "guillotine" && cellRects.length > 0) {
                markCount += drawGuillotineMarks(
                    cropLayer,
                    colBounds,
                    rowBounds,
                    startX,
                    startY,
                    startX + usedW,
                    startY - usedH,
                    lenPt,
                    offPt,
                    markWeightPt,
                    blackColor
                );
            } else if (cropStyle === "per_item" && cellRects.length > 0) {
                markCount += drawPerItemMarks(cropLayer, cellRects, lenPt, offPt, markWeightPt, blackColor);
            } else if (cropStyle === "plotter_reg") {
                markCount += drawPlotterRegMarks(cropLayer, sRect, marginPt, blackColor);
            }
        }

        if (!createNewArtboard) {
            for (var rm = 0; rm < srcSel.length; rm++) {
                try { srcSel[rm].remove(); } catch (eRm) {}
            }
        }

        try { app.redraw(); } catch (eRedraw) {}
        return toJSON({
            ok: true,
            packMulti: true,
            autoFitPerPage: autoFitPerPage,
            perPageCount: autoFitPerPage ? perPageCount : 0,
            stickerUnits: units.length,
            copiesEach: copiesEach,
            placedCount: placedTotal,
            cols: 0,
            rows: 0,
            numSheets: numSheets,
            rotated90: anyRotated,
            markCount: markCount,
            cropStyle: cropStyle,
            plotterTemplate: (cropStyle === "plotter_reg") ? detectPlotterTemplateName(sheetW, sheetH) : "",
            usedIsolationFallback: usedFallback
        });
    }

    function imposeGridWithCropMarks(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var cfg = decodeArg(argEncoded);
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد التصميم المراد رصّه أولاً." });
            }

            var activeAbIdx = doc.artboards.getActiveArtboardIndex();
            var activeAb = doc.artboards[activeAbIdx];
            var activeRect = activeAb.artboardRect;
            var activeW = activeRect[2] - activeRect[0];
            var activeH = activeRect[1] - activeRect[3];

            var sheetPreset = cfg.sheetPreset || "A4_P";
            var sheetSize = getPageSizePt(sheetPreset, cfg.customSheetWcm, cfg.customSheetHcm, activeW, activeH);
            var sheetW = sheetSize[0];
            var sheetH = sheetSize[1];

            var marginMm = parseFloat(cfg.sheetMarginMm);
            if (isNaN(marginMm) || marginMm < 0) marginMm = 10.0;
            var marginPt = marginMm * PT_PER_MM;
            // Protect the 10mm optical cutter registration marks so stickers never overlap them
            if ((cfg.cropStyle || "guillotine") === "plotter_reg") {
                marginPt = Math.max(marginPt, 13.0 * PT_PER_MM);
            }

            var gapXmm = parseFloat(cfg.gapXmm);
            if (isNaN(gapXmm) || gapXmm < 0) gapXmm = 0;
            var gapYmm = parseFloat(cfg.gapYmm);
            if (isNaN(gapYmm) || gapYmm < 0) gapYmm = 0;
            var gapX = gapXmm * PT_PER_MM;
            var gapY = gapYmm * PT_PER_MM;

            var gridMode = cfg.gridMode || "auto_max";
            if (gridMode === "pack_multi") {
                return imposeMultiStickersInternal(
                    doc, sel, cfg, activeAb, activeRect, sheetPreset, sheetW, sheetH, marginPt, gapX, gapY
                );
            }

            var origBounds = getSelectionBounds(sel);
            var origL = origBounds[0], origT = origBounds[1], origR = origBounds[2], origB = origBounds[3];
            var origW = origR - origL;
            var origH = origT - origB;
            if (origW <= 0 || origH <= 0) {
                return toJSON({ ok: false, error: "العنصر المحدد ليس له أبعاد صالحة." });
            }
            var origCx = (origL + origR) / 2;
            var origCy = (origT + origB) / 2;

            var sizeMode = cfg.sizeMode || "current";
            var lockAspect = (cfg.lockAspect !== false);
            var baseW = origW;
            var baseH = origH;
            if (sizeMode === "custom") {
                var cw = parseFloat(cfg.customItemWcm);
                var ch = parseFloat(cfg.customItemHcm);
                if (!isNaN(cw) && cw > 0) baseW = cw * PT_PER_CM;
                if (lockAspect) {
                    baseH = origH * (baseW / origW);
                } else if (!isNaN(ch) && ch > 0) {
                    baseH = ch * PT_PER_CM;
                }
            }

            var sx = (baseW / origW) * 100.0;
            var sy = (baseH / origH) * 100.0;

            var autoRotate90 = (cfg.autoRotate90 === true);
            var availW = Math.max(10, sheetW - 2 * marginPt);
            var availH = Math.max(10, sheetH - 2 * marginPt);

            var cols = 1, rows = 1, rotated90 = false, totalCount = 1, numSheets = 1;

            if (gridMode === "custom_grid") {
                cols = Math.max(1, parseInt(cfg.customCols, 10) || 1);
                rows = Math.max(1, parseInt(cfg.customRows, 10) || 1);
                totalCount = cols * rows;
                numSheets = 1;
            } else {
                var c0 = calcFitCount(baseW, availW, gapX);
                var r0 = calcFitCount(baseH, availH, gapY);
                var n0 = c0 * r0;
                cols = c0; rows = r0; rotated90 = false;

                if (autoRotate90) {
                    var c90 = calcFitCount(baseH, availW, gapX);
                    var r90 = calcFitCount(baseW, availH, gapY);
                    var n90 = c90 * r90;
                    if (n90 > n0) {
                        cols = c90; rows = r90; rotated90 = true;
                    }
                }

                if (cols < 1 || rows < 1) {
                    return toJSON({ ok: false, error: "مقاس القطعة أكبر من المساحة المتاحة في الورقة مع الهوامش الحالية." });
                }

                var perSheet = cols * rows;
                if (gridMode === "fixed_count") {
                    totalCount = Math.max(1, parseInt(cfg.fixedCount, 10) || 1);
                    numSheets = Math.ceil(totalCount / perSheet);
                } else {
                    totalCount = perSheet;
                    numSheets = 1;
                }
            }

            var cellW = rotated90 ? baseH : baseW;
            var cellH = rotated90 ? baseW : baseH;
            var createNewArtboard = (cfg.createNewArtboard !== false);

            var cropStyle = cfg.cropStyle || "guillotine";
            var markLengthMm = parseFloat(cfg.markLengthMm);
            if (isNaN(markLengthMm) || markLengthMm <= 0) markLengthMm = 5.0;
            var markOffsetMm = parseFloat(cfg.markOffsetMm);
            if (isNaN(markOffsetMm) || markOffsetMm < 0) markOffsetMm = 2.0;
            var markWeightPt = parseFloat(cfg.markWeightPt);
            if (isNaN(markWeightPt) || markWeightPt <= 0) markWeightPt = 0.5;

            var lenPt = markLengthMm * PT_PER_MM;
            var offPt = markOffsetMm * PT_PER_MM;

            // Keep an immutable copy of original selection references before duplicating
            var srcItems = [];
            for (var si = 0; si < sel.length; si++) srcItems.push(sel[si]);

            var artboardsToAdd = createNewArtboard ? numSheets : Math.max(0, numSheets - 1);
            var abLimitErr = checkArtboardLimit(doc, artboardsToAdd);
            if (abLimitErr) return toJSON({ ok: false, error: abLimitErr });

            var anchor = computeNewArtboardsAnchor(doc);
            var abGap = 30;
            var maxAbCols = 4;
            var sheetRects = [];

            for (var s = 0; s < numSheets; s++) {
                var targetRect;
                if (s === 0 && !createNewArtboard) {
                    if (sheetPreset !== "current") {
                        var aCx = (activeRect[0] + activeRect[2]) / 2;
                        var aCy = (activeRect[1] + activeRect[3]) / 2;
                        activeAb.artboardRect = [aCx - sheetW / 2, aCy + sheetH / 2, aCx + sheetW / 2, aCy - sheetH / 2];
                    }
                    targetRect = activeAb.artboardRect;
                } else {
                    var abIdx = createNewArtboard ? s : (s - 1);
                    var abCol = abIdx % maxAbCols;
                    var abRow = Math.floor(abIdx / maxAbCols);
                    var abL = anchor[0] + abCol * (sheetW + abGap);
                    var abT = anchor[1] - abRow * (sheetH + abGap);
                    var abR = abL + sheetW;
                    var abB = abT - sheetH;
                    var addedAb;
                    try {
                        addedAb = doc.artboards.add([abL, abT, abR, abB]);
                    } catch (eAb) {
                        if (isInIsolationMode(doc)) {
                            return toJSON({ ok: false, error: "أنت داخل وضع العزل (Isolation Mode) — اضغط مفتاح Esc في إليستريتور للخروج من العزل ثم أعد المحاولة." });
                        }
                        throw eAb;
                    }
                    addedAb.name = "Print_Sheet_" + (s + 1);
                    targetRect = addedAb.artboardRect;
                }
                sheetRects.push([targetRect[0], targetRect[1], targetRect[2], targetRect[3]]);
            }

            var cropLayer = null;
            var blackColor = null;
            var usedFallback = false;
            if (cropStyle !== "none") {
                var cropTarget = getWritableContainer(doc, "CropMarks", true, srcItems[0]);
                cropLayer = cropTarget.container;
                usedFallback = cropTarget.isFallback;
                blackColor = createBlackColor(doc);
            }

            var placedTotal = 0;
            var markCount = 0;

            for (var shIdx = 0; shIdx < numSheets; shIdx++) {
                var sRect = sheetRects[shIdx];
                var abCx = (sRect[0] + sRect[2]) / 2;
                var abCy = (sRect[1] + sRect[3]) / 2;

                var remaining = totalCount - placedTotal;
                var onThisSheet = Math.min(cols * rows, remaining);
                var usedRows = Math.ceil(onThisSheet / cols);
                var usedCols = Math.min(cols, onThisSheet);

                var gridW = usedCols * cellW + (usedCols - 1) * gapX;
                var gridH = usedRows * cellH + (usedRows - 1) * gapY;
                var startX = abCx - gridW / 2;
                var startY = abCy + gridH / 2;

                var cellRects = [];
                var colBounds = [];
                var rowBounds = [];
                for (var uc = 0; uc < usedCols; uc++) {
                    var cL = startX + uc * (cellW + gapX);
                    colBounds.push([cL, cL + cellW]);
                }
                for (var ur = 0; ur < usedRows; ur++) {
                    var rT = startY - ur * (cellH + gapY);
                    rowBounds.push([rT, rT - cellH]);
                }

                for (var idxOnSheet = 0; idxOnSheet < onThisSheet; idxOnSheet++) {
                    var rIdx = Math.floor(idxOnSheet / cols);
                    var cIdx = idxOnSheet % cols;
                    var cellL = startX + cIdx * (cellW + gapX);
                    var cellT = startY - rIdx * (cellH + gapY);

                    duplicateAndPlaceCell(doc, srcItems, origCx, origCy, sx, sy, rotated90, cellL, cellT);
                    cellRects.push([cellL, cellT, cellL + cellW, cellT - cellH]);
                    placedTotal += 1;
                }

                if (cropStyle === "guillotine" && cellRects.length > 0) {
                    markCount += drawGuillotineMarks(
                        cropLayer,
                        colBounds,
                        rowBounds,
                        startX,
                        startY,
                        startX + gridW,
                        startY - gridH,
                        lenPt,
                        offPt,
                        markWeightPt,
                        blackColor
                    );
                } else if (cropStyle === "per_item" && cellRects.length > 0) {
                    markCount += drawPerItemMarks(cropLayer, cellRects, lenPt, offPt, markWeightPt, blackColor);
                } else if (cropStyle === "plotter_reg") {
                    markCount += drawPlotterRegMarks(cropLayer, sRect, marginPt, blackColor);
                }
            }

            if (!createNewArtboard) {
                for (var rm = 0; rm < srcItems.length; rm++) {
                    try { srcItems[rm].remove(); } catch (eRm) {}
                }
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({
                ok: true,
                placedCount: placedTotal,
                cols: cols,
                rows: rows,
                numSheets: numSheets,
                rotated90: rotated90,
                markCount: markCount,
                cropStyle: cropStyle,
                plotterTemplate: (cropStyle === "plotter_reg") ? detectPlotterTemplateName(sheetW, sheetH) : "",
                usedIsolationFallback: usedFallback
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function resizeSelection(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد العنصر المراد تعديل مقاسه أولاً." });
            }
            var cfg = decodeArg(argEncoded);
            var newW = parseFloat(cfg.widthCm) * PT_PER_CM;
            var newH = parseFloat(cfg.heightCm) * PT_PER_CM;
            if (isNaN(newW) || isNaN(newH) || newW <= 0 || newH <= 0) {
                return toJSON({ ok: false, error: "الرجاء إدخال مقاس صالح أكبر من الصفر." });
            }

            var origBounds = getSelectionBounds(sel);
            var origW = origBounds[2] - origBounds[0];
            var origH = origBounds[1] - origBounds[3];
            if (origW <= 0 || origH <= 0) {
                return toJSON({ ok: false, error: "العنصر المحدد ليس له أبعاد صالحة." });
            }
            var origCx = (origBounds[0] + origBounds[2]) / 2;
            var origCy = (origBounds[1] + origBounds[3]) / 2;
            var sx = (newW / origW) * 100.0;
            var sy = (newH / origH) * 100.0;

            for (var i = 0; i < sel.length; i++) {
                var it = sel[i];
                try { unlockLayer(it.layer); } catch (eL) {}
                try { it.locked = false; } catch (eI) {}
                var b = getTrueBounds(it);
                var itemCx = (b[0] + b[2]) / 2;
                var itemCy = (b[1] + b[3]) / 2;
                var relX = (itemCx - origCx) * (sx / 100.0);
                var relY = (itemCy - origCy) * (sy / 100.0);
                it.resize(sx, sy, true, true, true, true, Math.min(sx, sy), Transformation.CENTER);
                var b2 = getTrueBounds(it);
                var curCx = (b2[0] + b2[2]) / 2;
                var curCy = (b2[1] + b2[3]) / 2;
                it.translate((origCx + relX) - curCx, (origCy + relY) - curCy);
            }

            try { app.redraw(); } catch (eRedraw) {}
            var finalB = getSelectionBounds(sel);
            return toJSON({
                ok: true,
                newWcm: Math.round(((finalB[2] - finalB[0]) / PT_PER_CM) * 100) / 100,
                newHcm: Math.round(((finalB[1] - finalB[3]) / PT_PER_CM) * 100) / 100
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function fixSelectionProportions() {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "الرجاء تحديد الصورة أو الشكل المراد تنسيق مقاسه أولاً." });
            }

            var fixedCount = 0;
            var unstretched = 0;
            var equalized = 0;

            for (var i = 0; i < sel.length; i++) {
                var item = sel[i];
                try { unlockLayer(item.layer); } catch (eL) {}
                try { item.locked = false; } catch (eI) {}

                var distInfo = findDistortedMatrixInfo(item);
                if (distInfo) {
                    if (distInfo.distorted) {
                        var targetScale = Math.sqrt(distInfo.scaleX * distInfo.scaleY);
                        var pctX = (targetScale / distInfo.scaleX) * 100.0;
                        var pctY = (targetScale / distInfo.scaleY) * 100.0;
                        var rotated = Math.abs(distInfo.angleDeg) > 0.1;
                        if (rotated) {
                            item.rotate(-distInfo.angleDeg, true, true, true, true, Transformation.CENTER);
                        }
                        item.resize(pctX, pctY, true, true, true, true, 100, Transformation.CENTER);
                        if (rotated) {
                            item.rotate(distInfo.angleDeg, true, true, true, true, Transformation.CENTER);
                        }
                        fixedCount += 1;
                        unstretched += 1;
                    }
                } else {
                    var b = getTrueBounds(item);
                    var w = b[2] - b[0];
                    var h = b[1] - b[3];
                    if (w > 0 && h > 0 && (Math.abs(w - h) / Math.max(w, h)) > 0.005) {
                        var target = (w + h) / 2.0;
                        item.resize((target / w) * 100.0, (target / h) * 100.0, true, true, true, true, 100, Transformation.CENTER);
                        fixedCount += 1;
                        equalized += 1;
                    }
                }
            }

            var finalB = getSelectionBounds(sel);
            try { app.redraw(); } catch (eRedraw) {}

            var mode = "already_balanced";
            if (unstretched > 0 && equalized === 0) mode = "unstretch";
            else if (equalized > 0 && unstretched === 0) mode = "equalize";
            else if (fixedCount > 0) mode = "mixed";

            return toJSON({
                ok: true,
                fixedCount: fixedCount,
                unstretched: unstretched,
                equalized: equalized,
                mode: mode,
                newWcm: Math.round(((finalB[2] - finalB[0]) / PT_PER_CM) * 100) / 100,
                newHcm: Math.round(((finalB[1] - finalB[3]) / PT_PER_CM) * 100) / 100
            });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    function replaceItemWithCutout(argEncoded) {
        try {
            if (!app.documents || app.documents.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد مستند مفتوح." });
            }
            var doc = app.activeDocument;
            var sel = doc.selection || [];
            if (sel.length === 0) {
                return toJSON({ ok: false, error: "لا يوجد عنصر محدد لاستبداله." });
            }
            var cfg = decodeArg(argEncoded);
            if (!cfg.cutoutPath) {
                return toJSON({ ok: false, error: "مسار الصورة المفرغة غير موجود." });
            }
            var cutFile = new File(cfg.cutoutPath);
            if (!cutFile.exists) {
                return toJSON({ ok: false, error: "ملف الصورة المفرغة غير موجود: " + cfg.cutoutPath });
            }

            var itemIndex = (cfg.itemIndex !== undefined && cfg.itemIndex !== null) ? parseInt(cfg.itemIndex, 10) : -1;
            if (isNaN(itemIndex)) itemIndex = -1;
            if (itemIndex === -1 && sel.length > 1) {
                return toJSON({ ok: true, skipped: true, reason: "multi_combined" });
            }
            if (itemIndex >= 0 && itemIndex >= sel.length) {
                return toJSON({ ok: false, error: "فهرس العنصر خارج النطاق." });
            }
            var targetItem = (itemIndex >= 0) ? sel[itemIndex] : sel[0];

            if (!isRasterLikeItem(targetItem)) {
                return toJSON({ ok: true, skipped: true, reason: "vector" });
            }

            var parent = null;
            try {
                if (targetItem.parent && targetItem.parent.placedItems) {
                    parent = targetItem.parent;
                }
            } catch (eP) {}
            if (!parent) {
                parent = findWritableParent(doc, targetItem);
            }
            unlockLayer(parent);
            try { targetItem.locked = false; targetItem.hidden = false; } catch (eU) {}

            var fullB = cfg.bounds || getTrueBounds(targetItem);
            var L = fullB[0], T = fullB[1], R = fullB[2], B = fullB[3];
            var nb = cfg.cutoutNormBounds;
            if (nb && nb.length === 4) {
                var fullW = R - L;
                var fullH = T - B;
                var nL = L + nb[0] * fullW;
                var nT = T - nb[1] * fullH;
                var nR = L + nb[2] * fullW;
                var nB = T - nb[3] * fullH;
                if ((nR - nL) > 0.5 && (nT - nB) > 0.5) {
                    L = nL; T = nT; R = nR; B = nB;
                }
            }
            var targetW = R - L;
            var targetH = T - B;

            var fresh = parent.placedItems.add();
            fresh.file = cutFile;

            var fb = getTrueBounds(fresh);
            var fw = fb[2] - fb[0];
            var fh = fb[1] - fb[3];
            if (fw > 0 && fh > 0 && targetW > 0 && targetH > 0) {
                fresh.resize((targetW / fw) * 100.0, (targetH / fh) * 100.0, true, true, true, true, 100, Transformation.CENTER);
            }
            translateToGeomTopLeft(fresh, L, T);

            try { fresh.move(targetItem, ElementPlacement.PLACEBEFORE); } catch (eMove) {}
            if (cfg.selectAfter === true) {
                try { fresh.selected = true; } catch (eSel) {}
            }
            var embeddedItem = null;
            try { embeddedItem = fresh.embed(); } catch (eEmbed) {}
            if (cfg.selectAfter === true && embeddedItem) {
                try { embeddedItem.selected = true; } catch (eSel2) {}
            }
            try { targetItem.remove(); } catch (eRm) {
                try { targetItem.hidden = true; } catch (eHide) {}
            }

            try { app.redraw(); } catch (eRedraw) {}
            return toJSON({ ok: true });
        } catch (e) {
            return toJSON({ ok: false, error: e.message + (e.line ? " (line " + e.line + ")" : "") });
        }
    }

    return {
        getSelectionInfo: getSelectionInfo,
        resizeSelection: resizeSelection,
        fixSelectionProportions: fixSelectionProportions,
        exportSelectionForAnalysis: exportSelectionForAnalysis,
        exportSelectionBatchForAnalysis: exportSelectionBatchForAnalysis,
        drawContours: drawContours,
        drawContoursBatch: drawContoursBatch,
        replaceItemWithCutout: replaceItemWithCutout,
        applySplitRasterResults: applySplitRasterResults,
        splitVectorSelection: splitVectorSelection,
        imposeGridWithCropMarks: imposeGridWithCropMarks
    };
})();
