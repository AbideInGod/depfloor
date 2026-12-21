# Changelog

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
