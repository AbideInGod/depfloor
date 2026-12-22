"""The languages that are read as text: how to recognize, load and check a project of each."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..check import Result
from ..metadata import ProjectError
from ..upgrade import Upgrade
from . import beam, clojure, cpp, engine, julia, lua, r, scala, swift


@dataclass(frozen=True)
class Language:
    load: Callable[[Path], Any]
    registry: Callable[..., Any]
    check: Callable[..., Result]
    is_project: Callable[[Path], bool]
    missing: str  # what a project without source code lacks
    has_ranges: bool = True  # or else each dependency has one version


def _has(*names: str) -> Callable[[Path], bool]:
    return lambda root: any((root / name).is_file() for name in names)


def _is_r(root: Path) -> bool:
    try:
        text = engine.read_manifest(root, r.MANIFEST) if (root / r.MANIFEST).is_file() else ""
    except ProjectError:
        return False
    return bool(re.search(r"^Package:", text, re.MULTILINE))


# An earlier one is taken for a directory that has several. C and C++ are last, as packages of
# other languages have parts in them.
LANGUAGES = {
    "swift": Language(
        swift.load_project, swift.SwiftRegistry, swift.check, _has(swift.MANIFEST),
        "no .swift files found in Sources",
    ),
    "elixir": Language(
        lambda root: beam.load_project(root, "elixir"), beam.HexRegistry, beam.check,
        _has("mix.exs"), "no .ex files found in lib",
    ),
    "erlang": Language(
        lambda root: beam.load_project(root, "erlang"), beam.HexRegistry, beam.check,
        _has("rebar.config"), "no .erl files found in src",
    ),
    "scala": Language(
        scala.load_project, scala.ScalaRegistry, scala.check, _has(scala.MANIFEST),
        "no .scala files found", has_ranges=False,
    ),
    "clojure": Language(
        clojure.load_project, clojure.ClojureRegistry, clojure.check, _has(*clojure.MANIFESTS),
        "no .clj or .cljc files found in src", has_ranges=False,
    ),
    "julia": Language(
        julia.load_project, julia.JuliaRegistry, julia.check, _has(*julia.MANIFESTS),
        "no .jl files found in src",
    ),
    "r": Language(r.load_project, r.RRegistry, r.check, _is_r, "no .R files found in R"),
    "lua": Language(
        lua.load_project, lua.RocksRegistry, lua.check, lambda root: any(root.glob("*.rockspec")),
        "no .lua files found",
    ),
    "cpp": Language(
        cpp.load_project, cpp.CppRegistry, cpp.check, cpp.is_project,
        "no source files of C or C++ found",
    ),
}  # fmt: skip


def languages_of(root: Path) -> list[str]:
    found = [name for name, language in LANGUAGES.items() if language.is_project(root)]
    # Parts of a package are often in C.
    return [name for name in found if name != "cpp"] or found


def check(
    language: Language,
    project: Any,
    url: str | None,
    locate: bool,
    between: bool,
    upgrade: Upgrade | None,
) -> Result:
    registry = language.registry(url) if url else language.registry()
    if language.has_ranges:
        return language.check(project, registry, locate, between, upgrade)
    registry.any_major = upgrade is not None
    return language.check(project, registry, locate, upgrade)
