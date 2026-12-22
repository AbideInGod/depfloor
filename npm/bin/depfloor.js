#!/usr/bin/env node
// Runs the Python program depfloor with uvx or pipx, whichever is there.
"use strict";

const { spawn } = require("child_process");
const fs = require("fs");
const path = require("path");
const { version } = require("../package.json");

const TOOLS = [
  // Without the uv settings of the project, which could name another source for the program.
  ["uvx", ["--no-config", "--python", ">=3.12", `depfloor@${version}`]],
  ["pipx", ["run", "--spec", `depfloor==${version}`, "depfloor"]],
];

const HELP = `depfloor is a Python program, and this npm package only starts it. It needs uv, a small
tool that gets Python programs and Python itself. Install uv, open a new terminal, and try again:

  Windows:       winget install --id=astral-sh.uv -e
  macOS:         brew install uv
  Linux, others: https://docs.astral.sh/uv/getting-started/installation/
`;

/** The full path of a program in PATH. Never one from the current directory, as on Windows. */
function find(name) {
  const file = process.platform === "win32" ? `${name}.exe` : name;
  for (const folder of (process.env.PATH || "").split(path.delimiter)) {
    if (!path.isAbsolute(folder)) continue;
    const full = path.join(folder, file);
    try {
      fs.accessSync(full, fs.constants.X_OK);
      if (fs.statSync(full).isFile()) return full;
    } catch {
      // Not here.
    }
  }
  return undefined;
}

function main() {
  for (const [name, start] of TOOLS) {
    const file = find(name);
    if (!file) continue;
    const child = spawn(file, [...start, ...process.argv.slice(2)], { stdio: "inherit" });
    // The terminal sends Ctrl+C to both: wait for the program to end by itself.
    process.on("SIGINT", () => {});
    for (const signal of ["SIGTERM", "SIGHUP"]) process.on(signal, () => child.kill(signal));
    child.on("error", (error) => {
      console.error(`depfloor: cannot run ${file}: ${error.message}`);
      process.exitCode = 2;
    });
    child.on("exit", (code, signal) => {
      if (signal) {
        process.removeAllListeners(signal);
        process.kill(process.pid, signal);
      } else process.exitCode = code;
    });
    return;
  }
  console.error(HELP);
  process.exitCode = 2; // As for every check that could not be done.
}

main();
