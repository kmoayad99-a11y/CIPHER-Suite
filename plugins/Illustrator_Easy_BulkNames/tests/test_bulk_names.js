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
        if (c === "[") {
          inClass = true;
        } else if (c === "]") {
          inClass = false;
        } else if (c === "/") {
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
    { name: ".forEach(", re: /\.forEach\s*\(/ },
    { name: ".includes(", re: /\.includes\s*\(/ },
    { name: ".trim(", re: /\.trim\s*\(/ },
  ];
  for (const r of forbidden) {
    assert.strictEqual(r.re.test(stripped), false, `ES3 violation: ${r.name}`);
  }
  const regexes = extractRegexLiterals(raw);
  for (const rx of regexes) {
    assert.strictEqual(/[^\x00-\x7F]/.test(rx), false, `Non-ASCII character inside ExtendScript regex literal: /${rx}/`);
  }
  console.log(`[PASS] ES3 linter clean on jsx/host.jsx (${regexes.length} ExtendScript-safe regex literals)`);
}

function testPanelDomConsistency() {
  const html = fs.readFileSync(INDEX_HTML_PATH, "utf8");
  const js = fs.readFileSync(PANEL_JS_PATH, "utf8");
  const idsInHtml = new Set([...html.matchAll(/id="([^"]+)"/g)].map((m) => m[1]));
  const domLookups = [...js.matchAll(/(?:\$\(|readInt\()"([^"]+)"/g)].map((m) => m[1]);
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
      this.parent = { exists: fs.existsSync(path.dirname(p)), create: () => fs.mkdirSync(path.dirname(p), { recursive: true }) };
    }
    get exists() { return fs.existsSync(this.fsName); }
    open(m) { if (m === "r") this._content = fs.readFileSync(this.fsName, "utf8"); return true; }
    read() { return this._content; }
    close() {}
  }

  class MockFolder {
    constructor(p) { this.fsName = p; }
    get exists() { return fs.existsSync(this.fsName); }
    create() { fs.mkdirSync(this.fsName, { recursive: true }); }
  }

  class MockTextFrame {
    constructor(parent, bounds, contents, fontSize = 24) {
      this.typename = "TextFrame";
      this.layer = parent.typename === "Layer" ? parent : parent.layer;
      this.parent = parent;
      this.name = "";
      this.hidden = false;
      this.locked = false;
      this._contents = contents || "";
      this._size = fontSize;
      this._origBounds = bounds ? bounds.slice() : [100, 300, 300, 260];
      this._cx = (this._origBounds[0] + this._origBounds[2]) / 2;
      this._cy = (this._origBounds[1] + this._origBounds[3]) / 2;
      this.geometricBounds = this._origBounds.slice();
      const self = this;
      this.textRange = {
        characterAttributes: {
          get size() { return self._size; },
          set size(v) { self._size = v; self._recomputeBounds(); },
        },
        paragraphAttributes: { justification: "CENTER" },
      };
      this.lines = { get length() { return 1; } };
      this._recomputeBounds();
    }
    _recomputeBounds() {
      // Simulate natural point-text width scaling proportionally with character count & fontSize
      const charW = Math.max(4, this._contents.length * (this._size * 0.45));
      const h = this._size * 1.2;
      this.geometricBounds = [this._cx - charW / 2, this._cy + h / 2, this._cx + charW / 2, this._cy - h / 2];
    }
    get contents() { return this._contents; }
    set contents(val) { this._contents = String(val); this._recomputeBounds(); }
    translate(dx, dy) {
      this._cx += dx;
      this._cy += dy;
      this.geometricBounds = [
        this.geometricBounds[0] + dx,
        this.geometricBounds[1] + dy,
        this.geometricBounds[2] + dx,
        this.geometricBounds[3] + dy,
      ];
    }
    duplicate(targetParent) {
      const clone = new MockTextFrame(targetParent, this.geometricBounds, this._contents, this._size);
      clone.name = this.name;
      targetParent.pageItems.push(clone);
      return clone;
    }
  }

  class MockRectItem {
    constructor(parent, bounds) {
      this.typename = "PathItem";
      this.layer = parent;
      this.parent = parent;
      this.geometricBounds = bounds.slice();
      this.hidden = false;
      this.locked = false;
      this.guides = false;
    }
    translate(dx, dy) {
      this.geometricBounds = [
        this.geometricBounds[0] + dx, this.geometricBounds[1] + dy,
        this.geometricBounds[2] + dx, this.geometricBounds[3] + dy,
      ];
    }
    duplicate(targetParent) {
      const c = new MockRectItem(targetParent, this.geometricBounds);
      targetParent.pageItems.push(c);
      return c;
    }
  }

  class MockGroupItem {
    constructor(parent) {
      this.typename = "GroupItem";
      this.layer = parent;
      this.parent = parent;
      this.name = "";
      this.hidden = false;
      this.locked = false;
      this.pageItems = [];
      this.groupItems = [];
      this.pathItems = [];
      this.groupItems.add = () => { const g = new MockGroupItem(this); this.groupItems.push(g); this.pageItems.push(g); return g; };
    }
    translate(dx, dy) { for (const c of this.pageItems) c.translate(dx, dy); }
    duplicate(targetParent) {
      const g = new MockGroupItem(targetParent);
      g.name = this.name;
      for (const ch of this.pageItems) ch.duplicate(g);
      targetParent.pageItems.push(g);
      return g;
    }
  }

  function makeLayer(name) {
    const l = {
      typename: "Layer",
      name,
      locked: false,
      visible: true,
      pageItems: [],
      groupItems: [],
      zOrder: () => {},
    };
    l.groupItems.add = () => { const g = new MockGroupItem(l); l.groupItems.push(g); l.pageItems.push(g); return g; };
    return l;
  }

  function makeDoc(w = 600, h = 420) {
    const docObj = {
      typename: "Document",
      name: "CertificateTemplate.ai",
      documentColorSpace: "CMYK",
      selection: [],
      _savedFiles: [],
      _exportedFiles: [],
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
    const artboards = [{ name: "Template", artboardRect: [0, h, w, 0] }];
    artboards.getActiveArtboardIndex = () => 0;
    artboards.add = (rect) => {
      const ab = { name: "AB " + (artboards.length + 1), artboardRect: rect.slice() };
      artboards.push(ab);
      return ab;
    };
    docObj.layers = layers;
    docObj.activeLayer = layers[0];
    docObj.artboards = artboards;
    docObj.__setIsolationMode = (f) => { iso = !!f; layers[0].name = iso ? "Isolation Mode" : "Layer 1"; };
    docObj.addText = (bounds, txt, size) => {
      const tf = new MockTextFrame(layers[0], bounds, txt, size);
      layers[0].pageItems.push(tf);
      return tf;
    };
    docObj.addRect = (bounds) => {
      const r = new MockRectItem(layers[0], bounds);
      layers[0].pageItems.push(r);
      return r;
    };
    docObj.saveAs = (fileObj) => {
      fs.writeFileSync(fileObj.fsName, "%PDF-MOCK%", "utf8");
      docObj.name = path.basename(fileObj.fsName);
      docObj._savedFiles.push(fileObj.fsName);
    };
    docObj.exportFile = (fileObj) => {
      fs.writeFileSync(fileObj.fsName, "PNG-MOCK", "utf8");
      docObj._exportedFiles.push(fileObj.fsName);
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
    d.documentColorSpace = cs;
    docs.push(d);
    context.app.activeDocument = d;
    context.__lastScratch = d;
    return d;
  };
  docs.addDocument = (_p, pr) => docs.add(pr.colorMode, pr.width, pr.height);

  const context = {
    File: MockFile,
    Folder: MockFolder,
    DocumentColorSpace: { RGB: "RGB", CMYK: "CMYK" },
    ElementPlacement: { PLACEATEND: "END", PLACEATBEGINNING: "BEGIN" },
    ZOrderMethod: { BRINGTOFRONT: "FRONT" },
    Justification: { CENTER: "CENTER", RIGHT: "RIGHT", LEFT: "LEFT" },
    ExportType: { PNG24: "PNG24" },
    ExportOptionsPNG24: function () {},
    PDFSaveOptions: function () {},
    PDFCompatibility: { ACROBAT5: "ACROBAT5" },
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
    __lastScratch: null,
    __resetDoc: () => {
      const d = makeDoc();
      docs.length = 0;
      docs.push(d);
      context.app.activeDocument = d;
      context.__lastScratch = null;
      return d;
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(HOST_JSX_PATH, "utf8"), context);
  return context;
}

function callHost(ctx, fn, argObj) {
  const code = argObj === undefined
    ? `BulkNamesHost.${fn}()`
    : `BulkNamesHost.${fn}("${encodeURIComponent(JSON.stringify(argObj))}")`;
  return JSON.parse(vm.runInContext(code, ctx));
}

function runTests() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "bulknames_test_"));
  try {
    const ctx = createMockIllustratorEnv();

    // 1. Bind field, detect inline token, merge 5 Arabic names -> 5 artboards + Auto-Fit
    {
      const doc = ctx.__resetDoc();
      doc.addRect([10, 410, 590, 10]); // Border frame
      const nameTf = doc.addText([180, 260, 420, 220], "الاسم هنا", 24);
      const tokenTf = doc.addText([180, 180, 420, 150], "رقم التذكرة: {رقم}", 16);
      doc.selection = [nameTf];

      const bindRes = callHost(ctx, "bindSelectedTextToTag", { tag: "COL1" });
      assert.strictEqual(bindRes.ok, true);
      assert.strictEqual(nameTf.name, "{{COL1}}");

      const info = callHost(ctx, "getDocumentFields");
      assert.strictEqual(info.fields.length, 2);

      const jobPath = path.join(tmpDir, "job_ab.json");
      fs.writeFileSync(jobPath, JSON.stringify({
        outputMode: "artboards",
        autoFit: true,
        minScalePct: 50,
        rows: [
          { cols: ["أحمد علي"], serial: "001", fileName: "01_أحمد" },
          { cols: ["عبدالرحمن بن عبدالعزيز آل سعود المحترم جداً"], serial: "002", fileName: "02_عبدالرحمن" },
          { cols: ["سارة خالد"], serial: "003", fileName: "03_سارة" },
          { cols: ["فهد الدوسري"], serial: "004", fileName: "04_فهد" },
          { cols: ["نورة القحطاني"], serial: "005", fileName: "05_نورة" },
        ],
      }), "utf8");

      const res = callHost(ctx, "runBulkMerge", { jobJsonPath: jobPath });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.count, 5);
      assert.strictEqual(doc.artboards.length, 6);
      // Verify 4-col wrapping: sheet 5 starts second row
      assert.ok(doc.artboards[5].artboardRect[1] < doc.artboards[1].artboardRect[1]);
      // Verify Auto-Fit shrunk font size on long row 2 while keeping inline text prefix intact
      const allTfs = doc.layers[0].pageItems.filter((x) => x.typename === "TextFrame");
      const longTf = allTfs.find((t) => t.contents.indexOf("عبدالرحمن") !== -1);
      assert.ok(longTf && longTf._size < 24, `Expected Auto-Fit to shrink font size (<24), got ${longTf && longTf._size}`);
      const inlineDup = allTfs.find((t) => t.contents === "رقم التذكرة: 003");
      assert.ok(inlineDup, "Inline token replacement should keep static Arabic label");
      console.log("[PASS] bindSelectedTextToTag + 5-row artboards + 4-col wrap + Auto-Fit + inline token");
    }

    // 2. 100-artboard guard
    {
      const doc = ctx.__resetDoc();
      const tf = doc.addText([100, 200, 300, 160], "{الاسم}", 20);
      while (doc.artboards.length < 96) doc.artboards.add([0, 100, 100, 0]);
      const jobPath = path.join(tmpDir, "job_limit.json");
      fs.writeFileSync(jobPath, JSON.stringify({
        outputMode: "artboards",
        rows: [1, 2, 3, 4, 5, 6].map((i) => ({ cols: ["N" + i], serial: String(i), fileName: "N" + i })),
      }), "utf8");
      const res = callHost(ctx, "runBulkMerge", { jobJsonPath: jobPath });
      assert.strictEqual(res.ok, false);
      assert.ok(res.error.indexOf("100") !== -1);
      assert.strictEqual(doc.artboards.length, 96);
      console.log("[PASS] 100-artboard guard verified cleanly");
    }

    // 3. Layers mode in Isolation Mode (fallback GroupItems)
    {
      const doc = ctx.__resetDoc();
      doc.__setIsolationMode(true);
      doc.addText([100, 200, 300, 160], "{الاسم}", 20);
      const jobPath = path.join(tmpDir, "job_layers.json");
      fs.writeFileSync(jobPath, JSON.stringify({
        outputMode: "layers",
        rows: [
          { cols: ["عميل_أول"], serial: "1", fileName: "01_عميل" },
          { cols: ["عميل_ثاني"], serial: "2", fileName: "02_عميل" },
        ],
      }), "utf8");
      const res = callHost(ctx, "runBulkMerge", { jobJsonPath: jobPath });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.usedIsolationFallback, true);
      assert.strictEqual(res.count, 2);
      console.log("[PASS] layers mode in Isolation Mode verified");
    }

    // 4. export_pdf_files uses isolated scratch doc (never hijacks user's open doc) & deduplicates duplicate names
    {
      const doc = ctx.__resetDoc();
      const origDocName = doc.name;
      const tf = doc.addText([100, 200, 300, 160], "Name", 20);
      tf.name = "{{COL1}}";
      const outDir = path.join(tmpDir, "pdf_out");
      const jobPath = path.join(tmpDir, "job_pdf.json");
      fs.writeFileSync(jobPath, JSON.stringify({
        outputMode: "export_pdf_files",
        exportDir: outDir,
        autoFit: true,
        rows: [
          { cols: ["أحمد"], serial: "1", fileName: "أحمد" },
          { cols: ["أحمد"], serial: "2", fileName: "أحمد" },
          { cols: ["سارة"], serial: "3", fileName: "سارة" },
        ],
      }), "utf8");
      const res = callHost(ctx, "runBulkMerge", { jobJsonPath: jobPath });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.count, 3);
      assert.strictEqual(ctx.app.activeDocument, doc, "Active doc restored to user's original document");
      assert.strictEqual(doc.name, origDocName, "User document name must NOT be overwritten by saveAs!");
      assert.strictEqual(tf.contents, "Name", "Template frame in original doc stays untouched");
      assert.ok(fs.existsSync(path.join(outDir, "أحمد.pdf")));
      assert.ok(fs.existsSync(path.join(outDir, "أحمد_2.pdf")));
      assert.ok(fs.existsSync(path.join(outDir, "سارة.pdf")));
      console.log("[PASS] export_pdf_files uses isolated scratch doc & deduplicates filenames cleanly");
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

testEs3Compliance();
testPanelDomConsistency();
runTests();
console.log("ALL EASY BULK NAMES TESTS PASSED");
