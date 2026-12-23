// What does not need VS Code: finding the program, and reading its output.
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

const TOOL_VERSION = "0.11.0";
const WINDOWS = process.platform === "win32";

const MANIFESTS = [
  ...["pyproject.toml", "setup.py", "setup.cfg", "package.json", "composer.json", "Cargo.toml"],
  ...["go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "pubspec.yaml"],
  ...["Package.swift", "build.sbt", "deps.edn", "project.clj", "mix.exs", "rebar.config"],
  ...["Project.toml", "JuliaProject.toml", "conanfile.txt", "conanfile.py", "vcpkg.json"],
  ...["requirements.txt", "requirements.in", "Pipfile", "environment.yml", "pixi.toml"],
];
// Many projects have these files, but only what is said in them makes them projects for depfloor.
const SOMETIMES = {
  "CMakeLists.txt": /\bfind_package\s*\(\s*\w[\w-]*\s+\d|\bGIT_TAG\s/i,
  DESCRIPTION: /^Package:/m,
};
const PROJECT_FILE = /\.(csproj|gemspec|slnx?|rockspec|lols?|ws)$/i;
const RELEVANT =
  /\.(pyi?|ipynb|[cm]?[jt]sx?|php|rs|go|java|kt|rb|gemspec|dart|cs|csproj|props|slnx?|gradle|gradle\.kts|versions\.toml|lols?|ws|swift|sbt|scala|clj[cs]?|exs?|erl|hrl|jl|r|lua|rockspec|c|cc|cpp|cxx|h|hh|hpp|hxx|mm?|cmake|sh|bash)$/i;
const ALSO_RELEVANT = new Set([
  ...MANIFESTS,
  ...Object.keys(SOMETIMES),
  ...["gradle.properties", "NAMESPACE", "depfloor.toml"],
]);
const NOT_OURS = new Set(["node_modules", ".venv", "venv", ".git", "__pycache__"]);

function isFile(file) {
  try {
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function says(file, pattern) {
  try {
    const { size } = fs.statSync(file);
    return size < 5_000_000 && pattern.test(fs.readFileSync(file, "utf8"));
  } catch {
    return false;
  }
}

function hasProject(target) {
  if (isFile(target)) return PROJECT_FILE.test(target);
  if (MANIFESTS.some((name) => isFile(path.join(target, name)))) return true;
  if (Object.entries(SOMETIMES).some(([name, said]) => says(path.join(target, name), said))) {
    return true;
  }
  try {
    return fs.readdirSync(target).some((name) => PROJECT_FILE.test(name));
  } catch {
    return false;
  }
}

function isInside(file, folder) {
  const relative = path.relative(folder, file);
  return relative !== ".." && !relative.startsWith(".." + path.sep) && !path.isAbsolute(relative);
}

/** Whether saving this file can change the result for the project. */
function concerns(file, folder) {
  if (!isInside(file, folder)) return false;
  const parts = path.relative(folder, file).split(path.sep);
  if (parts.some((part) => NOT_OURS.has(part))) return false;
  return RELEVANT.test(file) || ALSO_RELEVANT.has(path.basename(file));
}

/** The full path of a program. Never one from the current directory, which may be the project. */
function findProgram(name, env = process.env, usual = usualFolders(env)) {
  const key = Object.keys(env).find((k) => k.toUpperCase() === "PATH");
  const folders = ((key && env[key]) || "").split(path.delimiter);
  const file = WINDOWS ? name + ".exe" : name;
  for (const folder of [...folders, ...usual]) {
    if (!path.isAbsolute(folder)) continue;
    const full = path.join(folder, file);
    if (!isFile(full)) continue;
    try {
      fs.accessSync(full, fs.constants.X_OK);
      return full;
    } catch {
      // Not a program.
    }
  }
  return undefined;
}

/** Where installers put uv: VS Code may have been started before PATH had it. */
function usualFolders(env) {
  const home = os.homedir();
  const folders = [path.join(home, ".local", "bin"), path.join(home, ".cargo", "bin")];
  if (WINDOWS) {
    if (env.LOCALAPPDATA) {
      folders.push(path.join(env.LOCALAPPDATA, "Microsoft", "WinGet", "Links"));
    }
  } else folders.push("/opt/homebrew/bin", "/usr/local/bin");
  return folders;
}

/** The program and its first arguments, or what is wrong. */
function findTool(settings, env = process.env, usual = undefined) {
  for (const [name, start] of [
    ["path", []],
    ["uvxPath", ["--python", ">=3.12", `depfloor@${TOOL_VERSION}`]],
  ]) {
    const file = settings[name];
    if (!file) continue;
    if (!path.isAbsolute(file) || !isFile(file)) {
      return { error: `The setting depfloor.${name} is not the full path of a file.` };
    }
    return { file, start };
  }
  const uvx = findProgram("uvx", env, usual);
  if (uvx) return { file: uvx, start: ["--python", ">=3.12", `depfloor@${TOOL_VERSION}`] };
  return { missing: true, error: "depfloor needs uv, which was not found on this computer." };
}

function some(versions) {
  const more = versions.length > 3 ? ` and ${versions.length - 3} more` : "";
  return versions.slice(0, 3).join(", ") + more;
}

/** Go, Java and C# projects name one version: there, a finding is about an upgrade. */
function isPinned(finding) {
  if (typeof finding.pinned === "boolean") return finding.pinned;
  return finding.usages.length > 0 && finding.usages.every((u) => /\.(go|java|cs)$/i.test(u.path));
}

/** The same sentence as _explain in depfloor's report.py. */
function explain(f) {
  if (f.kind === "undefined") {
    return (
      `${f.symbol} is not one of the ${f.declared} of ${f.package}; what it does depends on ` +
      `the interpreter; ${f.working_version} is similar`
    );
  }
  const where = `${f.package} ${f.broken_version}`;
  if (f.reason) {
    const why = isPinned(f) ? `you use ${f.working_version}` : `\`${f.declared}\` allows it`;
    const text = `${f.symbol} cannot be called like this in ${where}: ${f.reason}; ${why}`;
    return text + (f.boundary_version ? `; changed in ${f.boundary_version}` : "");
  }
  if (f.kind === "too-new") {
    const text = `${f.symbol} does not exist in ${where}, which \`${f.declared}\` allows`;
    if (f.boundary_version) return `${text}; added in ${f.boundary_version}`;
    return text + (f.floor_version ? `; added in ${f.floor_version} or earlier` : "");
  }
  if (f.kind === "gap") {
    return (
      `${f.symbol} does not exist in ${f.package} ${some(f.versions_between)}, ` +
      `which \`${f.declared}\` allows; older and newer releases have it`
    );
  }
  if (f.kind === "passing") {
    return (
      `${f.symbol} exists in ${f.package} ${some(f.versions_between)}, but neither in the ` +
      `oldest nor in the newest release that \`${f.declared}\` allows`
    );
  }
  const text = `${f.symbol} no longer exists in ${where}`;
  const why = isPinned(f)
    ? `; you use ${f.working_version}`
    : `, which \`${f.declared}\` allows`;
  return text + why + (f.boundary_version ? `; removed in ${f.boundary_version}` : "");
}

/** What works today, but may not for long: the same sentences as in _warned in report.py. */
function warnings(report) {
  const list = (name) => (Array.isArray(report[name]) ? report[name] : []);
  const old = list("deprecated").map((d) => ({
    text: `${d.symbol} is deprecated in ${d.package} ${d.version}${d.note ? `: ${d.note}` : ""}`,
    usages: d.usages,
    deprecated: true,
  }));
  const unlisted = list("unlisted").map((u) => ({
    text:
      `${u.name} is imported, but not in the list of dependencies` +
      (u.comes_with ? `; it is only there because ${u.comes_with} needs it` : ""),
    usages: u.usages,
    deprecated: false,
  }));
  return [...old, ...unlisted].filter((w) => Array.isArray(w.usages));
}

const COMMENTS = [
  [/\.(swift|scala|c|cc|cpp|cxx|h|hh|hpp|hxx)$/i, "//"],
  [/\.(exs?|jl|r)$/i, "#"],
  [/\.lua$/i, "--"],
  [/\.clj[cs]?$/i, ";"],
  [/\.[eh]rl$/i, "%"],
];

/** The comment that makes depfloor ignore a line, or undefined if it may break the code. */
function ignoreComment(file, line) {
  // The line may go on, or end inside of a text or another comment.
  if (/\\\s*$|"""|\'\'\'|`|<<|\/\*/.test(line)) return undefined;
  if (/\.(pyi?|rb)$/i.test(file)) return "  # depfloor: ignore";
  if (/\.([cm]?[jt]s|php|rs|go|java|kt|dart|cs)$/i.test(file)) return " // depfloor: ignore";
  const found = COMMENTS.find(([ending]) => ending.test(file));
  // In these, a text can go on in the next line.
  const isOpen = line.split('"').length % 2 === 0 || /\[=*\[/.test(line);
  return found && !isOpen ? `  ${found[1]} depfloor: ignore` : undefined;
}

/** The report, or undefined if the output is something else. */
function readReport(stdout) {
  let report;
  try {
    report = JSON.parse(stdout);
  } catch {
    return undefined;
  }
  const lists = ["findings", "checked", "skipped", "failed"];
  if (!report || lists.some((name) => !Array.isArray(report[name]))) return undefined;
  if (report.findings.some((f) => !f || !Array.isArray(f.usages))) return undefined;
  return report;
}

module.exports = {
  TOOL_VERSION,
  concerns,
  explain,
  findProgram,
  findTool,
  hasProject,
  ignoreComment,
  isFile,
  isInside,
  readReport,
  warnings,
};
