# Changelog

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
