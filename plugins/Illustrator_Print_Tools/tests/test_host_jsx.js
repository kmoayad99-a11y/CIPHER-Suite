"use strict";

const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");

const ROOT_DIR = path.resolve(__dirname, "..");
const HOST_JSX_PATH = path.join(ROOT_DIR, "jsx", "host.jsx");
const PANEL_JS_PATH = path.join(ROOT_DIR, "js", "panel.js");
const PT_PER_MM = 2.83464567;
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
    { name: "arrow function =>", re: /=>/ },
    { name: "template literal", re: /`/ },
    { name: "class keyword", re: /\bclass\b/ },
    { name: "native JSON", re: /\bJSON\b/ },
    { name: "Array.prototype.map", re: /\.map\s*\(/ },
    { name: "Array.prototype.filter", re: /\.filter\s*\(/ },
    { name: "Array.prototype.forEach", re: /\.forEach\s*\(/ },
    { name: "Array.prototype.includes", re: /\.includes\s*\(/ },
    { name: "String.prototype.trim", re: /\.trim\s*\(/ },
  ];

  for (const rule of forbidden) {
    assert.strictEqual(rule.re.test(stripped), false, `ES3 violation in host.jsx: ${rule.name}`);
  }
  const regexes = extractRegexLiterals(raw);
  for (const rx of regexes) {
    assert.strictEqual(/[^\x00-\x7F]/.test(rx), false, `Non-ASCII character inside ExtendScript regex literal: /${rx}/`);
  }
  console.log(`[PASS] ES3 + ExtendScript regex-literal linter verified (${regexes.length} regexes)`);
}

function createMockIllustratorEnv() {
  class MockFile {
    constructor(p) {
      this.fsName = p;
      this.name = path.basename(p);
      this.encoding = "UTF-8";
      this._content = "";
      this._mode = null;
      this.parent = {
        exists: fs.existsSync(path.dirname(p)),
        create: () => fs.mkdirSync(path.dirname(p), { recursive: true }),
      };
    }
    get exists() {
      return fs.existsSync(this.fsName);
    }
    open(mode) {
      this._mode = mode;
      if (mode === "r") {
        this._content = fs.readFileSync(this.fsName, "utf8");
      }
      return true;
    }
    read() {
      return this._content;
    }
    write(txt) {
      fs.writeFileSync(this.fsName, txt, "utf8");
    }
    close() {}
  }

  class RGBColor { constructor() { this.red = 0; this.green = 0; this.blue = 0; } }
  class CMYKColor { constructor() { this.cyan = 0; this.magenta = 0; this.yellow = 0; this.black = 0; } }
  class SpotColor { constructor() { this.spot = null; this.tint = 100; } }
  class NoColor {}

  class MockPathPoint {
    constructor() {
      this.anchor = [0, 0];
      this.leftDirection = [0, 0];
      this.rightDirection = [0, 0];
      this.pointType = "CORNER";
    }
  }

  class MockPageItem {
    constructor(typename, layer, bounds) {
      this.typename = typename;
      this.layer = layer;
      this.parent = layer;
      this.geometricBounds = bounds ? bounds.slice() : [0, 100, 100, 0];
      this.hidden = false;
      this.locked = false;
      this.guides = false;
      this.name = "";
      this._rotateCalls = 0;
    }
    translate(dx, dy) {
      this.geometricBounds = [
        this.geometricBounds[0] + dx,
        this.geometricBounds[1] + dy,
        this.geometricBounds[2] + dx,
        this.geometricBounds[3] + dy,
      ];
      if (this.pathPoints) {
        for (const pp of this.pathPoints) {
          pp.anchor = [pp.anchor[0] + dx, pp.anchor[1] + dy];
          pp.leftDirection = [pp.leftDirection[0] + dx, pp.leftDirection[1] + dy];
          pp.rightDirection = [pp.rightDirection[0] + dx, pp.rightDirection[1] + dy];
        }
      }
      if (this.pageItems) {
        for (const ch of this.pageItems) ch.translate(dx, dy);
      }
    }
    resize(sx, sy) {
      const b = this.geometricBounds;
      const cx = (b[0] + b[2]) / 2;
      const cy = (b[1] + b[3]) / 2;
      const nw = ((b[2] - b[0]) * sx) / 100;
      const nh = ((b[1] - b[3]) * sy) / 100;
      this.geometricBounds = [cx - nw / 2, cy + nh / 2, cx + nw / 2, cy - nh / 2];
      if (this.matrix) {
        this.matrix.mValueA *= sx / 100;
        this.matrix.mValueB *= sx / 100;
        this.matrix.mValueC *= sy / 100;
        this.matrix.mValueD *= sy / 100;
      }
    }
    rotate(deg) {
      this._rotateCalls += 1;
      if (Math.abs(Math.abs(deg) - 90) < 0.01) {
        const b = this.geometricBounds;
        const cx = (b[0] + b[2]) / 2;
        const cy = (b[1] + b[3]) / 2;
        const w = b[2] - b[0];
        const h = b[1] - b[3];
        this.geometricBounds = [cx - h / 2, cy + w / 2, cx + h / 2, cy - w / 2];
      }
    }
    duplicate(targetLayer) {
      const crossDocOffset = (targetLayer && targetLayer !== this.layer && targetLayer.__doc && this.layer && this.layer.__doc && targetLayer.__doc !== this.layer.__doc) ? 900 : 0;
      const b = this.geometricBounds;
      const clone = new MockPageItem(this.typename, targetLayer, [
        b[0] + crossDocOffset,
        b[1] + crossDocOffset,
        b[2] + crossDocOffset,
        b[3] + crossDocOffset,
      ]);
      clone.file = this.file;
      clone.embedded = this.embedded;
      targetLayer.pageItems.push(clone);
      if (clone.typename === "PlacedItem") targetLayer.placedItems.push(clone);
      if (clone.typename === "PathItem") targetLayer.pathItems.push(clone);
      return clone;
    }
    move(targetLayer) {
      this.layer = targetLayer;
      this.parent = targetLayer;
      if (!targetLayer.pageItems.includes(this)) targetLayer.pageItems.push(this);
    }
    remove() {
      const idx = this.layer.pageItems.indexOf(this);
      if (idx !== -1) this.layer.pageItems.splice(idx, 1);
    }
  }

  class MockPathItem extends MockPageItem {
    constructor(layer, bounds) {
      super("PathItem", layer, bounds || [0, 0, 0, 0]);
      this.closed = true;
      this.filled = false;
      this.stroked = true;
      this.strokeWidth = 1;
      this.strokeColor = null;
      this.strokeOverprint = false;
      const pts = [];
      pts.add = () => {
        const p = new MockPathPoint();
        pts.push(p);
        return p;
      };
      this.pathPoints = pts;
    }
    setEntirePath(coords) {
      this.pathPoints.length = 0;
      let minX = Infinity, maxY = -Infinity, maxX = -Infinity, minY = Infinity;
      for (const c of coords) {
        const pp = this.pathPoints.add();
        pp.anchor = [c[0], c[1]];
        pp.leftDirection = [c[0], c[1]];
        pp.rightDirection = [c[0], c[1]];
        if (c[0] < minX) minX = c[0];
        if (c[0] > maxX) maxX = c[0];
        if (c[1] > maxY) maxY = c[1];
        if (c[1] < minY) minY = c[1];
      }
      this.geometricBounds = [minX, maxY, maxX, minY];
    }
  }

  class MockPlacedItem extends MockPageItem {
    constructor(layer) {
      super("PlacedItem", layer, [0, 100, 100, 0]);
      this._file = null;
      this.embedded = false;
    }
    set file(f) {
      this._file = f;
      this.geometricBounds = [0, 100, 100, 0];
    }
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
    constructor(parentContainer) {
      super("GroupItem", parentContainer.typename === "Layer" ? parentContainer : parentContainer.layer, [0, 0, 0, 0]);
      this.parent = parentContainer;
      this.clipped = false;
      this.pageItems = [];
      this.pathItems = [];
      this.placedItems = [];
      this.compoundPathItems = [];
      this.groupItems = [];

      this.pathItems.add = () => {
        const p = new MockPathItem(this);
        this.pathItems.push(p);
        this.pageItems.push(p);
        return p;
      };
      this.pathItems.rectangle = (top, left, w, h) => {
        const p = new MockPathItem(this, [left, top, left + w, top - h]);
        this.pathItems.push(p);
        this.pageItems.push(p);
        return p;
      };
      this.placedItems.add = () => {
        const p = new MockPlacedItem(this);
        this.placedItems.push(p);
        this.pageItems.push(p);
        return p;
      };
      this.compoundPathItems.add = () => {
        const c = new MockCompoundPathItem(this);
        this.compoundPathItems.push(c);
        this.pageItems.push(c);
        return c;
      };
      this.groupItems.add = () => {
        const g = new MockGroupItem(this);
        this.groupItems.push(g);
        this.pageItems.push(g);
        return g;
      };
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
    layer.pathItems.add = () => {
      const p = new MockPathItem(layer);
      layer.pathItems.push(p);
      layer.pageItems.push(p);
      return p;
    };
    layer.pathItems.rectangle = (top, left, w, h) => {
      const p = new MockPathItem(layer, [left, top, left + w, top - h]);
      layer.pathItems.push(p);
      layer.pageItems.push(p);
      return p;
    };
    layer.placedItems.add = () => {
      const p = new MockPlacedItem(layer);
      layer.placedItems.push(p);
      layer.pageItems.push(p);
      return p;
    };
    layer.compoundPathItems.add = () => {
      const c = new MockCompoundPathItem(layer);
      layer.compoundPathItems.push(c);
      layer.pageItems.push(c);
      return c;
    };
    layer.groupItems.add = () => {
      const g = new MockGroupItem(layer);
      layer.groupItems.push(g);
      layer.pageItems.push(g);
      return g;
    };
    return layer;
  }

  function makeDoc(wPt, hPt) {
    const abW = wPt || (21.0 * PT_PER_CM);
    const abH = hPt || (29.7 * PT_PER_CM);
    const docObj = {
      typename: "Document",
      name: "MockDoc.ai",
      documentColorSpace: "CMYK",
      layers: null,
      activeLayer: null,
      artboards: null,
      spots: null,
      selection: [],
      _exportedItemsBounds: [],
    };
    const layers = [makeLayer("Layer 1")];
    layers[0].__doc = docObj;
    let isolationMode = false;
    layers.add = () => {
      if (isolationMode) {
        throw new Error("Cannot add a new layer as sibling to 'Isolation Mode' synthetic layer.");
      }
      const l = makeLayer("Layer " + (layers.length + 1));
      l.__doc = docObj;
      layers.unshift(l);
      return l;
    };
    layers.getByName = (name) => {
      const found = layers.find((l) => l.name === name);
      if (!found) throw new Error("Layer not found: " + name);
      return found;
    };

    const artboards = [{ name: "Artboard 1", artboardRect: [0, abH, abW, 0] }];
    let activeAb = 0;
    artboards.getActiveArtboardIndex = () => activeAb;
    artboards.add = (rect) => {
      const ab = { name: "Artboard " + (artboards.length + 1), artboardRect: rect.slice() };
      artboards.push(ab);
      return ab;
    };

    const spots = [];
    spots.getByName = (name) => {
      const f = spots.find((s) => s.name === name);
      if (!f) throw new Error("Spot not found");
      return f;
    };
    spots.add = () => {
      const s = { name: "", colorType: null, color: null };
      spots.push(s);
      return s;
    };

    docObj.layers = layers;
    docObj.activeLayer = layers[0];
    docObj.artboards = artboards;
    docObj.spots = spots;
    docObj.__setIsolationMode = (flag) => {
      isolationMode = !!flag;
      layers[0].name = isolationMode ? "Isolation Mode" : "Layer 1";
    };
    docObj.addItem = (name, bounds) => {
      const it = new MockPageItem("PathItem", layers[0], bounds);
      it.name = name;
      layers[0].pageItems.push(it);
      return it;
    };
    docObj.addPlaced = (fileObj, bounds, matrix) => {
      const it = new MockPlacedItem(layers[0]);
      it.file = fileObj;
      it.geometricBounds = bounds.slice();
      it.matrix = matrix || { mValueA: 1, mValueB: 0, mValueC: 0, mValueD: 1 };
      layers[0].placedItems.push(it);
      layers[0].pageItems.push(it);
      return it;
    };
    docObj.exportFile = (outFile) => {
      docObj._exportedItemsBounds = layers[0].pageItems.map((p) => p.geometricBounds.slice());
      fs.writeFileSync(outFile.fsName, "PNG", "utf8");
    };
    docObj.close = () => {
      const idx = docs.indexOf(docObj);
      if (idx !== -1) docs.splice(idx, 1);
    };
    return docObj;
  }

  const docs = [makeDoc()];
  docs.add = (cs, w, h) => {
    const d = makeDoc(w, h);
    d.documentColorSpace = cs || "RGB";
    docs.push(d);
    context.app.activeDocument = d;
    context.__lastScratchDoc = d;
    return d;
  };
  docs.addDocument = (_presetName, preset) => docs.add(preset.colorMode, preset.width, preset.height);

  const context = {
    File: MockFile,
    Folder: { temp: { fsName: os.tmpdir() } },
    RGBColor,
    CMYKColor,
    SpotColor,
    NoColor,
    DocumentColorSpace: { RGB: "RGB", CMYK: "CMYK" },
    ColorModel: { SPOT: "SPOT" },
    ElementPlacement: { PLACEATBEGINNING: "BEGIN", PLACEATEND: "END" },
    ZOrderMethod: { BRINGTOFRONT: "FRONT" },
    PointType: { SMOOTH: "SMOOTH", CORNER: "CORNER" },
    StrokeCap: { BUTTENDCAP: "BUTT", ROUNDENDCAP: "ROUND" },
    StrokeJoin: { ROUNDENDJOIN: "ROUND" },
    Transformation: { CENTER: "CENTER" },
    ExportType: { PNG24: "PNG24" },
    ExportOptionsPNG24: function () {},
    SaveOptions: { DONOTSAVECHANGES: "DONOTSAVECHANGES" },
    DocumentPreset: function () {},
    UserInteractionLevel: { DISPLAYALERTS: 1, DONTDISPLAYALERTS: 0 },
    app: {
      documents: docs,
      activeDocument: docs[0],
      userInteractionLevel: 1,
      redraw: () => {},
    },
    decodeURIComponent,
    encodeURIComponent,
    Math,
    parseFloat,
    parseInt,
    isNaN,
    isFinite,
    __lastScratchDoc: null,
    __resetDoc: () => {
      const d = makeDoc();
      docs.length = 0;
      docs.push(d);
      context.app.activeDocument = d;
      context.__lastScratchDoc = null;
      return d;
    },
  };

  vm.createContext(context);
  vm.runInContext(fs.readFileSync(HOST_JSX_PATH, "utf8"), context);
  return context;
}

function callHost(ctx, fn, argObj) {
  const code = argObj === undefined
    ? `PrintShopHost.${fn}()`
    : `PrintShopHost.${fn}("${encodeURIComponent(JSON.stringify(argObj))}")`;
  return JSON.parse(vm.runInContext(code, ctx));
}

function runMockDomTests() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "printshop_jsx_test_"));
  try {
    const ctx = createMockIllustratorEnv();

    // 1. Test drawContours (coordinate mapping + Spot CutContour + CompoundPathItem)
    {
      const doc = ctx.__resetDoc();
      const contourJson = path.join(tmpDir, "contours.json");
      fs.writeFileSync(contourJson, JSON.stringify({
        ok: true,
        paths: [
          {
            groupId: 1,
            isCompound: true,
            isHole: false,
            points: [
              { anchor: [0.0, 0.0], left: [0.0, 0.0], right: [0.2, 0.0], smooth: true },
              { anchor: [1.0, 0.0], left: [0.8, 0.0], right: [1.0, 0.0], smooth: true },
              { anchor: [1.0, 1.0], left: [1.0, 0.8], right: [1.0, 1.0], smooth: true },
              { anchor: [0.0, 1.0], left: [0.2, 1.0], right: [0.0, 1.0], smooth: true },
            ],
          },
          {
            groupId: 1,
            isCompound: true,
            isHole: true,
            points: [
              { anchor: [0.25, 0.25], left: [0.25, 0.25], right: [0.25, 0.25], smooth: false },
              { anchor: [0.75, 0.25], left: [0.75, 0.25], right: [0.75, 0.25], smooth: false },
              { anchor: [0.75, 0.75], left: [0.75, 0.75], right: [0.75, 0.75], smooth: false },
            ],
          },
        ],
      }), "utf8");

      const res = callHost(ctx, "drawContours", {
        jsonPath: contourJson,
        bounds: [100, 500, 300, 300],
        layerName: "CutContour",
        colorMode: "cutcontour",
        strokeWidthPt: 1.5,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.pathCount, 2);

      const cutLayer = doc.layers.getByName("CutContour");
      assert.strictEqual(cutLayer.compoundPathItems.length, 1);
      const outer = cutLayer.compoundPathItems[0].pathItems[0];
      // Verify Y-up coordinate mapping: (nx=0, ny=0) -> (100, 500), (nx=1, ny=1) -> (300, 300)
      assert.deepStrictEqual(Array.from(outer.pathPoints[0].anchor), [100, 500]);
      assert.deepStrictEqual(Array.from(outer.pathPoints[2].anchor), [300, 300]);
      assert.strictEqual(outer.strokeColor.spot.name, "CutContour");
      assert.strictEqual(outer.strokeOverprint, true);
      console.log("[PASS] drawContours verified (Y-up coords, CompoundPathItem, CutContour spot)");
    }

    // 2. Test splitVectorSelection (6 shapes where 1 shape has 2 nearby parts clustered via Union-Find)
    {
      const doc = ctx.__resetDoc();
      // Shape 1 (top-right): two sub-parts 1mm apart
      const s1a = doc.addItem("s1a", [400, 700, 480, 650]);
      const s1b = doc.addItem("s1b", [410, 647, 470, 620]); // 3 pt = ~1.05mm below s1a
      // Shapes 2..6 separated by > 40 pt
      const s2 = doc.addItem("s2", [220, 700, 300, 620]);
      const s3 = doc.addItem("s3", [50, 700, 130, 620]);
      const s4 = doc.addItem("s4", [400, 500, 480, 420]);
      const s5 = doc.addItem("s5", [220, 500, 300, 420]);
      const s6 = doc.addItem("s6", [50, 500, 130, 420]);
      doc.selection = [s1a, s1b, s2, s3, s4, s5, s6];

      const res = callHost(ctx, "splitVectorSelection", {
        outputMode: "artboards_and_layers",
        pagePreset: "A4",
        marginCm: 1.0,
        fitToPage: true,
        hideOriginal: true,
        clusterNearby: true,
        mergeGapMm: 2.5,
        rtlOrder: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.shapeCount, 6);
      assert.strictEqual(res.createdArtboards, 6);
      assert.strictEqual(res.createdLayers, 6);
      assert.strictEqual(doc.layers.getByName("Shape_1").pageItems.length, 2);
      console.log("[PASS] splitVectorSelection verified (6 clustered shapes -> 6 layers + 6 artboards)");
    }

    // 3. Test applySplitRasterResults (places & embeds 6 split PNGs onto 6 centered A4 artboards)
    {
      const doc = ctx.__resetDoc();
      const orig = doc.addItem("sheet", [50, 750, 550, 250]);
      doc.selection = [orig];

      const splitJson = path.join(tmpDir, "split.json");
      const fakePngs = [];
      for (let i = 1; i <= 6; i++) {
        const fp = path.join(tmpDir, `shape_0${i}.png`);
        fs.writeFileSync(fp, "PNG", "utf8");
        fakePngs.push({
          index: i,
          file: fp,
          norm_bounds: [0.05 * i, 0.1, 0.05 * i + 0.15, 0.3],
        });
      }
      fs.writeFileSync(splitJson, JSON.stringify({ ok: true, count: 6, shapes: fakePngs }), "utf8");

      const res = callHost(ctx, "applySplitRasterResults", {
        jsonPath: splitJson,
        origBounds: [50, 750, 550, 250],
        outputMode: "artboards_and_layers",
        pagePreset: "A4",
        marginCm: 1.0,
        fitToPage: true,
        hideOriginal: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.shapeCount, 6);
      assert.strictEqual(res.createdArtboards, 6);
      assert.strictEqual(res.createdLayers, 6);
      for (let i = 1; i <= 6; i++) {
        const lyr = doc.layers.getByName(`Shape_${i}`);
        assert.strictEqual(lyr.placedItems.length, 1);
        assert.strictEqual(lyr.placedItems[0].embedded, true);
        const ab = doc.artboards[i];
        const abCx = (ab.artboardRect[0] + ab.artboardRect[2]) / 2;
        const abCy = (ab.artboardRect[1] + ab.artboardRect[3]) / 2;
        const pb = lyr.placedItems[0].geometricBounds;
        const pCx = (pb[0] + pb[2]) / 2;
        const pCy = (pb[1] + pb[3]) / 2;
        assert.ok(Math.abs(abCx - pCx) < 0.01 && Math.abs(abCy - pCy) < 0.01, "Placed item centered on artboard");
      }
      console.log("[PASS] applySplitRasterResults verified (6 centered & embedded A4 artboards)");
    }

    // 4. Test imposeGridWithCropMarks: 2x3 with gap=0 -> 6 items + 14 guillotine marks
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("card", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "custom_grid",
        customCols: 2,
        customRows: 3,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "guillotine",
        markLengthMm: 5,
        markOffsetMm: 2,
        markWeightPt: 0.5,
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.placedCount, 6);
      assert.strictEqual(res.markCount, 14, "Expected 14 deduplicated guillotine ticks for 2x3 gap=0");
      const cropLayer = doc.layers.getByName("CropMarks");
      assert.strictEqual(cropLayer.pathItems.length, 14);
      console.log("[PASS] imposeGridWithCropMarks (2x3, gap=0) -> 6 items + 14 deduplicated ticks");
    }

    // 5. Test imposeGridWithCropMarks: 2x3 with gap=3mm -> 6 items + 20 guillotine marks
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("card", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "custom_grid",
        customCols: 2,
        customRows: 3,
        sheetMarginMm: 10,
        gapXmm: 3,
        gapYmm: 3,
        cropStyle: "guillotine",
        markLengthMm: 5,
        markOffsetMm: 2,
        markWeightPt: 0.5,
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.placedCount, 6);
      assert.strictEqual(res.markCount, 20, "Expected 20 guillotine ticks for 2x3 gap=3mm");
      console.log("[PASS] imposeGridWithCropMarks (2x3, gap=3mm) -> 6 items + 20 paired ticks");
    }

    // 6. Test auto_max + autoRotate90=true on 13x5 cm card on A4_P (0°=5, 90°=6)
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("wideCard", [0, 5 * PT_PER_CM, 13 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "auto_max",
        autoRotate90: true,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "guillotine",
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.rotated90, true);
      assert.strictEqual(res.placedCount, 6);
      assert.strictEqual(res.cols, 3);
      assert.strictEqual(res.rows, 2);
      console.log("[PASS] imposeGridWithCropMarks auto_max + autoRotate90 verified (rotated90=true, 6 items)");
    }

    // 7. Test fixed_count=15 on 6-per-sheet (8x8 cm on A4_P) -> 3 sheets (6 + 6 + 3 = 15)
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("sqCard", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "fixed_count",
        fixedCount: 15,
        autoRotate90: false,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "guillotine",
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.numSheets, 3);
      assert.strictEqual(res.placedCount, 15);
      // 1 original artboard + 3 newly created print sheets = 4
      assert.strictEqual(doc.artboards.length, 4);
      console.log("[PASS] imposeGridWithCropMarks fixed_count=15 verified (3 sheets, 15 items)");
    }

    // 8. Test drawContours inside Isolation Mode (Error 9034 guard -> fallback GroupItem)
    {
      const doc = ctx.__resetDoc();
      doc.__setIsolationMode(true);
      const isoSticker = doc.addItem("sticker", [100, 500, 300, 300]);
      doc.selection = [isoSticker];

      const info = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(info.ok, true);
      assert.strictEqual(info.inIsolationMode, true);

      const contourJson = path.join(tmpDir, "contours_iso.json");
      fs.writeFileSync(contourJson, JSON.stringify({
        ok: true,
        paths: [
          {
            groupId: 1,
            isCompound: true,
            isHole: false,
            points: [
              { anchor: [0.0, 0.0], left: [0.0, 0.0], right: [0.0, 0.0], smooth: false },
              { anchor: [1.0, 0.0], left: [1.0, 0.0], right: [1.0, 0.0], smooth: false },
              { anchor: [1.0, 1.0], left: [1.0, 1.0], right: [1.0, 1.0], smooth: false },
              { anchor: [0.0, 1.0], left: [0.0, 1.0], right: [0.0, 1.0], smooth: false },
            ],
          },
          {
            groupId: 1,
            isCompound: true,
            isHole: true,
            points: [
              { anchor: [0.3, 0.3], left: [0.3, 0.3], right: [0.3, 0.3], smooth: false },
              { anchor: [0.7, 0.3], left: [0.7, 0.3], right: [0.7, 0.3], smooth: false },
              { anchor: [0.7, 0.7], left: [0.7, 0.7], right: [0.7, 0.7], smooth: false },
            ],
          },
        ],
      }), "utf8");

      const res = callHost(ctx, "drawContours", {
        jsonPath: contourJson,
        bounds: [100, 500, 300, 300],
        layerName: "CutContour",
        colorMode: "black",
        strokeWidthPt: 1.0,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.usedIsolationFallback, true);
      assert.strictEqual(res.pathCount, 2);

      const isoLayer = doc.layers[0];
      const cutGroup = isoLayer.groupItems.find((g) => g.name === "CutContour");
      assert.ok(cutGroup, "Expected CutContour GroupItem created inside writable parent");
      assert.strictEqual(cutGroup.compoundPathItems.length, 1);
      assert.strictEqual(cutGroup.compoundPathItems[0].pathItems.length, 2);
      console.log("[PASS] drawContours in Isolation Mode verified (fallback GroupItem, 2 paths)");
    }

    // 9. Test imposeGridWithCropMarks with cropStyle: "none" (no CropMarks layer, 0 marks)
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("cardNoCrop", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "custom_grid",
        customCols: 2,
        customRows: 3,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.placedCount, 6);
      assert.strictEqual(res.markCount, 0);
      assert.strictEqual(doc.layers.some((l) => l.name === "CropMarks"), false);
      console.log("[PASS] imposeGridWithCropMarks cropStyle='none' verified (6 items, 0 marks, no CropMarks layer)");
    }

    // 10. Test imposeGridWithCropMarks with cropStyle: "guillotine" inside Isolation Mode
    {
      const doc = ctx.__resetDoc();
      doc.__setIsolationMode(true);
      const card = doc.addItem("isoCard", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "custom_grid",
        customCols: 2,
        customRows: 3,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "guillotine",
        markLengthMm: 5,
        markOffsetMm: 2,
        markWeightPt: 0.5,
        createNewArtboard: false,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.usedIsolationFallback, true);
      assert.strictEqual(res.placedCount, 6);
      assert.strictEqual(res.markCount, 14);
      const cropGroup = doc.layers[0].groupItems.find((g) => g.name === "CropMarks");
      assert.ok(cropGroup, "Expected CropMarks fallback GroupItem in Isolation Mode");
      assert.strictEqual(cropGroup.pathItems.length, 14);
      console.log("[PASS] imposeGridWithCropMarks in Isolation Mode verified (fallback CropMarks group, 14 marks)");
    }

    // 11. Test exportSelectionForAnalysis fast-path in mode="contour" for unrotated PlacedItem
    {
      const doc = ctx.__resetDoc();
      const stickerPath = path.join(tmpDir, "direct_sticker.png");
      fs.writeFileSync(stickerPath, "PNG", "utf8");
      const placed = doc.addPlaced(new ctx.File(stickerPath), [50, 400, 250, 150]);
      doc.selection = [placed];

      const res = callHost(ctx, "exportSelectionForAnalysis", {
        mode: "contour",
        itemIndex: 0,
        offsetMm: 2.0,
        maxPx: 2200,
        tempDir: tmpDir,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.isDirectFile, true);
      assert.deepStrictEqual(Array.from(res.bounds), [50, 400, 250, 150]);
      assert.strictEqual(res.wPt, 200);
      assert.strictEqual(res.hPt, 250);
      console.log("[PASS] exportSelectionForAnalysis contour direct-file fast-path verified");
    }

    // 12. Test exportSelectionForAnalysis scratch export aligns cross-document shifted duplicates inside tmpDoc artboard
    {
      const doc = ctx.__resetDoc();
      const vec = doc.addItem("vectorSticker", [120, 450, 320, 200]);
      doc.selection = [vec];

      const res = callHost(ctx, "exportSelectionForAnalysis", {
        mode: "contour",
        itemIndex: 0,
        offsetMm: 2.0,
        maxPx: 2200,
        tempDir: tmpDir,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.isDirectFile, false);
      assert.ok(ctx.__lastScratchDoc, "Expected scratch doc created");
      const ab = ctx.__lastScratchDoc.artboards[0].artboardRect;
      const exported = ctx.__lastScratchDoc._exportedItemsBounds[0];
      const padPt = Math.max(2.0 * PT_PER_MM + 14, 14);
      assert.ok(Math.abs(exported[0] - (ab[0] + padPt)) < 0.01, "Duplicate left aligned inside scratch artboard");
      assert.ok(Math.abs(exported[1] - (ab[1] - padPt)) < 0.01, "Duplicate top aligned inside scratch artboard");
      assert.ok(exported[2] < ab[2] && exported[3] > ab[3], "Duplicate stays fully inside scratch artboard");
      console.log("[PASS] exportSelectionForAnalysis scratch-doc cross-document alignment verified");
    }

    // 13. Test resizeSelection (7x9 cm -> 10x10 cm centered at same cx, cy)
    {
      const doc = ctx.__resetDoc();
      const box = doc.addItem("box7x9", [100, 100 + 9 * PT_PER_CM, 100 + 7 * PT_PER_CM, 100]);
      doc.selection = [box];
      const origCx = (box.geometricBounds[0] + box.geometricBounds[2]) / 2;
      const origCy = (box.geometricBounds[1] + box.geometricBounds[3]) / 2;

      const res = callHost(ctx, "resizeSelection", { widthCm: 10, heightCm: 10 });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.newWcm, 10);
      assert.strictEqual(res.newHcm, 10);
      const newCx = (box.geometricBounds[0] + box.geometricBounds[2]) / 2;
      const newCy = (box.geometricBounds[1] + box.geometricBounds[3]) / 2;
      assert.ok(Math.abs(newCx - origCx) < 0.01 && Math.abs(newCy - origCy) < 0.01);
      console.log("[PASS] resizeSelection verified (7x9 cm -> 10x10 cm centered)");
    }

    // 14. Test fixSelectionProportions unstretches distorted PlacedItem & flips isDistorted
    {
      const doc = ctx.__resetDoc();
      const fp = path.join(tmpDir, "distorted.png");
      fs.writeFileSync(fp, "PNG", "utf8");
      const placed = doc.addPlaced(
        new ctx.File(fp),
        [0, 9.8 * PT_PER_CM, 7.0 * PT_PER_CM, 0],
        { mValueA: 0.20, mValueB: 0, mValueC: 0, mValueD: 0.28 }
      );
      doc.selection = [placed];

      const infoBefore = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(infoBefore.isDistorted, true);

      const res = callHost(ctx, "fixSelectionProportions");
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.mode, "unstretch");
      assert.strictEqual(res.fixedCount, 1);
      assert.ok(Math.abs(placed.matrix.mValueA - placed.matrix.mValueD) < 1e-4, "scaleX equals scaleY after unstretch");

      const infoAfter = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(infoAfter.isDistorted, false);
      console.log("[PASS] fixSelectionProportions unstretch verified (isDistorted true->false, scaleX==scaleY)");
    }

    // 15. Test fixSelectionProportions equalizes uneven pure vector shape (7x9 cm -> 8x8 cm)
    {
      const doc = ctx.__resetDoc();
      const sq = doc.addItem("unevenSquare", [50, 50 + 9 * PT_PER_CM, 50 + 7 * PT_PER_CM, 50]);
      doc.selection = [sq];
      const origCx = (sq.geometricBounds[0] + sq.geometricBounds[2]) / 2;
      const origCy = (sq.geometricBounds[1] + sq.geometricBounds[3]) / 2;

      const res = callHost(ctx, "fixSelectionProportions");
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.mode, "equalize");
      assert.strictEqual(res.fixedCount, 1);
      assert.strictEqual(res.newWcm, 8);
      assert.strictEqual(res.newHcm, 8);
      const newCx = (sq.geometricBounds[0] + sq.geometricBounds[2]) / 2;
      const newCy = (sq.geometricBounds[1] + sq.geometricBounds[3]) / 2;
      assert.ok(Math.abs(newCx - origCx) < 0.01 && Math.abs(newCy - origCy) < 0.01);
      console.log("[PASS] fixSelectionProportions equalize vector verified (7x9 cm -> 8x8 cm centered)");
    }

    // 16. Test replaceItemWithCutout places cutout at exact bounds, embeds it, and removes original
    {
      const doc = ctx.__resetDoc();
      const origPath = path.join(tmpDir, "orig_photo.jpg");
      const cutoutPath = path.join(tmpDir, "cutout.png");
      fs.writeFileSync(origPath, "JPG", "utf8");
      fs.writeFileSync(cutoutPath, "PNG", "utf8");

      const origPlaced = doc.addPlaced(new ctx.File(origPath), [40, 320, 340, 120]);
      doc.selection = [origPlaced];

      const res = callHost(ctx, "replaceItemWithCutout", {
        itemIndex: 0,
        cutoutPath,
        bounds: [40, 320, 340, 120],
      });
      assert.strictEqual(res.ok, true);
      const lyr = doc.layers[0];
      assert.strictEqual(lyr.pageItems.includes(origPlaced), false, "Original item should be removed");
      const newPlaced = lyr.placedItems.find((p) => p.file && p.file.fsName === cutoutPath);
      assert.ok(newPlaced, "Expected replacement PlacedItem with cutout.png");
      assert.strictEqual(newPlaced.embedded, true, "Cutout PlacedItem should be embedded");
      assert.deepStrictEqual(Array.from(newPlaced.geometricBounds), [40, 320, 340, 120]);
      console.log("[PASS] replaceItemWithCutout verified (exact bounds, embedded, original removed)");
    }

    // 17. Test replaceItemWithCutout refuses to destroy pure vector PathItem
    {
      const doc = ctx.__resetDoc();
      const cutoutPath = path.join(tmpDir, "vec_cutout.png");
      fs.writeFileSync(cutoutPath, "PNG", "utf8");
      const vec = doc.addItem("vectorLogo", [50, 300, 250, 100]);
      doc.selection = [vec];

      const res = callHost(ctx, "replaceItemWithCutout", {
        itemIndex: 0,
        cutoutPath,
        bounds: [50, 300, 250, 100],
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.skipped, true);
      assert.strictEqual(res.reason, "vector");
      assert.strictEqual(doc.layers[0].pageItems.includes(vec), true, "Vector item must remain intact");
      console.log("[PASS] replaceItemWithCutout protects pure vector PathItem (skipped: vector)");
    }

    // 18. Test replaceItemWithCutout with itemIndex: -1 and 2 selected items returns skipped: multi_combined
    {
      const doc = ctx.__resetDoc();
      const p1 = path.join(tmpDir, "m1.jpg");
      const p2 = path.join(tmpDir, "m2.jpg");
      const cutoutPath = path.join(tmpDir, "m_cutout.png");
      fs.writeFileSync(p1, "JPG", "utf8");
      fs.writeFileSync(p2, "JPG", "utf8");
      fs.writeFileSync(cutoutPath, "PNG", "utf8");
      const it1 = doc.addPlaced(new ctx.File(p1), [20, 220, 120, 120]);
      const it2 = doc.addPlaced(new ctx.File(p2), [150, 220, 250, 120]);
      doc.selection = [it1, it2];

      const res = callHost(ctx, "replaceItemWithCutout", {
        itemIndex: -1,
        cutoutPath,
        bounds: [20, 220, 250, 120],
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.skipped, true);
      assert.strictEqual(res.reason, "multi_combined");
      assert.strictEqual(doc.layers[0].pageItems.includes(it1), true);
      assert.strictEqual(doc.layers[0].pageItems.includes(it2), true);
      console.log("[PASS] replaceItemWithCutout safely skips combined multi-selection (multi_combined)");
    }

    // 19. Test replaceItemWithCutout maps cutoutNormBounds to exact sub-bounds
    {
      const doc = ctx.__resetDoc();
      const origPath = path.join(tmpDir, "wide_photo.jpg");
      const cutoutPath = path.join(tmpDir, "trimmed_cutout.png");
      fs.writeFileSync(origPath, "JPG", "utf8");
      fs.writeFileSync(cutoutPath, "PNG", "utf8");
      const origPlaced = doc.addPlaced(new ctx.File(origPath), [40, 320, 340, 120]);
      doc.selection = [origPlaced];

      const res = callHost(ctx, "replaceItemWithCutout", {
        itemIndex: 0,
        cutoutPath,
        bounds: [40, 320, 340, 120],
        cutoutNormBounds: [0.25, 0.1, 0.75, 0.9],
      });
      assert.strictEqual(res.ok, true);
      assert.ok(!res.skipped);
      const newPlaced = doc.layers[0].placedItems.find((p) => p.file && p.file.fsName === cutoutPath);
      assert.ok(newPlaced);
      // [40 + 0.25*300, 320 - 0.1*200, 40 + 0.75*300, 320 - 0.9*200] = [115, 300, 265, 140]
      const gb = Array.from(newPlaced.geometricBounds);
      assert.ok(Math.abs(gb[0] - 115) < 0.01 && Math.abs(gb[1] - 300) < 0.01 && Math.abs(gb[2] - 265) < 0.01 && Math.abs(gb[3] - 140) < 0.01);
      console.log("[PASS] replaceItemWithCutout maps cutoutNormBounds to exact sub-bounds [115, 300, 265, 140]");
    }

    // 20. Test getSelectionInfo detects clipped-raster GroupItem as isRasterSingle === true
    {
      const doc = ctx.__resetDoc();
      const grp = doc.layers[0].groupItems.add();
      grp.clipped = true;
      const maskPath = grp.pathItems.rectangle(300, 50, 200, 150);
      maskPath.clipping = true;
      const pFile = path.join(tmpDir, "clipped.jpg");
      fs.writeFileSync(pFile, "JPG", "utf8");
      const placedInGrp = grp.placedItems.add();
      placedInGrp.file = new ctx.File(pFile);
      placedInGrp.geometricBounds = [30, 320, 280, 30];
      doc.selection = [grp];

      const info = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(info.ok, true);
      assert.strictEqual(info.isRasterSingle, true, "Clipped raster GroupItem must report isRasterSingle: true");
      console.log("[PASS] getSelectionInfo detects clipped-raster GroupItem as raster single");
    }

    // 21. Test imposeGridWithCropMarks generating 10 sheets wraps artboards into 4-column rows
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("card10", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "fixed_count",
        fixedCount: 60,
        autoRotate90: false,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.numSheets, 10);
      assert.strictEqual(doc.artboards.length, 11);
      const newAbs = doc.artboards.slice(1);
      const yRows = new Set(newAbs.map((a) => Math.round(a.artboardRect[1] * 100) / 100));
      assert.strictEqual(yRows.size, 3, "10 sheets wrapped at 4 columns must span 3 distinct Y rows");
      const rowCounts = {};
      for (const a of newAbs) {
        const key = String(Math.round(a.artboardRect[1] * 100) / 100);
        rowCounts[key] = (rowCounts[key] || 0) + 1;
      }
      assert.ok(Object.values(rowCounts).every((c) => c <= 4), "No artboard row should exceed 4 columns");
      console.log("[PASS] imposeGridWithCropMarks 10 sheets wraps cleanly into 4-column rows (3 Y rows)");
    }

    // 22. Test 100-artboard guard triggers cleanly in imposeGridWithCropMarks
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("cardLimit", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];
      while (doc.artboards.length < 95) {
        doc.artboards.add([0, 100, 100, 0]);
      }
      assert.strictEqual(doc.artboards.length, 95);

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "fixed_count",
        fixedCount: 60,
        autoRotate90: false,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, false);
      assert.ok(res.error && res.error.indexOf("100") !== -1, "Expected 100-artboard limit Arabic error");
      assert.strictEqual(doc.artboards.length, 95, "No artboards should be created when limit guard triggers");
      console.log("[PASS] 100-artboard guard in imposeGridWithCropMarks triggers cleanly without side effects");
    }

    // 23. Test fixSelectionProportions unstretches horizontally flipped distorted PlacedItem without rotating
    {
      const doc = ctx.__resetDoc();
      const fp = path.join(tmpDir, "flipped_distorted.png");
      fs.writeFileSync(fp, "PNG", "utf8");
      const placed = doc.addPlaced(
        new ctx.File(fp),
        [0, 9.8 * PT_PER_CM, 7.0 * PT_PER_CM, 0],
        { mValueA: -0.20, mValueB: 0, mValueC: 0, mValueD: 0.28 }
      );
      doc.selection = [placed];

      const res = callHost(ctx, "fixSelectionProportions");
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.mode, "unstretch");
      assert.strictEqual(placed._rotateCalls, 0, "Horizontally flipped item must NOT be rotated");
      assert.ok(placed.matrix.mValueA < 0, "Horizontal flip sign must be preserved");
      assert.ok(Math.abs(Math.abs(placed.matrix.mValueA) - Math.abs(placed.matrix.mValueD)) < 1e-4, "Equalized scale magnitudes");
      console.log("[PASS] fixSelectionProportions unstretches horizontally flipped PlacedItem with 0 rotations");
    }

    // 24. Test imposeGridWithCropMarks with markOffsetMm: 0 places guillotine ticks touching grid boundary
    {
      const doc = ctx.__resetDoc();
      const card = doc.addItem("zeroOffCard", [0, 8 * PT_PER_CM, 8 * PT_PER_CM, 0]);
      doc.selection = [card];

      const res = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "custom_grid",
        customCols: 2,
        customRows: 2,
        sheetMarginMm: 10,
        gapXmm: 0,
        gapYmm: 0,
        cropStyle: "guillotine",
        markLengthMm: 5,
        markOffsetMm: 0,
        markWeightPt: 0.5,
        createNewArtboard: true,
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.markCount, 12);
      const ab = doc.artboards[1].artboardRect;
      const abCy = (ab[1] + ab[3]) / 2;
      const gridT = abCy + 8 * PT_PER_CM;
      const cropLayer = doc.layers.getByName("CropMarks");
      const topTick = cropLayer.pathItems.find((p) => {
        const pts = p.pathPoints;
        return pts.length === 2 && Math.abs(pts[0].anchor[0] - pts[1].anchor[0]) < 0.01 && pts[1].anchor[1] > pts[0].anchor[1];
      });
      assert.ok(topTick, "Expected vertical top guillotine tick");
      assert.ok(Math.abs(topTick.pathPoints[0].anchor[1] - gridT) < 0.01, "Tick start must touch exact grid top boundary when markOffsetMm=0");
      console.log("[PASS] imposeGridWithCropMarks markOffsetMm=0 touches exact grid boundary");
    }

    // 25. Test drawContours fillBlack silhouette mode (RGB & CMYK + single & compound paths + selectResult)
    {
      const silhouetteJson = path.join(tmpDir, "contours_black.json");
      fs.writeFileSync(silhouetteJson, JSON.stringify({
        ok: true,
        paths: [
          {
            groupId: 1,
            isCompound: true,
            isHole: false,
            points: [
              { anchor: [0.0, 0.0], left: [0.0, 0.0], right: [0.2, 0.0], smooth: true },
              { anchor: [1.0, 0.0], left: [0.8, 0.0], right: [1.0, 0.0], smooth: true },
              { anchor: [1.0, 1.0], left: [1.0, 0.8], right: [1.0, 1.0], smooth: true },
              { anchor: [0.0, 1.0], left: [0.2, 1.0], right: [0.0, 1.0], smooth: true },
            ],
          },
          {
            groupId: 1,
            isCompound: true,
            isHole: true,
            points: [
              { anchor: [0.3, 0.3], left: [0.3, 0.3], right: [0.3, 0.3], smooth: false },
              { anchor: [0.7, 0.3], left: [0.7, 0.3], right: [0.7, 0.3], smooth: false },
              { anchor: [0.7, 0.7], left: [0.7, 0.7], right: [0.7, 0.7], smooth: false },
            ],
          },
          {
            groupId: 2,
            isCompound: false,
            isHole: false,
            points: [
              { anchor: [0.1, 0.1], left: [0.1, 0.1], right: [0.1, 0.1], smooth: false },
              { anchor: [0.9, 0.1], left: [0.9, 0.1], right: [0.9, 0.1], smooth: false },
              { anchor: [0.9, 0.9], left: [0.9, 0.9], right: [0.9, 0.9], smooth: false },
            ],
          },
        ],
      }), "utf8");

      // CMYK mode
      const docCmyk = ctx.__resetDoc();
      docCmyk.documentColorSpace = ctx.DocumentColorSpace.CMYK;
      const resCmyk = callHost(ctx, "drawContours", {
        jsonPath: silhouetteJson,
        bounds: [0, 100, 100, 0],
        layerName: "CutContour",
        colorMode: "cutcontour",
        strokeWidthPt: 1.0,
        fillBlack: true,
        selectResult: true,
      });
      assert.strictEqual(resCmyk.ok, true);
      assert.strictEqual(resCmyk.fillBlack, true);
      assert.strictEqual(resCmyk.pathCount, 3);
      const cutCmyk = docCmyk.layers.getByName("CutContour");
      assert.strictEqual(cutCmyk.compoundPathItems.length, 1);
      assert.strictEqual(cutCmyk.pathItems.length, 1);
      for (const sp of [
        cutCmyk.compoundPathItems[0].pathItems[0],
        cutCmyk.compoundPathItems[0].pathItems[1],
        cutCmyk.pathItems[0],
      ]) {
        assert.strictEqual(sp.closed, true);
        assert.strictEqual(sp.filled, true);
        assert.strictEqual(sp.stroked, false);
        assert.strictEqual(sp.evenOdd, true);
        assert.strictEqual(sp.fillColor.black, 100);
        assert.strictEqual(sp.fillColor.cyan, 0);
      }
      assert.strictEqual(docCmyk.selection.length, 2, "selectResult must select created compound + single silhouettes");

      // RGB mode
      const docRgb = ctx.__resetDoc();
      docRgb.documentColorSpace = ctx.DocumentColorSpace.RGB;
      const resRgb = callHost(ctx, "drawContours", {
        jsonPath: silhouetteJson,
        bounds: [0, 100, 100, 0],
        layerName: "CutContour",
        colorMode: "black",
        strokeWidthPt: 1.0,
        fillBlack: true,
        selectResult: false,
      });
      assert.strictEqual(resRgb.ok, true);
      const cutRgb = docRgb.layers.getByName("CutContour");
      const pRgb = cutRgb.pathItems[0];
      assert.strictEqual(pRgb.filled, true);
      assert.strictEqual(pRgb.stroked, false);
      assert.strictEqual(pRgb.fillColor.red, 0);
      assert.strictEqual(pRgb.fillColor.green, 0);
      assert.strictEqual(pRgb.fillColor.blue, 0);
      assert.strictEqual(docRgb.selection.length, 0, "selectResult=false must not alter selection");
      console.log("[PASS] drawContours fillBlack silhouette mode verified (CMYK/RGB, compound/single, selectResult)");
    }

    // 25. Multi-sticker mixed-size packing (pack_multi): 5 different sizes, overlap-clustered artwork+cutline, fill_sheet & multi-sheet
    {
      const doc = ctx.__resetDoc();
      const baseLayer = doc.activeLayer;
      const cutLayer = doc.layers.add();
      cutLayer.name = "CutContour";
      const sizesCm = [
        [10, 6],
        [8, 8],
        [6, 4],
        [5, 5],
        [4, 7],
      ];
      const selItems = [];
      let cursorX = 0;
      for (let i = 0; i < sizesCm.length; i++) {
        const wPt = sizesCm[i][0] * PT_PER_CM;
        const hPt = sizesCm[i][1] * PT_PER_CM;
        const art = baseLayer.pathItems.rectangle(500, cursorX, wPt, hPt);
        const cut = cutLayer.pathItems.rectangle(500, cursorX, wPt, hPt);
        selItems.push(art, cut);
        cursorX += wPt + 25;
      }
      doc.selection = selItems;

      const selInfo = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(selInfo.ok, true);
      assert.strictEqual(selInfo.selectionCount, 10);
      assert.strictEqual(selInfo.stickerCount, 5, "Overlapping art+cut pairs must cluster into 5 logical stickers");
      assert.strictEqual(selInfo.itemBoxes.length, 5);
      assert.strictEqual(selInfo.isPureVector, true);

      // (a) Pack 5 mixed-size stickers (each keeping its own size) with per_item crop marks
      const resPack = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "pack_multi",
        multiFillMode: "copies_each",
        copiesEach: 1,
        clusterOverlap: true,
        autoRotate90: true,
        sheetMarginMm: 10,
        gapXmm: 3,
        gapYmm: 3,
        cropStyle: "per_item",
        createNewArtboard: true,
      });
      assert.strictEqual(resPack.ok, true, `pack_multi failed: ${resPack.error}`);
      assert.strictEqual(resPack.packMulti, true);
      assert.strictEqual(resPack.stickerUnits, 5);
      assert.strictEqual(resPack.placedCount, 5);
      assert.strictEqual(resPack.numSheets, 1);
      assert.strictEqual(resPack.markCount, 40, "5 stickers x 8 per_item ticks = 40 marks");

      // Verify zero overlap among the 5 newly placed baseLayer rectangles and exact preservation of each sticker's size
      const placedArts = baseLayer.pageItems.slice(5);
      const placedCuts = cutLayer.pageItems.slice(5);
      assert.strictEqual(placedArts.length, 5);
      assert.strictEqual(placedCuts.length, 5);
      for (let i = 0; i < 5; i++) {
        const ba = placedArts[i].geometricBounds;
        const bc = placedCuts[i].geometricBounds;
        assert.ok(Math.abs(ba[0] - bc[0]) < 0.1 && Math.abs(ba[1] - bc[1]) < 0.1, "Art and CutContour must stay aligned");
        for (let j = i + 1; j < 5; j++) {
          const bj = placedArts[j].geometricBounds;
          const overlapX = Math.min(ba[2], bj[2]) - Math.max(ba[0], bj[0]);
          const overlapY = Math.min(ba[1], bj[1]) - Math.max(ba[3], bj[3]);
          assert.ok(overlapX < 0.01 || overlapY < 0.01, `Placed stickers ${i} and ${j} overlapped!`);
        }
      }
      // Verify all 5 original sticker areas were preserved (no distortion / no uniform-grid forcing)
      const expectedAreas = sizesCm.map((s) => Math.round(s[0] * s[1] * PT_PER_CM * PT_PER_CM)).sort((a, b) => a - b);
      const actualAreas = placedArts
        .map((it) => {
          const b = it.geometricBounds;
          return Math.round((b[2] - b[0]) * (b[1] - b[3]));
        })
        .sort((a, b) => a - b);
      for (let i = 0; i < 5; i++) {
        assert.ok(Math.abs(expectedAreas[i] - actualAreas[i]) <= 5, `Area mismatch at ${i}: ${actualAreas[i]} vs ${expectedAreas[i]}`);
      }

      // (b) fill_sheet mode packs multiple full sets of all 5 mixed-size stickers onto 1 A4 sheet
      const resFill = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "pack_multi",
        multiFillMode: "fill_sheet",
        clusterOverlap: true,
        autoRotate90: true,
        sheetMarginMm: 10,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(resFill.ok, true);
      assert.strictEqual(resFill.numSheets, 1);
      assert.ok(resFill.copiesEach >= 2, `Expected >=2 full sets of 5 stickers on A4, got ${resFill.copiesEach}`);
      assert.strictEqual(resFill.placedCount, 5 * resFill.copiesEach);

      // (c) copiesEach=4 spills cleanly onto 2 A4 sheets
      const resMultiSheet = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "pack_multi",
        multiFillMode: "copies_each",
        copiesEach: 4,
        clusterOverlap: true,
        autoRotate90: true,
        sheetMarginMm: 10,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "guillotine",
        createNewArtboard: true,
      });
      assert.strictEqual(resMultiSheet.ok, true);
      assert.strictEqual(resMultiSheet.placedCount, 20);
      assert.ok(resMultiSheet.numSheets >= 2, `Expected >=2 sheets for 20 mixed stickers, got ${resMultiSheet.numSheets}`);
      console.log(`[PASS] imposeGridWithCropMarks pack_multi verified (5 mixed sizes aligned with CutContour, fill_sheet=${resFill.copiesEach} sets, multi-sheet=${resMultiSheet.numSheets} sheets)`);
    }

    // 26. Batch multi-sticker contour export + drawContoursBatch (5 separate stickers -> 5 independent contours/silhouettes selected)
    {
      const doc = ctx.__resetDoc();
      const layer = doc.activeLayer;
      const items = [];
      for (let i = 0; i < 5; i++) {
        items.push(layer.pathItems.rectangle(400, i * 150, 80 + i * 10, 80));
      }
      doc.selection = items;
      const batchDir = path.join(tmpDir, "batch_contour");
      fs.mkdirSync(batchDir, { recursive: true });
      const expBatch = callHost(ctx, "exportSelectionBatchForAnalysis", {
        mode: "contour",
        perItem: true,
        clusterOverlap: true,
        offsetMm: 2.0,
        maxPx: 1200,
        tempDir: batchDir,
      });
      assert.strictEqual(expBatch.ok, true);
      assert.strictEqual(expBatch.count, 5);
      const entries = [];
      for (let i = 0; i < 5; i++) {
        assert.strictEqual(expBatch.exports[i].isPureVector, true);
        const jp = path.join(batchDir, `c_${i}.json`);
        fs.writeFileSync(jp, JSON.stringify({
          ok: true,
          paths: [{
            groupId: 1,
            isHole: false,
            points: [
              { anchor: [0.1, 0.1], left: [0.1, 0.1], right: [0.1, 0.1], smooth: false },
              { anchor: [0.9, 0.1], left: [0.9, 0.1], right: [0.9, 0.1], smooth: false },
              { anchor: [0.9, 0.9], left: [0.9, 0.9], right: [0.9, 0.9], smooth: false },
              { anchor: [0.1, 0.9], left: [0.1, 0.9], right: [0.1, 0.9], smooth: false },
            ],
          }],
        }), "utf8");
        entries.push({ jsonPath: jp, bounds: expBatch.exports[i].bounds });
      }
      const drawBatch = callHost(ctx, "drawContoursBatch", {
        entries,
        layerName: "CutContour",
        colorMode: "black",
        strokeWidthPt: 1.0,
        fillBlack: true,
        selectResult: true,
      });
      assert.strictEqual(drawBatch.ok, true);
      assert.strictEqual(drawBatch.stickerCount, 5);
      assert.strictEqual(drawBatch.pathCount, 5);
      assert.strictEqual(doc.selection.length, 5, "All 5 drawn black silhouettes must be selected together");
      console.log("[PASS] exportSelectionBatchForAnalysis + drawContoursBatch verified (5 stickers -> 5 independent silhouettes)");
    }

    // 27. Regression test for user screenshot bugs:
    //     - Touching/grazing PlacedItem photos NEVER merge in Tab 1 (contour batch) OR Tab 3 (pack_multi)
    //     - Existing paths on CutContour layer are skipped in Tab 1 batch export
    //     - 90-deg rotated PlacedItem exports matrixAngleDeg (~90)
    //     - All 6 stickers from user's A4 layout pack cleanly onto 1 single A4 sheet with 0 overlaps
    {
      const doc = ctx.__resetDoc();
      const artLayer = doc.activeLayer;

      const pFile = path.join(tmpDir, "photo_dummy.png");
      fs.writeFileSync(pFile, "PNG", "utf8");

      // Exact 6 sticker sizes from user's A4 screenshot (in cm), with photo 0 & photo 1 grazing/overlapping corners by 2pt!
      const dimsCm = [
        [10.5, 7.5], // Juju (rotated 90 deg CCW)
        [7.0, 10.0], // Girl (touching Juju's bottom-right corner!)
        [10.5, 5.5], // Boss Baby
        [6.0, 5.0],  // GTA VI (rotated 90 deg CCW)
        [13.5, 7.0], // Family with cake
        [6.0, 4.5],  // Man in blue shirt
      ];
      const coordsPt = [
        [30, 800],
        [30 + 10.5 * PT_PER_CM - 2, 800 - 7.5 * PT_PER_CM + 2], // intentionally grazes photo 0 by 2pt!
        [30, 560],
        [360, 790],
        [30, 300],
        [430, 300],
      ];
      const placedList = [];
      for (let i = 0; i < dimsCm.length; i++) {
        const wPt = dimsCm[i][0] * PT_PER_CM;
        const hPt = dimsCm[i][1] * PT_PER_CM;
        const x0 = coordsPt[i][0];
        const yTop = coordsPt[i][1];
        const mat = (i === 0 || i === 3)
          ? { mValueA: 0, mValueB: 1, mValueC: -1, mValueD: 0 } // 90 deg rotation
          : { mValueA: 1, mValueB: 0, mValueC: 0, mValueD: 1 };
        const pl = doc.addPlaced(new ctx.File(pFile), [x0, yTop, x0 + wPt, yTop - hPt], mat);
        placedList.push(pl);
      }

      // Add an existing CutContour path on CutContour layer around photo 0 (and slightly touching photo 1)
      const cutLayer = doc.layers.add();
      cutLayer.name = "CutContour";
      const oldCut0 = cutLayer.pathItems.rectangle(
        coordsPt[0][1] + 2,
        coordsPt[0][0] - 2,
        dimsCm[0][0] * PT_PER_CM + 6,
        dimsCm[0][1] * PT_PER_CM + 6
      );

      // Select all 6 photos + the existing CutContour
      doc.selection = placedList.concat([oldCut0]);

      // (a) Tab 1 batch export MUST skip oldCut0 and export all 6 photos independently (never merging photo 0 + photo 1!)
      const batchDir2 = path.join(tmpDir, "batch_photos6");
      fs.mkdirSync(batchDir2, { recursive: true });
      const exp6 = callHost(ctx, "exportSelectionBatchForAnalysis", {
        mode: "contour",
        perItem: true,
        clusterOverlap: true,
        layerName: "CutContour",
        offsetMm: 2.0,
        maxPx: 1200,
        tempDir: batchDir2,
      });
      assert.strictEqual(exp6.ok, true);
      assert.strictEqual(exp6.count, 6, `Touching PlacedItems + old CutContour must export exactly 6 photos, got ${exp6.count}`);
      const rotAngles = exp6.exports.map((e) => Math.abs(e.matrixAngleDeg || 0)).filter((a) => a >= 85 && a <= 95);
      assert.strictEqual(rotAngles.length, 2, `Expected 2 exports with ~90deg matrixAngleDeg, got ${rotAngles.length}`);

      // (b) getSelectionInfo MUST cluster oldCut0 with photo 0 ONLY -> stickerCount === 6 (never gluing photo 0 & photo 1!)
      const info6 = callHost(ctx, "getSelectionInfo");
      assert.strictEqual(info6.ok, true);
      assert.strictEqual(info6.stickerCount, 6, `Expected 6 logical stickers (photo0+cut0 paired, photo1 separate), got ${info6.stickerCount}`);

      // (c) Tab 3 pack_multi MUST pack all 6 stickers cleanly onto 1 single A4 sheet!
      const pack6 = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "pack_multi",
        multiFillMode: "copies_each",
        copiesEach: 1,
        clusterOverlap: true,
        autoRotate90: true,
        sheetMarginMm: 5,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(pack6.ok, true, `pack6 failed: ${pack6.error}`);
      assert.strictEqual(pack6.stickerUnits, 6);
      assert.strictEqual(pack6.placedCount, 6);
      assert.strictEqual(pack6.numSheets, 1, `All 6 stickers MUST fit on 1 single A4 sheet, got ${pack6.numSheets}`);

      // Verify zero overlaps among the 6 newly placed photos
      const placedNew = artLayer.pageItems.slice(6);
      assert.strictEqual(placedNew.length, 6);
      for (let i = 0; i < placedNew.length; i++) {
        const bi = placedNew[i].geometricBounds;
        for (let j = i + 1; j < placedNew.length; j++) {
          const bj = placedNew[j].geometricBounds;
          const ox = Math.min(bi[2], bj[2]) - Math.max(bi[0], bj[0]);
          const oy = Math.min(bi[1], bj[1]) - Math.max(bi[3], bj[3]);
          assert.ok(ox < 0.01 || oy < 0.01, `Packed photo ${i} and ${j} overlapped!`);
        }
      }
      console.log("[PASS] Touching 6-photo sheet never merges in contour/pack, skips old CutContour, exports matrixAngleDeg, and packs on 1 A4 sheet");
    }

    // 28. Auto-fit per-page mode (autoFitPerPage=true, perPageCount=4) with mixed square/portrait/landscape stickers + toggle OFF mode
    {
      const doc = ctx.__resetDoc();
      const artLayer = doc.activeLayer;
      const cutLayer = doc.layers.add();
      cutLayer.name = "CutContour";

      // 10 mixed stickers at wildly different initial sizes (squares, portraits, landscapes)
      const shapesCm = [
        [4, 4],   // square small
        [6, 10],  // portrait (0.6)
        [10, 6],  // landscape (1.667)
        [12, 12], // square large
        [5, 8],   // portrait (0.625)
        [9, 6],   // landscape (1.5)
        [7, 7],   // square medium
        [4, 7],   // portrait (0.571)
        [8, 8],   // page 3 square
        [9, 5],   // page 3 landscape (1.8)
      ];
      const selItems = [];
      let cx = 0;
      for (let i = 0; i < shapesCm.length; i++) {
        const wPt = shapesCm[i][0] * PT_PER_CM;
        const hPt = shapesCm[i][1] * PT_PER_CM;
        const art = artLayer.pathItems.rectangle(500, cx, wPt, hPt);
        const cut = cutLayer.pathItems.rectangle(500, cx, wPt, hPt);
        selItems.push(art, cut);
        cx += wPt + 20;
      }
      doc.selection = selItems;

      // (a) autoFitPerPage = true, perPageCount = 4, autoRotate90 = false -> keeps landscape horizontal, portrait vertical, square square!
      const resAuto = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "pack_multi",
        autoFitPerPage: true,
        perPageCount: 4,
        copiesEach: 1,
        clusterOverlap: true,
        autoRotate90: false,
        sheetMarginMm: 5,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(resAuto.ok, true, `autoFitPerPage failed: ${resAuto.error}`);
      assert.strictEqual(resAuto.autoFitPerPage, true);
      assert.strictEqual(resAuto.perPageCount, 4);
      assert.strictEqual(resAuto.placedCount, 10);
      assert.strictEqual(resAuto.numSheets, 3, "10 stickers at 4/page must span exactly 3 sheets (4 + 4 + 2)");
      assert.strictEqual(resAuto.rotated90, false, "autoRotate90=false must not rotate any sticker");

      const placedArts = artLayer.pageItems.slice(10);
      const placedCuts = cutLayer.pageItems.slice(10);
      assert.strictEqual(placedArts.length, 10);
      assert.strictEqual(placedCuts.length, 10);

      // Verify every sticker preserved exact original aspect ratio & CutContour alignment, and stayed inside its sheet bounds
      const sheetAbs = doc.artboards.slice(1); // 3 newly created A4 sheets
      assert.strictEqual(sheetAbs.length, 3);
      const perSheetItems = [[], [], []];
      for (let i = 0; i < 10; i++) {
        const ba = placedArts[i].geometricBounds;
        const bc = placedCuts[i].geometricBounds;
        assert.ok(Math.abs(ba[0] - bc[0]) < 0.1 && Math.abs(ba[1] - bc[1]) < 0.1 && Math.abs(ba[2] - bc[2]) < 0.1 && Math.abs(ba[3] - bc[3]) < 0.1,
          `CutContour must stay locked to auto-resized sticker ${i}`);
        const w = ba[2] - ba[0];
        const h = ba[1] - ba[3];
        // Find which sheet this sticker sits on
        const midX = (ba[0] + ba[2]) / 2;
        const midY = (ba[1] + ba[3]) / 2;
        const shIdx = sheetAbs.findIndex((ab) => {
          const r = ab.artboardRect;
          return midX >= r[0] && midX <= r[2] && midY <= r[1] && midY >= r[3];
        });
        assert.ok(shIdx >= 0, `Placed sticker ${i} fell outside all artboards`);
        perSheetItems[shIdx].push({ w, h, b: ba, ar: w / h });
      }
      assert.strictEqual(perSheetItems[0].length, 4, "Page 1 must have exactly 4 stickers");
      assert.strictEqual(perSheetItems[1].length, 4, "Page 2 must have exactly 4 stickers");
      assert.strictEqual(perSheetItems[2].length, 2, "Page 3 must have the remaining 2 stickers");

      // Check aspect ratios of all 10 original shapes match placed items (order on sheet may be sorted by MaxRects)
      const origArs = shapesCm.map((s) => s[0] / s[1]).sort((a, b) => a - b);
      const placedArs = perSheetItems.flat().map((p) => p.ar).sort((a, b) => a - b);
      for (let i = 0; i < 10; i++) {
        assert.ok(Math.abs(origArs[i] - placedArs[i]) < 0.015,
          `Aspect ratio distorted at idx ${i}: expected ${origArs[i].toFixed(3)}, got ${placedArs[i].toFixed(3)}`);
      }

      // Check Page 1's two squares (originally 4cm and 12cm!) were harmonized to the SAME size (~9cm+)
      const p1Squares = perSheetItems[0].filter((p) => Math.abs(p.ar - 1.0) < 0.02);
      assert.strictEqual(p1Squares.length, 2);
      assert.ok(Math.abs(p1Squares[0].w - p1Squares[1].w) < 0.2, "Squares on same page must be harmonized to equal size");
      assert.ok(p1Squares[0].w / PT_PER_CM >= 8.5, `Expected auto-sized squares >= 8.5cm on A4 4/page, got ${(p1Squares[0].w / PT_PER_CM).toFixed(2)}cm`);

      // Check partial Page 3's square was NOT blown up huge (consistent with Page 1's ~9.5cm square, NOT >13cm!)
      const p3Square = perSheetItems[2].find((p) => Math.abs(p.ar - 1.0) < 0.02);
      assert.ok(p3Square, "Expected square on Page 3");
      assert.ok(p3Square.w / PT_PER_CM <= 12.0, `Partial Page 3 square blew up unexpectedly to ${(p3Square.w / PT_PER_CM).toFixed(2)}cm`);

      // Check zero overlaps within every sheet
      for (let s = 0; s < 3; s++) {
        const list = perSheetItems[s];
        for (let i = 0; i < list.length; i++) {
          for (let j = i + 1; j < list.length; j++) {
            const ox = Math.min(list[i].b[2], list[j].b[2]) - Math.max(list[i].b[0], list[j].b[0]);
            const oy = Math.min(list[i].b[1], list[j].b[1]) - Math.max(list[i].b[3], list[j].b[3]);
            assert.ok(ox < 0.01 || oy < 0.01, `Sheet ${s + 1} stickers ${i} and ${j} overlapped!`);
          }
        }
      }

      // (b) Toggle OFF (autoFitPerPage = false): preserves user's exact original sizes (4cm stays 4cm, 12cm stays 12cm!)
      const beforeCount = artLayer.pageItems.length;
      const resManual = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "pack_multi",
        autoFitPerPage: false,
        perPageCount: 4, // ignored when autoFitPerPage=false!
        copiesEach: 1,
        clusterOverlap: true,
        autoRotate90: false,
        sheetMarginMm: 5,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "none",
        createNewArtboard: true,
      });
      assert.strictEqual(resManual.ok, true);
      assert.strictEqual(resManual.autoFitPerPage, false);
      assert.strictEqual(resManual.placedCount, 10);
      const manualArts = artLayer.pageItems.slice(beforeCount);
      const manualAreas = manualArts.map((it) => Math.round((it.geometricBounds[2] - it.geometricBounds[0]) * (it.geometricBounds[1] - it.geometricBounds[3]))).sort((a, b) => a - b);
      const expectedManualAreas = shapesCm.map((s) => Math.round(s[0] * s[1] * PT_PER_CM * PT_PER_CM)).sort((a, b) => a - b);
      for (let i = 0; i < 10; i++) {
        assert.ok(Math.abs(manualAreas[i] - expectedManualAreas[i]) <= 5, `Manual mode altered user size at ${i}`);
      }
      console.log("[PASS] pack_multi autoFitPerPage=4 (10 mixed square/portrait/landscape -> 3 sheets, exact aspect ratios, consistent Page 3) & toggle OFF verified");
    }

    // 29. Auto plotter registration templates (A4 die cut & SHEET die cut 33x48.3cm + landscape + current SHEET auto-detect)
    {
      // (a) A4_P auto-applies exact "A4 die cut.pdf" template (10 paths, 1pt black, 2 BR optical dashes + 13mm safe margin)
      const docA4 = ctx.__resetDoc();
      const sticker = docA4.activeLayer.pathItems.rectangle(500, 0, 5 * PT_PER_CM, 5 * PT_PER_CM);
      docA4.selection = [sticker];
      const resA4 = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_P",
        sizeMode: "current",
        gridMode: "auto_max",
        autoRotate90: false,
        sheetMarginMm: 5, // must auto-protect to >=13mm so stickers stay clear of 10mm registration marks!
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "plotter_reg",
        createNewArtboard: true,
      });
      assert.strictEqual(resA4.ok, true);
      assert.strictEqual(resA4.plotterTemplate, "A4");
      assert.strictEqual(resA4.markCount, 10, "A4 plotter template must draw all 10 paths (4 L-marks + 2 BR optical dashes)");
      const a4Ab = docA4.artboards[1].artboardRect;
      const a4Crop = docA4.layers.getByName("CropMarks");
      assert.strictEqual(a4Crop.pathItems.length, 10);
      // Verify bottom-right 2 optical dashes (~1.444pt long at ~27.5pt from bottom)
      const a4Dashes = a4Crop.pathItems.filter((p) => {
        const pts = p.pathPoints;
        const len = Math.hypot(pts[1].anchor[0] - pts[0].anchor[0], pts[1].anchor[1] - pts[0].anchor[1]);
        return Math.abs(len - 1.444) < 0.05;
      });
      assert.strictEqual(a4Dashes.length, 2, "A4 template must include exact 2 bottom-right optical sensor dashes (1.444pt)");
      // Verify all placed stickers stay strictly >=13mm inside the artboard edges (clear of the 10mm marks)
      const placedA4 = docA4.activeLayer.pageItems.slice(1);
      for (const it of placedA4) {
        const b = it.geometricBounds;
        assert.ok(b[0] >= a4Ab[0] + 12.9 * PT_PER_MM, "Sticker encroached left registration mark");
        assert.ok(b[2] <= a4Ab[2] - 12.9 * PT_PER_MM, "Sticker encroached right registration mark");
        assert.ok(b[1] <= a4Ab[1] - 12.9 * PT_PER_MM, "Sticker encroached top registration mark");
        assert.ok(b[3] >= a4Ab[3] + 12.9 * PT_PER_MM, "Sticker encroached bottom registration mark");
      }

      // (b) SHEET_P creates exact 935.28 x 1368.96pt artboard and auto-applies exact "sheet die cut.pdf" template
      const docSh = ctx.__resetDoc();
      const s2 = docSh.activeLayer.pathItems.rectangle(500, 0, 8 * PT_PER_CM, 8 * PT_PER_CM);
      docSh.selection = [s2];
      const resSh = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "SHEET_P",
        sizeMode: "current",
        gridMode: "auto_max",
        autoRotate90: false,
        sheetMarginMm: 5,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "plotter_reg",
        createNewArtboard: true,
      });
      assert.strictEqual(resSh.ok, true);
      assert.strictEqual(resSh.plotterTemplate, "SHEET");
      assert.strictEqual(resSh.markCount, 10);
      const shAb = docSh.artboards[1].artboardRect;
      assert.ok(Math.abs((shAb[2] - shAb[0]) - 935.28) < 0.05, "SHEET_P width must match sheet die cut.pdf (935.28pt)");
      assert.ok(Math.abs((shAb[1] - shAb[3]) - 1368.96) < 0.05, "SHEET_P height must match sheet die cut.pdf (1368.96pt)");
      const shCrop = docSh.layers.getByName("CropMarks");
      const shDashes = shCrop.pathItems.filter((p) => {
        const pts = p.pathPoints;
        const len = Math.hypot(pts[1].anchor[0] - pts[0].anchor[0], pts[1].anchor[1] - pts[0].anchor[1]);
        return Math.abs(len - 1.308) < 0.05;
      });
      assert.strictEqual(shDashes.length, 2, "SHEET template must include exact 2 bottom-right optical sensor dashes (1.308pt)");
      // Verify top-right vertical line exact coordinate matches PDF (x = abL + 907.3333)
      const hasExactTr = shCrop.pathItems.some((p) =>
        Math.abs((p.pathPoints[0].anchor[0] - shAb[0]) - 907.3333) < 0.05 &&
        Math.abs((p.pathPoints[0].anchor[1] - shAb[3]) - 1301.3704) < 0.05
      );
      assert.strictEqual(hasExactTr, true, "SHEET template must place marks at exact sheet die cut.pdf coordinates");

      // (c) current artboard sized 33x48.7cm (digital sheet) auto-detects SHEET template, and A4_L rotates A4 template cleanly
      const docCurSh = ctx.__resetDoc();
      docCurSh.artboards[0].artboardRect = [0, 48.7 * PT_PER_CM, 33.0 * PT_PER_CM, 0];
      docCurSh.selection = [docCurSh.activeLayer.pathItems.rectangle(500, 0, 6 * PT_PER_CM, 6 * PT_PER_CM)];
      const resCurSh = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "current",
        sizeMode: "current",
        gridMode: "pack_multi",
        copiesEach: 1,
        sheetMarginMm: 5,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "plotter_reg",
        createNewArtboard: true,
      });
      assert.strictEqual(resCurSh.ok, true);
      assert.strictEqual(resCurSh.plotterTemplate, "SHEET");
      assert.strictEqual(resCurSh.markCount, 10);

      const docA4L = ctx.__resetDoc();
      docA4L.selection = [docA4L.activeLayer.pathItems.rectangle(500, 0, 5 * PT_PER_CM, 5 * PT_PER_CM)];
      const resA4L = callHost(ctx, "imposeGridWithCropMarks", {
        sheetPreset: "A4_L",
        sizeMode: "current",
        gridMode: "auto_max",
        sheetMarginMm: 5,
        gapXmm: 2,
        gapYmm: 2,
        cropStyle: "plotter_reg",
        createNewArtboard: true,
      });
      assert.strictEqual(resA4L.ok, true);
      assert.strictEqual(resA4L.plotterTemplate, "A4");
      assert.strictEqual(resA4L.markCount, 10);
      const a4lAb = docA4L.artboards[1].artboardRect;
      for (const p of docA4L.layers.getByName("CropMarks").pathItems) {
        for (const pt of p.pathPoints) {
          assert.ok(pt.anchor[0] >= a4lAb[0] && pt.anchor[0] <= a4lAb[2], "A4_L mark X must stay inside landscape artboard");
          assert.ok(pt.anchor[1] >= a4lAb[3] && pt.anchor[1] <= a4lAb[1], "A4_L mark Y must stay inside landscape artboard");
        }
      }
      console.log("[PASS] Auto plotter registration templates verified (exact A4 die cut, exact SHEET die cut, 13mm clearance, current SHEET & A4_L)");
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

testEs3Compliance();
runMockDomTests();
console.log("ALL HOST.JSX TESTS PASSED");
