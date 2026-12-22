"""Read go.mod and find the source files."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

from ..files import read_inside
from ..metadata import ProjectError
from ..pinned import PinnedDependency, PinnedProject

NOT_SOURCE = {"vendor", "testdata", "node_modules"}
IGNORE = re.compile(r"\bdepfloor:\s*ignore\b")
WORD = re.compile(r'"((?:[^"\\]|\\.)*)"|`([^`]*)`|["`].*|=>|[()\[\],]|[^\s()\[\],"`]+')


def is_ignored(line: str) -> bool:
    """Whether a comment in the line says so."""
    return bool(IGNORE.search(line.partition("//")[2]))


def directives(text: str) -> Iterator[tuple[list[str], str]]:
    """The words of each line of a go.mod, with ``require (`` applied, and its comment."""
    block = ""
    for line in text.splitlines():
        # An address such as https:// cannot be in there.
        code, slashes, comment = line.partition("//")
        words = [m[1] or m[2] or m[0] for m in WORD.finditer(code)]
        if block and words == [")"]:
            block = ""
        elif len(words) == 2 and words[1] == "(":
            block = words[0]
        elif words:
            yield ([block, *words] if block else words), slashes + comment


class GoProject(PinnedProject):
    module: str = ""
    excluded: frozenset[tuple[str, str]] = frozenset()
    sums: Mapping[tuple[str, str], frozenset[str]] = {}  # the hashes in go.sum


def load_project(root: Path) -> GoProject:
    path = root / "go.mod"
    try:
        text = read_inside(root, path.name).decode("utf-8-sig")
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc
    found: dict[str, str] = {}
    module, ignore, replaced = "", set(), set()
    excluded = set()
    for words, comment in directives(text):
        match words:
            case ["module", name]:
                module = name
            case ["require", name, version]:
                found[name] = version
                if is_ignored(comment):
                    ignore.add(name)
            case ["exclude", name, version]:
                excluded.add((name, version))
            case ["replace", name, *_]:
                replaced.add(name)
    if not module:
        raise ProjectError(f"{path} does not say what the module is called")
    project = GoProject(
        root,
        [PinnedDependency(n, v) for n, v in found.items() if n not in replaced],
        _sources(root),
        ignore,
        [(name, "go.mod replaces it") for name in sorted(replaced & found.keys())],
    )
    project.module = module
    project.excluded = frozenset(excluded)
    project.sums = _sums(root)
    return project


def _sums(root: Path) -> dict[tuple[str, str], frozenset[str]]:
    path = root / "go.sum"
    try:
        text = read_inside(root, path.name).decode("utf-8", "replace")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc
    found: dict[tuple[str, str], set[str]] = {}
    for line in text.splitlines():
        match line.split():
            # Go ignores the hashes that it does not know.
            case [name, version, value] if value.startswith("h1:"):
                found.setdefault((name, version), set()).add(value)
    return {key: frozenset(values) for key, values in found.items()}


def _sources(root: Path) -> list[Path]:
    files = []
    for folder, folders, names in os.walk(root):
        if "go.mod" in names and Path(folder) != root:
            folders.clear()  # A module of its own.
            continue
        folders[:] = [f for f in folders if f not in NOT_SOURCE and f[0] not in "._"]
        files += [
            Path(folder) / n
            for n in names
            if n.endswith(".go") and not n.endswith("_test.go") and n[0] not in "._"
        ]
    # A link could lead to a file that is not part of the project.
    top = root.resolve()
    return sorted(f for f in files if f.resolve().is_relative_to(top))
