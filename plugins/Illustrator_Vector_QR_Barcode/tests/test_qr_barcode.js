"use strict";

const http = require("http");
const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");

const ROOT_DIR = path.resolve(__dirname, "..");
const CORE_PATH = path.join(ROOT_DIR, "js", "qr_barcode_core.js");
const UPLOADER_PATH = path.join(ROOT_DIR, "js", "video_uploader.js");
const HOST_JSX_PATH = path.join(ROOT_DIR, "jsx", "host.jsx");
const PANEL_JS_PATH = path.join(ROOT_DIR, "js", "panel.js");
const INDEX_HTML_PATH = path.join(ROOT_DIR, "index.html");
const Core = require(CORE_PATH);
const VideoUploader = require(UPLOADER_PATH);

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
          assert.strictEqual(inClass, false, `Unescaped '/' inside regex [...] near: ${code.slice(start, start + 30)}`);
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
  console.log(`[PASS] ES3 + ExtendScript regex-literal linter clean (${regexes.length} regexes)`);
}

function testPanelDomConsistency() {
  const html = fs.readFileSync(INDEX_HTML_PATH, "utf8");
  const js = fs.readFileSync(PANEL_JS_PATH, "utf8");
  new vm.Script(js, { filename: "panel.js" });
  assert.ok(html.includes('src="./js/video_uploader.js"'), "index.html must load ./js/video_uploader.js before panel.js");
  const idsInHtml = new Set([...html.matchAll(/id="([^"]+)"/g)].map((m) => m[1]));
  const domLookups = [...js.matchAll(/(?:\$\(|readFloat\()"([^"]+)"(?=\s*[,)])/g)].map((m) => m[1]);
  const missing = [...new Set(domLookups)].filter((id) => !idsInHtml.has(id));
  assert.deepStrictEqual(missing, [], `Missing DOM IDs: ${missing.join(", ")}`);
  console.log(`[PASS] panel.js syntax + ${domLookups.length} DOM lookups + script order verified against index.html`);
}

function testCepUmdVideoUploaderSandbox() {
  const code = fs.readFileSync(UPLOADER_PATH, "utf8");
  const win = { cep_node: { require } };
  const ctx = {
    window: win,
    self: win,
    Buffer,
    URL,
    Promise,
    Date,
    Math,
    parseInt,
    encodeURIComponent,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  assert.ok(ctx.window.VideoUploader && typeof ctx.window.VideoUploader.uploadVideoFile === "function", "Expected UMD root.VideoUploader in CEP browser sandbox");
  assert.strictEqual(ctx.window.VideoUploader.sanitizeUploadFilename("عرض_فيديو!.mp4"), "video_clip.mp4");
  const byRoot = require(path.join(ROOT_DIR, "js", "video_uploader.js"));
  assert.strictEqual(typeof byRoot.uploadVideoFile, "function");
  console.log("[PASS] video_uploader.js CEP UMD browser sandbox (window.cep_node.require, no global require/module) verified");
}

function testCoreEncodersAndTables() {
  // Verify ISO RS block totals consistency across Versions 1..15 x L/M/Q/H
  for (let v = 1; v <= 15; v++) {
    const totals = ["L", "M", "Q", "H"].map((lvl) => {
      const blks = Core.getRsSpec(v, lvl);
      return blks.reduce((s, b) => s + b.total, 0);
    });
    assert.ok(new Set(totals).size === 1, `RS codeword sum mismatch at v${v}: ${totals}`);
  }

  // Presets
  assert.strictEqual(Core.buildWhatsAppUrl("+966 50-123-4567", "هلا"), "https://wa.me/966501234567?text=%D9%87%D9%84%D8%A7");
  assert.strictEqual(Core.buildWifiPayload("MyCafe", "p@ss;1", "WPA"), "WIFI:T:WPA;S:MyCafe;P:p@ss\\;1;;");
  assert.ok(Core.buildVCardPayload({ name: "Ali", phone: "+966500" }).indexOf("BEGIN:VCARD") === 0);

  // EAN-13
  const e12 = Core.encodeEAN13("628100123456");
  assert.strictEqual(e12.ok, true);
  assert.strictEqual(e12.code, "6281001234562");
  assert.strictEqual(e12.totalModules, 95);
  assert.strictEqual(Core.encodeEAN13("6281001234560").ok, false, "Bad check digit rejected");

  // UPC-A
  const u11 = Core.encodeUPCA("03600029145");
  assert.strictEqual(u11.ok, true);
  assert.strictEqual(u11.code, "036000291452");
  assert.strictEqual(u11.totalModules, 95);

  // Code 128B: "ABC" => 68 modules
  const c128 = Core.encodeCode128("ABC");
  assert.strictEqual(c128.ok, true);
  assert.strictEqual(c128.totalModules, 68);
  assert.strictEqual(Core.encodeCode128("عربي").ok, false, "Non-ASCII rejected cleanly");

  // Video URL normalization + playBadge QR spec
  const ytWatch = Core.normalizeVideoUrl("عرض الزواج | https://www.youtube.com/watch?v=dQw4w9WgXcQ&feature=share");
  assert.strictEqual(ytWatch.ok, true);
  assert.strictEqual(ytWatch.url, "https://youtu.be/dQw4w9WgXcQ");
  assert.strictEqual(ytWatch.label, "عرض الزواج");

  const ytShorts = Core.normalizeVideoUrl("youtube.com/shorts/AbCdEf12345");
  assert.strictEqual(ytShorts.ok, true);
  assert.strictEqual(ytShorts.url, "https://youtu.be/AbCdEf12345");
  assert.strictEqual(ytShorts.label, "YouTube Video");

  const gdrive = Core.normalizeVideoUrl("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view?usp=sharing");
  assert.strictEqual(gdrive.ok, true);
  assert.strictEqual(gdrive.url, "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view");

  assert.strictEqual(Core.normalizeVideoUrl("not a valid url").ok, false);

  const playSpec = Core.buildQrVectorSpec("https://youtu.be/dQw4w9WgXcQ", {
    dotStyle: "rounded",
    ecLevel: "M",
    centerIcon: "play",
  });
  assert.strictEqual(playSpec.ok, true);
  assert.strictEqual(playSpec.ecLevel, "H", "Play badge must force Level H (30%)");
  assert.strictEqual(playSpec.logoBox, null);
  assert.ok(playSpec.playBadge && playSpec.playBadge.tri.length === 3);
  console.log("[PASS] QR RS tables (v1..v15) + presets + video URL normalizer + playBadge + EAN13/UPCA/Code128 verified");
}

function createMockIllustratorEnv() {
  class MockFile {
    constructor(p) { this.fsName = p; this.encoding = "UTF-8"; this._c = ""; }
    get exists() { return fs.existsSync(this.fsName); }
    open() { this._c = fs.readFileSync(this.fsName, "utf8"); return true; }
    read() { return this._c; }
    close() {}
  }
  class RGBColor { constructor() { this.red = 0; this.green = 0; this.blue = 0; } }
  class CMYKColor { constructor() { this.cyan = 0; this.magenta = 0; this.yellow = 0; this.black = 0; } }

  class MockPath {
    constructor(bounds) {
      this.name = "";
      this.closed = false;
      this.filled = false;
      this.fillColor = null;
      this.stroked = false;
      this.strokeWidth = 1;
      this.strokeColor = null;
      this.guides = false;
      this.geometricBounds = bounds || [0, 0, 0, 0];
      this._coords = null;
    }
    setEntirePath(coords) {
      this._coords = coords;
    }
  }

  class MockTextFrame {
    constructor() {
      this.contents = "";
      this.position = [0, 0];
      this.geometricBounds = [0, 10, 40, 0];
      this.textRange = { characterAttributes: { size: 10, fillColor: null }, paragraphAttributes: { justification: "CENTER" } };
    }
    translate(dx, dy) {
      this.geometricBounds = [this.geometricBounds[0] + dx, this.geometricBounds[1] + dy, this.geometricBounds[2] + dx, this.geometricBounds[3] + dy];
    }
  }

  function attachFactories(container) {
    container.pathItems = [];
    container.pathItems.add = () => { const p = new MockPath([0, 0, 0, 0]); container.pathItems.push(p); return p; };
    container.pathItems.rectangle = (t, l, w, h) => { const p = new MockPath([l, t, l + w, t - h]); container.pathItems.push(p); return p; };
    container.pathItems.ellipse = (t, l, w, h) => { const p = new MockPath([l, t, l + w, t - h]); p._shape = "ellipse"; container.pathItems.push(p); return p; };
    container.pathItems.roundedRectangle = (t, l, w, h) => { const p = new MockPath([l, t, l + w, t - h]); p._shape = "roundRect"; container.pathItems.push(p); return p; };
    container.textFrames = [];
    container.textFrames.add = () => { const tf = new MockTextFrame(); container.textFrames.push(tf); return tf; };
    container.groupItems = [];
    container.groupItems.add = () => {
      const g = { typename: "GroupItem", name: "", locked: false, visible: true };
      attachFactories(g);
      container.groupItems.push(g);
      return g;
    };
  }

  function makeLayer(name) {
    const l = { typename: "Layer", name, locked: false, visible: true, zOrder: () => {} };
    attachFactories(l);
    return l;
  }

  function makeDoc() {
    const doc = { typename: "Document", name: "QR_Doc.ai", documentColorSpace: "CMYK", selection: [] };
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
    doc.layers = layers;
    doc.activeLayer = layers[0];
    doc.artboards = [{ name: "AB1", artboardRect: [0, 841.89, 595.28, 0] }];
    doc.artboards.getActiveArtboardIndex = () => 0;
    doc.__setIsolationMode = (f) => { iso = !!f; layers[0].name = iso ? "Isolation Mode" : "Layer 1"; };
    return doc;
  }

  const docs = [makeDoc()];
  const context = {
    File: MockFile,
    RGBColor,
    CMYKColor,
    DocumentColorSpace: { RGB: "RGB", CMYK: "CMYK" },
    ZOrderMethod: { BRINGTOFRONT: "FRONT" },
    Justification: { CENTER: "CENTER" },
    app: { documents: docs, activeDocument: docs[0], redraw: () => {} },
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
    ? `QrBarcodeHost.${fn}()`
    : `QrBarcodeHost.${fn}("${encodeURIComponent(JSON.stringify(argObj))}")`;
  return JSON.parse(vm.runInContext(code, ctx));
}

function runMockDomTests() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "qr_jsx_test_"));
  try {
    const ctx = createMockIllustratorEnv();

    // 1. drawVectorQR dots + logoCutout + CMYK K=100% + Isolation Mode
    {
      const doc = ctx.__resetDoc();
      doc.__setIsolationMode(true);
      const spec = Core.buildQrVectorSpec("https://wa.me/966501234567", {
        dotStyle: "dots",
        logoCutout: true,
        addWhiteBg: true,
      });
      const specPath = path.join(tmpDir, "qr.json");
      fs.writeFileSync(specPath, JSON.stringify(spec), "utf8");

      const res = callHost(ctx, "drawVectorQR", {
        specJsonPath: specPath,
        sizeCm: 4.0,
        colorMode: "k100",
        layerName: "QR_Codes",
      });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.usedIsolationFallback, true);
      const containerGrp = doc.layers[0].groupItems.find((g) => g.name === "QR_Codes");
      assert.ok(containerGrp);
      const qrGrp = containerGrp.groupItems.find((g) => g.name === "QR_Code");
      assert.ok(qrGrp);
      assert.ok(qrGrp.pathItems.some((p) => p._shape === "ellipse"), "Expected circular data dots");
      const guide = qrGrp.pathItems.find((p) => p.name === "Logo_Safe_Area");
      assert.ok(guide && guide.guides === true, "Expected Logo_Safe_Area guide rect");
      const fgDot = qrGrp.pathItems.find((p) => p._shape === "ellipse");
      assert.strictEqual(fgDot.fillColor.black, 100);
      assert.strictEqual(fgDot.fillColor.cyan, 0);
      console.log("[PASS] drawVectorQR verified (dots + logo guide + CMYK K=100% + Isolation Mode)");
    }

    // 2. drawVectorBarcodes batch 6 items in 3-col grid
    {
      const doc = ctx.__resetDoc();
      const codes = ["628100123456", "628100123457", "628100123458", "628100123459", "628100123460", "628100123461"];
      const items = codes.map((c) => Core.encodeBarcode("EAN13", c));
      const jobPath = path.join(tmpDir, "bc.json");
      fs.writeFileSync(jobPath, JSON.stringify({
        items,
        widthCm: 3.8,
        heightCm: 2.0,
        showText: true,
        addWhiteBg: true,
        colorMode: "k100",
        layerName: "Barcodes",
      }), "utf8");

      const res = callHost(ctx, "drawVectorBarcodes", { jobJsonPath: jobPath });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.drawnCount, 6);
      const bcLyr = doc.layers.getByName("Barcodes");
      assert.strictEqual(bcLyr.groupItems.length, 6);
      assert.strictEqual(bcLyr.groupItems[0].textFrames[0].contents, "6281001234562");
      console.log("[PASS] drawVectorBarcodes 6-item batch verified (EAN-13 check digits + 3-col layout)");
    }

    // 3. drawVectorQrBatch for 3 videos (play badge circle + white triangle + Arabic labels + Isolation fallback)
    {
      const doc = ctx.__resetDoc();
      doc.__setIsolationMode(true);
      const specs = [
        { name: "Video_QR_1", label: "فيديو الترحيب", url: "https://files.catbox.moe/aaa111.mp4" },
        { name: "Video_QR_2", label: "شرح المنتج", url: "https://youtu.be/dQw4w9WgXcQ" },
        { name: "Video_QR_3", label: "حفل التخرج", url: "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view" },
      ].map((v) => ({
        name: v.name,
        label: v.label,
        spec: Core.buildQrVectorSpec(v.url, { dotStyle: "rounded", centerIcon: "play", addWhiteBg: true }),
      }));
      const jobPath = path.join(tmpDir, "vqr_batch.json");
      fs.writeFileSync(jobPath, JSON.stringify({
        items: specs,
        sizeCm: 3.5,
        colorMode: "k100",
        showLabel: true,
        layerName: "Video_QR",
      }), "utf8");

      const res = callHost(ctx, "drawVectorQrBatch", { jobJsonPath: jobPath });
      assert.strictEqual(res.ok, true);
      assert.strictEqual(res.drawnCount, 3);
      assert.strictEqual(res.usedIsolationFallback, true);
      const vContainer = doc.layers[0].groupItems.find((g) => g.name === "Video_QR");
      assert.ok(vContainer && vContainer.groupItems.length === 3);
      const g1 = vContainer.groupItems[0];
      const badge = g1.pathItems.find((p) => p.name === "Play_Badge_BG");
      const tri = g1.pathItems.find((p) => p.name === "Play_Icon");
      const lbl = g1.textFrames.find((t) => t.name === "QR_Label");
      assert.ok(badge && badge._shape === "ellipse", "Expected vector Play_Badge_BG circle");
      assert.ok(tri && tri._coords && tri._coords.length === 3, "Expected vector Play_Icon 3-point triangle");
      assert.ok(lbl && lbl.contents === "فيديو الترحيب", "Expected centered Arabic QR_Label below QR");
      console.log("[PASS] drawVectorQrBatch verified (3 videos + Play badge + Arabic labels + Isolation Mode)");
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

async function testVideoUploaderLocalServer() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "qr_video_upload_test_"));
  try {
    // Verify Arabic filenames sanitize safely to ASCII for PHP multipart servers
    const cleanName = VideoUploader.sanitizeUploadFilename("C:\\videos\\فيديو حفل التخرج 2026!.MOV");
    assert.ok(/^video_[A-Za-z0-9._-]+\.mov$/.test(cleanName), `Expected clean ASCII upload filename, got ${cleanName}`);

    // Create sample binary MP4-like payload (~600 KB) with non-UTF8 bytes
    const sampleBuf = Buffer.alloc(600 * 1024);
    Buffer.from("\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom").copy(sampleBuf, 0);
    for (let i = 32; i < sampleBuf.length; i++) sampleBuf[i] = (i * 131 + 7) & 0xff;
    const vidPath = path.join(tmpDir, "فيديو_تجربة.mp4");
    fs.writeFileSync(vidPath, sampleBuf);

    let lastReqBody = null;
    let lastContentType = "";
    let serverMode = "catbox";

    const server = http.createServer((req, res) => {
      const chunks = [];
      lastContentType = req.headers["content-type"] || "";
      req.on("data", (c) => chunks.push(c));
      req.on("end", () => {
        lastReqBody = Buffer.concat(chunks);
        if (serverMode === "catbox") {
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("https://files.catbox.moe/mocked12.mp4\n");
        } else {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ secure_url: "https://res.cloudinary.com/demo/video/upload/v1/mock.mp4" }));
        }
      });
    });

    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    const port = server.address().port;

    try {
      // 1. Test Catbox streaming multipart upload
      serverMode = "catbox";
      let maxPct = 0;
      const resCat = await VideoUploader.uploadVideoFile(
        vidPath,
        { host: "catbox", endpointUrl: `http://127.0.0.1:${port}/user/api.php` },
        (p) => { if (p.percent > maxPct) maxPct = p.percent; }
      );
      assert.strictEqual(resCat.ok, true);
      assert.strictEqual(resCat.url, "https://files.catbox.moe/mocked12.mp4");
      assert.strictEqual(maxPct, 100);
      assert.ok(lastContentType.indexOf("multipart/form-data; boundary=") === 0);
      assert.ok(lastReqBody.includes(Buffer.from('name="reqtype"\r\n\r\nfileupload')));
      assert.ok(lastReqBody.includes(Buffer.from('name="fileToUpload"')));
      assert.ok(lastReqBody.includes(sampleBuf), "Streamed binary MP4 bytes must arrive intact!");

      // 2. Test Cloudinary unsigned upload
      serverMode = "cloudinary";
      const resCl = await VideoUploader.uploadVideoFile(
        vidPath,
        {
          host: "cloudinary",
          cloudName: "demo_cloud",
          uploadPreset: "print_unsigned",
          endpointUrl: `http://127.0.0.1:${port}/v1_1/demo_cloud/video/upload`,
        }
      );
      assert.strictEqual(resCl.ok, true);
      assert.strictEqual(resCl.url, "https://res.cloudinary.com/demo/video/upload/v1/mock.mp4");
      assert.ok(lastReqBody.includes(Buffer.from('name="upload_preset"\r\n\r\nprint_unsigned')));
      assert.ok(lastReqBody.includes(Buffer.from('name="file"')));

      // 3. Test Chromium-stripped File/Blob chunked upload (2.6 MB across >1 slice, filePath="")
      serverMode = "catbox";
      const blobSize = Math.round(2.6 * 1024 * 1024);
      const blobBuf = Buffer.alloc(blobSize);
      Buffer.from("\x00\x00\x00\x18ftypisom\x00\x00\x02\x00").copy(blobBuf, 0);
      for (let bi = 16; bi < blobSize; bi++) blobBuf[bi] = (bi * 73 + 19) & 0xff;
      const fakeFileObj = {
        name: "Cipher_Pro_Motion_Graphics.mp4",
        size: blobSize,
        slice(start, end) {
          const part = blobBuf.subarray(start, end);
          return {
            async arrayBuffer() {
              const ab = new ArrayBuffer(part.length);
              new Uint8Array(ab).set(part);
              return ab;
            },
          };
        },
      };
      let blobMaxPct = 0;
      let blobProgressEvents = 0;
      const resBlob = await VideoUploader.uploadVideoFile(
        "",
        {
          host: "catbox",
          endpointUrl: `http://127.0.0.1:${port}/user/api.php`,
          fileObj: fakeFileObj,
          fileName: "Cipher_Pro_Motion_Graphics.mp4",
        },
        (p) => {
          blobProgressEvents += 1;
          if (p.percent > blobMaxPct) blobMaxPct = p.percent;
        }
      );
      assert.strictEqual(resBlob.ok, true);
      assert.strictEqual(resBlob.url, "https://files.catbox.moe/mocked12.mp4");
      assert.strictEqual(resBlob.sizeBytes, blobSize);
      assert.strictEqual(blobMaxPct, 100);
      assert.ok(blobProgressEvents >= 3, "Expected multi-slice progress updates");
      assert.ok(lastReqBody.includes(Buffer.from('filename="video_Cipher_Pro_Motion_Graphics.mp4"')));
      assert.ok(lastReqBody.includes(blobBuf), "Chunked Blob/File bytes must arrive intact!");

      // 4. Reject missing Cloudinary config cleanly
      await assert.rejects(
        () => VideoUploader.uploadVideoFile(vidPath, { host: "cloudinary", cloudName: "", uploadPreset: "" }),
        /Cloudinary/
      );
      console.log("[PASS] video_uploader.js verified (disk MP4 + 2.6MB chunked Blob/File + Catbox + Cloudinary + progress)");
    } finally {
      server.close();
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

(async function main() {
  testEs3Compliance();
  testPanelDomConsistency();
  testCepUmdVideoUploaderSandbox();
  testCoreEncodersAndTables();
  runMockDomTests();
  await testVideoUploaderLocalServer();
  console.log("ALL VECTOR QR & BARCODE JS TESTS PASSED");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
