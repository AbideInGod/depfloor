"""Raise lower bounds where the project declares them.

Every edit is tried on a copy first. It is kept only if the project, read again, allows
exactly the releases it allowed before minus those below the new bound, and if nothing else
about its dependencies changes. So it does not matter that finding the text is guesswork.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import lolcode
from .check import Result, suggested_floors
from .javascript.project import SECTIONS, read_manifest
from .javascript.semver import Range, SemVer
from .metadata import ProjectError, poetry_versions, read_metadata, read_pyproject, strings, table
from .php import project as php_project
from .php.version import Constraint, PhpVersion
from .rust.project import entries, labels, read_cargo
from .rust.registry import parse_requirement

MAX_FILE = 1024 * 1024
MAX_FILES = 200
MAX_CANDIDATES = 1000
CLAUSE = r"(?:===|==|~=|!=|<=|>=|<|>)\s*[\w.!+*-]+"
CLAUSES = rf"{CLAUSE}(?:\s*,\s*{CLAUSE})*"
LOWER = re.compile(r">=?(\s*)[\w.!+*-]+")


@dataclass
class Change:
    path: Path
    line: int
    name: str
    before: str
    after: str


@dataclass
class _Candidate:
    """A piece of text that may be the declared range, and what could replace it."""

    start: int
    end: int
    options: list[str]


# Whether an edited copy of the project is what we want.
Accept = Callable[[], bool]


def fix(root: Path, language: str, result: Result) -> tuple[list[Change], list[str]]:
    """Edit the project. Returns the changes, and the packages that need a person."""
    floors = suggested_floors(result)
    if language == "lolcode":
        return _fix_lolcode(result), []
    if not floors:
        return [], []
    with tempfile.TemporaryDirectory(prefix="depfloor-") as temporary:
        copy = Path(temporary) / (root.name or "project")
        copy.mkdir()
        manifests = {"javascript": "package.json", "rust": "Cargo.toml", "php": "composer.json"}
        listed = [root / manifests[language]] if language in manifests else _python_files(root)
        files = _inside(root, listed)
        edits = {"javascript": _edit_npm, "rust": _edit_cargo, "php": _edit_composer}
        edit = edits.get(language, _edit_python)
        originals: dict[Path, bytes] = {}
        for file in files:
            originals[file] = file.read_bytes()
            target = copy / file.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, target)
        changes: list[Change] = []
        for name, floor in sorted(floors.items()):
            versions = result.versions.get(name, [])
            for file in files:
                target = copy / file.relative_to(root)
                for change in edit(copy, target, name, floor, versions):
                    change.path = file
                    changes.append(change)
        contents = {
            f: (before, (copy / f.relative_to(root)).read_bytes())
            for f, before in originals.items()
        }
        write_files({f: pair for f, pair in contents.items() if pair[0] != pair[1]})
    changed = {change.name for change in changes}
    return changes, sorted(floors.keys() - changed)


def write_files(edited: dict[Path, tuple[bytes, bytes]]) -> None:
    """Replace the content of all files, or of none. The values are ``(before, after)``."""
    written: list[Path] = []
    try:
        for file, (before, after) in edited.items():
            if file.read_bytes() != before:
                raise ProjectError(f"{file} changed while depfloor was running")
            _replace(file, after)
            written.append(file)
    except (OSError, ProjectError) as exc:
        broken = []
        for file in written:
            try:
                _replace(file, edited[file][0])
            except OSError:
                broken.append(str(file))
        done = (
            f"only these files were changed: {', '.join(broken)}" if broken else "no file changed"
        )
        raise ProjectError(f"cannot write the fix, so {done}: {exc}") from exc


def _replace(file: Path, content: bytes) -> None:
    """Never leave a file half written, for example if the disk is full."""
    if not os.access(file, os.W_OK):
        raise PermissionError(f"{file} is read-only")
    handle, name = tempfile.mkstemp(prefix=f".{file.name}.", dir=file.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
        shutil.copymode(file, temporary)
        temporary.replace(file)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _edit(
    target: Path, name: str, candidates: list[_Candidate], accepted: Accept
) -> Iterator[Change]:
    """Try the options of each candidate; from the end, so that positions stay right."""
    text = target.read_bytes().decode("utf-8")
    for candidate in sorted(candidates, key=lambda c: c.start, reverse=True)[:MAX_CANDIDATES]:
        before = text[candidate.start : candidate.end]
        for option in dict.fromkeys(candidate.options):
            edited = text[: candidate.start] + option + text[candidate.end :]
            target.write_bytes(edited.encode("utf-8"))
            if option != before and accepted():
                line = text.count("\n", 0, candidate.start) + 1
                yield Change(target, line, name, before, option)
                text = edited
                break
        target.write_bytes(text.encode("utf-8"))


def _raised(before: Callable[[Any], bool], after: Callable[[Any], bool],
            versions: list[Any], floor: Any) -> bool:  # fmt: skip
    """Whether only the versions below ``floor`` are gone, and others are left.

    ``versions`` should include some that do not exist yet, so that upper bounds count.
    """
    old = [v for v in versions if before(v)]
    new = [v for v in versions if after(v)]
    return bool(new) and new != old and new == [v for v in old if v >= floor]


def _inside(root: Path, files: list[Path]) -> list[Path]:
    """Leave out what is too large, or outside of the project because of a link."""
    top = root.resolve()
    kept: dict[Path, None] = {}
    for file in files:
        if len(kept) < MAX_FILES and file.is_file() and file.stat().st_size <= MAX_FILE:
            resolved = file.resolve()
            if resolved.is_relative_to(top):
                kept[root / resolved.relative_to(top)] = None
    return list(kept)


# -- Python ----------------------------------------------------------------


def _python_files(root: Path) -> list[Path]:
    """The files that may declare dependencies."""
    pyproject = read_pyproject(root)
    listed = strings(table(pyproject, "tool", "depfloor").get("requirements", []), "requirements")
    found = [root / name for name in ("pyproject.toml", "setup.cfg", "setup.py", *listed)]
    for pattern in ("*.txt", "*.in", "*require*/*.txt", "*require*/*.in"):
        found += sorted(root.glob(pattern))
    return found


def _python_requirements(copy: Path) -> list[str] | None:
    try:
        pyproject = read_pyproject(copy)
        listed = table(pyproject, "tool", "depfloor").get("requirements", [])
        found = read_metadata(copy, pyproject, listed)
    except ProjectError:
        return None
    # The empty strings keep the extras apart.
    return [r for group in (found.base, *found.extras) for r in (*group, "")]


def _edit_python(
    copy: Path, target: Path, name: str, floor: Any, versions: list[Any]
) -> Iterator[Change]:
    try:
        text = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return
    current = _python_requirements(copy)
    if current is None:
        return

    def accepted() -> bool:
        nonlocal current
        edited = _python_requirements(copy)
        if edited is None or current is None or len(edited) != len(current):
            return False
        pairs = [(b, a) for b, a in zip(current, edited, strict=True) if b != a]
        if not pairs or not all(_is_raised(b, a, name, floor, versions) for b, a in pairs):
            return False
        if not _extras_still_work(current, edited, name, versions):
            return False
        current = edited
        return True

    spelled = re.escape(name).replace(r"\-", "[-_.]+")
    declared = re.compile(
        rf"(?<![\w.-]){spelled}\s{{0,99}}(?:\[[\w\s,.-]*\]\s{{0,99}})?\(?\s{{0,99}}({CLAUSES})",
        re.IGNORECASE,
    )
    candidates = [
        _Candidate(m.start(1), m.end(1), _python_options(m[1], floor))
        for m in declared.finditer(text)
    ]
    if target.name == "pyproject.toml" and "poetry" in text:
        for m in re.finditer(r"""(["'])([\^~<>=]?[^"'\n]{0,99}?\d[^"'\n]{0,99})\1""", text):
            candidates.append(_Candidate(m.start(2), m.end(2), _poetry_options(m[2], floor)))
    yield from _edit(target, name, [c for c in candidates if c.options], accepted)


def _python_probes(*specifiers: SpecifierSet) -> Iterator[Version]:
    """Versions around each bound, and one far in the future."""
    yield Version("99999")
    for clause in (c for specifier in specifiers for c in specifier):
        try:
            version = Version(clause.version.removesuffix(".*"))
        except InvalidVersion:
            continue
        release = version.release
        yield version
        yield Version(f"{version.epoch}!{'.'.join(map(str, release))}.1")
        for position in range(len(release)):
            after = (*release[:position], release[position] + 1)
            yield Version(f"{version.epoch}!{'.'.join(map(str, after))}")


def _is_raised(before: str, after: str, name: str, floor: Any, versions: list[Any]) -> bool:
    try:
        old, new = Requirement(before), Requirement(after)
    except InvalidRequirement:
        return False
    if not any(new.specifier.contains(v, prereleases=True) for v in versions):
        return False  # Only versions that do not exist are left.
    same = (str(old.marker), old.extras, old.url) == (str(new.marker), new.extras, new.url)
    return (
        same
        and canonicalize_name(old.name) == canonicalize_name(new.name) == name
        and _raised(
            lambda v: old.specifier.contains(v, prereleases=True),
            lambda v: new.specifier.contains(v, prereleases=True),
            sorted({*versions, *_python_probes(old.specifier, new.specifier)}),
            floor,
        )
    )


def _extras_still_work(before: list[str], after: list[str], name: str, versions: list[Any]) -> bool:
    """Whether every extra can still be installed together with the base requirements."""

    def possible(requirements: list[str]) -> list[bool]:
        groups: list[list[Requirement]] = [[]]
        for text in requirements:
            if not text:  # The end of the base requirements, or of an extra.
                groups.append(list(groups[0]))
            elif canonicalize_name((requirement := Requirement(text)).name) == name:
                groups[-1].append(requirement)
        found = []
        for group in groups:
            for marker in dict.fromkeys(str(r.marker) for r in group):
                combined = SpecifierSet()
                for requirement in group:
                    if str(requirement.marker) in ("None", marker):
                        combined &= requirement.specifier
                found.append(any(combined.contains(v, prereleases=True) for v in versions))
        return found

    pairs = zip(possible(before), possible(after), strict=True)
    return all(new or not old for old, new in pairs)


def _python_options(declared: str, floor: Any) -> list[str]:
    raised = LOWER.sub(lambda m: f">={m[1]}{floor}", declared)
    return [raised if raised != declared else f"{declared},>={floor}"]


def _poetry_options(declared: str, floor: Any) -> list[str]:
    options = []
    if match := re.fullmatch(r"(\^|~)(\s*)[\w.]+", declared):
        options.append(f"{match[1]}{match[2]}{floor}")
    if declared[:1] in ("<", ">", "="):
        options += _python_options(declared, floor)
    try:
        alternatives = poetry_versions(declared)
    except ProjectError:
        return []
    if len(alternatives) == 1 and re.fullmatch(CLAUSES, alternatives[0]):
        options += _python_options(alternatives[0], floor)
    return options


# -- npm -------------------------------------------------------------------


def _npm_ranges(copy: Path) -> dict[tuple[str, str], str] | None:
    try:
        manifest = read_manifest(copy)
    except ProjectError:
        return None
    return {
        (section, name): str(declared)
        for section in SECTIONS
        for name, declared in (manifest.get(section) or {}).items()
    }


def _npm_probes(*ranges: Range) -> Iterator[SemVer]:
    """Versions around each bound, and one far in the future."""
    yield SemVer((99999, 0, 0))
    for bound in (c.version for r in ranges for part in r.alternatives for c in part):
        major, minor, patch = bound.release
        yield bound
        yield SemVer(bound.release)
        yield SemVer((major, minor, patch + 1))
        yield SemVer((major, minor + 1, 0))
        yield SemVer((major + 1, 0, 0))


def _edit_npm(
    copy: Path, target: Path, name: str, floor: Any, versions: list[Any]
) -> Iterator[Change]:
    text = target.read_bytes().decode("utf-8")
    current = _npm_ranges(copy)

    def accepted() -> bool:
        nonlocal current
        edited = _npm_ranges(copy)
        if edited is None or current is None or edited.keys() != current.keys():
            return False
        changed = [key for key in current if current[key] != edited[key]]
        if not changed or any(key[1] != name for key in changed):
            return False
        for key in changed:
            try:
                old, new = Range.parse(current[key]), Range.parse(edited[key])
            except ValueError:
                return False
            probes = sorted({*versions, *_npm_probes(old, new)})
            if not _raised(old.allows, new.allows, probes, floor):
                return False
        current = edited
        return True

    declared = re.compile(rf'"{re.escape(name)}"\s*:\s*"([^"\\\n]*)"')
    candidates = [
        _Candidate(m.start(1), m.end(1), _npm_options(m[1], floor, versions))
        for m in declared.finditer(text)
    ]
    yield from _edit(target, name, candidates, accepted)


def _npm_options(declared: str, floor: Any, versions: list[Any]) -> list[str]:
    """Shorter spellings first. Alternatives below the bound go away."""
    short, explicit = [], []
    for part in declared.split("||"):
        try:
            parsed = Range.parse(part.strip())
        except ValueError:
            return []
        allowed = [v for v in versions if parsed.allows(v)]
        if not allowed or allowed[-1] < floor:
            continue
        if allowed[0] >= floor:
            short.append(part.strip())
            explicit.append(part.strip())
            continue
        operator = re.match(r"\^|~|>=", part.strip())
        only = operator and " " not in part.strip()
        short.append(f"{operator[0] if operator and only else '^'}{floor}")
        upper = [
            f"{c.operator}{'.'.join(map(str, c.version.release))}"
            if c.version.prerelease == ("0",)
            else f"{c.operator}{c.version}"
            for c in parsed.alternatives[0]
            if c.operator in ("<", "<=")
        ]
        explicit.append(" ".join([f">={floor}", *upper]))
    return [" || ".join(short), " || ".join(explicit)] if short else []


# -- Composer --------------------------------------------------------------


def _composer_ranges(copy: Path) -> dict[str, str] | None:
    try:
        return php_project.requirements(php_project.read_manifest(copy))
    except ProjectError:
        return None


def _composer_probes(*constraints: Constraint) -> Iterator[PhpVersion]:
    """Versions around each bound, and one far in the future."""
    yield PhpVersion((99999, 0, 0, 0))
    for bound in (c.version for r in constraints for part in r.alternatives for c in part):
        major, minor, patch, _ = bound.release
        yield bound
        yield PhpVersion(bound.release)
        yield PhpVersion((major, minor, patch + 1, 0))
        yield PhpVersion((major, minor + 1, 0, 0))
        yield PhpVersion((major + 1, 0, 0, 0))


def _edit_composer(
    copy: Path, target: Path, name: str, floor: Any, versions: list[Any]
) -> Iterator[Change]:
    text = target.read_bytes().decode("utf-8")
    current = _composer_ranges(copy)

    def accepted() -> bool:
        nonlocal current
        edited = _composer_ranges(copy)
        if edited is None or current is None or edited.keys() != current.keys():
            return False
        changed = [key for key in current if current[key] != edited[key]]
        if [key.lower() for key in changed] != [name]:
            return False
        try:
            old = Constraint.parse(current[changed[0]])
            new = Constraint.parse(edited[changed[0]])
        except ValueError:
            return False
        probes = sorted({*versions, *_composer_probes(old, new)})
        if not _raised(old.allows, new.allows, probes, floor):
            return False
        current = edited
        return True

    spelled = re.escape(name).replace("/", r"\\?/")  # JSON may escape the slash.
    declared = re.compile(rf'"{spelled}"\s*:\s*"([^"\\\n]*)"', re.IGNORECASE)
    candidates = [
        _Candidate(m.start(1), m.end(1), _composer_options(m[1], floor, versions))
        for m in declared.finditer(text)
    ]
    yield from _edit(target, name, candidates, accepted)


def _composer_options(declared: str, floor: Any, versions: list[Any]) -> list[str]:
    """Alternatives below the bound go away. The others stay as they are."""
    parts = re.split(r"(\s*\|\|?\s*)", declared)
    kept: list[list[str]] = []
    for part in parts[::2]:
        try:
            parsed = Constraint.parse(part)
        except ValueError:
            return []
        allowed = [v for v in versions if parsed.allows(v)]
        if not allowed or allowed[-1] < floor:
            continue
        if allowed[0] >= floor:
            kept.append([part])
            continue
        options = []
        if simple := re.fullmatch(r"(\^|~|>=)(\s*)v?[\d.]+", part.strip()):
            options.append(f"{simple[1]}{simple[2]}{floor}")
        options.append(LOWER.sub(lambda m: f">={m[1]}{floor}", part.strip()))
        options.append(f"{part.strip()} >={floor}")
        kept.append(options)
    if not kept:
        return []
    separator = parts[1] if len(parts) > 1 else ""
    longest = max(map(len, kept))
    return [separator.join(o[min(i, len(o) - 1)] for o in kept) for i in range(longest)]


# -- Cargo -----------------------------------------------------------------


def _cargo_ranges(copy: Path) -> list[tuple[str, Any]] | None:
    """The label of each dependency, and everything that is declared about it."""
    found = []
    try:
        manifest = read_cargo(copy)
        called = labels(manifest)
        for name, value in entries(manifest):
            details = value if isinstance(value, dict) else {"version": value}
            found.append((called[name], details))
    except ProjectError:
        return None
    return found


def _edit_cargo(
    copy: Path, target: Path, name: str, floor: Any, versions: list[Any]
) -> Iterator[Change]:
    try:
        text = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return
    current = _cargo_ranges(copy)

    def accepted() -> bool:
        nonlocal current
        edited = _cargo_ranges(copy)
        if edited is None or current is None or len(edited) != len(current):
            return False
        pairs = [(b, a) for b, a in zip(current, edited, strict=True) if b != a]
        for (package, before), (_, after) in pairs:
            if package != name or before | {"version": ""} != after | {"version": ""}:
                return False
            try:
                old = parse_requirement(before["version"])
                new = parse_requirement(after["version"])
            except (KeyError, ValueError, AttributeError):
                return False
            probes = sorted({*versions, *_npm_probes(old, new)})
            if not _raised(old.allows, new.allows, probes, floor):
                return False
        current = edited
        return bool(pairs)

    candidates = [
        _Candidate(m.start(2), m.end(2), [_cargo_option(m[2], floor)])
        for m in re.finditer(r"""=\s*(["'])([\^~<>=]*\s*\d[^"'\n]*)\1""", text)
    ]
    yield from _edit(target, name, candidates, accepted)


def _cargo_option(declared: str, floor: Any) -> str:
    if declared[0] == ">":
        return LOWER.sub(lambda m: f">={m[1]}{floor}", declared, count=1)
    return re.sub(r"[\d*][\w.*+-]*", str(floor), declared, count=1)


# -- LOLCODE ---------------------------------------------------------------


def _fix_lolcode(result: Result) -> list[Change]:
    changes = []
    edited = {}
    for path in sorted({usage.path for f in result.findings for usage in f.usages}):
        content = path.read_bytes()
        text = content.decode("utf-8")
        hai = lolcode.find_hai(text)
        if hai:
            start, end = hai.start(1), hai.end(2)
            edited[path] = content, (text[:start] + "1.3" + text[end:]).encode("utf-8")
            line = text.count("\n", 0, start) + 1
            changes.append(Change(path, line, "HAI", f"HAI {text[start:end]}", "HAI 1.3"))
    write_files(edited)
    return changes
