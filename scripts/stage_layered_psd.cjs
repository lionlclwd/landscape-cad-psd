// Stage the complete editable stack off-host. Photoshop resolves the vector fills,
// typesets the native text and writes the authoritative composite in the next step.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const zlib = require('node:zlib');
const { Worker, isMainThread, parentPort, workerData } = require('node:worker_threads');

function resolveModule(name) {
  try {
    return require(name);
  } catch (_) {
    // Search standard local and workspace node_modules locations so callers
    // across any AI architecture do not have to set NODE_PATH manually.
  }
  const candidates = [];
  if (process.env.NODE_PATH) {
    for (const entry of process.env.NODE_PATH.split(path.delimiter)) {
      if (entry) candidates.push(entry);
    }
  }
  const skillRoot = path.resolve(__dirname, '..');
  candidates.push(
    path.join(skillRoot, 'node_modules'),
    path.resolve(skillRoot, '..', 'node_modules'),
    path.resolve(skillRoot, '..', '..', 'ps-production-lab', 'xincheng-production', 'node_modules'),
    path.resolve(process.cwd(), 'node_modules')
  );
  let cursor = skillRoot;
  for (let depth = 0; depth < 5; depth++) {
    const parent = path.dirname(cursor);
    if (parent === cursor) break;
    candidates.push(path.join(parent, 'node_modules'));
    cursor = parent;
  }
  for (const dir of candidates) {
    const target = path.join(dir, name);
    if (fs.existsSync(target)) {
      return require(target);
    }
  }
  throw new Error(`Cannot find module '${name}'. Install it in ${path.join(skillRoot, 'node_modules')} or set NODE_PATH.`);
}

// Native C++ zlib + tight scanline unfilter for 8-bit non-interlaced PNGs (color types 0, 2, 4, 6).
// Returns null for exotic PNGs so callers fall back seamlessly to pngjs.
function fastDecodePng(buf) {
  if (buf.length < 33 || buf[0] !== 0x89 || buf[1] !== 0x50 || buf[2] !== 0x4E || buf[3] !== 0x47) {
    return null;
  }
  let width = 0, height = 0, bitDepth = 0, colorType = 0, interlace = 0;
  const idats = [];
  let offset = 8;
  while (offset + 12 <= buf.length) {
    const len = buf.readUInt32BE(offset);
    const type = buf.toString('ascii', offset + 4, offset + 8);
    const dataStart = offset + 8;
    const dataEnd = dataStart + len;
    if (dataEnd + 4 > buf.length) return null;
    if (type === 'IHDR') {
      width = buf.readUInt32BE(dataStart);
      height = buf.readUInt32BE(dataStart + 4);
      bitDepth = buf[dataStart + 8];
      colorType = buf[dataStart + 9];
      interlace = buf[dataStart + 12];
      if (bitDepth !== 8 || interlace !== 0 || (colorType !== 6 && colorType !== 2 && colorType !== 0 && colorType !== 4)) {
        return null;
      }
    } else if (type === 'IDAT') {
      idats.push(buf.subarray(dataStart, dataEnd));
    } else if (type === 'tRNS') {
      return null;
    } else if (type === 'IEND') {
      break;
    }
    offset = dataEnd + 4;
  }
  if (!width || !height || !idats.length) return null;
  const bpp = colorType === 6 ? 4 : colorType === 2 ? 3 : colorType === 4 ? 2 : 1;
  const stride = width * bpp;
  const raw = zlib.inflateSync(idats.length === 1 ? idats[0] : Buffer.concat(idats));
  if (raw.length < height * (stride + 1)) return null;
  const recon = new Uint8Array(height * stride);
  for (let y = 0; y < height; y++) {
    const srcOff = y * (stride + 1);
    const filter = raw[srcOff];
    const rowOff = y * stride;
    const prevOff = rowOff - stride;
    const inStart = srcOff + 1;
    if (filter === 0) {
      recon.set(raw.subarray(inStart, inStart + stride), rowOff);
    } else if (filter === 1) {
      for (let i = 0; i < bpp; i++) recon[rowOff + i] = raw[inStart + i];
      for (let i = bpp; i < stride; i++) recon[rowOff + i] = (raw[inStart + i] + recon[rowOff + i - bpp]) & 255;
    } else if (filter === 2) {
      if (y === 0) recon.set(raw.subarray(inStart, inStart + stride), rowOff);
      else for (let i = 0; i < stride; i++) recon[rowOff + i] = (raw[inStart + i] + recon[prevOff + i]) & 255;
    } else if (filter === 3) {
      if (y === 0) {
        for (let i = 0; i < bpp; i++) recon[rowOff + i] = raw[inStart + i];
        for (let i = bpp; i < stride; i++) recon[rowOff + i] = (raw[inStart + i] + (recon[rowOff + i - bpp] >> 1)) & 255;
      } else {
        for (let i = 0; i < bpp; i++) recon[rowOff + i] = (raw[inStart + i] + (recon[prevOff + i] >> 1)) & 255;
        for (let i = bpp; i < stride; i++) recon[rowOff + i] = (raw[inStart + i] + ((recon[rowOff + i - bpp] + recon[prevOff + i]) >> 1)) & 255;
      }
    } else if (filter === 4) {
      if (y === 0) {
        for (let i = 0; i < bpp; i++) recon[rowOff + i] = raw[inStart + i];
        for (let i = bpp; i < stride; i++) recon[rowOff + i] = (raw[inStart + i] + recon[rowOff + i - bpp]) & 255;
      } else {
        for (let i = 0; i < bpp; i++) recon[rowOff + i] = (raw[inStart + i] + recon[prevOff + i]) & 255;
        for (let i = bpp; i < stride; i++) {
          const a = recon[rowOff + i - bpp];
          const b = recon[prevOff + i];
          const c = recon[prevOff + i - bpp];
          const p = a + b - c;
          const pa = p >= a ? p - a : a - p;
          const pb = p >= b ? p - b : b - p;
          const pc = p >= c ? p - c : c - p;
          recon[rowOff + i] = (raw[inStart + i] + ((pa <= pb && pa <= pc) ? a : (pb <= pc ? b : c))) & 255;
        }
      }
    } else {
      return null;
    }
  }
  let data = recon;
  if (colorType !== 6) {
    data = new Uint8Array(width * height * 4);
    const n = width * height;
    if (colorType === 2) {
      for (let i = 0, s = 0, d = 0; i < n; i++, s += 3, d += 4) {
        data[d] = recon[s]; data[d + 1] = recon[s + 1]; data[d + 2] = recon[s + 2]; data[d + 3] = 255;
      }
    } else if (colorType === 0) {
      for (let i = 0, d = 0; i < n; i++, d += 4) {
        const v = recon[i]; data[d] = v; data[d + 1] = v; data[d + 2] = v; data[d + 3] = 255;
      }
    } else if (colorType === 4) {
      for (let i = 0, s = 0, d = 0; i < n; i++, s += 2, d += 4) {
        const v = recon[s]; data[d] = v; data[d + 1] = v; data[d + 2] = v; data[d + 3] = recon[s + 1];
      }
    }
  }
  return { width, height, data };
}

if (!isMainThread) {
  const results = [];
  const transfers = [];
  for (const filename of workerData.files) {
    const buf = fs.readFileSync(filename);
    const dec = fastDecodePng(buf);
    if (dec) {
      results.push([filename, dec.width, dec.height, dec.data.buffer]);
      transfers.push(dec.data.buffer);
    } else {
      results.push([filename, 0, 0, null]);
    }
  }
  parentPort.postMessage(results, transfers);
  return;
}

const { writePsdBuffer } = resolveModule('ag-psd');
let lazyPng = null;
function decodeWithFallback(filename) {
  const buf = fs.readFileSync(filename);
  const dec = fastDecodePng(buf);
  if (dec) return dec;
  if (!lazyPng) lazyPng = resolveModule('pngjs').PNG;
  return lazyPng.sync.read(buf);
}

async function decodeAllImages(job, base) {
  const unique = new Set();
  function collect(item) {
    if (item.children) {
      for (const child of item.children) collect(child);
      for (const curve of item.crown_curves || []) collect(curve);
    } else {
      if (item.file) unique.add(path.resolve(base, item.file));
      if (item.mask_file) unique.add(path.resolve(base, item.mask_file));
    }
  }
  for (const item of job.layers) collect(item);
  const files = [...unique];
  const assets = new Map();
  if (!files.length) return { assets, workers: 0, fallbackCount: 0 };

  const sized = files.map(f => [f, fs.statSync(f).size]).sort((a, b) => b[1] - a[1]);
  const totalBytes = sized.reduce((sum, [, sz]) => sum + sz, 0);
  const workerBudget = job.stage_workers ?? 8;
  if (!Number.isInteger(workerBudget) || workerBudget < 1) throw new Error('Invalid stage_workers');
  const maxThreads = Math.min(8, workerBudget, Math.max(1, os.availableParallelism ? os.availableParallelism() : os.cpus().length));
  // Avoid thread startup overhead on tiny staging jobs (e.g. brush path staging with 0-2 small files).
  if (files.length < 4 || totalBytes < 512 * 1024 || maxThreads <= 1) {
    for (const [f] of sized) assets.set(f, decodeWithFallback(f));
    return { assets, workers: 1, fallbackCount: 0 };
  }

  const nWorkers = Math.min(maxThreads, files.length);
  const buckets = Array.from({ length: nWorkers }, () => []);
  const loads = new Array(nWorkers).fill(0);
  for (const [f, sz] of sized) {
    let best = 0;
    for (let i = 1; i < nWorkers; i++) if (loads[i] < loads[best]) best = i;
    buckets[best].push(f);
    loads[best] += sz;
  }
  let fallbackCount = 0;
  await Promise.all(
    buckets.filter(b => b.length).map(bucket => new Promise((resolve, reject) => {
      const w = new Worker(__filename, { workerData: { files: bucket } });
      w.on('message', rows => {
        for (const [filename, width, height, ab] of rows) {
          if (ab) {
            assets.set(filename, { width, height, data: new Uint8Array(ab) });
          } else {
            fallbackCount++;
            assets.set(filename, decodeWithFallback(filename));
          }
        }
        resolve();
      });
      w.on('error', reject);
      w.on('exit', code => {
        if (code !== 0) reject(new Error(`PNG decode worker exited with code ${code}`));
      });
    }))
  );
  return { assets, workers: nWorkers, fallbackCount };
}

function stagedSections(data) {
  // ag-psd 34.2.5 pads the global saved-path names descriptor to 2 bytes.
  // Photoshop requires a 4-byte block here; its size depends on the path names.
  let section = 26;
  for (let i = 0; i < 2; i++) section += 4 + data.readUInt32BE(section);
  const length = data.readUInt32BE(section);
  const end = section + 4 + length;
  const globalMask = section + 8 + data.readUInt32BE(section + 4);
  const tag = globalMask + 4 + data.readUInt32BE(globalMask);
  if (tag + 12 > end || data.toString('ascii', tag, tag + 8) !== '8BIMpths') return [data];
  const descriptorLength = data.readUInt32BE(tag + 8);
  const pad = (4 - descriptorLength % 4) % 4;
  if (!pad || tag + 12 + descriptorLength !== end) return [data];
  data.writeUInt32BE(length + pad, section);
  data.writeUInt32BE(descriptorLength + pad, tag + 8);
  return [data.subarray(0, end), Buffer.alloc(pad), data.subarray(end)];
}

function bezier(points, open = false) {
  if (points.length < (open ? 2 : 3) || !points.every(p => p.length === 2 && p.every(Number.isFinite))) {
    throw new Error('Invalid path coordinates');
  }
  return { open, operation: 'exclude', fillRule: 'even-odd', knots: points.map(([x, y]) =>
    ({ linked: false, points: [x, y, x, y, x, y] })) };
}

function rgb(hex) {
  if (!/^[0-9a-f]{6}$/i.test(hex)) throw new Error(`Invalid color ${hex}`);
  const value = parseInt(hex, 16);
  return { r: value >> 16, g: (value >> 8) & 255, b: value & 255 };
}

function build(job, base, assets) {
  function layer(item) {
    const result = { name: item.name };
    if (item.blend_mode) result.blendMode = item.blend_mode;
    if (item.hidden) result.hidden = true;
    if (item.clip_to_below) result.clipping = true;
    if (item.native_shadow) result.effects = { dropShadow: [item.native_shadow] };
    // Crown PNGs already carry their painted opacity in the alpha channel.
    if (item.layer_opacity !== undefined) result.opacity = item.layer_opacity / 255;
    else if (item.opacity !== undefined && !item.master) result.opacity = item.opacity;
    if (item.children) {
      result.children = item.children.map(layer);
      for (const curve of item.crown_curves || []) result.children.push(layer(curve));
      result.opened = false;
    } else if (item.curve_midpoint !== undefined) {
      result.adjustment = { type: 'curves', channels: [[
        { input: 0, output: 0 }, { input: 128, output: item.curve_midpoint }, { input: 255, output: 255 }
      ]] };
    } else if (item.loops) {
      result.vectorFill = { type: 'color', color: rgb(item.color) };
      const paths = item.bezier_loops ? item.bezier_loops.map((ring, index) => {
        if (ring.length < 2 || !ring.every(k => k.length === 6 && k.every(Number.isFinite))) {
          throw new Error(`Invalid cubic outline on ${item.name}`);
        }
        return { open: Boolean(item.open_rings && item.open_rings[index]), operation: 'exclude', fillRule: 'even-odd', knots: ring.map(points => {
          const [ax, ay, x, y, bx, by] = points;
          const len = Math.hypot(x-ax, y-ay) * Math.hypot(bx-x, by-y);
          const linked = len > 0 && (x-ax)*(bx-x)+(y-ay)*(by-y) > (1-1e-8)*len;
          return { linked, points };
        }) };
      }) : item.loops.map(points => bezier(points));
      result.vectorMask = { paths };
      if (item.stroke_px !== undefined) {
        if (!(item.stroke_px > 0) || !Number.isFinite(item.stroke_px)) throw new Error('Invalid stroke on '+item.name);
        result.vectorStroke = {strokeEnabled:true, fillEnabled:false, lineWidth:{units:'Pixels',value:item.stroke_px},
          lineCapType:'round', lineJoinType:'round', lineAlignment:'center', opacity:1,
          content:{type:'color',color:rgb(item.color)}, resolution:job.dpi};
      }
    } else if (item.file) {
      const filename = path.resolve(base, item.file);
      if (!assets.has(filename)) assets.set(filename, decodeWithFallback(filename));
      result.imageData = assets.get(filename);
      result.left = item.left || 0;
      result.top = item.top || 0;
    } else {
      throw new Error(`Missing layer content: ${item.name}`);
    }
    if (item.mask_file) {
      const maskPath = path.resolve(base, item.mask_file);
      if (!assets.has(maskPath)) assets.set(maskPath, decodeWithFallback(maskPath));
      result.mask = { imageData: assets.get(maskPath), left: item.left || 0, top: item.top || 0, defaultColor: 0 };
    }
    return result;
  }
  const [width, height] = job.size;
  if (![width, height].every(n => Number.isInteger(n) && n > 0 && n <= 30000) || !(job.dpi > 0)) {
    throw new Error('Invalid PSD sheet size or resolution');
  }
  const resolution = { horizontalResolution: job.dpi, verticalResolution: job.dpi,
    horizontalResolutionUnit: 'PPI', verticalResolutionUnit: 'PPI', widthUnit: 'Centimeters', heightUnit: 'Centimeters' };
  const paths = (job.paths || []).map(p => ({ name: p.name, paths: p.lines.map((points, i) => {
    if (!p.curves) return bezier(points, true);
    const curve=p.curves[i];
    if (!curve || curve.knots.length < 2 || !curve.knots.every(k=>k.length===6 && k.every(Number.isFinite))) {
      throw new Error('Invalid saved curve on '+p.name);
    }
    return {open:!curve.closed, operation:'exclude', fillRule:'even-odd',
      knots:curve.knots.map(k=>({linked:false,points:k}))};
  }) }));
  return { width, height, children: job.layers.map(layer), imageResources: {
    ...(job.crown_global_angle !== undefined ? { globalAngle: job.crown_global_angle } : {}),
    resolutionInfo: resolution, iccProfile: fs.readFileSync(path.resolve(base, job.icc)),
    ...(paths.length ? { savedPaths: paths } : {}) } };
}

async function main() {
  const filename = path.resolve(process.argv[2]);
  const base = path.dirname(filename);
  const job = JSON.parse(fs.readFileSync(filename, 'utf8').replace(/^\uFEFF/, ''));
  const dest = path.resolve(base, job.stage);
  const started = performance.now();
  const decoded = await decodeAllImages(job, base);
  const decodeDone = performance.now();
  const data = writePsdBuffer(build(job, base, decoded.assets), { noBackground: true });
  const packDone = performance.now();
  const sections = stagedSections(data);
  const fd = fs.openSync(dest, 'wx');
  try {
    for (const section of sections) fs.writeFileSync(fd, section);
  } finally {
    fs.closeSync(fd);
  }
  const finished = performance.now();
  console.log(JSON.stringify({
    stage_bytes: sections.reduce((n, s) => n + s.length, 0),
    stage_seconds: (finished - started) / 1000,
    decode_seconds: (decodeDone - started) / 1000,
    pack_seconds: (packDone - decodeDone) / 1000,
    write_seconds: (finished - packDone) / 1000,
    decode_workers: decoded.workers,
    fallback_decodes: decoded.fallbackCount,
  }));
}

main().catch(err => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
