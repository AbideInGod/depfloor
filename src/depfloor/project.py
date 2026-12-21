"""Read a project's metadata and find its source files."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from itertools import product
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

PYTHON_MINORS = range(7, 31)
NOT_SOURCE = {
    "tests", "test", "testing", "docs", "doc", "examples", "example", "benchmarks",
    "scripts", "tools", "build", "dist", "node_modules", "venv", "env",
}  # fmt: skip


class ProjectError(Exception):
    """The project cannot be checked; the message is meant for the user."""


@dataclass
class Dependency:
    """One distribution and every specifier the project declares for it."""

    name: str
    specifiers: list[SpecifierSet]
    pythons: list[str]

    @property
    def has_floor(self) -> bool:
        return all(
            any(s.operator in (">=", ">", "==", "~=", "===") for s in spec)
            for spec in self.specifiers
        )

    def allowed(self, versions: Iterable[Version]) -> list[Version]:
        """The versions an installer could pick; prereleases only if it would, too."""
        known = list(versions)
        return sorted({v for spec in self.specifiers for v in spec.filter(known)})

    @property
    def declared(self) -> str:
        return " or ".join(str(s) or "(any version)" for s in self.specifiers)


@dataclass
class Project:
    root: Path
    name: str
    dependencies: list[Dependency]
    sources: list[Path]
    own_modules: set[str] = field(default_factory=set)
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProjectError(f"{where} must be a list of strings")
    return value


def _table(parent: dict[str, Any], key: str, where: str) -> dict[str, Any]:
    value = parent.get(key, {})
    if not isinstance(value, dict):
        raise ProjectError(f"{where}.{key} must be a table".lstrip("."))
    return value


def load_project(root: Path) -> Project:
    path = root / "pyproject.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProjectError(f"no pyproject.toml in {root}") from None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc

    meta = data.get("project")
    if not isinstance(meta, dict) or not isinstance(meta.get("name"), str):
        raise ProjectError(f"{path} has no [project] table with a name (PEP 621)")
    dynamic = _strings(meta.get("dynamic", []), "project.dynamic")
    if "dependencies" in dynamic:
        raise ProjectError("dependencies are dynamic; depfloor needs them in pyproject.toml")

    name = canonicalize_name(meta["name"])
    base = _strings(meta.get("dependencies", []), "project.dependencies")
    extras = [
        _strings(reqs, f"project.optional-dependencies.{extra}")
        for extra, reqs in _table(meta, "optional-dependencies", "project").items()
    ]
    config = _table(_table(data, "tool", ""), "depfloor", "tool")
    unknown = set(config) - {"ignore", "source", "exclude"}
    if unknown:
        raise ProjectError(f"unknown [tool.depfloor] keys: {', '.join(sorted(unknown))}")

    pythons = _pythons(str(meta.get("requires-python", "")))
    ignore = _strings(config.get("ignore", []), "tool.depfloor.ignore")
    deps, skipped = _dependencies(base, extras, name, pythons)
    exclude = _strings(config.get("exclude", []), "tool.depfloor.exclude")
    source = _strings(config.get("source", []), "tool.depfloor.source")
    sources, own_modules = find_sources(root, name, source, exclude)
    return Project(
        root=root,
        name=name,
        dependencies=deps,
        sources=sources,
        own_modules=own_modules,
        ignore=set(ignore),
        skipped=skipped,
    )


def _pythons(requires: str) -> list[str]:
    try:
        spec = SpecifierSet(requires)
    except InvalidSpecifier as exc:
        raise ProjectError(f"invalid requires-python: {exc}") from exc
    # The high patch number comes first so that ">=3.9.2" still includes 3.9.
    candidates = [[f"3.{m}.{patch}" for patch in (99, *range(50))] for m in PYTHON_MINORS]
    found = [next(filter(spec.contains, versions), None) for versions in candidates]
    pythons = [version for version in found if version]
    if not pythons:
        raise ProjectError(f"requires-python {requires!r} allows no known Python version")
    return pythons


def _environments(pythons: list[str], markers: str) -> Iterator[dict[str, str]]:
    machines = ["x86_64"]
    if "platform_machine" in markers:
        machines += ["aarch64", "arm64", "AMD64"]
    implementations = [("cpython", "CPython")]
    if "implementation" in markers:
        implementations.append(("pypy", "PyPy"))
    systems = [
        ("linux", "Linux", "posix"),
        ("darwin", "Darwin", "posix"),
        ("win32", "Windows", "nt"),
    ]
    for python, system, machine, implementation in product(
        pythons, systems, machines, implementations
    ):
        yield {
            "python_version": python.rsplit(".", 1)[0],
            "python_full_version": python,
            "sys_platform": system[0],
            "platform_system": system[1],
            "os_name": system[2],
            "platform_machine": machine,
            "implementation_name": implementation[0],
            "platform_python_implementation": implementation[1],
            "extra": "",
        }


def _dependencies(
    base: list[str], extras: list[list[str]], own_name: str, pythons: list[str]
) -> tuple[list[Dependency], list[tuple[str, str]]]:
    """Combine all requirements on one distribution the way an installer would."""
    skipped: list[tuple[str, str]] = []

    def parse(raw: list[str]) -> list[tuple[str, Requirement]]:
        parsed: list[tuple[str, Requirement]] = []
        for text in raw:
            try:
                requirement = Requirement(text)
            except InvalidRequirement as exc:
                raise ProjectError(f"invalid requirement {text!r}: {exc}") from exc
            name = canonicalize_name(requirement.name)
            if requirement.url:
                skipped.append((name, "direct URL requirement"))
            elif name != own_name:
                parsed.append((name, requirement))
        return parsed

    groups = [parse(base), *map(parse, extras)]
    markers = " ".join(str(r.marker) for group in groups for _, r in group if r.marker)
    found: dict[str, Dependency] = {}
    for environment in _environments(pythons, markers):
        required: dict[str, SpecifierSet] = {}
        for position, group in enumerate(groups):
            # An extra is installed on top of the base requirements.
            combined: dict[str, SpecifierSet] = {}
            for name, requirement in group:
                if requirement.marker and not requirement.marker.evaluate(environment):
                    continue
                known = combined.get(name, required.get(name, SpecifierSet()))
                combined[name] = known & requirement.specifier
            for name, spec in combined.items():
                dependency = found.setdefault(name, Dependency(name, [], []))
                if spec not in dependency.specifiers:
                    dependency.specifiers.append(spec)
                if environment["python_full_version"] not in dependency.pythons:
                    dependency.pythons.append(environment["python_full_version"])
            if position == 0:
                required = combined
    return list(found.values()), skipped


def _excluded(path: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(path, p) or path.startswith(p.rstrip("/") + "/") for p in patterns)


def find_sources(
    root: Path, name: str, configured: list[str], exclude: list[str]
) -> tuple[list[Path], set[str]]:
    """The source files, and the top-level modules that belong to the project itself."""
    if configured:
        bases = [root / c for c in configured]
        for base in bases:
            if not base.exists():
                raise ProjectError(f"tool.depfloor.source path does not exist: {base}")
    elif (root / "src").is_dir():
        bases = [root / "src"]
    else:
        module = re.sub(r"[-.]", "_", name)
        entries = [p for p in root.iterdir() if p.name.lower().replace("-", "_") == module]
        entries += [p for p in root.glob("*.py") if p.stem.lower() == module]
        bases = [p for p in entries if p.is_dir() or p.suffix == ".py"] or [
            p
            for p in root.iterdir()
            if (p / "__init__.py").is_file() and p.name.lower() not in NOT_SOURCE
        ]
    files = set()
    own = set()
    for base in bases:
        is_module = base.is_file() or (base / "__init__.py").is_file()
        for module_path in [base] if is_module else base.iterdir():
            if module_path.suffix == ".py" or (module_path / "__init__.py").is_file():
                own.add(module_path.stem)
        for file in [base] if base.is_file() else base.rglob("*.py"):
            hidden = any(part.startswith(".") for part in file.relative_to(base).parts)
            shown = file.relative_to(root) if file.is_relative_to(root) else file
            if not hidden and not _excluded(shown.as_posix(), exclude):
                files.add(file)
    return sorted(files), own
