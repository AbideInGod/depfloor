// Runs depfloor in Pyodide. play.js starts this from a blob: URL, because such a worker is
// bound by the Content-Security-Policy of the page: it can only reach the hosts named there.
"use strict";

const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.5/full/";
const FILES = {
  "pyodide.js": "sha384-VR47TfKeAmT7vMej7bwOVg0tHTQLLGMSIpsXtFMCZG5OpKZSIXoSLtGY//qHcxc6",
  "pyodide.asm.js": "sha384-8mBRd9rjeP9blbPmWuCum2qq484+GPVFDSaebLOh+ryUrQZz9SJ4v2dh4STKX9Jo",
  "pyodide.asm.wasm": "sha384-8LoW84uYNGn2avpfQNVvzVXqylKrFwJgbBNJ87g6D5Ud+8bzAJzOV38jQkOpVBq7",
  "python_stdlib.zip": "sha384-qFTVfVvRHvt1V/9yXR9tJ0uAKF7men+qhxh13+YPQPYWYMAq4dKaaL6N+/DIo4gR",
  "pyodide-lock.json": "sha384-xDHcZeNLjl7+brzrlYDRbrxe3I9kROtVuWNljcqvsUtLl47M+jg2UGQ13S7KV5Xc",
  "packaging-26.2-py3-none-any.whl": "sha256-eg6ApN5nf++ieC6k00BjcIo6w9VEaSmPIs7cxMe+u0s=",
};

self.progress = (text) => postMessage({ progress: text });

// Every file of Pyodide has to be the one that was tested, also those that it loads itself.
const plainFetch = self.fetch.bind(self);
self.fetch = (address, options) => {
  const url = String(address.url || address);
  if (!url.startsWith(PYODIDE)) return plainFetch(address, options);
  const integrity = FILES[url.slice(PYODIDE.length)];
  if (!integrity) return Promise.reject(new Error(`unexpected file ${url}`));
  return plainFetch(url, { integrity, credentials: "omit" });
};

async function read(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`HTTP ${response.status} for ${url}`);
  return response.arrayBuffer();
}

async function script(name) {
  const type = "text/javascript";
  const url = URL.createObjectURL(new Blob([await read(PYODIDE + name)], { type }));
  importScripts(url);
  URL.revokeObjectURL(url);
}

async function start({ wheel, bridge }) {
  progress("Loading Python");
  await script("pyodide.js");
  await script("pyodide.asm.js");
  const python = await loadPyodide({ indexURL: PYODIDE });
  progress("Loading depfloor");
  python.unpackArchive(await read(`${PYODIDE}packaging-26.2-py3-none-any.whl`), "wheel");
  python.unpackArchive(await read(wheel), "wheel");
  python.runPython(new TextDecoder().decode(await read(bridge)));
  return python.globals.get("run");
}

let ready;
self.onmessage = async ({ data }) => {
  try {
    ready ??= start(data);
    const run = await ready;
    progress("Checking");
    const answer = run(data.language, data.codeName, data.code, data.manifestName, data.manifest);
    postMessage({ answer: JSON.parse(answer) });
  } catch (error) {
    postMessage({ failure: String(error && error.message ? error.message : error).slice(-600) });
  }
};
