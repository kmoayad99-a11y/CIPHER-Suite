"use strict";

const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");

const ROOT_DIR = path.resolve(__dirname, "..");
const HOST_JSX_PATH = path.join(ROOT_DIR, "jsx", "host.jsx");
const PANEL_JS_PATH = path.join(ROOT_DIR, "js", "panel.js");
const INDEX_HTML_PATH = path.join(ROOT_DIR, "index.html");
const PT_PER_CM = 28.3464567;

function stripCommentsAndStrings(code) {
  let out = "";
  let i = 0;
  while (i < code.length) {
    const ch = code[i];
    const next = code[i + 1];
    if (ch === "/" && next === "/") {
      while (i < code.length && code[i] !== "\n") i++;
    } else if (ch === "/" && next === "*") {
      i += 2;
      while (i < code.length && !(code[i] === "*" && code[i + 1] === "/")) i++;
      i += 2;
    } else if (ch === '"' || ch === "'") {
      const q = ch;
      i++;
      while (i < code.length && code[i] !== q) {
        if (code[i] === "\\") i++;
        i++;
      }
      i++;
      out += '""';
    } else {
      out += ch;
      i++;
    }
  }
  return out;
}

function extractRegexLiterals(code) {
  const found = [];
  let i = 0;
  let prevToken = "";
  const regexAllowedAfter = new Set(["", "(", "[", "{", ",", ";", ":", "=", "!", "&", "|", "?", "+", "-", "*", "%", "~", "^", "<", ">", "return", "typeof", "void", "delete", "throw", "in", "of"]);
  while (i < code.length) {
    const ch = code[i];
    const next = code[i + 1];
    if (ch === "/" && next === "/") {
      while (i < code.length && code[i] !== "\n") i++;
    } else if (ch === "/" && next === "*") {
      i += 2;
      while (i < code.length && !(code[i] === "*" && code[i + 1] === "/")) i++;
      i += 2;
    } else if (ch === '"' || ch === "'") {
      const q = ch;
      i++;
      while (i < code.length && code[i] !== q) {
        if (code[i] === "\\") i++;
        i++;
      }
      i++;
      prevToken = '""';
    } else if (ch === "/" && regexAllowedAfter.has(prevToken)) {
      const start = i;
      i++;
      let inClass = false;
      let body = "";
      while (i < code.length) {
        const c = code[i];
        if (c === "\\") {
          body += c + (code[i + 1] || "");
          i += 2;
          continue;
        }
        if (c === "[") inClass = true;
        else if (c === "]") inClass = false;
        else if (c === "/") {
          assert.strictEqual(inClass, false, `Unescaped '/' inside regex [...] class near: ${code.slice(start, start + 30)}`);
          i++;
          break;
        } else if (c === "\n") {
          throw new Error(`Unterminated regex literal near: ${code.slice(start, start + 30)}`);
        }
        body += c;
        i++;
      }
      while (i < code.length && /[gimsuvy]/.test(code[i])) i++;
      found.push(body);
      prevToken = "/";
    } else if (/\s/.test(ch)) {
      i++;
    } else if (/[A-Za-z0-9_$]/.test(ch)) {
      let word = "";
      while (i < code.length && /[A-Za-z0-9_$]/.test(code[i])) {
        word += code[i];
        i++;
      }
      prevToken = word;
    } else {
      prevToken = ch;
      i++;
    }
  }
  return found;
}

function testEs3Compliance() {
  const raw = fs.readFileSync(HOST_JSX_PATH, "utf8");
  const stripped = stripCommentsAndStrings(raw);
  const forbidden = [
    { name: "let", re: /\blet\b/ },
    { name: "const", re: /\bconst\b/ },
    { name: "arrow =>", re: /=>/ },
    { name: "template literal", re: /`/ },
    { name: "class", re: /\bclass\b/ },
    { name: "native JSON", re: /\bJSON\b/ },
    { name: ".map(", re: /\.map\s*\(/ },
    { name: ".filter(", re: /\.filter\s*\(/ },
    { name: "Array.forEach", re: /\.forEach\s*\(/ },
    { name: ".includes(", re: /\.includes\s*\(/ },
    { name: ".trim(", re: /\.trim\s*\(/ },
  ];
  for (const r of forbidden) {
    assert.strictEqual(r.re.test(stripped), false, `ES3 violation: ${r.name}`);
  }
  const regexes = extractRegexLiterals(raw);
  for (const rx of regexes) {
    assert.strictEqual(/[^\x00-\x7F]/.test(rx), false, `Non-ASCII character inside regex literal: /${rx}/`);
  }
  console.log(`[PASS] ES3 + ExtendScript regex-literal linter clean (${regexes.length} regexes)`);
}

function testPanelDomConsistency() {
  const html = fs.readFileSync(INDEX_HTML_PATH, "utf8");
  const js = fs.readFileSync(PANEL_JS_PATH, "utf8");
  const idsInHtml = new Set([...html.matchAll(/id="([^"]+)"/g)].map((m) => m[1]));
  const domLookups = [...js.matchAll(/(?:\$\(|read(?:Int|Float)\()"([^"]+)"/g)].map((m) => m[1]);
  const missing = [...new Set(domLookups)].filter((id) => !idsInHtml.has(id));
  assert.deepStrictEqual(missing, [], `Missing DOM IDs: ${missing.join(", ")}`);
  console.log(`[PASS] All ${domLookups.length} panel.js DOM lookups verified against index.html`);
}

function createMockIllustratorEnv() {
  class MockFile {
    constructor(p) {
      this.fsName = p;
      this.name = path.basename(p);
      this.encoding = "UTF-8";
      this._content = "";
      this.parent = {
        exists: fs.existsSync(path.dirname(p)),
        create: () => fs.mkdirSync(path.dirname(p), { recursive: true }),
      };
    }
    get exists() { return fs.existsSync(this.fsName); }
    open(m) {
      if (m === "r") this._content = fs.readFileSync(this.fsName, "utf8");
      return true;
    }
    read() { return this._content; }
    close() {}
  }

  class RGBColor { constructor() { this.red = 0; this.green = 0; this.blue = 0; } }
  class CMYKColor { constructor() { this.cyan = 0; this.magenta = 0; this.yellow = 0; this.black = 0; } }

  class MockPageItem {
    constructor(typename, layer, bounds) {
      this.typename = typename;
      this.layer = layer;
      this.parent = layer;
      this.geometricBounds = bounds ? bounds.slice() : [0, 100, 100, 0];
      this.hidden = false;
      this.locked = false;
      this.guides = false;
      this.selected = false;
      this.name = "";
    }
    translate(dx, dy) {
      this.geometricBounds = [
        this.geometricBounds[0] + dx,
        this.geometricBounds[1] + dy,
        this.geometricBounds[2] + dx,
        this.geometricBounds[3] + dy,
      ];
    }
    resize(sx, sy) {
      const b = this.geometricBounds;
      const cx = (b[0] + b[2]) / 2;
      const cy = (b[1] + b[3]) / 2;
      const nw = ((b[2] - b[0]) * sx) / 100;
      const nh = ((b[1] - b[3]) * sy) / 100;
      this.geometricBounds = [cx - nw / 2, cy + nh / 2, cx + nw / 2, cy - nh / 2];
    }
    duplicate(targetLayer) {
      const b = this.geometricBounds;
      const c = new MockPageItem(this.typename, targetLayer, b);
      targetLayer.pageItems.push(c);
      return c;
    }
    move() {}
    remove() {
      const idx = this.layer.pageItems.indexOf(this);
      if (idx !== -1) this.layer.pageItems.splice(idx, 1);
    }
  }

  class MockPathItem extends MockPageItem {
    constructor(layer) {
      super("PathItem", layer, [0, 0, 0, 0]);
      this.closed = true;
      this.filled = false;
      this.stroked = false;
      this.fillColor = null;
      this._coords = [];
    }
    setEntirePath(coords) { this._coords = coords; }
  }

  class MockPlacedItem extends MockPageItem {
    constructor(layer) {
      super("PlacedItem", layer, [0, 100, 100, 0]);
      this._file = null;
      this.embedded = false;
    }
    set file(f) { this._file = f; this.geometricBounds = [0, 100, 100, 0]; }
    get file() { return this._file; }
    embed() { this.embedded = true; }
  }

  class MockCompoundPathItem extends MockPageItem {
    constructor(layer) {
      super("CompoundPathItem", layer, [0, 0, 0, 0]);
      const arr = [];
      arr.add = () => {
        const p = new MockPathItem(layer);
        arr.push(p);
        return p;
      };
      this.pathItems = arr;
    }
  }

  class MockGroupItem extends MockPageItem {
    constructor(parent) {
      super("GroupItem", parent, [0, 0, 0, 0]);
      this.parent = parent;
      this.clipped = false;
      this.pageItems = [];
      this.pathItems = [];
      this.placedItems = [];
      this.compoundPathItems = [];
      this.groupItems = [];
      this.pathItems.add = () => { const p = new MockPathItem(this); this.pathItems.push(p); this.pageItems.push(p); return p; };
      this.placedItems.add = () => { const p = new MockPlacedItem(this); this.placedItems.push(p); this.pageItems.push(p); return p; };
      this.compoundPathItems.add = () => { const c = new MockCompoundPathItem(this); this.compoundPathItems.push(c); this.pageItems.push(c); return c; };
      this.groupItems.add = () => { const g = new MockGroupItem(this); this.groupItems.push(g); this.pageItems.push(g); return g; };
    }
  }

  function makeLayer(name) {
    const layer = {
      typename: "Layer",
      name,
      locked: false,
      visible: true,
      pageItems: [],
      pathItems: [],
      placedItems: [],
      compoundPathItems: [],
      groupItems: [],
      zOrder: () => {},
    };
    layer.pathItems.add = () => { const p = new MockPathItem(layer); layer.pathItems.push(p); layer.pageItems.push(p); return p; };
    layer.placedItems.add = () => { const p = new MockPlacedItem(layer); layer.placedItems.push(p); layer.pageItems.push(p); return p; };
    layer.compoundPathItems.add = () => { const c = new MockCompoundPathItem(layer); layer.compoundPathItems.push(c); layer.pageItems.push(c); return c; };
    layer.groupItems.add = () => { const g = new MockGroupItem(layer); layer.groupItems.push(g); layer.pageItems.push(g); return g; };
    return layer;
  }

  function makeDoc(wPt, hPt) {
    const abW = wPt || 21 * PT_PER_CM;
    const abH = hPt || 29.7 * PT_PER_CM;
    const docObj = {
      typename: "Document",
      name: "MockPhotoDoc.ai",
      documentColorSpace: "CMYK",
      selection: [],
    };
    const layers = [makeLayer("Layer 1")];
    let iso = false;
    layers.add = () => {
      if (iso) throw new Error("Cannot add layer in Isolation Mode");
      const l = makeLayer("Layer " + (layers.length + 1));
      layers.unshift(l);
      return l;
    };
    layers.getByName = (name) => {
      const f = layers.find((l) => l.name === name);
      if (!f) throw new Error("Not found");
      return f;
    };
    docObj.layers = layers;
    docObj.activeLayer = layers[0];
    docObj.artboards = [{ name: "AB1", artboardRect: [0, abH, abW, 0] }];
    docObj.__setIsolationMode = (flag) => {
      iso = !!flag;
      layers[0].name = iso ? "Isolation Mode" : "Layer 1";
    };
    docObj.addPlaced = (fileObj, bounds, matrix) => {
      const p = new MockPlacedItem(layers[0]);
      p.file = fileObj;
      p.geometricBounds = bounds.slice();
      p.matrix = matrix || { mValueA: 1, mValueB: 0, mValueC: 0, mValueD: 1 };
      layers[0].placedItems.push(p);
      layers[0].pageItems.push(p);
      return p;
    };
    docObj.addRaster = (bounds, matrix) => {
      const r = new MockPageItem("RasterItem", layers[0], bounds);
      r.matrix = matrix || { mValueA: 1, mValueB: 0, mValueC: 0, mValueD: 1 };
      layers[0].pageItems.push(r);
      return r;
    };
    docObj.exportFile = (f) => fs.writeFileSync(f.fsName, "PNG", "utf8");
    docObj.close = () => {
      const idx = docs.indexOf(docObj);
      if (idx !== -1) docs.splice(idx, 1);
    };
    return docObj;
  }

  const docs = [makeDoc()];
  docs.add = (cs, w, h) => {
    const d = makeDoc(w, h);
    docs.push(d);
    context.app.activeDocument = d;
    return d;
  };
  docs.addDocument = (_p, pr) => docs.add(pr.colorMode, pr.width, pr.height);

  const context = {
    File: MockFile,
    Folder: { temp: { fsName: os.tmpdir() } },
    RGBColor,
    CMYKColor,
    DocumentColorSpace: { RGB: "RGB", CMYK: "CMYK" },
    ElementPlacement: { PLACEATBEGINNING: "BEGIN", PLACEATEND: "END", PLACEBEFORE: "BEFORE" },
    ZOrderMethod: { BRINGTOFRONT: "FRONT" },
    Transformation: { CENTER: "CENTER" },
    ExportType: { PNG24: "PNG24" },
    ExportOptionsPNG24: function () {},
    SaveOptions: { DONOTSAVECHANGES: "DONOTSAVECHANGES" },
    DocumentPreset: function () {},
    UserInteractionLevel: { DISPLAYALERTS: 1, DONTDISPLAYALERTS: 0 },
    app: { documents: docs, activeDocument: docs[0], userInteractionLevel: 1, redraw: () => {} },
    decodeURIComponent,
    encodeURIComponent,
    Math,
    parseFloat,
    parseInt,
    isNaN,
    isFinite,
    __resetDoc: () => {
      const d = makeDoc();
      docs.length = 0;
      docs.push(d);
      context.app.activeDocument = d;
      return d;
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(HOST_JSX_PATH, "utf8"), context);
  return context;
}

function callHost(ctx, fn, argObj) {
  const code = argObj === undefined
    ? `PhotoFixHost.${fn}()`
    : `PhotoFixHost.${fn}("${encodeURIComponent(JSON.stringify(argObj))}")`;
  return JSON.parse(vm.runInContext(code, ctx));
}

function runMockDomTests() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "photofix_jsx_test_"));
  try {
    const ctx = createMockIllustratorEnv();

    // 1. getSelectionInfo + exportSelectedImage direct-file fast-path
    {
      const doc = ctx.__resetDoc();
      const fp = path.join(tmpDir, "wa_photo.jpg");
      fs.writeFileSync(fp, "JPG", "utf8");
      const placed = doc.addPlaced(new ctx.File(fp), [20, 220, 220, 20]);
      doc.selection = [placed];

      const info = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(info.ok, true);
      assert.strictEqual(info.isRasterSingle, true);
      assert.strictEqual(info.isDirectFile, true);

      const exp = callHost(ctx, "exportSelectedImage", { tempDir: tmpDir, maxPx: 2400 });
      assert.strictEqual(exp.ok, true);
      assert.strictEqual(exp.isDirectFile, true);
      assert.deepStrictEqual(Array.from(exp.bounds), [20, 220, 220, 20]);
      console.log("[PASS] getSelectionInfo & exportSelectedImage direct fast-path");
    }

    // 2. placeProcessedImage (replace with normBounds trim + side-by-side copy)
    {
      const doc = ctx.__resetDoc();
      const origFp = path.join(tmpDir, "orig.jpg");
      const outFp = path.join(tmpDir, "clean.png");
      fs.writeFileSync(origFp, "JPG", "utf8");
      fs.writeFileSync(outFp, "PNG", "utf8");
      const placed = doc.addPlaced(new ctx.File(origFp), [100, 300, 300, 100]);
      doc.selection = [placed];

      const resSide = callHost(ctx, "placeProcessedImage", {
        imagePath: outFp,
        bounds: [100, 300, 300, 100],
        replaceOriginal: false,
      });
      assert.strictEqual(resSide.ok, true);
      assert.strictEqual(doc.layers[0].pageItems.includes(placed), true);
      assert.strictEqual(resSide.placedBounds[0], 318);

      const resRep = callHost(ctx, "placeProcessedImage", {
        imagePath: outFp,
        bounds: [100, 300, 300, 100],
        normBounds: [0.1, 0.2, 0.9, 0.8],
        replaceOriginal: true,
      });
      assert.strictEqual(resRep.ok, true);
      assert.strictEqual(doc.layers[0].pageItems.includes(placed), false);
      assert.deepStrictEqual(resRep.placedBounds, [120, 260, 280, 140]);
      console.log("[PASS] placeProcessedImage side-by-side + trim normBounds replacement");
    }

    // 3. drawVectorizedArtwork (CompoundPath + Isolation Mode fallback)
    {
      const doc = ctx.__resetDoc();
      doc.__setIsolationMode(true);
      const origFp = path.join(tmpDir, "sig.jpg");
      fs.writeFileSync(origFp, "JPG", "utf8");
      const placed = doc.addPlaced(new ctx.File(origFp), [50, 250, 250, 50]);
      doc.selection = [placed];

      const jsonPath = path.join(tmpDir, "vec.json");
      fs.writeFileSync(jsonPath, JSON.stringify({
        ok: true,
        norm_bounds: [0.0, 0.0, 1.0, 1.0],
        vector_paths: [
          { groupId: 1, isCompound: true, isHole: false, points: [[0, 0], [1, 0], [1, 1], [0, 1]] },
          { groupId: 1, isCompound: true, isHole: true, points: [[0.3, 0.3], [0.7, 0.3], [0.7, 0.7]] },
        ],
      }), "utf8");

      const res = callHost(ctx, "drawVectorizedArtwork", {
        jsonPath,
        bounds: [50, 250, 250, 50],
        inkColor: "stamp_blue",
        hideOriginal: true,
        layerName: "Vector_Clean",
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.pathCount, 2);
      assert.strictEqual(res.usedIsolationFallback, true);
      assert.strictEqual(placed.hidden, true);
      const grp = doc.layers[0].groupItems.find((g) => g.name === "Vector_Clean");
      assert.ok(grp);
      assert.strictEqual(grp.compoundPathItems[0].pathItems[0].fillColor.cyan, 92);
      console.log("[PASS] drawVectorizedArtwork CompoundPath + CMYK stamp_blue + Isolation Mode");
    }

    // 4. Native 1:1 pixel export for upscaled embedded RasterItem (critical fix: avoids blurry Illustrator pre-upscale!)
    {
      const doc = ctx.__resetDoc();
      // 400x300 native image stretched to 800x600 pt on artboard -> sx=2.0, sy=2.0 -> native exportScale must be 50% (400px, NOT 300%)
      const raster = doc.addRaster([0, 600, 800, 0], { mValueA: 2.0, mValueB: 0, mValueC: 0, mValueD: 2.0 });
      doc.selection = [raster];

      const info = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(info.ok, true);
      assert.strictEqual(info.isRasterSingle, true);
      assert.strictEqual(info.pixelW, 400);
      assert.strictEqual(info.pixelH, 300);

      const exp = callHost(ctx, "exportSelectedImage", { maxPx: 2400, tempDir: tmpDir });
      assert.strictEqual(exp.ok, true);
      assert.strictEqual(exp.isDirectFile, false);
      assert.ok(Math.abs(exp.exportScale - 50.0) < 0.01, `Expected 50% native export scale, got ${exp.exportScale}`);
      assert.strictEqual(exp.antiAliasing, false);
      console.log("[PASS] Native 1:1 pixel export for upscaled embedded RasterItem (50% scale, AA off)");
    }

    // 5. Clipped GroupItem wrapping a single embedded RasterItem preserves native scale too
    {
      const doc = ctx.__resetDoc();
      const lyr = doc.layers[0];
      const grp = lyr.groupItems.add();
      grp.clipped = true;
      const clipRect = grp.pathItems.add();
      clipRect.clipping = true;
      clipRect.geometricBounds = [50, 450, 450, 50]; // 400x400 pt visible crop
      const raster = doc.addRaster([0, 500, 500, 0], { mValueA: 2.0, mValueB: 0, mValueC: 0, mValueD: 2.0 });
      raster.parent = grp;
      grp.pageItems.push(raster);
      doc.selection = [grp];

      const info = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(info.ok, true);
      assert.strictEqual(info.isRasterSingle, true);
      assert.strictEqual(info.pixelW, 200);
      assert.strictEqual(info.pixelH, 200);

      const exp = callHost(ctx, "exportSelectedImage", { maxPx: 2400, tempDir: tmpDir });
      assert.strictEqual(exp.ok, true);
      assert.ok(Math.abs(exp.exportScale - 50.0) < 0.01, `Expected 50% native export scale for clipped raster, got ${exp.exportScale}`);
      console.log("[PASS] Clipped GroupItem single RasterItem native 1:1 scale verified");
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

testEs3Compliance();
testPanelDomConsistency();
runMockDomTests();
console.log("ALL PHOTOFIX HOST.JSX TESTS PASSED");
