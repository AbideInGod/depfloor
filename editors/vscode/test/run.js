// Runs the extension with a stand-in for VS Code: node run.js FOLDER SETTINGS STEP...
// Steps are commands, such as depfloor.check, or save:FILE. Prints what a user would see as JSON.
"use strict";

const Module = require("module");
const path = require("path");
const { pathToFileURL } = require("url");

const [folder, settings, ...steps] = process.argv.slice(2);
const configured = JSON.parse(settings);
const declared = require("../package.json").contributes.configuration.properties;
const seen = { problems: {}, messages: [], output: [], status: undefined, runs: 0 };
const commands = new Map();
const savers = [];
let busy = false;

const uriOf = (file) => ({
  scheme: "file",
  fsPath: file,
  toString: () => pathToFileURL(file).href,
});
const nothing = { dispose() {} };
const message = (kind) => async (text, ...rest) => {
  seen.messages.push({ kind, text, detail: rest[0]?.detail });
  return rest.find((item) => typeof item === "string" && item === configured.answer);
};
const vscode = {
  Uri: { file: uriOf, parse: (text) => ({ toString: () => text }) },
  Range: class {
    constructor(line, column) {
      Object.assign(this, { line, column });
      Object.defineProperty(this, "start", { value: { line, column } });
    }
  },
  Diagnostic: class {
    constructor(range, text, severity) {
      Object.assign(this, { range, message: text, severity });
    }
  },
  DiagnosticSeverity: { Warning: 1, Information: 2, Hint: 3 },
  DiagnosticTag: { Deprecated: 2 },
  CodeActionKind: { QuickFix: "quickfix" },
  CodeAction: class {
    constructor(title) {
      this.title = title;
    }
  },
  WorkspaceEdit: class {
    insert(uri, position, text) {
      Object.assign(this, { file: uri.fsPath, position, text });
    }
  },
  StatusBarAlignment: { Left: 1 },
  env: {
    clipboard: { writeText: async (text) => (seen.copied = text) },
    openExternal: async (uri) => seen.messages.push({ kind: "link", text: String(uri) }),
  },
  window: {
    createOutputChannel: () => ({
      ...nothing,
      appendLine: (line) => {
        seen.output.push(line);
        if (/^(Checking|Raising) /.test(line)) seen.runs++;
      },
      show() {},
    }),
    createStatusBarItem: () => ({
      ...nothing,
      show() {
        busy = this.text.includes("spin");
        seen.status = `${this.text} | ${this.tooltip}`;
      },
      hide() {
        busy = false;
        seen.status = undefined;
      },
    }),
    showWarningMessage: message("warning"),
    showErrorMessage: message("error"),
    showInformationMessage: message("information"),
    showQuickPick: async (items) => items[0],
  },
  languages: {
    registerCodeActionsProvider: (_, provider) => ((seen.provider = provider), nothing),
    createDiagnosticCollection: () => ({
      ...nothing,
      set(uri, problems) {
        const name = path.relative(folder, uri.fsPath).replaceAll("\\", "/");
        if (problems.length) seen.problems[name] = problems;
        else delete seen.problems[name];
      },
    }),
  },
  commands: {
    registerCommand: (name, run) => (commands.set(name, run), nothing),
    executeCommand: async () => {},
  },
  workspace: {
    workspaceFolders: [{ uri: uriOf(folder) }],
    textDocuments: [],
    getConfiguration: () => ({
      get: (name) => configured[name] ?? declared[`depfloor.${name}`].default,
    }),
    onDidChangeWorkspaceFolders: () => nothing,
    onDidChangeConfiguration: () => nothing,
    onDidSaveTextDocument: (run) => (savers.push(run), nothing),
  },
};

const load = Module._load;
Module._load = (name, ...rest) => (name === "vscode" ? vscode : load(name, ...rest));

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function settle() {
  do await pause(50);
  while (busy);
}

async function main() {
  const extension = require("../extension.js");
  extension.activate({ subscriptions: [] });
  for (const step of steps) {
    if (step.startsWith("save:")) {
      savers.forEach((run) => run({ uri: uriOf(path.join(folder, step.slice(5))) }));
      await pause(10);
    } else if (step.startsWith("actions:")) {
      const name = step.slice(8);
      const uri = uriOf(path.join(folder, name));
      const document = { uri, lineAt: (line) => ({ text: "", range: { end: { line, column: 99 } } }) };
      // Copies, as in VS Code.
      const diagnostics = seen.problems[name].map((p) => ({ ...p }));
      seen.actions = seen.provider.provideCodeActions(document, undefined, { diagnostics });
    } else if (step.startsWith("do:")) {
      const { command } = seen.actions.find((a) => a.title.startsWith(step.slice(3)));
      await commands.get(command.command)(...command.arguments);
    } else if (step.startsWith("wait:")) await pause(Number(step.slice(5)));
    else if (step === "settle") await settle();
    else await commands.get(step)();
  }
  await settle();
  delete seen.provider;
  seen.commands = [...commands.keys()].sort();
  console.log(JSON.stringify(seen));
  extension.deactivate();
}

main();
