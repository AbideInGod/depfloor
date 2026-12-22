# Contributing

Bug reports are as valuable as code. The most useful one is a **false positive**:
depfloor reported a symbol that does exist in that release. Problems that it
missed are useful, too: there is a form for each.

## Setup

```console
$ uv sync
$ uv run pytest
$ uv run ruff check && uv run ruff format && uv run mypy
```

## How it works

| Module | Job |
| --- | --- |
| `metadata.py` | Finds the declared dependencies, wherever they are |
| `setup_py.py` | Reads a `setup.py` without running it |
| `project.py` | Combines the requirements and finds source files |
| `usage.py` | Lists the third-party symbols and keyword arguments the source uses |
| `index.py` | Lists and downloads releases |
| `api.py` | Answers "does this symbol exist in this release?" from the archive |
| `check.py` | Compares both ends of each range and searches for the boundary |
| `report.py` | Formats the result |
| `fix.py` | Raises lower bounds in the files that declare them |
| `javascript/semver.py` | npm's versions and ranges |
| `javascript/tokens.py` | Splits JavaScript and TypeScript into tokens |
| `javascript/usage.py` | Lists what the source imports from packages |
| `javascript/package.py`, `commonjs.py` | Answer "does this package export this name?" |
| `javascript/registry.py` | Lists and downloads npm releases |
| `javascript/holders.py` | Tells whether code can add to the exports of a module |
| `javascript/options.py` | Tells which options a function reads |
| `php/project.py`, `version.py` | Read `composer.json`, and Composer's versions and ranges |
| `php/tokens.py`, `names.py` | Split PHP into tokens, and resolve names in namespaces |
| `php/usage.py` | Lists the classes, functions and members the source uses |
| `php/declared.py`, `package.py` | Answer "does this package have this name?" |
| `php/registry.py` | Lists and downloads Composer packages |
| `php/check.py` | Tells which files handle several versions themselves |
| `rust/project.py`, `registry.py` | Read `Cargo.toml`, and download crates |
| `rust/usage.py`, `tokens.py` | List the paths the source uses from crates |
| `rust/crate.py` | Answers "does this crate have this path?" |
| `pinned.py` | Compares the version in use with newer ones, for Go, Java and C# |
| `golang/`, `java/`, `csharp/` | `project.py` reads the build files, `registry.py` downloads, `usage.py` lists what the source uses, and `module.py` or `package.py` answers "is it there?" |
| `java/classfile.py`, `csharp/metadata.py` | Read compiled classes, without loading them |
| `lolcode.py`, `whitespace.py`, `intercal.py`, `piet.py` | KTHXBYE |

## The one rule

`Package.state()`, `JsPackage.state()`, `PhpPackage.state()` and `Crate.state()` may answer
`UNKNOWN` whenever they like, but must never answer `MISSING` for something that exists. If a
change makes depfloor find more, run the benchmark for that language, which reads real releases
and compares:

```console
$ uv run python benchmarks/accuracy.py
$ uv run python benchmarks/javascript.py
$ uv run python benchmarks/rust.py
$ uv run --with tree-sitter --with tree-sitter-php python benchmarks/php.py
$ uv run --with tree-sitter --with tree-sitter-go python benchmarks/golang.py
```

No finding may be wrong. Try packages that are not in the lists, too: the rules were
written while looking at those that are.

## Good places to start

Each of these is a real gap:

- Classes built by `attrs`: work out their `__init__` keywords.
- Bundled CommonJS packages, whose exports are often uncertain (`-v` lists them as `missed`).
- npm and Cargo workspaces: check all packages at once.
- Poetry constraints with alternatives (`^1 || ^2`).
- Rust: compare the parameters of functions, not only their names.

Please open an issue before a large change, and add a test for every behaviour you change.
AI-assisted contributions are fine if you have understood and tested them yourself.
