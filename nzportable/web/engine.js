// Starts the NZ:P engine (the Emscripten build in builds/<version>/) on a canvas.
//
// Game data is one deterministic .tar.gz per upstream data version. The hub serves .gz files with Content-Encoding,
// so fetch() hands over the plain tar, which is unpacked into the engine's in-memory file system. The tar is kept in
// IndexedDB under its hash, so the 110 MB download happens once per data version, not once per visit or per engine
// update. Files the engine writes (config.cfg and other settings) are saved to IndexedDB as well and put back on the
// next start, since the in-memory file system forgets everything when the page closes.

const DB_NAME = "nzportable";
const GAME_DIR = "/game";
const DATA_KEY = "data";
const USER_KEY = "user";

function openDB() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore(DATA_KEY);
      request.result.createObjectStore(USER_KEY);
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function idb(db, store, mode, run) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const request = run(tx.objectStore(store));
    tx.oncomplete = () => resolve(request && request.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

async function cachedData(db, sha) {
  if (!db) return null;
  try {
    const entry = await idb(db, DATA_KEY, "readonly", (s) => s.get(sha));
    return entry instanceof ArrayBuffer ? new Uint8Array(entry) : null;
  } catch (e) {
    console.warn("NZ:P: couldn't read the cached game data", e);
    return null;
  }
}

async function storeData(db, sha, bytes) {
  if (!db) return;
  try {
    // Only one data version is worth keeping: an older one is never asked for again
    await idb(db, DATA_KEY, "readwrite", (s) => {
      s.clear();
      return s.put(bytes.buffer, sha);
    });
  } catch (e) {
    // Out of quota, or a private window: the game still runs, it downloads again next time
    console.warn("NZ:P: couldn't cache the game data", e);
  }
}

async function download(url, expected, onProgress) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`Couldn't download the game data (${response.status})`);
  // The body arrives already unpacked from gzip, so its length is the tar's, which the manifest gives
  const bytes = new Uint8Array(expected);
  const reader = response.body.getReader();
  let at = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (at + value.length > bytes.length) throw new Error("The game data is bigger than expected");
    bytes.set(value, at);
    at += value.length;
    onProgress(at / expected);
  }
  if (at !== expected) throw new Error("The game data download was cut short");
  return bytes;
}

// The files in a ustar archive, as views into it (no copies)
function* tarEntries(bytes) {
  const text = (start, length) => {
    let end = start;
    while (end < start + length && bytes[end] !== 0) end++;
    return new TextDecoder().decode(bytes.subarray(start, end));
  };
  let at = 0;
  while (at + 512 <= bytes.length && bytes[at] !== 0) {
    const name = text(at, 100);
    const size = parseInt(text(at + 124, 12).trim() || "0", 8);
    const type = String.fromCharCode(bytes[at + 156] || 48);
    const prefix = text(at + 345, 155);
    const start = at + 512;
    if (type === "0" || type === "\0") {
      yield { path: prefix ? `${prefix}/${name}` : name, data: bytes.subarray(start, start + size) };
    }
    at = start + Math.ceil(size / 512) * 512;
  }
}

function writeTree(FS, root, entries) {
  const made = new Set();
  for (const { path, data } of entries) {
    if (path.startsWith("/") || path.split("/").includes("..")) continue;
    const full = `${root}/${path}`;
    const dir = full.slice(0, full.lastIndexOf("/"));
    if (!made.has(dir)) {
      FS.mkdirTree(dir);
      made.add(dir);
    }
    // canOwn lets the file system keep the view instead of copying 110 MB
    FS.writeFile(full, data, { canOwn: true });
  }
}

function walk(FS, dir, found = []) {
  for (const name of FS.readdir(dir)) {
    if (name === "." || name === "..") continue;
    const path = `${dir}/${name}`;
    const stat = FS.stat(path);
    if (FS.isDir(stat.mode)) walk(FS, path, found);
    else found.push({ path, mtime: stat.mtime.getTime() });
  }
  return found;
}

/**
 * Start the engine.
 * @param {object} o
 * @param {string} o.build      Folder holding nzportable.mjs and nzportable.wasm, ending in "/"
 * @param {object} o.data       { url, sha256, tar_size } from the build's manifest
 * @param {string} o.version    Shown on the main menu (nzp/version.txt)
 * @param {HTMLCanvasElement} o.canvas
 * @param {string[]} o.args     Engine arguments, like ["+connect", "127.0.0.1:27600"]
 * @param {object} [o.net]      The co-op bridge (net.js), or nothing for solo play
 * @param {(stage: string, fraction: number) => void} o.onProgress
 * @param {(code: number) => void} o.onExit
 */
export async function startEngine(o) {
  let db = null;
  try {
    db = await openDB();
  } catch (e) {
    console.warn("NZ:P: no IndexedDB, nothing will be cached", e);
  }

  o.onProgress("Loading game data", 0);
  let tar = await cachedData(db, o.data.sha256);
  if (!tar) {
    tar = await download(o.data.url, o.data.tar_size, (f) => o.onProgress("Downloading game data", f));
    o.onProgress("Saving game data", 1);
    await storeData(db, o.data.sha256, tar);
  }
  const saved = db ? (await idb(db, USER_KEY, "readonly", (s) => s.get("files")).catch(() => null)) || {} : {};

  o.onProgress("Starting the engine", 1);
  // Emscripten's SDL2 finds its canvas by the selector #canvas, for drawing size and every input event
  o.canvas.id = "canvas";
  // A path like "builds/<version>/" would read as a package name to import(): resolve it against the page first
  const build = new URL(o.build, document.baseURI).href;
  const { default: createNZP } = await import(`${build}nzportable.mjs`);
  let startedAt = 0;
  const module = await createNZP({
    canvas: o.canvas,
    nzpNet: o.net || null,
    locateFile: (name) => `${build}${name}`,
    print: (line) => console.log(line),
    printErr: (line) => console.warn(line),
    // Quit Game from the menu (0), or an engine error (Sys_Error exits with 1): see pre.js
    nzpOnQuit: (code) => o.onExit(code),
    onAbort: (what) => o.onExit(-1, what),
  });
  const { FS } = module;
  writeTree(FS, GAME_DIR, tarEntries(tar));
  writeTree(FS, GAME_DIR, Object.entries(saved).map(([path, data]) => ({ path, data })));
  FS.writeFile(`${GAME_DIR}/nzp/version.txt`, `${o.version}\n`);
  startedAt = Date.now();

  // Anything the engine wrote after it started is the player's: save it now and then, and when the page goes away
  let saving = false;
  async function saveUserFiles() {
    if (!db || saving) return;
    saving = true;
    try {
      const files = { ...saved };
      for (const { path, mtime } of walk(FS, GAME_DIR)) {
        if (mtime >= startedAt && !path.endsWith("/version.txt")) {
          files[path.slice(GAME_DIR.length + 1)] = FS.readFile(path);
        }
      }
      Object.assign(saved, files);
      await idb(db, USER_KEY, "readwrite", (s) => s.put(files, "files"));
    } catch (e) {
      console.warn("NZ:P: couldn't save settings", e);
    } finally {
      saving = false;
    }
  }
  const timer = setInterval(saveUserFiles, 15000);
  window.addEventListener("pagehide", () => {
    clearInterval(timer);
    saveUserFiles();
  });

  // SDL sees a canvas sized by CSS as sized from outside and leaves its pixels alone, so set them here. The window
  // is the CSS size; SDL's high-DPI support scales the drawing buffer to the screen's pixel density
  const width = Math.max(320, Math.round(o.canvas.clientWidth));
  const height = Math.max(240, Math.round(o.canvas.clientHeight));
  const density = Math.min(window.devicePixelRatio || 1, 2);
  o.canvas.width = Math.round(width * density);
  o.canvas.height = Math.round(height * density);
  module.callMain(["-basedir", GAME_DIR, "-width", String(width), "-height", String(height), ...o.args]);
  return {
    module,
    command: (text) => module.ccall("nzp_command", null, ["string"], [text]),
    connected: () => module._nzp_connected() === 1,
    save: saveUserFiles,
  };
}
