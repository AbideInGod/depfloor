"""Read a project's metadata and find its source files."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from itertools import product
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from . import notebook
from .metadata import (
    ProjectError,
    local,
    read_metadata,
    read_pyproject,
    strings,
    table,
    without_secrets,
)

PYTHON_MINORS = range(7, 31)
MAX_REQUIREMENTS = 20_000
MAX_FOLDERS = 20_000
MAX_DEPTH = 20
SUFFIXES = (".py", notebook.SUFFIX)
NOT_SOURCE = {
    "tests", "test", "testing", "docs", "doc", "examples", "example", "benchmarks",
    "scripts", "tools", "build", "dist", "node_modules", "venv", "env",
}  # fmt: skip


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
    is_conda: bool = False  # some of the dependencies are packages of Conda


def load_project(root: Path) -> Project:
    if not root.is_dir():
        raise ProjectError(f"{root} is not a directory")
    pyproject = read_pyproject(root)
    config = table(pyproject, "tool", "depfloor")
    unknown = set(config) - {"ignore", "source", "exclude", "requirements", "min-age-months"}
    if unknown:
        raise ProjectError(f"unknown [tool.depfloor] keys: {', '.join(sorted(unknown))}")
    ignore, source, exclude, requirements = (
        strings(config.get(key, []), f"tool.depfloor.{key}")
        for key in ("ignore", "source", "exclude", "requirements")
    )

    metadata = read_metadata(root, pyproject, requirements)
    name = canonicalize_name(metadata.name)
    pythons = _pythons(metadata.requires_python)
    dependencies, skipped = _dependencies(metadata.base, metadata.extras, name, pythons)
    if metadata.simple and not source:
        sources, own_modules = _every_source(root, exclude)
    else:
        sources, own_modules = find_sources(root, name, source, exclude)
    return Project(
        root=root,
        name=name,
        dependencies=dependencies,
        sources=sources,
        own_modules=own_modules,
        ignore=set(ignore),
        skipped=metadata.skipped + skipped,
        is_conda=metadata.is_conda,
    )


def load_dependencies(root: Path) -> tuple[list[Dependency], dict[str, str]]:
    """Only those, for a copy of a project without its code, and the text of the others."""
    pyproject = read_pyproject(root)
    listed = table(pyproject, "tool", "depfloor").get("requirements", [])
    metadata = read_metadata(root, pyproject, strings(listed, "tool.depfloor.requirements"))
    name = canonicalize_name(metadata.name)
    pythons = _pythons(metadata.requires_python)
    found, skipped = _dependencies(metadata.base, metadata.extras, name, pythons)
    others = dict(metadata.skipped + skipped)
    for text in dict.fromkeys(t for group in (metadata.base, *metadata.extras) for t in group):
        requirement = Requirement(text)
        if requirement.url:
            others[canonicalize_name(requirement.name)] = without_secrets(requirement.url)
    return found, others


def _pythons(requires: str) -> list[str]:
    try:
        specs = [SpecifierSet(alternative) for alternative in requires.split("||")]
    except InvalidSpecifier as exc:
        raise ProjectError(f"invalid requires-python: {exc}") from exc

    def allowed(version: str) -> bool:
        return any(spec.contains(version) for spec in specs)

    # The high patch number comes first so that ">=3.9.2" still includes 3.9.
    candidates = [[f"3.{m}.{patch}" for patch in (99, *range(50))] for m in PYTHON_MINORS]
    found = [next(filter(allowed, versions), None) for versions in candidates]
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

    groups = [parse(list(dict.fromkeys(group))) for group in (base, *extras)]
    if sum(map(len, groups)) > MAX_REQUIREMENTS:
        raise ProjectError(f"more than {MAX_REQUIREMENTS} requirements")
    markers = {str(r.marker): r.marker for group in groups for _, r in group if r.marker}
    # Many environments select the same requirements; combine those only once.
    selections: dict[frozenset[str], list[str]] = {}
    for environment in _environments(pythons, " ".join(markers)):
        active = frozenset(text for text, m in markers.items() if m.evaluate(environment))
        selections.setdefault(active, []).append(environment["python_full_version"])

    found: dict[str, Dependency] = {}
    for active, versions in selections.items():
        required: dict[str, SpecifierSet] = {}
        for position, group in enumerate(groups):
            # An extra is installed on top of the base requirements.
            combined: dict[str, SpecifierSet] = {}
            for name, requirement in group:
                if requirement.marker and str(requirement.marker) not in active:
                    continue
                known = combined.get(name, required.get(name, SpecifierSet()))
                combined[name] = known & requirement.specifier
            for name, spec in combined.items():
                dependency = found.setdefault(name, Dependency(name, [], []))
                if spec not in dependency.specifiers:
                    dependency.specifiers.append(spec)
                dependency.pythons += versions
            if position == 0:
                required = combined
    for dependency in found.values():
        used = set(dependency.pythons)
        dependency.pythons = [python for python in pythons if python in used]
    return list(found.values()), skipped


def _every_source(root: Path, exclude: list[str]) -> tuple[list[Path], set[str]]:
    """The code of a project that is no package, wherever it is, and its own modules."""
    files: list[Path] = []
    own: set[str] = set()
    waiting = [(root, 0)]
    seen = 0
    while waiting:
        folder, depth = waiting.pop()
        seen += 1
        if seen > MAX_FOLDERS:
            raise ProjectError(f"more than {MAX_FOLDERS} directories; set tool.depfloor.source")
        for path in sorted(folder.iterdir()):
            shown = path.relative_to(root).as_posix()
            # Links could lead anywhere, or in circles.
            if path.name[0] == "." or path.is_symlink() or path.is_junction():
                continue
            if excluded(shown, exclude):
                own.add(path.stem)
            elif path.is_dir():
                own.add(path.name)
                skip = NOT_SOURCE - {"scripts", "tools"} | {"site-packages", "__pycache__"}
                is_other = (path / "pyvenv.cfg").exists() or (path / "conda-meta").exists()
                if path.name.lower() not in skip and not is_other and depth < MAX_DEPTH:
                    waiting.append((path, depth + 1))
            elif path.suffix in SUFFIXES:
                own.add(path.stem)
                files.append(path)
    return sorted(files), own


def excluded(path: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(path, p) or path.startswith(p.rstrip("/") + "/") for p in patterns)


def find_sources(
    root: Path, name: str, configured: list[str], exclude: list[str]
) -> tuple[list[Path], set[str]]:
    """The source files, and the top-level modules that belong to the project itself."""
    if configured:
        bases = [root / local(c) for c in configured]
        for base in bases:
            is_outside = not base.resolve().is_relative_to(root.resolve())
            if is_outside and base.is_file() and base.suffix not in SUFFIXES:
                raise ProjectError(
                    f"tool.depfloor.source has a file outside of the project: {base}"
                )
            if not base.exists():
                raise ProjectError(f"tool.depfloor.source path does not exist: {base}")
    elif (root / "src").is_dir():
        bases = [root / "src"]
    else:
        module = re.sub(r"[-.]", "_", name)
        entries = [p for p in root.iterdir() if p.name.lower().replace("-", "_") == module]
        entries += [p for p in root.glob("*.py") if p.stem.lower() == module and module != "setup"]
        bases = [p for p in entries if p.is_dir() or p.suffix == ".py"] or [
            p
            for p in root.iterdir()
            if (p / "__init__.py").is_file() and p.name.lower() not in NOT_SOURCE
        ]
    files = set()
    own = set()
    for base in bases:
        # A link could lead to a file that belongs to neither.
        inside = (root.resolve(), base.resolve())
        is_module = base.is_file() or (base / "__init__.py").is_file()
        for module_path in [base] if is_module else base.iterdir():
            if module_path.suffix == ".py" or (module_path / "__init__.py").is_file():
                own.add(module_path.stem)
        inner = (f for suffix in SUFFIXES for f in base.rglob(f"*{suffix}"))
        for file in [base] if base.is_file() else inner:
            hidden = any(part.startswith(".") for part in file.relative_to(base).parts)
            shown = file.relative_to(root) if file.is_relative_to(root) else file
            if hidden or excluded(shown.as_posix(), exclude):
                continue
            if any(file.resolve().is_relative_to(folder) for folder in inside):
                files.add(file)
    return sorted(files), own
