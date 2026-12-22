"use strict";

const { spawn } = require("child_process");
const path = require("path");
const vscode = require("vscode");
const tool = require("./depfloor");

const stopped = new WeakSet();
const fixes = new WeakMap(); // by problem: what the light bulb can do

/** On Windows, ending uvx alone would leave the Python that it started. */
function stop(child) {
  if (!child) return;
  stopped.add(child);
  if (process.platform !== "win32" || !child.pid) {
    child.kill();
    return;
  }
  const file = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "taskkill.exe");
  const options = { stdio: "ignore", windowsHide: true };
  spawn(file, ["/pid", String(child.pid), "/T", "/F"], options).on("error", () => child.kill());
}

const DELAY = 1500; // milliseconds after a save
const MAX_OUTPUT = 64 * 1024 * 1024;
const INSTALL = "https://docs.astral.sh/uv/getting-started/installation/";
const LANGUAGES = [
  ...["auto", "python", "javascript", "php", "rust", "go", "java", "csharp", "ruby", "dart"],
  ...["swift", "cpp", "scala", "clojure", "elixir", "erlang", "r", "julia", "lua", "shell"],
];

let output;
let diagnostics;
let status;
let askedForUv = false;
const folders = new Map(); // of the workspace, by URI

/** The checks of one folder: one program at a time. */
class Folder {
  constructor(folder) {
    this.root = folder.uri.fsPath;
    this.uri = folder.uri;
    this.waiting = new Set(); // projects to check next
    this.results = new Map(); // by project: { report, error }
    this.shown = new Map(); // by project: the URIs that have diagnostics
    this.timer = undefined;
    this.child = undefined;
    this.current = undefined;
    this.working = undefined; // a promise, while something runs
    this.fixing = false;
    this.closed = false;
  }

  settings() {
    return vscode.workspace.getConfiguration("depfloor", this.uri);
  }

  get automatic() {
    return this.settings().get("run") !== "manual";
  }

  projects() {
    const listed = this.settings().get("projects");
    const names = Array.isArray(listed) ? listed.filter((n) => typeof n === "string") : ["."];
    const paths = names.map((name) => path.resolve(this.root, name));
    return [...new Set(paths)].filter((p) => tool.isInside(p, this.root) && tool.hasProject(p));
  }

  saved(file) {
    if (!this.automatic) return;
    const base = (project) => (tool.isFile(project) ? path.dirname(project) : project);
    const found = this.projects().filter((p) => tool.concerns(file, base(p)));
    if (!found.length) return;
    found.forEach((project) => this.waiting.add(project));
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.start(), DELAY);
  }

  /** Check what is waiting. A check of the same project that is running is out of date. */
  start() {
    clearTimeout(this.timer);
    if (this.closed) return Promise.resolve();
    if (this.child && !this.fixing && this.waiting.has(this.current)) stop(this.child);
    this.working ??= this.work().finally(() => {
      this.working = undefined;
      showStatus();
    });
    return this.working;
  }

  check(projects) {
    projects.forEach((project) => this.waiting.add(project));
    return this.start();
  }

  async work() {
    while (this.waiting.size && !this.closed) {
      const [project] = this.waiting;
      this.waiting.delete(project);
      await this.run(project, false);
    }
  }

  async fix(project) {
    while (this.working) await this.working;
    if (this.closed) return undefined;
    this.fixing = true;
    let result;
    this.working = this.run(project, true)
      .then((value) => (result = value))
      .finally(() => {
        this.fixing = false;
        this.working = undefined;
        showStatus();
        if (this.waiting.size) this.start();
      });
    await this.working;
    return result;
  }

  /** The settings changed. */
  refresh() {
    const projects = this.projects();
    for (const project of new Set([...this.results.keys(), ...this.shown.keys()])) {
      if (projects.includes(project)) continue;
      this.results.delete(project);
      this.show(project, undefined);
    }
    if (this.automatic) this.check(projects);
  }

  cancel() {
    clearTimeout(this.timer);
    this.waiting.clear();
    if (this.child && !this.fixing) stop(this.child);
  }

  close() {
    this.closed = true;
    clearTimeout(this.timer);
    this.waiting.clear();
    stop(this.child);
    for (const project of [...this.shown.keys()]) this.show(project, undefined);
  }

  async run(project, fix) {
    const settings = this.settings();
    const found = tool.findTool({ path: settings.get("path"), uvxPath: settings.get("uvxPath") });
    if (found.error) {
      this.results.set(project, { error: found.error });
      output.appendLine(found.error);
      if (found.missing) askForUv();
      return this.results.get(project);
    }
    const language = settings.get("language");
    const args = [...found.start, "--format", "json"];
    if (LANGUAGES.includes(language)) args.push("--language", language);
    if (settings.get("between") === true) args.push("--between");
    if (fix) args.push("--fix");
    args.push("--", project);
    output.appendLine(`${fix ? "Raising the lower bounds of" : "Checking"} ${project}`);

    this.current = project;
    const ended = await this.execute(found.file, args);
    this.current = undefined;
    if (ended.stopped || this.closed) {
      output.appendLine("Stopped.");
      return { stopped: true };
    }
    const report = ended.error ? undefined : tool.readReport(ended.stdout);
    const said = ended.stderr.trim().replaceAll("\r\n", "\n");
    if (said) output.appendLine(said);
    const last = said.split("\n").pop();
    const error = report ? undefined : ended.error || last || `It ended with code ${ended.code}.`;
    const result = { report, error, code: ended.code, said };
    this.results.set(project, result);
    this.show(project, report);
    describe(result);
    return result;
  }

  /** No shell, and not in the directory of the project, whose files could change what runs. */
  execute(file, args) {
    return new Promise((resolve) => {
      const parts = { stdout: [], stderr: [] };
      let size = 0;
      let error;
      let child;
      const env = { ...process.env, PYTHONIOENCODING: "utf-8", NO_COLOR: "1" };
      try {
        child = spawn(file, args, {
          cwd: __dirname,
          env,
          shell: false,
          stdio: ["ignore", "pipe", "pipe"],
          windowsHide: true,
        });
      } catch (exc) {
        resolve({ error: `Cannot run ${file}: ${exc.message}`, stdout: "", stderr: "" });
        return;
      }
      this.child = child;
      showStatus();
      for (const name of ["stdout", "stderr"]) {
        child[name].on("data", (data) => {
          size += data.length;
          if (size <= MAX_OUTPUT) parts[name].push(data);
          else if (!error) {
            error = "The output is too large.";
            stop(child);
          }
        });
      }
      const end = (code) => {
        if (this.child === child) this.child = undefined;
        const text = (name) => Buffer.concat(parts[name]).toString("utf8");
        const wasStopped = stopped.has(child) && !error;
        resolve({ code, error, stopped: wasStopped, stdout: text("stdout"), stderr: text("stderr") });
      };
      child.on("error", (exc) => {
        error ??= `Cannot run ${file}: ${exc.message}`;
        end(null);
      });
      child.on("close", end);
    });
  }

  show(project, report) {
    const base = tool.isFile(project) ? path.dirname(project) : project;
    const files = new Map();
    const { Warning, Information, Hint } = vscode.DiagnosticSeverity;
    const all = (report?.findings ?? []).map((finding) => ({
      text: tool.explain(finding),
      usages: finding.usages,
      severity: Warning,
      code: finding.kind,
      guard: finding.guard,
      raises: finding.kind === "too-new" && finding.package in (report.suggested_floors ?? {}),
    }));
    for (const { text, usages, deprecated } of report ? tool.warnings(report) : []) {
      const code = deprecated ? "deprecated" : "unlisted";
      const tags = deprecated ? [vscode.DiagnosticTag.Deprecated] : undefined;
      all.push({ text, usages, code, tags, severity: deprecated ? Hint : Information });
    }
    for (const { text, usages, severity, code, tags, guard, raises } of all) {
      for (const usage of usages) {
        const uri = vscode.Uri.file(path.resolve(base, usage.path));
        const line = Math.max(0, (usage.line || 1) - 1);
        const column = Math.max(0, (usage.column || 1) - 1);
        // VS Code extends an empty range to the word that is there.
        const range = new vscode.Range(line, column, line, column);
        const problem = new vscode.Diagnostic(range, text, severity);
        if (tags) problem.tags = tags;
        problem.source = "depfloor";
        problem.code = code;
        fixes.set(problem, { guard, raises, project });
        const key = uri.toString();
        if (!files.has(key)) files.set(key, { uri, problems: [] });
        files.get(key).problems.push(problem);
      }
    }
    const before = this.shown.get(project) ?? new Map();
    if (files.size) this.shown.set(project, files);
    else this.shown.delete(project);
    // Projects may share files: put together what all of them say.
    for (const [key, { uri }] of [...before, ...files]) {
      const all = [];
      for (const folder of new Set([...folders.values(), this])) {
        for (const shown of folder.shown.values()) all.push(...(shown.get(key)?.problems ?? []));
      }
      diagnostics.set(uri, all);
    }
  }
}

/** What the light bulb offers. VS Code hands out copies of the problems, so compare them. */
function quickFixes(document, _range, context) {
  const key = document.uri.toString();
  const known = [...folders.values()].flatMap((folder) =>
    [...folder.shown.values()].flatMap((files) => files.get(key)?.problems ?? []),
  );
  const actions = [];
  const add = (title, problem, more) => {
    const action = new vscode.CodeAction(title, vscode.CodeActionKind.QuickFix);
    actions.push(Object.assign(action, { diagnostics: [problem], ...more }));
  };
  for (const problem of context.diagnostics) {
    if (problem.source !== "depfloor") continue;
    const same = known.find(
      (k) => k.message === problem.message && k.range.start.line === problem.range.start.line,
    );
    const { guard, raises, project } = (same && fixes.get(same)) ?? {};
    if (raises) {
      const command = { command: "depfloor.fix", title: "Raise", arguments: [project] };
      add("Raise the lower bound", problem, { command });
    }
    if (typeof guard === "string") {
      const command = { command: "depfloor.copy", title: "Copy", arguments: [guard] };
      add("Copy code that works with both versions", problem, { command });
    }
    const line = document.lineAt(problem.range.start.line);
    const comment = tool.ignoreComment(document.uri.fsPath, line.text);
    if (comment) {
      const edit = new vscode.WorkspaceEdit();
      edit.insert(document.uri, line.range.end, comment);
      add("Let depfloor ignore this line", problem, { edit });
    }
  }
  return actions;
}

async function copyCommand(text) {
  if (typeof text !== "string") return;
  await vscode.env.clipboard.writeText(text);
  vscode.window.showInformationMessage("depfloor: copied. Paste it, and adapt it to your code.");
}

function describe({ report, error }) {
  if (error) {
    output.appendLine(error);
    return;
  }
  for (const { name, reason } of report.skipped) output.appendLine(`skipped ${name}: ${reason}`);
  for (const { name, reason } of report.failed) output.appendLine(`failed ${name}: ${reason}`);
  const unsure = report.unsure?.length;
  if (unsure) output.appendLine(`not sure about ${unsure} of ${report.names} names`);
  for (const { text } of tool.warnings(report)) output.appendLine(`warning: ${text}`);
  const checked = report.checked.length;
  const what = `${checked} dependenc${checked === 1 ? "y" : "ies"} checked`;
  output.appendLine(`${count(report.findings.length)}; ${what}`);
}

function count(findings) {
  return findings ? `${findings} problem${findings === 1 ? "" : "s"} found` : "no problems found";
}

/** Never let a check that was not completed look like a pass. */
function summary() {
  const all = [...folders.values()].flatMap((folder) => [...folder.results.values()]);
  const findings = all.reduce((sum, r) => sum + (r.report?.findings.length ?? 0), 0);
  const errors = all.filter((r) => r.error);
  const incomplete = all.some((r) => r.report && (r.report.failed.length || r.code === 2));
  return { all, findings, errors, incomplete };
}

function showStatus() {
  if (!status) return;
  if ([...folders.values()].some((folder) => folder.working)) {
    status.text = "$(sync~spin) depfloor";
    status.tooltip = "Checking. The first time takes longer. Click to stop.";
    status.command = "depfloor.cancel";
    status.show();
    return;
  }
  const { all, findings, errors, incomplete } = summary();
  const projects = [...folders.values()].some((folder) => folder.projects().length);
  if (!all.length && !projects) {
    status.hide();
    return;
  }
  status.command = "depfloor.check";
  if (!all.length) {
    status.text = "depfloor";
    status.tooltip = "Not checked yet. Click to check.";
  } else if (errors.length) {
    status.text = "$(error) depfloor";
    status.tooltip = `${errors[0].error} Click to check again.`;
    status.command = "depfloor.output";
  } else {
    const note = incomplete ? "; some of it could not be checked" : "";
    const icon = findings ? `$(warning) depfloor: ${findings}` : "$(check) depfloor";
    status.text = !findings && incomplete ? "$(question) depfloor" : icon;
    status.tooltip = `${count(findings)}${note}. Click to check again.`;
    if (incomplete) status.command = "depfloor.output";
  }
  if (status.command === "depfloor.output") {
    status.tooltip = status.tooltip.replace("Click to check again.", "Click for details.");
  }
  status.show();
}

async function askForUv(again = false) {
  if (askedForUv && !again) return;
  askedForUv = true;
  const button = "How to install uv";
  const text = "depfloor needs uv, a free tool that runs Python programs. It was not found.";
  const answer = await vscode.window.showWarningMessage(text, button);
  if (answer === button) await vscode.env.openExternal(vscode.Uri.parse(INSTALL));
}

function allProjects() {
  return [...folders.values()].flatMap((f) => f.projects().map((project) => [f, project]));
}

async function showProblem(text) {
  const answer = await vscode.window.showErrorMessage(`depfloor: ${text}`, "Show output");
  if (answer) output.show();
}

async function checkCommand() {
  const projects = allProjects();
  if (!projects.length) {
    const text = "depfloor found no project here. If it is in another directory of this folder, set depfloor.projects.";
    vscode.window.showInformationMessage(text);
    return;
  }
  askedForUv = false;
  await Promise.all([...folders.values()].map((folder) => folder.check(folder.projects())));
  const { errors, findings, incomplete } = summary();
  if (errors.length) {
    if (!askedForUv) showProblem(errors[0].error);
  } else if (findings) {
    vscode.commands.executeCommand("workbench.actions.view.problems");
  } else if (incomplete) showProblem("some of it could not be checked");
}

async function pickProject() {
  const projects = allProjects();
  if (projects.length < 2) return projects[0];
  const items = projects.map(([folder, project]) => ({
    label: path.relative(path.dirname(folder.root), project),
    value: [folder, project],
  }));
  const options = { placeHolder: "Which project?" };
  return (await vscode.window.showQuickPick(items, options))?.value;
}

async function fixCommand(wanted) {
  const picked = allProjects().find(([, project]) => project === wanted) ?? (await pickProject());
  if (!picked) {
    if (!allProjects().length) vscode.window.showInformationMessage("depfloor found no project here.");
    return;
  }
  const [folder, project] = picked;
  askedForUv = false;
  folder.results.delete(project);
  await folder.check([project]);
  const before = folder.results.get(project);
  if (!before) return; // stopped
  if (before.error) {
    if (!askedForUv) showProblem(before.error);
    return;
  }
  const floors = Object.entries(before.report.suggested_floors ?? {});
  if (!floors.length) {
    vscode.window.showInformationMessage("depfloor: no lower bound needs to be raised.");
    return;
  }
  const base = tool.isFile(project) ? path.dirname(project) : project;
  const unsaved = () =>
    vscode.workspace.textDocuments.some((d) => d.isDirty && tool.isInside(d.uri.fsPath, base));
  const detail = floors.map(([name, version]) => `${name} ${version} or newer`).join("\n");
  const button = "Raise";
  const answer = await vscode.window.showWarningMessage(
    "Raise these lower bounds in the files that declare them?",
    { modal: true, detail: `${detail}\n\nLock files are not updated.` },
    button,
  );
  if (answer !== button) return;
  if (unsaved()) {
    vscode.window.showWarningMessage("depfloor: save the files of the project first.");
    return;
  }
  const after = await folder.fix(project);
  if (!after || after.stopped) return;
  if (after.error) {
    showProblem(after.error);
    return;
  }
  const lines = after.said.split("\n");
  const left = lines.filter((line) => line.startsWith("could not raise "));
  const fixed = lines.filter((line) => line.startsWith("fixed ")).length;
  if (left.length || !fixed) showProblem(left[0] ?? "nothing was changed");
  else {
    const text = `depfloor raised ${fixed} lower bound${fixed === 1 ? "" : "s"}. If you have a lock file, update it now.`;
    vscode.window.showInformationMessage(text);
  }
}

function openFolders() {
  const open = new Map();
  for (const folder of vscode.workspace.workspaceFolders ?? []) {
    if (folder.uri.scheme === "file") open.set(folder.uri.toString(), folder);
  }
  for (const [key, folder] of folders) {
    if (!open.has(key)) {
      folders.delete(key);
      folder.close();
    }
  }
  for (const [key, folder] of open) {
    if (folders.has(key)) continue;
    const added = new Folder(folder);
    folders.set(key, added);
    if (added.automatic) added.check(added.projects());
  }
  showStatus();
}

function activate(context) {
  output = vscode.window.createOutputChannel("depfloor");
  diagnostics = vscode.languages.createDiagnosticCollection("depfloor");
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left);
  status.name = "depfloor";
  context.subscriptions.push(
    output,
    diagnostics,
    status,
    vscode.commands.registerCommand("depfloor.check", checkCommand),
    vscode.commands.registerCommand("depfloor.fix", fixCommand),
    vscode.commands.registerCommand("depfloor.copy", copyCommand),
    vscode.languages.registerCodeActionsProvider(
      { scheme: "file" },
      { provideCodeActions: quickFixes },
      { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] },
    ),
    vscode.commands.registerCommand("depfloor.output", () => output.show()),
    vscode.commands.registerCommand("depfloor.cancel", () => {
      for (const folder of folders.values()) folder.cancel();
    }),
    vscode.workspace.onDidChangeWorkspaceFolders(openFolders),
    vscode.workspace.onDidChangeConfiguration((event) => {
      for (const folder of folders.values()) {
        if (event.affectsConfiguration("depfloor", folder.uri)) folder.refresh();
      }
      showStatus();
    }),
    vscode.workspace.onDidSaveTextDocument((document) => {
      if (document.uri.scheme !== "file") return;
      for (const folder of folders.values()) folder.saved(document.uri.fsPath);
    }),
  );
  openFolders();
}

function deactivate() {
  for (const folder of folders.values()) folder.close();
  folders.clear();
  status = undefined;
}

module.exports = { activate, deactivate };
