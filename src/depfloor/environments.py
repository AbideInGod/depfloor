"""Read what projects without a package of their own need: files of pip, Pipenv, Conda and Pixi.

Conda has packages of its own. Those with the same name and version as a release on PyPI have
the same Python code, so that release is read instead.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from .files import read_inside

REQUIREMENTS = (
    "requirements.in", "requirements.txt", "requirements/base.in", "requirements/base.txt",
    "requirements/requirements.txt",
)  # fmt: skip
CONDA = ("environment.yml", "environment.yaml")
FILES = ("Pipfile", *REQUIREMENTS, "pixi.toml", *CONDA)
# Packages of Conda whose code has another name on PyPI, or none there ("").
NAMES = {
    "pytorch": "torch", "pytorch-cpu": "torch", "pytorch-gpu": "torch", "py-opencv": "",
    "opencv": "opencv-python", "matplotlib-base": "matplotlib", "msgpack-python": "msgpack",
    "python-graphviz": "graphviz", "graphviz": "", "redis-py": "redis", "redis-server": "",
    "tensorflow-base": "tensorflow", "tensorflow-gpu": "tensorflow", "tensorflow-cpu": "tensorflow",
    "dask-core": "dask", "seaborn-base": "seaborn", "plotly-orca": "", "pyqt": "pyqt5",
    "ray-core": "ray", "ray-default": "ray", "importlib_metadata": "importlib-metadata",
    "pytables": "tables", "snappy": "", "brotlipy": "brotlipy", "brotli-python": "brotli",
    "ruamel_yaml": "", "protobuf": "protobuf", "libprotobuf": "", "blosc": "", "python-blosc":
    "blosc", "lz4-c": "", "python-lmdb": "lmdb", "faiss": "faiss-cpu", "xgboost": "xgboost",
    "py-xgboost": "xgboost", "py-xgboost-cpu": "xgboost", "py-xgboost-gpu": "xgboost",
    "mysql-connector-python": "mysql-connector-python", "r-base": "", "nodejs": "", "gdal": "",
    "cudatoolkit": "", "cudnn": "", "mkl": "", "openssl": "", "zlib": "", "python": "",
}  # fmt: skip
CHANNEL = re.compile(r"^(?:[\w./:-]+::)")
SPEC = re.compile(r"([A-Za-z0-9_][\w.-]*)\s*(.*)", re.DOTALL)
NUMBER = r"[0-9][\w.!+*-]*"
UNCLEAR = "is declared in a way that depfloor does not understand"
NOT_INDEX = "not installed from an index"


class Found:
    """What a file declares: requirements as pip writes them, and what was left out."""

    def __init__(self) -> None:
        self.base: list[str] = []
        self.extras: list[list[str]] = []
        self.skipped: list[tuple[str, str]] = []
        self.requires_python = ""
        self.is_conda = False


def manifest(root: Path) -> str | None:
    """The file that lists the dependencies of a simple project."""
    return next((name for name in FILES if (root / name).is_file()), None)


def read(root: Path, name: str) -> Found:
    """Raises ``ValueError`` or ``OSError``, with a message that has no text of the file."""
    text = read_inside(root, name).decode("utf-8-sig")
    if name == "Pipfile":
        return _pipfile(_toml(text))
    if name == "pixi.toml":
        return pixi(_toml(text))
    return _conda(text)


def _toml(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ValueError("it is not valid TOML") from exc


def _requirement(name: str, specifier: str, marker: str = "") -> str | None:
    text = f"{name}{specifier}{f' ; {marker}' if marker else ''}"
    try:
        Requirement(text)
    except InvalidRequirement:
        return None
    return text


# -- Pipenv ----------------------------------------------------------------


def _pipfile(content: dict[str, Any]) -> Found:
    found = Found()
    requires = content.get("requires")
    if isinstance(requires, dict):
        full, minor = requires.get("python_full_version"), requires.get("python_version")
        if isinstance(full, str):
            found.requires_python = f"=={full}"
        elif isinstance(minor, str):
            found.requires_python = f"=={minor}.*"
        try:
            SpecifierSet(found.requires_python)
        except InvalidSpecifier:
            found.requires_python = ""
    packages = content.get("packages")
    for name, value in packages.items() if isinstance(packages, dict) else ():
        _add_table(found, found.base, name, value)
    return found


MARKERS = (
    "sys_platform", "platform_system", "platform_machine", "python_version", "os_name",
    "python_full_version", "platform_python_implementation", "implementation_name",
)  # fmt: skip


def _add_table(found: Found, target: list[str], name: str, value: Any) -> None:
    """An entry of a Pipfile, or of [pypi-dependencies] for Pixi."""
    details = {"version": value} if isinstance(value, str) else value
    if not isinstance(details, dict):
        found.skipped.append((name, UNCLEAR))
        return
    if details.keys() & {"git", "path", "file", "url", "editable", "ref"}:
        found.skipped.append((name, NOT_INDEX))
        return
    version = details.get("version", "*")
    markers = [details["markers"]] if isinstance(details.get("markers"), str) else []
    markers += [f"{m} {details[m]}" for m in MARKERS if isinstance(details.get(m), str)]
    specifier = "" if version == "*" else str(version)
    if re.fullmatch(NUMBER, specifier):
        specifier = f"=={specifier}"
    requirement = _requirement(name, specifier, " and ".join(f"({m})" for m in markers))
    if requirement is None:
        found.skipped.append((name, UNCLEAR))
    else:
        target.append(requirement)


NOT_FOR_USERS = {
    "test", "tests", "testing", "lint", "linting", "doc", "docs", "dev", "development",
}  # fmt: skip


# -- Pixi ------------------------------------------------------------------


def pixi(content: dict[str, Any]) -> Found:
    """The whole pixi.toml, or [tool.pixi] in a pyproject.toml."""
    found = Found()
    _pixi_part(found, found.base, content)
    features = content.get("feature")
    for name, feature in features.items() if isinstance(features, dict) else ():
        if isinstance(feature, dict) and not NOT_FOR_USERS & set(re.split(r"[-_.]", str(name))):
            extra: list[str] = []
            _pixi_part(found, extra, feature)
            found.extras.append(extra)
    return found


def _pixi_part(found: Found, target: list[str], content: dict[str, Any]) -> None:
    _pixi_tables(found, target, content)
    platforms = content.get("target")
    for each in platforms.values() if isinstance(platforms, dict) else ():
        if isinstance(each, dict):
            extra: list[str] = []
            _pixi_tables(found, extra, each)
            found.extras.append(extra)


def _pixi_tables(found: Found, target: list[str], content: dict[str, Any]) -> None:
    listed = content.get("dependencies")
    for name, value in listed.items() if isinstance(listed, dict) else ():
        details = {"version": value} if isinstance(value, str) else value
        if not isinstance(details, dict) or details.keys() & {"git", "path", "url"}:
            found.skipped.append((name, NOT_INDEX if isinstance(details, dict) else UNCLEAR))
            continue
        _add_conda(found, target, name, str(details.get("version", "*")))
    listed = content.get("pypi-dependencies")
    for name, value in listed.items() if isinstance(listed, dict) else ():
        _add_table(found, target, name, value)


# -- Conda -----------------------------------------------------------------


def _add_conda(found: Found, target: list[str], name: str, declared: str) -> None:
    found.is_conda = True
    name = name.lower()
    specifier = conda_specifier(declared)
    if name == "python":
        found.requires_python = found.requires_python or specifier or ""
        return
    known = NAMES.get(name, name)
    if not known or name.startswith(("r-", "_", "cuda")):
        return  # Not a Python package, so no code imports it.
    if specifier is None:
        found.skipped.append((name, UNCLEAR))
        return
    if requirement := _requirement(known, specifier):
        target.append(requirement)
    else:
        found.skipped.append((name, UNCLEAR))


def conda_specifier(text: str) -> str | None:
    """Translate a version of Conda, such as ``=1.2`` or ``>=1.2,<2``, or None if unclear."""
    text = text.strip()
    if text in ("", "*"):
        return ""
    if "|" in text or "(" in text:
        return None
    # A build comes last: "=1.2=py39_0", "1.2 py39_0" or ">=1.2 *_cuda".
    text = re.sub(r"\s*([<>=!~,]=?)\s*", r"\1", text)
    text, _, build = text.partition(" ")
    if "[" in text:
        return None
    clauses = []
    for part in text.split(","):
        match = re.fullmatch(rf"(==|=|>=|<=|>|<|!=|~=)?({NUMBER})(?:=([\w.*]+))?", part)
        if not match:
            return None
        operator, version = match[1], match[2]
        exact = bool(match[3] or build)
        if operator in (None, "=") or (operator == "==" and version.endswith("*")):
            star = version.rstrip("*").rstrip(".")
            fuzzy = operator == "=" and not exact
            clauses.append(f"=={star}.*" if fuzzy or version.endswith("*") else f"=={star}")
        elif version.endswith("*") and operator != "!=":
            clauses.append(f"{operator}{version.rstrip('*').rstrip('.')}")
        else:
            clauses.append(f"{operator}{version}")
    try:
        SpecifierSet(",".join(clauses))
    except InvalidSpecifier:
        return None
    return ",".join(clauses)


def _conda(text: str) -> Found:
    """The list in an environment.yml, with the packages of pip in it."""
    found = Found()
    inside = False
    level = inner = -1
    of_pip = False
    for line in text.splitlines():
        content = re.sub(r"(^|\s)#.*", "", line).rstrip()
        if not content.strip() or content.strip() == "---":
            continue
        indentation = len(content) - len(content.lstrip(" "))
        content = content.strip()
        if not content.startswith("-") and indentation == 0:
            key, _, rest = content.partition(":")
            inside = key == "dependencies"
            if inside and rest.strip() not in ("", "[]"):
                raise ValueError("its dependencies are not a list with one line for each")
            level = inner = -1
            continue
        if not inside:
            continue
        if not content.startswith("- ") and content != "-":
            raise ValueError("its list of dependencies has a line that is not understood")
        entry = content[1:].strip()
        if len(entry) > 1 and entry[0] == entry[-1] and entry[0] in "\"'":
            entry = entry[1:-1].strip()
        if level < 0:
            level = indentation
        if indentation == level:
            of_pip = entry == "pip:"
            inner = -1
            if not of_pip:
                _conda_line(found, entry)
        elif indentation > level and of_pip and inner in (-1, indentation):
            inner = indentation
            _pip_line(found, entry)
        else:
            raise ValueError("its indentation is not clear")
    return found


def _conda_line(found: Found, entry: str) -> None:
    entry = CHANNEL.sub("", entry)
    if entry.endswith(":") or not (match := SPEC.fullmatch(entry)):
        found.skipped.append((entry[:50], UNCLEAR))
        return
    version = match[2]
    if bracket := re.fullmatch(r"\[version=(['\"]?)([^'\"\]]+)\1\]", version):
        version = bracket[2]
    _add_conda(found, found.base, match[1], version)


def _pip_line(found: Found, entry: str) -> None:
    if entry.startswith("-"):
        found.skipped.append((entry[:80], "is not read from an environment of Conda"))
        return
    try:
        Requirement(entry)
    except InvalidRequirement:
        found.skipped.append((entry[:80], NOT_INDEX))
        return
    found.base.append(entry)


# -- lock files ------------------------------------------------------------

LOCKS = ("Pipfile.lock", "pixi.lock", "conda-lock.yml", "requirements.txt")


def locked(name: str, text: str) -> Iterator[tuple[str, str]]:
    """The names, as on PyPI, and versions in a lock file. Raises ``ValueError``."""
    text = text.replace("\r\n", "\n")
    if name == "Pipfile.lock":
        content = json.loads(text)
        listed = content.get("default") if isinstance(content, dict) else None
        for package, entry in listed.items() if isinstance(listed, dict) else ():
            version = entry.get("version") if isinstance(entry, dict) else None
            if isinstance(version, str) and version.startswith("=="):
                yield package, version[2:]
    elif name == "requirements.txt":
        for line in text.splitlines():
            if match := re.match(r"([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*==\s*([\w.!+-]+)", line):
                yield match[1], match[2]
    else:
        yield from _of_python(_pixi_lock(text) if name == "pixi.lock" else _conda_lock(text))


def _of_python(entries: Iterable[tuple[str, str, bool]]) -> Iterator[tuple[str, str]]:
    for name, version, is_conda in entries:
        known = NAMES.get(name.lower(), name) if is_conda else name
        if known:
            yield canonicalize_name(known), version


def _pixi_lock(text: str) -> Iterator[tuple[str, str, bool]]:
    for url in dict.fromkeys(re.findall(r"^- conda: (\S+)$", text, re.MULTILINE)):
        file = re.sub(r"\.(?:conda|tar\.bz2)$", "", url.rpartition("/")[2])
        if file.count("-") >= 2:
            name, version, _ = file.rsplit("-", 2)
            yield name, version, True
    for entry in re.split(r"^- (?=pypi: )", text, flags=re.MULTILINE)[1:]:
        entry = re.split(r"^- ", entry, maxsplit=1, flags=re.MULTILINE)[0]
        name_, version_ = (_value(entry, key) for key in ("name", "version"))
        if name_ and version_:
            yield name_, version_, False


def _conda_lock(text: str) -> Iterator[tuple[str, str, bool]]:
    for entry in re.split(r"^- ", text.partition("\npackage:")[2], flags=re.MULTILINE)[1:]:
        entry = "  " + entry
        name, version, manager = (_value(entry, key) for key in ("name", "version", "manager"))
        if name and version:
            yield name, version, manager != "pip"


def _value(entry: str, key: str) -> str | None:
    match = re.search(rf"^  {key}:[ \t]*['\"]?([^\s'\"#]+)['\"]?[ \t]*$", entry, re.MULTILINE)
    return match[1] if match else None
