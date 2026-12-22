"""Find packages that the code imports, but that the project does not list."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .files import read_inside, read_source
from .usage import Usage

# Modules that some version of Python had, or that belong to its installation.
OF_PYTHON = sys.stdlib_module_names | {
    "asynchat", "asyncore", "distutils", "imp", "smtpd", "lib2to3", "cgi", "cgitb", "crypt",
    "aifc", "audioop", "chunk", "imghdr", "mailcap", "msilib", "nis", "nntplib", "ossaudiodev",
    "pipes", "sndhdr", "spwd", "sunau", "telnetlib", "uu", "xdrlib", "binhex", "formatter",
    "parser", "symbol", "macpath", "dummy_threading", "_bootlocale", "tomllib", "zoneinfo",
    "graphlib", "compression", "annotationlib", "concurrent", "_typeshed", "__main__", "test",
}  # fmt: skip
OF_NODE = {
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants",
    "crypto", "dgram", "diagnostics_channel", "dns", "domain", "events", "fs", "http", "http2",
    "https", "inspector", "module", "net", "os", "path", "perf_hooks", "process", "punycode",
    "querystring", "readline", "repl", "stream", "string_decoder", "sys", "timers", "tls",
    "trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
}  # fmt: skip
TESTS = {"tests", "test", "testing", "_tests", "docs", "examples", "benchmarks"}
SCRIPTS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
MAX_LOCK = 64 * 1024 * 1024


@dataclass
class Unlisted:
    name: str
    via: str  # a dependency that brings it, if that is known
    usages: list[Usage]


def _is_for_tests(path: Path, root: Path) -> bool:
    parts = path.relative_to(root).parts if path.is_relative_to(root) else path.parts
    name = parts[-1].lower()
    return (
        not TESTS.isdisjoint(p.lower() for p in parts[:-1])
        or name.startswith(("test_", "conftest"))
        or name.endswith("_test.py")
    )


def _is_here(name: str, path: Path, root: Path) -> bool:
    """Whether a file or directory of the project has the name, next to the file or above."""
    folder = path.parent
    while folder.is_relative_to(root):
        if any((folder / option).exists() for option in (name, f"{name}.py", f"{name}.pyi")):
            return True
        folder = folder.parent
    return False


def _has_own_list(path: Path) -> bool:
    """Whether the file is a script that says itself what it needs (PEP 723)."""
    try:
        return re.search(rb"^# /// script\s*$", read_source(path), re.MULTILINE) is not None
    except OSError:
        return False


def _is_alias(name: str, root: Path) -> bool:
    """Whether the name may stand for files of the project."""
    first = name.partition("/")[0]
    for folder in (root, root / "src", root / "app", root / "lib"):
        if any((folder / f"{first}{ending}").exists() for ending in ("", *SCRIPTS)):
            return True
    for file in (*root.glob("tsconfig*.json"), *root.glob("jsconfig*.json")):
        try:
            text = read_inside(root, file.name).decode("utf-8", "replace")
        except OSError:
            return True
        if f'"{name}"' in text or f'"{name}/' in text or f'"{first}/*' in text:
            return True
    return False


def python(
    by_module: Mapping[str, list[Usage]], known: set[str], root: Path, ignore: set[str]
) -> list[Unlisted]:
    """``known`` has the modules of all dependencies; do not call this if some are not known."""
    found = []
    for name, usages in sorted(by_module.items()):
        if name in known or name in OF_PYTHON or name in ignore:
            continue
        if any(u.guarded for u in usages):
            continue  # It works without.
        kept = [u for u in usages if not _is_for_tests(u.path, root) and not _has_own_list(u.path)]
        if kept and not any(_is_here(name, u.path, root) for u in kept):
            found.append(Unlisted(name, "", _first_of_each_file(kept)))
    return found


def javascript(
    by_package: Mapping[str, list[Usage]],
    manifest: Mapping[str, Any],
    manifests: Mapping[str, Mapping[str, Any]],
    root: Path,
    ignore: set[str],
) -> list[Unlisted]:
    """Only what surely comes with another package, as many names are aliases of a bundler.

    ``manifests`` has the package.json of dependencies.
    """
    candidates = {}
    for name, usages in by_package.items():
        if name in ignore or name in OF_NODE or name == manifest.get("name"):
            continue
        if name[:1] in "./#~" or ":" in name or any(u.guarded for u in usages):
            continue
        candidates[name] = usages
    if not candidates or not candidates.keys() - _listed(root, manifest):
        return []
    listed = _listed(root, manifest)
    brought = _in_lock(root)
    for owner, content in manifests.items():
        for name in _names(content, ("dependencies",)):
            brought.setdefault(name, owner)
    return [
        Unlisted(name, brought[name], _first_of_each_file(usages))
        for name, usages in sorted(candidates.items())
        if name in brought and name not in listed and not _is_alias(name, root)
    ]


def _names(content: Mapping[str, Any], sections: Iterable[str]) -> set[str]:
    return {
        str(name)
        for section in sections
        if isinstance(entries := content.get(section), dict)
        for name in entries
    }


def _listed(root: Path, manifest: Mapping[str, Any]) -> set[str]:
    """What this package.json has, or one above it in the same repository."""
    every = ("dependencies", "peerDependencies", "optionalDependencies", "devDependencies")
    found = _names(manifest, every)
    folder = root
    while not (folder / ".git").exists() and folder.parent != folder:
        folder = folder.parent
        if (folder / "package.json").is_file():
            try:
                content = json.loads(read_inside(folder, "package.json"))
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(content, dict):
                found |= _names(content, every)
    return found


def _in_lock(root: Path) -> dict[str, str]:
    """The packages in package-lock.json, and one that each comes with."""
    try:
        content = json.loads(read_inside(root, "package-lock.json", MAX_LOCK))
        packages = content["packages"].items()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}
    found: dict[str, str] = {}
    for path, item in packages:
        owner = str(path).rpartition("node_modules/")[2]
        if owner and owner != path and isinstance(item, dict):
            for name in _names(item, ("dependencies",)):
                found.setdefault(name, owner)
    return found


def _first_of_each_file(usages: list[Usage]) -> list[Usage]:
    first: dict[Path, Usage] = {}
    for usage in sorted(usages, key=lambda u: (u.path, u.line, u.column)):
        first.setdefault(usage.path, usage)
    return list(first.values())
