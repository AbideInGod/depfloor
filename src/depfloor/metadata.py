"""Find a project's name, Python versions and dependencies, wherever it declares them."""

from __future__ import annotations

import configparser
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from . import environments
from .files import read_inside, read_source
from .setup_py import setup_arguments

# Addresses, paths and files, which pip takes in requirements files.
NOT_INDEXED = re.compile(
    r"[\w+.-]+://|file:|\.{0,2}[/\\]|~|[A-Za-z]:[/\\]|\S+\.(?:whl|zip|tar\.gz|tar\.bz2|tgz)(?:\s*;|\s*$)"
)
HINT = "if they are in requirements files, list those in tool.depfloor.requirements"


COMPUTED_DEPENDENCIES = f"setup.py computes install_requires, and depfloor does not run it; {HINT}"
INLINE_MARKER = re.compile(
    r";[\s(]*(python_version|python_full_version|sys_platform|os_name|platform_\w+"
    r"|implementation_\w+|extra)\s*([<>=!~]|in\s|not\s)"
)
UNREADABLE = "set by the build, in a way that depfloor cannot read"


class ProjectError(Exception):
    """The project cannot be checked; the message is meant for the user."""


def is_remote(path: str) -> bool:
    """Whether opening it could make Windows sign in to another computer: ``\\\\host\\share``."""
    return re.match(r"\s*[\\/]{2}", path) is not None


def local(path: str) -> str:
    """The path, which comes from the project, unless it is on another computer."""
    if is_remote(path):
        raise ProjectError(f"refusing to open {path}, which is on another computer")
    return path


@dataclass
class Metadata:
    """Requirements are PEP 508 strings, one list for each extra.

    ``requires_python`` may hold alternatives, separated by ``||``.
    """

    name: str
    requires_python: str = ""
    base: list[str] = field(default_factory=list)
    extras: list[list[str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    simple: bool = False  # no package, but code with a list of what it needs
    is_conda: bool = False


def strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProjectError(f"{where} must be a list of strings")
    return value


def table(parent: dict[str, Any], *keys: str) -> dict[str, Any]:
    """A nested table; empty if it does not exist."""
    found = parent
    for position, key in enumerate(keys, 1):
        value = found.get(key, {})
        if not isinstance(value, dict):
            raise ProjectError(f"{'.'.join(keys[:position])} must be a table")
        found = value
    return found


def read_pyproject(root: Path) -> dict[str, Any]:
    path = root / "pyproject.toml"
    try:
        content: dict[str, Any] = tomllib.loads(read_inside(root, path.name).decode("utf-8"))
        return content
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc


def read_metadata(
    root: Path, pyproject: dict[str, Any], requirement_files: list[str] | None = None
) -> Metadata:
    """``requirement_files`` replace whatever dependencies the project declares."""
    if requirement_files:
        return _from_files(root, pyproject, requirement_files)
    if "project" in pyproject:
        return _from_project(root, pyproject)
    if table(pyproject, "tool", "poetry", "dependencies"):
        return _from_poetry(root, table(pyproject, "tool", "poetry"))
    found = _from_setuptools(root) or _from_environment(root, pyproject)
    if found is None:
        raise ProjectError(
            f"no dependencies found in {root}: looked for [project], [tool.poetry] and "
            "[tool.pixi] in pyproject.toml, setup.cfg, setup.py, "
            f"{', '.join(environments.FILES[:3])}, pixi.toml and environment.yml"
        )
    return found


def _from_environment(root: Path, pyproject: dict[str, Any]) -> Metadata | None:
    """A project that is no package, but has a list of what it needs."""
    skipped: list[tuple[str, str]] = []
    name = environments.manifest(root)
    if name in environments.REQUIREMENTS:
        return Metadata("", base=_requirements(root, [name], skipped), skipped=skipped, simple=True)
    try:
        if name:
            found = environments.read(root, name)
        elif settings := table(pyproject, "tool", "pixi"):
            found = environments.pixi(settings)
        else:
            return None
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read {name}: {exc}") from exc
    if found.requires_python:
        try:
            SpecifierSet(found.requires_python)
        except InvalidSpecifier:
            found.requires_python = ""
    return Metadata(
        "",
        requires_python=found.requires_python,
        base=found.base,
        extras=found.extras,
        skipped=found.skipped,
        simple=True,
        is_conda=found.is_conda,
    )


def _from_files(root: Path, pyproject: dict[str, Any], files: list[str]) -> Metadata:
    project = table(pyproject, "project")
    skipped: list[tuple[str, str]] = []
    try:
        setuptools = _setuptools(root, skipped) or {}
    except ProjectError:
        setuptools = {}  # The files are listed because the rest cannot be read.
    skipped.clear()
    poetry = table(pyproject, "tool", "poetry")
    names = (project.get("name"), poetry.get("name"), setuptools.get("name"))
    pythons = (project.get("requires-python"), setuptools.get("python_requires"))
    return Metadata(
        name=next((n for n in names if isinstance(n, str)), root.resolve().name),
        requires_python=next((p for p in pythons if isinstance(p, str)), ""),
        base=_requirements(root, files, skipped),
        skipped=skipped,
    )


# -- pyproject.toml --------------------------------------------------------


def _from_project(root: Path, pyproject: dict[str, Any]) -> Metadata:
    project = table(pyproject, "project")
    if not isinstance(project.get("name"), str):
        raise ProjectError("[project] in pyproject.toml has no name")
    found = Metadata(
        name=project["name"],
        requires_python=str(project.get("requires-python", "")),
        base=strings(project.get("dependencies", []), "project.dependencies"),
        extras=[
            strings(requirements, f"project.optional-dependencies.{extra}")
            for extra, requirements in table(project, "optional-dependencies").items()
        ],
    )
    dynamic = set(strings(project.get("dynamic", []), "project.dynamic"))
    if not dynamic & {"dependencies", "optional-dependencies"}:
        return found
    other = _dynamic(root, pyproject, dynamic)
    if other is None:
        raise ProjectError(
            f"dependencies are dynamic, and are not in a place that depfloor can read; {HINT}"
        )
    if "dependencies" in dynamic:
        found.base = other.base
    if "optional-dependencies" in dynamic:
        found.extras = other.extras
    found.requires_python = found.requires_python or other.requires_python
    found.skipped = other.skipped
    return found


def _dynamic(root: Path, pyproject: dict[str, Any], dynamic: set[str]) -> Metadata | None:
    """Dependencies that a build backend fills in."""
    setuptools = table(pyproject, "tool", "setuptools", "dynamic")
    if setuptools.keys() & {"dependencies", "optional-dependencies"}:
        found = Metadata("")
        if "dependencies" in setuptools:
            found.base = _dynamic_files(root, setuptools["dependencies"], found.skipped)
        for extra in table(setuptools, "optional-dependencies").values():
            found.extras.append(_dynamic_files(root, extra, found.skipped))
        missing = (dynamic & {"dependencies", "optional-dependencies"}) - setuptools.keys()
        if missing:
            other = _from_setuptools(root) or Metadata(
                "", skipped=[(m, UNREADABLE) for m in missing]
            )
            found.skipped += other.skipped
            if "dependencies" in missing:
                found.base = other.base
            if "optional-dependencies" in missing:
                found.extras = other.extras
        return found
    for hook in table(pyproject, "tool", "hatch", "metadata", "hooks").values():
        if isinstance(hook, dict) and "dependencies" in hook:
            extras = table(hook, "optional-dependencies").items()
            found = Metadata(
                "",
                base=strings(hook["dependencies"], "dependencies of the hatch hook"),
                extras=[strings(reqs, f"{extra} of the hatch hook") for extra, reqs in extras],
            )
            if "optional-dependencies" in dynamic and not extras:
                found.skipped.append(("optional-dependencies", UNREADABLE))
            return _without_templates(found)
    if table(pyproject, "tool", "poetry", "dependencies"):
        return _from_poetry(root, table(pyproject, "tool", "poetry"))
    return _from_setuptools(root)


def _dynamic_files(root: Path, value: Any, skipped: list[tuple[str, str]]) -> list[str]:
    files = value.get("file") if isinstance(value, dict) else None
    files = [files] if isinstance(files, str) else files
    return _requirements(root, strings(files, "tool.setuptools.dynamic: file"), skipped)


def _without_templates(found: Metadata) -> Metadata:
    def keep(requirement: str) -> bool:
        if "{{" not in requirement:
            return True
        name = re.match(r"[\w.-]*", requirement)
        found.skipped.append((name[0] if name else requirement, "version is set by the build"))
        return False

    found.base = list(filter(keep, found.base))
    found.extras = [list(filter(keep, extra)) for extra in found.extras]
    return found


def _requirements(root: Path, files: list[str], skipped: list[tuple[str, str]]) -> list[str]:
    """The requirements in requirements files, and in the files that those include."""
    top = root.resolve()
    found: list[str] = []
    seen: set[Path] = set()
    pending = [(top, file) for file in reversed(files)]
    while pending:
        folder, name = pending.pop()
        try:
            path = (folder / local(name)).resolve()
            if not path.is_relative_to(top):
                raise ProjectError(f"refusing to read requirements from {name}")
            if path in seen:
                continue
            seen.add(path)
            content = read_source(path).decode("utf-8-sig")
        except (OSError, ValueError) as exc:
            raise ProjectError(f"cannot read requirements from {name!r}: {exc}") from exc
        included = []
        for line in _requirement_lines(content):
            if include := re.match(r"(?:-r|--requirement)[\s=]*(.+)", line):
                included.append((path.parent, include[1]))
            elif re.match(r"-e|--editable", line):
                skipped.append((without_secrets(line), "editable install"))
            elif re.match(r"-c|--constraint", line):
                skipped.append((line, "constraints are not read"))
            elif NOT_INDEXED.match(line):
                egg = re.search(r"#egg=([\w.-]+)", line)
                skipped.append((egg[1] if egg else without_secrets(line), "not from an index"))
            elif not line.startswith("-"):
                found.append(line)
        pending += reversed(included)
    return found


def without_secrets(url: str) -> str:
    """Addresses can have a password or token, which must not get into a report."""
    return re.sub(r"(?<=//)[^/@\s]*@", "", url)


def _requirement_lines(content: str) -> list[str]:
    lines = []
    joined = ""
    for line in content.splitlines():
        is_comment = line.lstrip().startswith("#")
        if line.endswith("\\") and not is_comment:
            joined += line[:-1]
            continue
        lines.append(joined + ("" if is_comment else line))
        joined = ""
    lines.append(joined)
    clean = (re.sub(r"\s--hash[= ]\S+", "", _without_comment(line)).strip() for line in lines)
    return [line for line in clean if line]


def _without_comment(line: str) -> str:
    return re.sub(r"(^|\s)#.*", "", line).strip()


# -- Poetry ----------------------------------------------------------------


def _from_poetry(root: Path, poetry: dict[str, Any]) -> Metadata:
    found = Metadata(str(poetry.get("name", root.resolve().name)))
    optional: dict[str, list[str]] = {}
    for name, value in table(poetry, "dependencies").items():
        for option in value if isinstance(value, list) else [value]:
            constraint = {"version": option} if isinstance(option, str) else option
            if not isinstance(constraint, dict):
                raise ProjectError(f"tool.poetry.dependencies.{name} is not valid")
            if name.lower() == "python":
                alternatives = poetry_versions(str(constraint.get("version", "*")))
                found.requires_python = "||".join(alternatives)
                continue
            if "version" not in constraint:
                found.skipped.append((name, "not installed from an index"))
                continue
            versions = poetry_versions(str(constraint["version"]))
            if len(versions) > 1:
                found.skipped.append((name, "alternatives with || are not supported"))
                continue
            requirement = f"{name}{versions[0]}{_poetry_marker(constraint)}"
            if constraint.get("optional"):
                optional.setdefault(canonicalize_name(name), []).append(requirement)
            else:
                found.base.append(requirement)
    for extra, members in table(poetry, "extras").items():
        names = [canonicalize_name(m) for m in strings(members, f"tool.poetry.extras.{extra}")]
        found.extras.append([r for name in names for r in optional.get(name, [])])
    return found


def _poetry_marker(constraint: dict[str, Any]) -> str:
    markers = []
    if "python" in constraint:
        alternatives = []
        for versions in poetry_versions(str(constraint["python"])):
            parts = re.findall(r"([<>=!~]+)([^,]+)", versions)
            alternatives.append(
                " and ".join(f"{_python_variable(v)} {op} '{v}'" for op, v in parts)
            )
        if all(alternatives):
            markers.append(" or ".join(f"({a})" for a in alternatives))
    if "markers" in constraint:
        markers.append(str(constraint["markers"]))
    if "platform" in constraint:
        markers.append(_poetry_platform(str(constraint["platform"])))
    return " ; " + " and ".join(f"({m})" for m in markers) if markers else ""


def _python_variable(version: str) -> str:
    """ "<=3.8" is meant to include 3.8.5, but "<=3.8.1" is not."""
    precise = len(version.removesuffix(".*").split(".")) > 2
    return "python_full_version" if precise else "python_version"


def _poetry_platform(platform: str) -> str:
    alternatives = []
    for alternative in re.split(r"\|\|?", platform):
        parts = [re.fullmatch(r"\s*(==|!=)?\s*(\w+)\s*", p) for p in alternative.split(",")]
        if not all(parts):
            raise ProjectError(f"unsupported platform {platform!r} in tool.poetry.dependencies")
        tests = (f"sys_platform {part[1] or '=='} '{part[2]}'" for part in parts if part)
        alternatives.append(f"({' and '.join(tests)})")
    return " or ".join(alternatives)


def poetry_versions(constraint: str) -> list[str]:
    """Translate Poetry's version syntax to PEP 440, one item for each ``||`` part."""
    alternatives = []
    for alternative in re.split(r"\s*\|\|?\s*", " ".join(constraint.split())):
        parts = re.split(r"\s*,\s*|\s+", re.sub(r"([<>=!~^])\s+", r"\1", alternative))
        alternatives.append(",".join(filter(None, map(_poetry_version, parts))))
    return alternatives


def _poetry_version(part: str) -> str:
    match = re.fullmatch(r"(\^|~=|~|[<>=!]=?|===)?v?(.+)", part)
    if not match:
        return ""
    operator, version = match[1] or "==", match[2]
    if version == "*":
        return ""
    if operator == "=":
        operator = "=="
    if operator not in ("^", "~"):
        return f"{operator}{version}"
    try:
        parsed = Version(version)
    except ValueError as exc:
        raise ProjectError(f"invalid version {part!r} in tool.poetry.dependencies") from exc
    release = parsed.release
    epoch = f"{parsed.epoch}!" if parsed.epoch else ""
    if operator == "~":
        position = min(1, len(release) - 1)
    else:
        # The first number that is not zero may not change.
        position = next((i for i, n in enumerate(release) if n), len(release) - 1)
    upper = [*release[:position], release[position] + 1]
    return f">={version},<{epoch}{'.'.join(map(str, upper))}"


# -- setuptools ------------------------------------------------------------


def _setuptools(root: Path, skipped: list[tuple[str, str]]) -> dict[str, Any] | None:
    """Like setuptools, prefer each value from setup.py and fill in from setup.cfg."""
    config = _setup_cfg(root, skipped)
    arguments = _setup_py(root)
    if arguments is None:
        return config
    if "**" in arguments:
        if "install_requires" not in arguments:
            raise ProjectError(COMPUTED_DEPENDENCIES)
        skipped.append(("setup.py", "some arguments of setup() are computed"))
    return (config or {}) | {k: v for k, v in arguments.items() if v}


def _from_setuptools(root: Path) -> Metadata | None:
    skipped: list[tuple[str, str]] = []
    merged = _setuptools(root, skipped)
    if merged is None:
        return None
    requires = merged.get("install_requires", [])
    if not isinstance(requires, (list, str)) or (
        requires and not any(isinstance(r, str) for r in requires)
    ):
        raise ProjectError(COMPUTED_DEPENDENCIES)

    name = merged.get("name")
    found = Metadata(name if isinstance(name, str) else root.resolve().name, skipped=skipped)
    python = merged.get("python_requires") or ""
    if isinstance(python, str):
        found.requires_python = python
    else:
        skipped.append(("python_requires", "computed by setup.py, so any Python is assumed"))
    found.base = _readable(requires, "install_requires", found)
    extras = merged.get("extras_require") or {}
    if not isinstance(extras, dict):
        skipped.append(("extras_require", "computed by setup.py"))
        extras = {}
    for extra, requirements in extras.items():
        listed = _readable(requirements, f"extra {extra}", found)
        # "name:marker" is an old way to write a condition; without a name it is no extra.
        label, _, marker = str(extra).partition(":")
        if marker:
            listed = [_with_marker(requirement, marker) for requirement in listed]
        if label.strip():
            found.extras.append(listed)
        else:
            found.base += listed
    return found


def _with_marker(requirement: str, marker: str) -> str:
    requirement, _, own = requirement.partition(";")
    return f"{requirement} ; ({own}) and ({marker})" if own else f"{requirement} ; {marker}"


def _readable(value: Any, where: str, found: Metadata) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        found.skipped.append((where, "partly computed by setup.py"))
        value = [v for v in value if isinstance(v, str)] if isinstance(value, list) else []
    return [line for v in value if (line := _without_comment(v))]


def _setup_py(root: Path) -> dict[str, Any] | None:
    path = root / "setup.py"
    if not path.is_file():
        return None
    try:
        arguments = setup_arguments(read_inside(root, path.name))
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise ProjectError(f"cannot read setup.py: {exc}; {HINT}") from exc
    if arguments is None:
        raise ProjectError(f"setup.py does not have exactly one setup() call; {HINT}")
    return arguments


def _setup_cfg(root: Path, skipped: list[tuple[str, str]]) -> dict[str, Any] | None:
    path = root / "setup.cfg"
    if not path.is_file():
        return None
    parser = configparser.RawConfigParser()
    try:
        parser.read_string(read_inside(root, path.name).decode("utf-8"))
    except configparser.Error as exc:
        # The whole message would quote the lines.
        lines = [number for number, _ in getattr(exc, "errors", [])] or [getattr(exc, "lineno", 0)]
        raise ProjectError(f"cannot read setup.cfg: line {lines[0]} is invalid") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ProjectError(f"cannot read setup.cfg: {exc}") from exc

    def section(name: str) -> dict[str, str]:
        return dict(parser.items(name)) if parser.has_section(name) else {}

    def listed(value: str) -> list[str]:
        if value.strip().startswith("file:"):
            names = value.strip().removeprefix("file:").split(",")
            return _requirements(root, [name.strip() for name in names], skipped)
        # A single line is a list with semicolons, unless they start a condition.
        whole = "\n" in value or INLINE_MARKER.search(value)
        lines = value.splitlines() if whole else value.split(";")
        return [line for line in map(_without_comment, lines) if line]

    # Older versions of setuptools accept "install-requires", too.
    options = {key.replace("-", "_"): value for key, value in section("options").items()}
    found: dict[str, Any] = {}
    if name := section("metadata").get("name"):
        found["name"] = name.strip()
    if "python_requires" in options:
        found["python_requires"] = options["python_requires"].strip()
    if "install_requires" in options:
        found["install_requires"] = listed(options["install_requires"])
    if extras := section("options.extras_require"):
        found["extras_require"] = {key: listed(value) for key, value in extras.items()}
    return found or None
