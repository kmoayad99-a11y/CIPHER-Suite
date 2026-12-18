(function (globalScope) {
  "use strict";

  // ---------- GF(256) & Reed-Solomon Tables (ISO/IEC 18004) ----------

  var GF_EXP = new Array(512);
  var GF_LOG = new Array(256);
  (function initGF() {
    var x = 1;
    for (var i = 0; i < 255; i++) {
      GF_EXP[i] = x;
      GF_EXP[i + 255] = x;
      GF_LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d;
    }
    GF_LOG[0] = 0;
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  function polyMultiply(p, q) {
    var res = new Array(p.length + q.length - 1).fill(0);
    for (var i = 0; i < p.length; i++) {
      for (var j = 0; j < q.length; j++) {
        res[i + j] ^= gfMul(p[i], q[j]);
      }
    }
    return res;
  }

  function rsGeneratorPoly(ecCount) {
    var g = [1];
    for (var i = 0; i < ecCount; i++) {
      g = polyMultiply(g, [1, GF_EXP[i]]);
    }
    return g;
  }

  function rsComputeEC(data, ecCount) {
    var gen = rsGeneratorPoly(ecCount);
    var msg = data.slice();
    for (var z = 0; z < ecCount; z++) msg.push(0);
    for (var i = 0; i < data.length; i++) {
      var coef = msg[i];
      if (coef !== 0) {
        for (var j = 0; j < gen.length; j++) {
          msg[i + j] ^= gfMul(gen[j], coef);
        }
      }
    }
    return msg.slice(data.length);
  }

  // ISO/IEC 18004 Table 9 for Versions 1..15 x [L, M, Q, H]
  // Each entry: [count1, total1, data1] or [count1, total1, data1, count2, total2, data2]
  var RS_BLOCKS = [
    // v1
    [1, 26, 19], [1, 26, 16], [1, 26, 13], [1, 26, 9],
    // v2
    [1, 44, 34], [1, 44, 28], [1, 44, 22], [1, 44, 16],
    // v3
    [1, 70, 55], [1, 70, 44], [2, 35, 17], [2, 35, 13],
    // v4
    [1, 100, 80], [2, 50, 32], [2, 50, 24], [4, 25, 9],
    // v5
    [1, 134, 108], [2, 67, 43], [2, 33, 15, 2, 34, 16], [2, 33, 11, 2, 34, 12],
    // v6
    [2, 86, 68], [4, 43, 27], [4, 43, 19], [4, 43, 15],
    // v7
    [2, 98, 78], [4, 49, 31], [2, 32, 14, 4, 33, 15], [4, 39, 13, 1, 40, 14],
    // v8
    [2, 121, 97], [2, 60, 38, 2, 61, 39], [4, 40, 18, 2, 41, 19], [4, 40, 14, 2, 41, 15],
    // v9
    [2, 146, 116], [3, 58, 36, 2, 59, 37], [4, 36, 16, 4, 37, 17], [4, 36, 12, 4, 37, 13],
    // v10
    [2, 86, 68, 2, 87, 69], [4, 69, 43, 1, 70, 44], [6, 43, 19, 2, 44, 20], [6, 43, 15, 2, 44, 16],
    // v11
    [4, 101, 81], [1, 80, 50, 4, 81, 51], [4, 50, 22, 4, 51, 23], [3, 36, 12, 8, 37, 13],
    // v12
    [2, 116, 92, 2, 117, 93], [6, 58, 36, 2, 59, 37], [4, 46, 20, 6, 47, 21], [7, 42, 14, 4, 43, 15],
    // v13
    [4, 133, 107], [8, 59, 37, 1, 60, 38], [8, 44, 20, 4, 45, 21], [12, 33, 11, 4, 34, 12],
    // v14
    [3, 145, 115, 1, 146, 116], [4, 64, 40, 5, 65, 41], [11, 36, 16, 5, 37, 17], [11, 36, 12, 5, 37, 13],
    // v15
    [5, 109, 87, 1, 110, 88], [5, 65, 41, 5, 66, 42], [5, 54, 24, 7, 55, 25], [11, 36, 12, 7, 37, 13]
  ];

  var ALIGN_POS = [
    [], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
    [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
    [6, 30, 54], [6, 32, 58], [6, 34, 62], [6, 26, 46, 66], [6, 26, 48, 70]
  ];

  // ISO format error level indicators: L=1(01), M=0(00), Q=3(11), H=2(10)
  var EC_LEVEL_MAP = { L: 0, M: 1, Q: 2, H: 3 };
  var EC_FORMAT_BITS = { L: 1, M: 0, Q: 3, H: 2 };

  function toUtf8Bytes(str) {
    if (typeof TextEncoder !== "undefined") {
      return Array.from(new TextEncoder().encode(str));
    }
    var utf8 = unescape(encodeURIComponent(str));
    var arr = [];
    for (var i = 0; i < utf8.length; i++) arr.push(utf8.charCodeAt(i));
    return arr;
  }

  function getRsSpec(version, ecLevel) {
    var row = RS_BLOCKS[(version - 1) * 4 + EC_LEVEL_MAP[ecLevel]];
    var blocks = [];
    for (var i = 0; i < row.length; i += 3) {
      var cnt = row[i], tot = row[i + 1], dat = row[i + 2];
      for (var k = 0; k < cnt; k++) blocks.push({ total: tot, data: dat });
    }
    return blocks;
  }

  function bchBitLen(d) {
    var digits = 0;
    while (d !== 0) { digits++; d >>>= 1; }
    return digits;
  }

  function calcBchFormat(data5) {
    var g = 0x537;
    var d = data5 << 10;
    while (bchBitLen(d) - bchBitLen(g) >= 0) {
      d ^= (g << (bchBitLen(d) - bchBitLen(g)));
    }
    return ((data5 << 10) | d) ^ 0x5412;
  }

  function calcBchVersion(ver) {
    var g = 0x1f25;
    var d = ver << 12;
    while (bchBitLen(d) - bchBitLen(g) >= 0) {
      d ^= (g << (bchBitLen(d) - bchBitLen(g)));
    }
    return (ver << 12) | d;
  }

  function buildQrDataCodewords(bytes, version, ecLevel) {
    var blocks = getRsSpec(version, ecLevel);
    var totalDataCap = 0;
    for (var i = 0; i < blocks.length; i++) totalDataCap += blocks[i].data;

    var bits = [];
    function pushBits(val, len) {
      for (var b = len - 1; b >= 0; b--) bits.push((val >>> b) & 1);
    }

    // Mode 0100 = 8-bit byte
    pushBits(4, 4);
    var countLen = version <= 9 ? 8 : 16;
    pushBits(bytes.length, countLen);
    for (var bi = 0; bi < bytes.length; bi++) pushBits(bytes[bi], 8);

    var maxBits = totalDataCap * 8;
    var termLen = Math.min(4, maxBits - bits.length);
    pushBits(0, termLen);
    while (bits.length % 8 !== 0) bits.push(0);

    var codewords = [];
    for (var k = 0; k < bits.length; k += 8) {
      var bVal = 0;
      for (var z = 0; z < 8; z++) bVal = (bVal << 1) | bits[k + z];
      codewords.push(bVal);
    }

    var padBytes = [0xec, 0x11];
    var pi = 0;
    while (codewords.length < totalDataCap) {
      codewords.push(padBytes[pi % 2]);
      pi += 1;
    }

    // Split into RS blocks & compute EC codewords
    var dcBlocks = [];
    var ecBlocks = [];
    var offset = 0;
    var maxData = 0, maxEc = 0;
    for (var bi2 = 0; bi2 < blocks.length; bi2++) {
      var blk = blocks[bi2];
      var dSlice = codewords.slice(offset, offset + blk.data);
      offset += blk.data;
      var ecCount = blk.total - blk.data;
      var eSlice = rsComputeEC(dSlice, ecCount);
      dcBlocks.push(dSlice);
      ecBlocks.push(eSlice);
      if (dSlice.length > maxData) maxData = dSlice.length;
      if (eSlice.length > maxEc) maxEc = eSlice.length;
    }

    var interleaved = [];
    for (var c = 0; c < maxData; c++) {
      for (var r = 0; r < dcBlocks.length; r++) {
        if (c < dcBlocks[r].length) interleaved.push(dcBlocks[r][c]);
      }
    }
    for (var c2 = 0; c2 < maxEc; c2++) {
      for (var r2 = 0; r2 < ecBlocks.length; r2++) {
        if (c2 < ecBlocks[r2].length) interleaved.push(ecBlocks[r2][c2]);
      }
    }
    return interleaved;
  }

  function applyMaskFn(maskId, r, c) {
    switch (maskId) {
      case 0: return ((r + c) % 2) === 0;
      case 1: return (r % 2) === 0;
      case 2: return (c % 3) === 0;
      case 3: return ((r + c) % 3) === 0;
      case 4: return ((Math.floor(r / 2) + Math.floor(c / 3)) % 2) === 0;
      case 5: return (((r * c) % 2) + ((r * c) % 3)) === 0;
      case 6: return ((((r * c) % 2) + ((r * c) % 3)) % 2) === 0;
      default: return ((((r + c) % 2) + ((r * c) % 3)) % 2) === 0;
    }
  }

  function computePenalty(mat) {
    var n = mat.length;
    var score = 0;
    // Rule 1: adjacent same-color modules in row/col (>=5)
    for (var r = 0; r < n; r++) {
      var run = 1;
      for (var c = 1; c < n; c++) {
        if (mat[r][c] === mat[r][c - 1]) {
          run++;
        } else {
          if (run >= 5) score += 3 + (run - 5);
          run = 1;
        }
      }
      if (run >= 5) score += 3 + (run - 5);
    }
    for (var c2 = 0; c2 < n; c2++) {
      var runC = 1;
      for (var r2 = 1; r2 < n; r2++) {
        if (mat[r2][c2] === mat[r2 - 1][c2]) {
          runC++;
        } else {
          if (runC >= 5) score += 3 + (runC - 5);
          runC = 1;
        }
      }
      if (runC >= 5) score += 3 + (runC - 5);
    }
    // Rule 2: 2x2 same-color blocks
    for (var r3 = 0; r3 < n - 1; r3++) {
      for (var c3 = 0; c3 < n - 1; c3++) {
        var v = mat[r3][c3];
        if (v === mat[r3][c3 + 1] && v === mat[r3 + 1][c3] && v === mat[r3 + 1][c3 + 1]) {
          score += 3;
        }
      }
    }
    // Rule 3: 1:1:3:1:1 pattern + 4 light modules either side
    function checkPat(line) {
      var pen = 0;
      for (var i = 0; i <= line.length - 11; i++) {
        if (line[i] && !line[i + 1] && line[i + 2] && line[i + 3] && line[i + 4] && !line[i + 5] && line[i + 6] && !line[i + 7] && !line[i + 8] && !line[i + 9] && !line[i + 10]) pen += 40;
        if (!line[i] && !line[i + 1] && !line[i + 2] && !line[i + 3] && line[i + 4] && !line[i + 5] && line[i + 6] && line[i + 7] && line[i + 8] && !line[i + 9] && line[i + 10]) pen += 40;
      }
      return pen;
    }
    for (var r4 = 0; r4 < n; r4++) score += checkPat(mat[r4]);
    for (var c4 = 0; c4 < n; c4++) {
      var col = [];
      for (var rk = 0; rk < n; rk++) col.push(mat[rk][c4]);
      score += checkPat(col);
    }
    // Rule 4: dark proportion deviation from 50%
    var dark = 0;
    for (var r5 = 0; r5 < n; r5++) {
      for (var c5 = 0; c5 < n; c5++) if (mat[r5][c5]) dark++;
    }
    var pct = (dark * 100) / (n * n);
    var prev5 = Math.floor(pct / 5) * 5;
    var next5 = prev5 + 5;
    score += Math.min(Math.abs(prev5 - 50) / 5, Math.abs(next5 - 50) / 5) * 10;
    return score;
  }

  function buildQrMatrixForMask(version, ecLevel, codewords, maskId) {
    var size = 17 + version * 4;
    var mod = Array.from({ length: size }, function () { return new Array(size).fill(null); });

    function setFinder(r0, c0) {
      for (var r = -1; r <= 7; r++) {
        for (var c = -1; c <= 7; c++) {
          var rr = r0 + r, cc = c0 + c;
          if (rr < 0 || rr >= size || cc < 0 || cc >= size) continue;
          var inOuter = r >= 0 && r <= 6 && c >= 0 && c <= 6 && (r === 0 || r === 6 || c === 0 || c === 6);
          var inCenter = r >= 2 && r <= 4 && c >= 2 && c <= 4;
          mod[rr][cc] = inOuter || inCenter;
        }
      }
    }
    setFinder(0, 0);
    setFinder(0, size - 7);
    setFinder(size - 7, 0);

    // Alignment patterns
    var pos = ALIGN_POS[version];
    for (var i = 0; i < pos.length; i++) {
      for (var j = 0; j < pos.length; j++) {
        var ar = pos[i], ac = pos[j];
        if (mod[ar][ac] !== null) continue;
        for (var dr = -2; dr <= 2; dr++) {
          for (var dc = -2; dc <= 2; dc++) {
            mod[ar + dr][ac + dc] = (Math.abs(dr) === 2 || Math.abs(dc) === 2 || (dr === 0 && dc === 0));
          }
        }
      }
    }

    // Timing patterns
    for (var t = 8; t < size - 8; t++) {
      if (mod[6][t] === null) mod[6][t] = (t % 2 === 0);
      if (mod[t][6] === null) mod[t][6] = (t % 2 === 0);
    }

    // Dark module
    mod[size - 8][8] = true;

    // Format info bits
    var fmt = calcBchFormat((EC_FORMAT_BITS[ecLevel] << 3) | maskId);
    for (var fi = 0; fi < 15; fi++) {
      var bit = ((fmt >>> fi) & 1) === 1;
      if (fi < 6) mod[fi][8] = bit;
      else if (fi < 8) mod[fi + 1][8] = bit;
      else mod[size - 15 + fi][8] = bit;

      if (fi < 8) mod[8][size - 1 - fi] = bit;
      else if (fi < 9) mod[8][15 - fi] = bit;
      else mod[8][14 - fi] = bit;
    }

    // Version info for v >= 7
    if (version >= 7) {
      var vbits = calcBchVersion(version);
      for (var vi = 0; vi < 18; vi++) {
        var vb = ((vbits >>> vi) & 1) === 1;
        mod[Math.floor(vi / 3)][(vi % 3) + size - 11] = vb;
        mod[(vi % 3) + size - 11][Math.floor(vi / 3)] = vb;
      }
    }

    // Data mapping zig-zag
    var byteIdx = 0;
    var bitIdx = 7;
    var up = true;
    for (var col = size - 1; col > 0; col -= 2) {
      if (col === 6) col -= 1;
      for (var step = 0; step < size; step++) {
        var r = up ? (size - 1 - step) : step;
        for (var dc2 = 0; dc2 < 2; dc2++) {
          var cc = col - dc2;
          if (mod[r][cc] === null) {
            var dBit = false;
            if (byteIdx < codewords.length) {
              dBit = ((codewords[byteIdx] >>> bitIdx) & 1) === 1;
              bitIdx -= 1;
              if (bitIdx < 0) { byteIdx += 1; bitIdx = 7; }
            }
            if (applyMaskFn(maskId, r, cc)) dBit = !dBit;
            mod[r][cc] = dBit;
          }
        }
      }
      up = !up;
    }
    return mod;
  }

  function encodeQR(text, ecLevel) {
    var level = EC_LEVEL_MAP.hasOwnProperty(ecLevel) ? ecLevel : "M";
    var bytes = toUtf8Bytes(String(text || ""));
    if (bytes.length === 0) {
      return { ok: false, error: "الرجاء إدخال محتوى QR Code." };
    }

    var chosenVer = -1;
    for (var v = 1; v <= 15; v++) {
      var blocks = getRsSpec(v, level);
      var capBytes = 0;
      for (var i = 0; i < blocks.length; i++) capBytes += blocks[i].data;
      var headerBits = 4 + (v <= 9 ? 8 : 16);
      var maxPayloadBytes = Math.floor((capBytes * 8 - headerBits) / 8);
      if (bytes.length <= maxPayloadBytes) {
        chosenVer = v;
        break;
      }
    }
    if (chosenVer === -1) {
      return { ok: false, error: "النص أطول من سعة QR (جرّب مستوى تصحيح M أو تقصير النص)." };
    }

    var codewords = buildQrDataCodewords(bytes, chosenVer, level);
    var bestMask = 0;
    var bestMat = null;
    var bestPen = Infinity;
    for (var m = 0; m < 8; m++) {
      var mat = buildQrMatrixForMask(chosenVer, level, codewords, m);
      var pen = computePenalty(mat);
      if (pen < bestPen) {
        bestPen = pen;
        bestMat = mat;
        bestMask = m;
      }
    }

    return {
      ok: true,
      version: chosenVer,
      ecLevel: level,
      maskId: bestMask,
      size: bestMat.length,
      modules: bestMat
    };
  }

  function isFinderModule(r, c, size) {
    if (r < 7 && c < 7) return true;
    if (r < 7 && c >= size - 7) return true;
    if (r >= size - 7 && c < 7) return true;
    return false;
  }

  function pushFinderRects(rects, qz, modCount, unit) {
    var origins = [[0, 0], [modCount - 7, 0], [0, modCount - 7]];
    for (var i = 0; i < origins.length; i++) {
      var ox = qz + origins[i][0];
      var oy = qz + origins[i][1];
      // Outer 7x7 hollow ring using 4 non-overlapping rectangles
      rects.push({ x: +(ox * unit).toFixed(6), y: +(oy * unit).toFixed(6), w: +(7 * unit).toFixed(6), h: +unit.toFixed(6) });
      rects.push({ x: +(ox * unit).toFixed(6), y: +((oy + 6) * unit).toFixed(6), w: +(7 * unit).toFixed(6), h: +unit.toFixed(6) });
      rects.push({ x: +(ox * unit).toFixed(6), y: +((oy + 1) * unit).toFixed(6), w: +unit.toFixed(6), h: +(5 * unit).toFixed(6) });
      rects.push({ x: +((ox + 6) * unit).toFixed(6), y: +((oy + 1) * unit).toFixed(6), w: +unit.toFixed(6), h: +(5 * unit).toFixed(6) });
      // Inner 3x3 square
      rects.push({ x: +((ox + 2) * unit).toFixed(6), y: +((oy + 2) * unit).toFixed(6), w: +(3 * unit).toFixed(6), h: +(3 * unit).toFixed(6) });
    }
  }

  function buildQrVectorSpec(text, opts) {
    var o = opts || {};
    var dotStyle = o.dotStyle || "square";
    var logoCutout = Boolean(o.logoCutout);
    var centerIcon = o.centerIcon || null;
    var hasCutout = logoCutout || centerIcon === "play";
    var addWhiteBg = o.addWhiteBg !== false;
    var quietZone = o.quietZone !== undefined ? Number(o.quietZone) : (addWhiteBg ? 4 : 0);
    var ec = hasCutout ? "H" : (o.ecLevel || "M");

    var encoded = encodeQR(text, ec);
    if (!encoded.ok) return encoded;

    var size = encoded.size;
    var modules = encoded.modules.map(function (row) { return row.slice(); });
    var logoBox = null;
    var playBadge = null;
    var totalMods = size + 2 * quietZone;

    if (hasCutout) {
      // Clear ~20% centered safe region (well within Level H 30% error recovery)
      var cutMods = Math.max(3, Math.floor(size * 0.20));
      if (cutMods % 2 !== size % 2) cutMods -= 1;
      if (cutMods < 3) cutMods = 3;
      var cStart = Math.floor((size - cutMods) / 2);
      var cEnd = cStart + cutMods;
      for (var lr = cStart; lr < cEnd; lr++) {
        for (var lc = cStart; lc < cEnd; lc++) {
          modules[lr][lc] = false;
        }
      }
      if (logoCutout) {
        logoBox = {
          x: +((quietZone + cStart) / totalMods).toFixed(6),
          y: +((quietZone + cStart) / totalMods).toFixed(6),
          w: +(cutMods / totalMods).toFixed(6),
          h: +(cutMods / totalMods).toFixed(6)
        };
      }
      if (centerIcon === "play") {
        var playR = +((cutMods * 0.42) / totalMods).toFixed(6);
        playBadge = {
          cx: 0.5,
          cy: 0.5,
          r: playR,
          tri: [
            [+(0.5 - 0.24 * playR).toFixed(6), +(0.5 - 0.38 * playR).toFixed(6)],
            [+(0.5 + 0.44 * playR).toFixed(6), 0.5],
            [+(0.5 - 0.24 * playR).toFixed(6), +(0.5 + 0.38 * playR).toFixed(6)]
          ]
        };
      }
    }

    var unit = 1.0 / totalMods;
    var rects = [];
    var circles = [];
    var roundedRects = [];

    if (dotStyle === "square") {
      // Row run-length merge of dark modules for lightweight clean vector artwork
      for (var r = 0; r < size; r++) {
        var c = 0;
        while (c < size) {
          if (!modules[r][c]) { c++; continue; }
          var runStart = c;
          while (c < size && modules[r][c]) c++;
          rects.push({
            x: +((quietZone + runStart) * unit).toFixed(6),
            y: +((quietZone + r) * unit).toFixed(6),
            w: +((c - runStart) * unit).toFixed(6),
            h: +unit.toFixed(6)
          });
        }
      }
    } else {
      // Always keep finder frames crisp rectangles so every camera locks instantaneously
      pushFinderRects(rects, quietZone, size, unit);
      for (var r2 = 0; r2 < size; r2++) {
        for (var c2 = 0; c2 < size; c2++) {
          if (!modules[r2][c2] || isFinderModule(r2, c2, size)) continue;
          if (dotStyle === "dots") {
            circles.push({
              cx: +((quietZone + c2 + 0.5) * unit).toFixed(6),
              cy: +((quietZone + r2 + 0.5) * unit).toFixed(6),
              r: +(0.44 * unit).toFixed(6)
            });
          } else {
            roundedRects.push({
              x: +((quietZone + c2 + 0.05) * unit).toFixed(6),
              y: +((quietZone + r2 + 0.05) * unit).toFixed(6),
              w: +(0.90 * unit).toFixed(6),
              h: +(0.90 * unit).toFixed(6),
              rx: +(0.26 * unit).toFixed(6)
            });
          }
        }
      }
    }

    return {
      ok: true,
      version: encoded.version,
      ecLevel: encoded.ecLevel,
      size: size,
      totalModules: totalMods,
      dotStyle: dotStyle,
      addWhiteBg: addWhiteBg,
      rects: rects,
      circles: circles,
      roundedRects: roundedRects,
      logoBox: logoBox,
      playBadge: playBadge
    };
  }

  // ---------- Preset Payload Builders ----------

  function buildWhatsAppUrl(phone, message) {
    var digits = String(phone || "").replace(/\D+/g, "");
    if (!digits) return "";
    if (digits.indexOf("00") === 0) digits = digits.slice(2);
    var url = "https://wa.me/" + digits;
    var msg = String(message || "").trim();
    if (msg) url += "?text=" + encodeURIComponent(msg);
    return url;
  }

  function escapeWifiField(s) {
    return String(s || "").replace(/([\\;,:"])/g, "\\$1");
  }

  function buildWifiPayload(ssid, pass, auth) {
    var cleanSsid = escapeWifiField(String(ssid || "").trim());
    if (!cleanSsid) return "";
    var t = auth || "WPA";
    if (t === "nopass") return "WIFI:T:nopass;S:" + cleanSsid + ";;";
    return "WIFI:T:" + t + ";S:" + cleanSsid + ";P:" + escapeWifiField(pass || "") + ";;";
  }

  function buildVCardPayload(opts) {
    var o = opts || {};
    var name = String(o.name || "").trim();
    var phone = String(o.phone || "").trim();
    if (!name && !phone) return "";
    var lines = ["BEGIN:VCARD", "VERSION:3.0"];
    if (name) lines.push("FN:" + name);
    if (o.org && String(o.org).trim()) lines.push("ORG:" + String(o.org).trim());
    if (phone) lines.push("TEL;TYPE=CELL:" + phone);
    if (o.email && String(o.email).trim()) lines.push("EMAIL:" + String(o.email).trim());
    if (o.url && String(o.url).trim()) lines.push("URL:" + String(o.url).trim());
    lines.push("END:VCARD");
    return lines.join("\n");
  }

  function buildLocationUrl(input) {
    var s = String(input || "").trim();
    if (!s) return "";
    if (/^https?:\/\//i.test(s)) return s;
    return "https://maps.google.com/?q=" + encodeURIComponent(s);
  }

  function normalizeVideoUrl(rawLine) {
    var raw = String(rawLine || "").trim();
    if (!raw) return { ok: false, error: "الرابط فارغ." };

    var explicitLabel = "";
    var urlPart = raw;
    var pipeIdx = raw.indexOf("|");
    if (pipeIdx > 0) {
      var left = raw.slice(0, pipeIdx).trim();
      var right = raw.slice(pipeIdx + 1).trim();
      if (right && (/^https?:\/\//i.test(right) || /\.[a-z]{2,}/i.test(right))) {
        explicitLabel = left;
        urlPart = right;
      }
    }

    if (!/^https?:\/\//i.test(urlPart)) {
      if (/^[a-z0-9-]+(\.[a-z0-9-]+)+(\/.*)?$/i.test(urlPart)) {
        urlPart = "https://" + urlPart;
      } else {
        return { ok: false, error: "رابط الفيديو غير صالح: " + urlPart };
      }
    }
    if (!/^https?:\/\/\S+\.\S+$/i.test(urlPart)) {
      return { ok: false, error: "رابط الفيديو غير صالح: " + urlPart };
    }

    var cleanUrl = urlPart;
    // Normalize YouTube URLs to shortest scannable form https://youtu.be/<ID>
    var ytMatch = cleanUrl.match(/^https?:\/\/(?:www\.|m\.)?youtube\.com\/(?:watch\?(?:[^#]*&)?v=|shorts\/|embed\/)([A-Za-z0-9_-]{6,})/i)
      || cleanUrl.match(/^https?:\/\/youtu\.be\/([A-Za-z0-9_-]{6,})/i);
    if (ytMatch && ytMatch[1]) {
      cleanUrl = "https://youtu.be/" + ytMatch[1];
    } else {
      // Normalize Google Drive share links to clean canonical view URL
      var gdMatch = cleanUrl.match(/^https?:\/\/drive\.google\.com\/(?:file\/d\/|open\?(?:[^#]*&)?id=)([A-Za-z0-9_-]{10,})/i);
      if (gdMatch && gdMatch[1]) {
        cleanUrl = "https://drive.google.com/file/d/" + gdMatch[1] + "/view";
      }
    }

    var label = explicitLabel;
    if (!label) {
      if (/^https?:\/\/youtu\.be\//i.test(cleanUrl)) {
        label = "YouTube Video";
      } else if (/^https?:\/\/drive\.google\.com\//i.test(cleanUrl)) {
        label = "Google Drive Video";
      } else if (/tiktok\.com/i.test(cleanUrl)) {
        label = "TikTok Video";
      } else if (/instagram\.com/i.test(cleanUrl)) {
        label = "Instagram Video";
      } else {
        var noQuery = cleanUrl.split("?")[0].split("#")[0];
        var segs = noQuery.replace(/\/+$/, "").split("/");
        var lastSeg = segs.length > 3 ? segs[segs.length - 1] : "";
        if (lastSeg) {
          try { lastSeg = decodeURIComponent(lastSeg); } catch (eDec) {}
          lastSeg = lastSeg.replace(/\.(mp4|mov|m4v|webm|mkv|avi)$/i, "");
        }
        label = lastSeg ? lastSeg.slice(0, 32) : "فيديو";
      }
    }

    return { ok: true, url: cleanUrl, label: label };
  }

  // ---------- ISO Barcode Encoders (EAN-13, UPC-A, Code 128) ----------

  function toWesternDigits(input) {
    return String(input === null || input === undefined ? "" : input).replace(/[\u0660-\u0669\u06F0-\u06F9]/g, function (ch) {
      var code = ch.charCodeAt(0);
      if (code >= 0x0660 && code <= 0x0669) return String.fromCharCode(48 + (code - 0x0660));
      if (code >= 0x06F0 && code <= 0x06F9) return String.fromCharCode(48 + (code - 0x06F0));
      return ch;
    });
  }

  var EAN_L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"];
  var EAN_G = ["0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111"];
  var EAN_R = ["1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100"];
  var EAN_PARITY = [
    "LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG",
    "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"
  ];

  function bitsToBarRuns(bitEntries) {
    var bars = [];
    var i = 0;
    while (i < bitEntries.length) {
      if (!bitEntries[i].dark) { i++; continue; }
      var start = i;
      var tall = bitEntries[i].tall;
      while (i < bitEntries.length && bitEntries[i].dark && bitEntries[i].tall === tall) i++;
      bars.push({ x: start, w: i - start, tall: tall });
    }
    return bars;
  }

  function pushBitStr(arr, str, tall) {
    for (var i = 0; i < str.length; i++) {
      arr.push({ dark: str.charAt(i) === "1", tall: tall });
    }
  }

  function calcEanCheckDigit(digits12) {
    var sum = 0;
    for (var i = 0; i < 12; i++) {
      var d = parseInt(digits12.charAt(i), 10);
      sum += (i % 2 === 0) ? d : d * 3;
    }
    return (10 - (sum % 10)) % 10;
  }

  function encodeEAN13(input) {
    var raw = toWesternDigits(input).replace(/\s+/g, "");
    if (!/^\d{12,13}$/.test(raw)) {
      return { ok: false, error: "EAN-13 يتطلب 12 أو 13 رقماً فقط." };
    }
    var check = calcEanCheckDigit(raw.slice(0, 12));
    var code = raw.length === 12 ? (raw + String(check)) : raw;
    if (raw.length === 13 && parseInt(raw.charAt(12), 10) !== check) {
      return { ok: false, error: "رقم التحقق (آخر خانة) لـ EAN-13 غير صحيح (المفترض " + check + ")." };
    }

    var first = parseInt(code.charAt(0), 10);
    var parity = EAN_PARITY[first];
    var stream = [];
    pushBitStr(stream, "101", true); // Left guard
    for (var i = 1; i <= 6; i++) {
      var digL = parseInt(code.charAt(i), 10);
      pushBitStr(stream, parity.charAt(i - 1) === "L" ? EAN_L[digL] : EAN_G[digL], false);
    }
    pushBitStr(stream, "01010", true); // Center guard
    for (var j = 7; j <= 12; j++) {
      var digR = parseInt(code.charAt(j), 10);
      pushBitStr(stream, EAN_R[digR], false);
    }
    pushBitStr(stream, "101", true); // Right guard

    return {
      ok: true,
      format: "EAN13",
      code: code,
      totalModules: stream.length,
      bars: bitsToBarRuns(stream)
    };
  }

  function calcUpcCheckDigit(digits11) {
    var odd = 0, even = 0;
    for (var i = 0; i < 11; i++) {
      var d = parseInt(digits11.charAt(i), 10);
      if (i % 2 === 0) odd += d; else even += d;
    }
    return (10 - ((odd * 3 + even) % 10)) % 10;
  }

  function encodeUPCA(input) {
    var raw = toWesternDigits(input).replace(/\s+/g, "");
    if (!/^\d{11,12}$/.test(raw)) {
      return { ok: false, error: "UPC-A يتطلب 11 أو 12 رقماً فقط." };
    }
    var check = calcUpcCheckDigit(raw.slice(0, 11));
    var code = raw.length === 11 ? (raw + String(check)) : raw;
    if (raw.length === 12 && parseInt(raw.charAt(11), 10) !== check) {
      return { ok: false, error: "رقم التحقق لـ UPC-A غير صحيح (المفترض " + check + ")." };
    }

    var stream = [];
    pushBitStr(stream, "101", true);
    for (var i = 0; i < 6; i++) {
      pushBitStr(stream, EAN_L[parseInt(code.charAt(i), 10)], i === 0);
    }
    pushBitStr(stream, "01010", true);
    for (var j = 6; j < 12; j++) {
      pushBitStr(stream, EAN_R[parseInt(code.charAt(j), 10)], j === 11);
    }
    pushBitStr(stream, "101", true);

    return {
      ok: true,
      format: "UPCA",
      code: code,
      totalModules: stream.length,
      bars: bitsToBarRuns(stream)
    };
  }

  // Exact Code 128 patterns (indices 0..106) as 6-digit bar/space width strings (Stop 106 has 7 digits)
  var C128_PATTERNS = [
    "212222","222122","222221","121223","121322","131222","122213","122312","132212","221213",
    "221312","231212","112232","122132","122231","113222","123122","123221","223211","221132",
    "221231","213212","223112","312131","311222","321122","321221","312212","322112","322211",
    "212123","212321","232121","111323","131123","131321","112313","132113","132311","211313",
    "231113","231311","112133","112331","132131","113123","113321","133121","313121","211331",
    "231131","213113","213311","213131","311123","311321","331121","312113","312311","332111",
    "314111","221411","431111","111224","111422","121124","121421","141122","141221","112214",
    "112412","122114","122411","142112","142211","241211","221114","413111","241112","134111",
    "111242","121142","121241","114212","124112","124211","411212","421112","421211","212141",
    "214121","412121","111143","111341","131141","114113","114311","411113","411311","113141",
    "114131","311141","411131","211412","211214","211232","2331112"
  ];

  function encodeCode128(input) {
    var text = toWesternDigits(input).trim();
    if (!text) {
      return { ok: false, error: "الرجاء إدخال نص أو رقم الباركود." };
    }
    var values = [];
    for (var i = 0; i < text.length; i++) {
      var code = text.charCodeAt(i);
      if (code < 32 || code > 126) {
        return { ok: false, error: "Code 128 يدعم الحروف والأرقام الإنجليزية فقط." };
      }
      values.push(code - 32);
    }

    var startB = 104;
    var sum = startB;
    for (var j = 0; j < values.length; j++) {
      sum += values[j] * (j + 1);
    }
    var checkVal = sum % 103;
    var fullSymbols = [startB].concat(values, [checkVal, 106]);

    var bars = [];
    var xCursor = 0;
    for (var si = 0; si < fullSymbols.length; si++) {
      var pat = C128_PATTERNS[fullSymbols[si]];
      for (var pi = 0; pi < pat.length; pi++) {
        var widthMod = parseInt(pat.charAt(pi), 10);
        if (pi % 2 === 0) {
          bars.push({ x: xCursor, w: widthMod, tall: false });
        }
        xCursor += widthMod;
      }
    }

    return {
      ok: true,
      format: "CODE128",
      code: text,
      totalModules: xCursor,
      bars: bars
    };
  }

  function encodeBarcode(format, value) {
    if (format === "EAN13") return encodeEAN13(value);
    if (format === "UPCA") return encodeUPCA(value);
    return encodeCode128(value);
  }

  var api = {
    encodeQR: encodeQR,
    buildQrVectorSpec: buildQrVectorSpec,
    buildWhatsAppUrl: buildWhatsAppUrl,
    buildWifiPayload: buildWifiPayload,
    buildVCardPayload: buildVCardPayload,
    buildLocationUrl: buildLocationUrl,
    normalizeVideoUrl: normalizeVideoUrl,
    encodeEAN13: encodeEAN13,
    encodeUPCA: encodeUPCA,
    encodeCode128: encodeCode128,
    encodeBarcode: encodeBarcode,
    toWesternDigits: toWesternDigits,
    getRsSpec: getRsSpec
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  globalScope.QrBarcodeCore = api;
})(typeof window !== "undefined" ? window : globalThis);
