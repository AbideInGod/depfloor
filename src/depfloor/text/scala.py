"""Scala: packages on Maven Central, as sbt names them.

Projects name one version of each, so this is about upgrades. It checks the classes, traits and
objects that are imported.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ..api import State, read_zip
from ..check import Result
from ..index import MAX_ARCHIVE
from ..java.package import JavaPackage
from ..java.pom import Coordinates
from ..java.registry import MavenRegistry
from ..java.version import MavenVersion
from ..pinned import Name, PinnedDependency, PinnedProject, PinnedReleases
from ..pinned import check as check_pinned
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import closing, hide

MANIFEST = "build.sbt"
HIDDEN = re.compile(
    r'"""(?:[^"]|"(?!""))*+(?:"{3,})?|"(?:[^"\\\n]|\\.)*+"?|\'(?:[^\'\\\n]|\\.[^\'\n]*)\''
    r"|//[^\n]*|/\*(?:(?!\*/).)*+(?:\*/)?|(?P<keep>`[^`\n]*+`)",
    re.DOTALL,
)
COMMENT = re.compile(
    r'(?P<keep>"""(?:[^"]|"(?!""))*+(?:"{3,})?|"(?:[^"\\\n]|\\.)*+"?)'
    r"|//[^\n]*|/\*(?:(?!\*/).)*+(?:\*/)?",
    re.DOTALL,
)
VALUE = r'"[^"\n$]*"|[A-Za-z_][\w.]*'
MODULE = re.compile(rf'"([\w.-]+)"\s*(%{{1,3}})\s*(?:"([\w.-]+)"|\w+)\s*%\s*({VALUE})([^\n,)]*)')
IMPORT = re.compile(r"(?<![\w.$`])import[ \t]+(?=[A-Za-z_`])")
NOT_FOR_USE = re.compile(r"%\s*(?:\"[^\"]*\"|\w+)")


def load_project(root: Path) -> PinnedProject:
    config = engine.read_config(root)
    texts = [hide(COMMENT, engine.read_manifest(root, MANIFEST))]
    folder = root / "project"
    if folder.is_dir():
        for path in sorted(folder.glob("*.scala")):
            texts.append(hide(COMMENT, engine.read_manifest(folder, path.name)))
    text = "\n".join(texts)
    values: dict[str, str | None] = {}
    for match in re.finditer(r'\bval\s+(\w+)\s*(?::\s*String\s*)?=\s*"([^"\n$]*)"', text):
        same = values.get(match[1], match[2]) == match[2]
        values[match[1]] = match[2] if same else None

    def value(written: str) -> str | None:
        if written.startswith('"'):
            return written.strip('"')
        return values.get(written.rpartition(".")[2])

    language = None
    if said := re.search(rf"\bscalaVersion\s*:=\s*({VALUE})", text):
        language = value(said[1])
    parts = (language or "").split(".")
    ending = f"_{'3' if parts[0] == '3' else '.'.join(parts[:2])}" if language else None
    found: dict[str, str] = {}
    skipped = []
    for match in MODULE.finditer(text):
        group, sign, artifact, version, rest = match.groups()
        name = f"{group}:{artifact}"
        only = NOT_FOR_USE.search(rest)
        if artifact is None or (only and re.search(r"(?i)\b(?:test|it|provided)\b", only[0])):
            continue
        if sign == "%%%":
            continue  # For JavaScript or without a virtual machine.
        number = value(version)
        if number is None:
            skipped.append((name, "has a version that is not written there"))
        elif sign == "%%" and ending is None:
            skipped.append((name, "scalaVersion is not written in build.sbt"))
        else:
            found[name + (ending or "" if sign == "%%" else "")] = number
    sources, links = engine.find_sources(root, config, [], (".scala",))
    tests = re.compile(r"(?:^|/)(?:src/(?:test|it)|test|project)/")
    sources = [s for s in sources if not tests.search(s.relative_to(root).as_posix())]
    dependencies = [PinnedDependency(name, version) for name, version in found.items()]
    return PinnedProject(root, dependencies, sources, config.ignore, skipped + links)


class ScalaRegistry(MavenRegistry):
    def package(self, name: str, version: MavenVersion) -> ScalaPackage:  # type: ignore[override]
        classes = super().package(name, version)
        group, _, artifact = name.partition(":")
        # Scala 3 has what class files cannot say in files of its own.
        jar = self._fetch(Coordinates(group, artifact, version.text), "jar", MAX_ARCHIVE)
        found = read_zip(jar, (".tasty",), engine.MAX_SOURCES)
        return ScalaPackage(classes, found)


class ScalaPackage:
    def __init__(self, classes: JavaPackage, tasty: dict[str, bytes | None] | None = None) -> None:
        self.classes = classes
        self.size = classes.size
        self._tasty = tasty or {}
        self._said: set[bytes] | None = None

    def state(self, symbol: Name) -> State:
        found = self.classes.state(symbol)
        if found is not State.MISSING:
            return found
        folder, _, last = symbol.owner.rpartition(".")
        # A package can give things other names, which only its signature tells. It can also have
        # them from anywhere else in the same release.
        inside = [n for n, _ in self.classes.files_in(folder.replace(".", "/"))]
        is_plain = not self._tasty and not any(n.startswith("package") for n in inside)
        if is_plain or last.encode() not in self._words():
            return State.MISSING
        return State.UNKNOWN

    def _words(self) -> set[bytes]:
        if self._said is None:
            word = re.compile(rb"[A-Za-z_$][\w$]*")
            self._said = {w for d in self._tasty.values() for w in word.findall(d or b"")}
            if None in self._tasty.values():
                return self._everything()
            for _, data in self.classes.files():
                try:
                    for text in constants(data or b""):
                        if text[:1] not in (b"(", b"L", b"["):
                            self._said.update(word.findall(text))
                        if len(text) > 20 and b"/" not in text[:20]:
                            self._said.update(word.findall(decoded(text)))
                except (ValueError, struct.error, IndexError):
                    return self._everything()
        return self._said

    def _everything(self) -> set[bytes]:
        self._said = _Everything()
        return self._said


class _Everything(set[bytes]):
    def __contains__(self, item: object) -> bool:
        return True


def constants(data: bytes) -> Iterator[bytes]:
    """The texts in a class file."""
    if data[:4] != b"\xca\xfe\xba\xbe":
        raise ValueError("not a class file")
    count = struct.unpack_from(">H", data, 8)[0]
    place, index = 10, 1
    sizes = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3, 16: 2,
             17: 4, 18: 4, 19: 2, 20: 2}  # fmt: skip
    while index < count:
        kind = data[place]
        if kind == 1:
            size = struct.unpack_from(">H", data, place + 1)[0]
            yield data[place + 3 : place + 3 + size]
            place += 3 + size
        elif kind in sizes:
            place += 1 + sizes[kind]
            index += kind in (5, 6)  # These take two places.
        else:
            raise ValueError("invalid constant")
        index += 1


def decoded(text: bytes) -> bytes:
    """Scala 2 packs the bytes of a signature into seven bits each, and adds one."""
    text = text.replace(b"\xc0\x80", b"\0")
    found = bytearray()
    bits = size = 0
    for byte in text:
        bits |= ((byte - 1) & 127) << size
        size += 7
        if size >= 8:
            found.append(bits & 255)
            bits >>= 8
            size -= 8
    return bytes(found)


# -- usages ----------------------------------------------------------------


def find_usages(text: engine.Text) -> Iterator[Usage]:
    code = hide(HIDDEN, text.raw)
    end = 0
    for match in IMPORT.finditer(code):
        if match.start() < end:
            continue
        for parts, position in _imported(code, match.end()):
            end = max(end, position)
            name = _outermost(parts)
            if name:
                yield text.usage(Name(name), position)  # type: ignore[arg-type]


def _imported(code: str, place: int) -> Iterator[tuple[list[str], int]]:
    """Each name of a statement, such as ``import a.{B, C => D}, e.F``."""
    path = re.compile(r"\s*(`[^`\n]+`|[\w$]+|\*)")
    while True:
        parts: list[str] = []
        start = place
        while match := path.match(code, place):
            start = match.start(1)
            parts.append(match[1].strip("`"))
            place = match.end()
            if code[place : place + 1] != ".":
                break
            place += 1
            if code[place : place + 1] == "{":
                end = min(closing(code, place), place + 5000)
                for item in re.finditer(r"[^,]+", code[place + 1 : end]):
                    words = re.split(r"\s+as\s+|=>", item[0].strip())
                    name = words[0].strip().strip("`")
                    if re.fullmatch(r"[\w$]+", name):
                        lead = len(item[0]) - len(item[0].lstrip())
                        yield [*parts, name], place + 1 + item.start() + lead
                place, parts = end + 1, []
                break
        if parts:
            yield parts, start
        after = re.compile(r"[ \t]*,").match(code, place)
        if not after:
            return
        place = after.end()


def _outermost(parts: list[str]) -> str | None:
    """The first class or object in a path, which is all that its file surely has."""
    for index, part in enumerate(parts):
        if part[:1].isupper():
            return ".".join(parts[: index + 1]) if index else None
        if not re.fullmatch(r"[a-z][\w]*", part):
            return None
    return None


def check(
    project: PinnedProject,
    registry: ScalaRegistry,
    locate: bool = True,
    upgrade: Upgrade | None = None,
) -> Result:
    for dependency in project.dependencies:
        group, _, artifact = dependency.name.partition(":")
        registry.direct.append(Coordinates(group, artifact, dependency.version))
    for name, _ in project.skipped:
        group, _, artifact = name.partition(":")
        if artifact:
            registry.unclear.append(Coordinates(group, artifact, ""))

    def read(newer: list[PinnedReleases[Any, Any]], result: Result) -> Iterable[Usage]:
        for path in project.sources if newer else []:
            try:
                yield from find_usages(engine.Text(path))
            except OSError as exc:
                result.unparsed.append((path, str(exc)))

    return check_pinned(project, registry, read, locate, upgrade=upgrade)
