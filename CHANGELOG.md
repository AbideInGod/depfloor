# Changelog

## 0.11.0 (2026-12-22)

- `depfloor review --base REVISION` tells what the new versions in a branch break. The GitHub
  action writes it as a comment on pull requests, with `comment: true`.
- `depfloor safe` finds the newest version of each dependency that has everything you use.
- `depfloor security` lists known security holes, and the lowest version that fixes them
  without breaking your code.
- `depfloor migrate` changes Python code to the new names of what was renamed or moved.
- `depfloor snippet` looks for made-up packages, functions and parameters in Python, JavaScript
  and TypeScript, such as in code that an AI wrote.
- `depfloor age` checks that the oldest versions you allow have been out for long enough.
- `depfloor watch` checks again whenever a file changes.
- `depfloor view` shows the results on the whole screen, with the code of each place.
- Names what to use instead of a name that was removed, if the package says so or has a name
  that is almost the same.
- `--notes` shows what the release notes say about it.
- `--html FILE` writes a web page. `--sarif FILE` writes a file for GitHub's Security tab, and the
  action sends it there with `security-tab: true`.
- Reads Python projects that only have a `requirements.txt`, `Pipfile`, `environment.yml` or
  `pixi.toml`, the lock files of Pipenv, Pixi and Conda, and Jupyter notebooks.
- Reads the versions in `yarn.lock`, `pnpm-lock.yaml` and `bun.lock`.
- Warns about Python names that are in none of the allowed versions.
- Lines with addresses and files in a `requirements.txt` are skipped, and no longer stop the check.
- Fixed: names of React Native were called removed, as its files have types for Flow.
- `depfloor init` has the options `--comment` and `--security-tab`.
- AI assistants can use the new tools `check_code`, `find_safe_versions` and `check_security`.

## 0.10.0 (2026-12-22)

- Checks eleven more languages: Swift, C, C++, Scala, Clojure, Elixir, Erlang, R, Julia, Lua and
  Bash. The README says what it reads and checks in each.
- `depfloor.toml` has the settings `ignore`, `source` and `exclude` for these languages.
- `depfloor init --updates` also sets up Dependabot for Elixir, Swift and Julia.

## 0.9.0 (2026-12-22)

- `depfloor diff PACKAGE OLD NEW` lists everything that a Python, npm, Rust or Java package
  removed, changed and added between two versions.
- `depfloor diff` compares your own library with its last release, or with a tag of git, and
  says which version number the next release needs.
- `depfloor test` runs the tests of a Python project with the oldest and the newest versions
  that it allows, on as many versions of Python as you want. Only this command runs code.
- `depfloor init` writes a workflow for GitHub Actions, and can set up Dependabot.
- Warns about names that a Python, npm or Java package calls deprecated, and about packages that
  your code imports but that you do not list. `--strict` makes the check fail because of them.
- In JavaScript and TypeScript, checks methods of objects such as `client.send()` after
  `const client = new Client()`, for packages that come with type declarations.
- `--guards` shows code to paste that works with both the older and the newer versions.
- The GitHub action shows a table on the page of each run, and has the input `strict`.
- The programs that need no Python no longer wait for each other: if GitHub cannot build one,
  the others are still attached to the release.
- `depfloor upgrade --all` checks every project below a directory.
- The GitHub action has the inputs `upgrade` and `diff`.
- AI assistants can compare two versions, with the tool `compare_versions`.

## 0.8.0 (2026-12-22)

- `depfloor upgrade` tells what breaks if you upgrade a dependency: what your code uses that
  the newer release does not have. It starts from the version in your lock file.
- `depfloor when PACKAGE NAME` tells in which release something was added or removed.
- In Python, finds calls that a function no longer accepts, or does not accept yet: too many
  positional arguments, or a missing one that is required.
- Checks Dart and Flutter projects against the packages they use from pub.dev.
- Checks Ruby gems and applications against the gems they use.
- Checks the classes that Kotlin code imports.
- A website with a playground that runs depfloor in the browser, a guide, and the releases
  that added well-known names.
- `--all` checks every project with packages below a directory.
- `--baseline` only reports what is new since `--save-baseline`.
- `depfloor mcp` serves these to AI assistants, and there is a plugin for Claude Code.
- The GitHub action has the inputs `all`, `baseline` and `fix`, which opens a pull request that
  raises lower bounds.
- Downloads of Go modules and of packages from Maven and NuGet are compared with the hashes that
  are published for them.
- `--format github` shows findings at the right place if the project is not at the root of the
  repository.
- Is sure about more names in npm packages, such as `render` in React DOM 19.
- In the JSON output, findings have `reason`, `pinned` and `floor_version`.

## 0.7.1 (2026-12-22)

A security review of everything that depfloor reads. Nothing was found that executes code or
writes outside the cache, but please update if you check projects or packages that you do
not trust, such as pull requests.

- Small packages and projects that were made for it could use gigabytes of memory or take
  hours. There are limits now; what is beyond them counts as "not sure" or as an error.
- A link in a project, such as `setup.cfg`, could lead to a file elsewhere, and an error
  message could show a part of it. Such links are refused, and messages do not quote files.
- Sources in the settings of JavaScript, PHP, Rust, Java and C# projects must be inside of the
  project, as `../shared` could be anywhere.
- npm releases whose `integrity` cannot be used are refused instead of compared with SHA-1.
- Go modules from different proxies no longer share a place in the cache.
- Messages leave out a user name and password in the address of an index.
- Text from packages and projects can no longer look like a command to GitHub Actions.
- SECURITY.md says which downloads are compared with a published hash, and which are not.

## 0.7.0 (2026-12-22)

- PLEASE NOTE that it checks INTERCAL and Whitespace programs for features that are newer
  than the version they are for, and Piet programs for colours that are not Piet's.

## 0.6.1 (2026-12-22)

- In a directory without a project, names the directories below it that have one.
- The GitHub action has an input `language`.
- `--help` shows examples.

## 0.6.0 (2026-12-22)

- Checks Go, Java and C# projects for upgrades: whether what they use is still in the
  newest release of the same major version of each dependency.
- Refuses paths to other computers, such as `\\host\share`, in a project's settings, so that
  checking somebody else's project cannot make Windows sign in there.

## 0.5.0 (2026-12-21)

- Checks PHP projects: classes, functions, class constants, static methods and named
  arguments from Composer packages, against the releases that `composer.json` allows.
  `--fix` works there, too.

## 0.4.1 (2026-12-21)

- Says which names it is not sure about, instead of only "no problems found".
- Reads React 18 and other packages that have an extra build for server components.
- Neither suggests a lower bound nor lets `--fix` set one that skips a whole major version
  which may have the name, too.

## 0.4.0 (2026-12-21)

- Checks Rust projects: the paths they use from crates, against the releases that
  `Cargo.toml` allows. `--fix` works there, too.
- Follows Python objects to their methods: `client = httpx.Client()`, annotations, `with`,
  and attributes of `self`.
- `--between` also checks releases between the oldest and the newest.
- Checks the options that JavaScript functions are given, where that can be proven.
- Knows far more about CommonJS packages, and something about compiled Python modules.
- Star imports only bring what `__all__` lists, so that more of httpx and others is checked.

## 0.3.0 (2026-12-21)

- Checks JavaScript and TypeScript projects: what they import from npm packages, and
  whether the oldest and newest releases that `package.json` allows export it.
- `--fix` raises lower bounds in `pyproject.toml`, `setup.cfg`, `setup.py`, requirements
  files and `package.json`.
- Finds more: keywords of dataclasses, modules with a readable `__getattr__`, and more.
- Suggests a lower bound even if some releases in between cannot be read.
- Downloads less: dependencies that are only used behind guards are not fetched.
- Instructions for coding agents in `skills/depfloor`.
- Checks whether LOLCODE programs say HAI to the right version. KTHXBYE.

## 0.2.0 (2026-12-21)

- Reads dependencies from Poetry's own table, `setup.cfg`, and `setup.py` (without running it).
- Reads dynamic dependencies from setuptools requirement files and hatch metadata hooks.
- New setting `requirements`, for projects whose dependencies cannot be read otherwise.
- A GitHub Action.
- `pyproject.toml` is no longer required.
- Fewer false alarms: version checks stored in a variable are understood across files.

## 0.1.0 (2026-12-21)

First release.

- Reports symbols and keyword arguments that are missing at the oldest or the newest
  release allowed by each declared dependency range.
- Finds the release that added or removed each symbol and suggests a lower bound.
- Text, JSON and GitHub annotation output, and a pre-commit hook.
