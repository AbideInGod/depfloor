// The playground. Text from packages is only ever set as textContent.
"use strict";
{
  const LANGUAGES = {
    python: {
      codeName: "src/app.py",
      manifestName: "pyproject.toml",
      hint: "A whole pyproject.toml, or one requirement on each line, such as anyio>=3.",
      code: "import anyio\n\n\nasync def read(path: str) -> str:\n    return await anyio.Path(path).read_text()\n",
      manifest: '[project]\nname = "example"\nversion = "1.0"\ndependencies = ["anyio>=3"]\n',
    },
    javascript: {
      codeName: "src/index.tsx",
      manifestName: "package.json",
      hint: "JavaScript or TypeScript, with or without JSX.",
      code: 'import { useId } from "react";\n\nexport const useFieldId = () => `field-${useId()}`;\n',
      manifest: '{\n  "name": "example",\n  "version": "1.0.0",\n  "peerDependencies": {\n    "react": ">=17.0.0"\n  }\n}\n',
    },
    go: {
      codeName: "main.go",
      manifestName: "go.mod",
      hint: "In Go, depfloor checks an upgrade to the newest release with the same import path.",
      code: 'package main\n\nimport (\n\t"os"\n\n\t"github.com/olekukonko/tablewriter"\n)\n\nfunc main() {\n\ttable := tablewriter.NewWriter(os.Stdout)\n\ttable.SetAlignment(tablewriter.ALIGN_LEFT)\n\ttable.Render()\n}\n',
      manifest: "module example.com/example\n\ngo 1.21\n\nrequire github.com/olekukonko/tablewriter v0.0.5\n",
    },
    csharp: {
      codeName: "Program.cs",
      manifestName: "app.csproj",
      hint: "In C#, depfloor checks an upgrade to the newest release of the same major version.",
      code: "using Discord;\n\npublic static class Errors\n{\n    public static bool IsWidgetDisabled(DiscordErrorCode code) =>\n        code == DiscordErrorCode.GuildWigitDisabled;\n}\n",
      manifest: '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n    <TargetFramework>net8.0</TargetFramework>\n  </PropertyGroup>\n  <ItemGroup>\n    <PackageReference Include="Discord.Net.Core" Version="3.0.0" />\n  </ItemGroup>\n</Project>\n',
    },
  };
  const MAX_INPUT = 200_000;
  const $ = (id) => document.getElementById(id);
  const form = $("play");
  const [code, manifest, status, result, stop, check] =
    ["code", "manifest", "status", "result", "stop", "check"].map($);
  const edited = {};
  let language = null;
  let worker = null;
  let busy = false;

  function element(tag, text, className) {
    const made = document.createElement(tag);
    if (text) made.textContent = text;
    if (className) made.className = className;
    return made;
  }

  function show(name) {
    if (language) edited[language] = [code.value, manifest.value];
    language = name;
    const chosen = LANGUAGES[name];
    [code.value, manifest.value] = edited[name] || [chosen.code, chosen.manifest];
    $("code-label").textContent = `Your code (${chosen.codeName})`;
    $("manifest-label").textContent = `Your dependencies (${chosen.manifestName})`;
    $("hint").textContent = chosen.hint;
    form.elements.language.value = name;
    result.replaceChildren();
  }

  function finish(text) {
    busy = false;
    stop.hidden = true;
    check.disabled = false;
    status.textContent = text;
  }

  function drop() {
    worker?.terminate();
    worker = null;
  }

  function goTo(line) {
    const lines = code.value.split("\n");
    const start = lines.slice(0, line - 1).join("\n").length + (line > 1 ? 1 : 0);
    code.focus();
    code.setSelectionRange(start, start + (lines[line - 1] || "").length);
  }

  function range(finding) {
    const drawing = element("div", "", "range");
    const isRemoved = finding.kind === "removed";
    const { boundary_version: boundary, broken_version: broken, working_version: works } = finding;
    const without = element("div", (isRemoved && boundary) || broken, "no");
    const having = element("div", (!isRemoved && boundary) || works);
    // The name can be there, but not take the arguments.
    const isCall = finding.symbol.endsWith(")");
    without.append(element("small", isCall ? "does not accept this" : "does not have it"));
    having.append(element("small", isCall ? "accepts this" : "has it"));
    drawing.append(...(isRemoved ? [having, without] : [without, having]));
    return drawing;
  }

  function render({ code: exit, error, text, data }) {
    const count = data ? data.findings.length : 0;
    const titles = ["No problems found", `${count} problem${count === 1 ? "" : "s"} found`];
    result.className = exit === 1 ? "found" : exit === 0 ? "clean" : "";
    result.replaceChildren(element("h2", titles[exit] || "The check is not complete, so this is not a pass"));
    if (error) result.append(element("p", error.replaceAll("/project/", "")));
    const blocks = text.split("\n\n");
    (data?.findings || []).forEach((finding, i) => {
      const item = element("div", "", "finding");
      item.append(element("h3", finding.symbol), element("p", blocks[i].split("\n")[0]), range(finding));
      for (const use of finding.usages) {
        const button = element("button", `line ${use.line}`, "where");
        button.type = "button";
        button.addEventListener("click", () => goTo(use.line));
        item.append(button);
      }
      result.append(item);
    });
    if (text) {
      const all = element("details");
      all.open = exit !== 1;
      all.append(element("summary", "What the command prints"), element("pre", text, "wrap"));
      result.append(all);
    }
  }

  async function run() {
    if (busy) return;
    if (code.value.length + manifest.value.length > MAX_INPUT) {
      status.textContent = "This is too long for the playground. Please run depfloor on your computer.";
      return;
    }
    busy = true;
    check.disabled = true;
    stop.hidden = false;
    result.replaceChildren();
    status.textContent = "Starting";
    const here = (path) => new URL(path, document.baseURI).href;
    try {
      if (!worker) {
        const response = await fetch("static/worker.js");
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const source = URL.createObjectURL(new Blob([await response.text()], { type: "text/javascript" }));
        if (!busy) return;
        const started = new Worker(source);
        worker = started;
        started.onerror = () => {
          if (worker !== started) return;
          drop();
          finish("The check stopped with an error, so there is no result.");
        };
        started.onmessage = ({ data }) => {
          if (worker !== started) return;
          if (data.progress) status.textContent = data.progress;
          if (data.answer) {
            render(data.answer);
            finish("Done");
          }
          if (data.failure) {
            drop();
            finish("The check could not run, so there is no result.");
            result.className = "";
            result.replaceChildren(element("pre", data.failure, "wrap"));
          }
        };
      }
      const { codeName, manifestName } = LANGUAGES[language];
      worker.postMessage({
        wheel: here(form.dataset.wheel), bridge: here("static/playground.py"),
        language, codeName, manifestName, code: code.value, manifest: manifest.value,
      });
    } catch (error) {
      drop();
      finish(`The playground could not start: ${error.message}`);
    }
  }

  // Links on the pages about packages lead to #try=python:anyio:Path:3.2.1
  function fromLink() {
    const match = /^#try=(python|javascript):((?:@[\w.-]+\/)?[\w.-]+):([A-Za-z_]\w*):([\w.+-]+)$/.exec(location.hash);
    if (!match) return false;
    const [, name, dependency, symbol, version] = match;
    show(name);
    if (name === "python") {
      code.value = `from ${dependency.replaceAll("-", "_")} import ${symbol}\n`;
      manifest.value = `${dependency}>=${version}\n`;
    } else {
      code.value = `import { ${symbol} } from "${dependency}";\n`;
      manifest.value = JSON.stringify({ name: "example", dependencies: { [dependency]: `>=${version}` } }, null, 2);
    }
    form.scrollIntoView();
    return true;
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run();
  });
  form.addEventListener("change", (event) => {
    if (event.target.name !== "language") return;
    if (busy) {
      drop();
      finish("Stopped");
    }
    show(event.target.value);
  });
  stop.addEventListener("click", () => {
    drop();
    finish("Stopped");
    check.focus();
  });
  window.addEventListener("hashchange", fromLink);
  form.hidden = false;
  if (!fromLink()) show("python");
}
