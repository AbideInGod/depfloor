"""Compare depfloor's answers about npm packages with what Node.js says.

For each package below, install an old and the newest release, let Node.js import both,
and ask depfloor about every name that either of them exports.

    uv run python benchmarks/javascript.py [-v]

This installs and RUNS third-party packages, in directories under .benchmark/.
Node.js comes from the nodejs-wheel package on PyPI.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WORK = Path(os.environ.get("DEPFLOOR_BENCHMARK_DIR", ".benchmark")).resolve() / "npm"

PACKAGES = """react@16.8.0 react-dom@16.8.0 react-router@6.0.0 react-router-dom@6.0.0 redux@4.0.0
@reduxjs/toolkit@1.3.0 react-redux@7.1.0 zustand@4.0.0 swr@1.0.0 @tanstack/react-query@4.0.0
axios@0.19.0 zod@3.0.0 yup@0.29.0 lodash@4.0.0 lodash-es@4.0.0 date-fns@2.0.0 dayjs@1.8.0
express@4.0.0 fastify@3.0.0 koa@2.0.0 commander@5.0.0 yargs@15.0.0 chalk@4.0.0 uuid@7.0.0
semver@6.0.0 vue@3.0.0 rxjs@6.0.0 immer@5.0.0 mobx@6.0.0 graphql@15.0.0 ws@7.0.0 undici@5.0.0
vite@3.0.0 rollup@2.0.0 esbuild@0.14.0 @babel/core@7.0.0 glob@7.0.0 fs-extra@8.0.0
formik@2.0.1 react-hook-form@7.0.0 jotai@1.0.0 valibot@0.20.0 hono@3.0.0 nanoid@3.0.0""".split()

SCRIPT = """
const name = process.argv[2], result = {};
const keys = (x) => {
  const found = new Set();
  if (x === null || !["object", "function"].includes(typeof x)) return [];
  for (const key in x) found.add(key);
  for (const key of Object.getOwnPropertyNames(x)) found.add(key);
  return [...found];
};
try { result.require = keys(require(name)); } catch (e) { result.requireError = String(e); }
import(name).then(
  (m) => {
    result.import = keys(m);
    result.default = keys(m.default);
    result.functions = typeof m.default === "function";
  },
  (e) => { result.importError = String(e); },
).then(() => { process.stdout.write("\\n" + JSON.stringify(result) + "\\n"); process.exit(0); });
"""


def node(*args: str, cwd: Path) -> str:
    command = ["uvx", "-q", "--from", "nodejs-wheel==24.*", *args]
    done = subprocess.run(command, cwd=cwd, capture_output=True, timeout=170, check=True)
    return done.stdout.decode("utf-8", "replace")


def truth(name: str, version: str) -> dict:
    folder = WORK / re.sub(r"\W+", "-", f"{name}-{version}")
    if not (folder / "ready").exists():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "package.json").write_text('{"private": true}', encoding="utf-8")
        major = 16 if name == "react-dom" and version.startswith("16.") else 18
        major = 19 if name == "react-dom" and version.startswith("19.") else major
        companions = [f"{r}@{major}" for r in ("react", "react-dom") if name not in ("react", r)]
        node("npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", "--legacy-peer-deps",
             f"{name}@{version}", *companions,
             cwd=folder)  # fmt: skip
        (folder / "ready").touch()
    (folder / "ask.cjs").write_text(SCRIPT, encoding="utf-8")
    return json.loads(node("node", "ask.cjs", name, cwd=folder).splitlines()[-1])


def evaluate(requirement: str) -> tuple[str, Counter, list[str]]:
    from depfloor.javascript.package import JsSymbol
    from depfloor.javascript.registry import Registry
    from depfloor.javascript.semver import SemVer

    name, _, old = requirement.rpartition("@")
    registry = Registry()
    releases, latest = registry.releases(name)
    floor = SemVer.parse(old)
    versions = [min(v for v in releases if v >= floor), latest or max(releases)]
    packages = [registry.package(releases[v]) for v in versions]
    try:
        truths = [truth(name, str(v)) for v in versions]
    except (subprocess.SubprocessError, ValueError) as exc:
        return f"{name}: {type(exc).__name__}", Counter({"not testable": 1}), []

    score: Counter = Counter()
    lines = []
    # Names that Node.js gives to every function and module.
    ignored = {"default", "module.exports", "__esModule", "length", "name", "prototype",
               "arguments", "caller"}  # fmt: skip
    has_default = ["default" in t.get("import", []) for t in truths]
    answers = [p.state(JsSymbol(name, "default")).value for p in packages]
    if "missing" in answers:
        actual = ["exists" if h else "missing" for h in has_default]
        kind = "confirmed" if answers == actual else "false"
        score[kind] += 1
        if kind == "false":
            lines.append(f"{kind}: {name} default import {answers}, really {actual}")
    # Without a default export, its members are not worth asking about.
    for of_default in (False, True) if all(has_default) else (False,):
        exists = [
            set(t.get("default", []))
            if of_default
            else {*t.get("import", []), *t.get("require", [])}
            for t in truths
        ]
        if any("import" not in t and "require" not in t for t in truths):
            score["not testable"] += 1
            continue
        for member in sorted((exists[0] | exists[1]) - ignored):
            if not re.fullmatch(r"[A-Za-z$][\w$]*", member):
                continue  # Not a name, or a private one.
            answers = [p.state(JsSymbol(name, member, of_default)).value for p in packages]
            actual = ["exists" if member in e else "missing" for e in exists]
            for answer, really in zip(answers, actual, strict=True):
                score["wrong answers" if answer not in ("unknown", really) else "answers"] += 1
            if {*answers} == {"exists", "missing"}:
                kind = "confirmed" if answers == actual else "false"
            else:
                kind = "missed" if actual[0] != actual[1] else "no change"
            score[kind] += 1
            if kind in ("false", "missed") or "unknown" not in answers and answers != actual:
                kind_of = "default" if of_default else "named"
                lines.append(f"{kind}: {name}.{member} ({kind_of}) {answers}, really {actual}")
    return f"{name} {versions[0]} -> {versions[1]}", score, lines


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    total: Counter = Counter()
    with ThreadPoolExecutor(6) as pool:
        for title, score, lines in pool.map(evaluate, PACKAGES):
            print(f"{title:44} {dict(score)}")
            total += score
            shown = lines if "-v" in sys.argv else [x for x in lines if x.startswith("false")]
            for line in shown[:6]:
                print(f"    {line}")
    print(f"\ntotal {dict(total)}")
    print(f"precision {total['confirmed'] / (total['confirmed'] + total['false']):.1%}")
    print(f"recall    {total['confirmed'] / (total['confirmed'] + total['missed']):.1%}")
    return 1 if total["false"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
