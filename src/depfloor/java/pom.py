"""Read pom.xml files, and what they inherit from parents and import from BOMs."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from xml.parsers import expat

from ..files import read_inside, read_source
from ..metadata import local

MAX_DEPTH = 12  # parents of parents, and BOMs in BOMs
MAX_XML_DEPTH = 60
MAX_NEARBY = 500  # modules of one project
MAX_POMS = 600  # to read in one run
MAX_NODES = 200_000  # of one file; the longest BOMs have 40,000
MAX_FILE = 5 * 1024 * 1024
MAX_MEMORY = 200 * 1024 * 1024  # bytes to keep in one run, about
MAX_WORK = 1_000_000  # dependencies to look at in one run
MAX_LENGTH = 300  # of a group, a version, and so on
MAX_SETTING = 10_000
PER_NODE, PER_MANAGED = 100, 150  # bytes that they take, about
UNCLEAR = "?"  # stands for a version that is not known
PROPERTY = re.compile(r"\$\{([^${}]{1,200})\}")


@dataclass(slots=True)
class Node:
    tag: str
    text: str = ""
    children: Sequence[Node] = ()

    def find(self, *path: str) -> Node | None:
        node: Node | None = self
        for tag in path:
            node = next((c for c in node.children if c.tag == tag), None) if node else None
        return node

    def value(self, *path: str) -> str:
        node = self.find(*path)
        return node.text.strip() if node else ""

    def all(self, *path: str) -> Sequence[Node]:
        node = self.find(*path)
        return node.children if node else ()


def parse_xml(data: bytes) -> Node:
    """Raises ``ValueError``. Definitions of entities are refused, as they can explode."""
    root = Node("")
    stack = [root]
    count = 0
    parser = expat.ParserCreate()
    parser.buffer_text = True

    def start(tag: str, attributes: dict[str, str]) -> None:
        nonlocal count
        count += 1
        if len(stack) > MAX_XML_DEPTH or count > MAX_NODES:
            raise ValueError("too deeply nested, or too long")
        node = Node(tag.rpartition(":")[2])
        above = stack[-1]
        if isinstance(above.children, list):
            above.children.append(node)
        else:
            above.children = [node]
        stack.append(node)

    def end(tag: str) -> None:
        stack.pop()

    def text(content: str) -> None:
        texts.setdefault(id(stack[-1]), (stack[-1], []))[1].append(content)

    def refuse(*args: object) -> None:
        raise ValueError("it has a document type definition")

    texts: dict[int, tuple[Node, list[str]]] = {}
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.StartDoctypeDeclHandler = refuse
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, LookupError) as exc:
        raise ValueError(f"invalid XML: {exc}") from exc
    for node, parts in texts.values():
        node.text = "".join(parts)
    return root.children[0]


@dataclass(frozen=True)
class Coordinates:
    group: str
    artifact: str
    version: str
    classifier: str = ""

    @property
    def name(self) -> str:
        return f"{self.group}:{self.artifact}"


@dataclass(frozen=True)
class Required:
    """A dependency of a project or package. ``version`` is empty if nothing declares it."""

    group: str
    artifact: str
    version: str
    scope: str = "compile"
    type: str = "jar"
    classifier: str = ""

    @property
    def name(self) -> str:
        return f"{self.group}:{self.artifact}"


Key = tuple[str, str, str, str]
Managed = dict[Key, tuple[str, str]]  # version and scope


class UnreachableError(ValueError):
    """The registry did not answer, which is not the fault of the project."""


@dataclass
class Pom:
    """A pom.xml together with what it inherits."""

    coordinates: Coordinates
    packaging: str
    properties: dict[str, str]  # with ${...} in them; see ``fill``
    managed: Managed
    dependencies: list[Required]
    node: Node
    broken: ValueError | None = None  # why a BOM is missing

    def fill(self, text: str) -> str:
        return _fill(text, self.properties, MAX_SETTING)


class PomReader:
    def __init__(self, fetch: Callable[[Coordinates], bytes]) -> None:
        """``fetch`` raises ``ValueError`` if there is no such file."""
        self.fetch = fetch
        self._nodes: dict[Coordinates | Path, Node | ValueError] = {}
        self._poms: dict[Coordinates | Path, Pom | ValueError] = {}
        self._memory = MAX_MEMORY
        self._work = MAX_WORK
        self._nearby: dict[str, list[tuple[str, Path]]] | None = None  # the modules here

    def remote(self, wanted: Coordinates) -> Pom:
        """Raises ``ValueError`` if it cannot be understood."""
        return self._pom(replace(wanted, classifier=""), ())

    def local(self, path: Path) -> Pom:
        # Another project, or the same one after a change.
        self._nodes = {k: v for k, v in self._nodes.items() if isinstance(k, Coordinates)}
        self._poms = {k: v for k, v in self._poms.items() if isinstance(k, Coordinates)}
        self._nearby = None
        self._keep(path.resolve(), read_inside(path.parent, path.name))
        return self._pom(path.resolve(), ())

    def _pom(self, wanted: Coordinates | Path, importing: tuple[Coordinates | Path, ...]) -> Pom:
        if wanted not in self._poms:
            if len(importing) > MAX_DEPTH:
                raise ValueError("too many BOMs in BOMs")
            self._spend()
            try:
                pom = self._effective(wanted, (*importing, wanted))
                self._poms[wanted] = pom
                self._spend(memory=PER_MANAGED * len(pom.managed))
            except ValueError as exc:
                self._poms[wanted] = exc
        found = self._poms[wanted]
        if isinstance(found, ValueError):
            raise found
        return found

    def _spend(self, memory: int = 0, work: int = 0) -> None:
        """Once there was too much, nothing more is read in this run."""
        self._memory -= memory
        self._work -= work
        if self._memory < 0 or self._work < 0:
            raise ValueError("too many POM files, or too long ones")

    def _keep(self, wanted: Coordinates | Path, data: bytes) -> None:
        self._spend(memory=len(data) + PER_NODE * data.count(b"<"))
        self._nodes[wanted] = parse_xml(data)

    def _node(self, wanted: Coordinates | Path) -> Node:
        """Also remembers what cannot be read, as many files can ask for it."""
        if wanted not in self._nodes:
            if len(self._nodes) >= MAX_POMS:
                raise ValueError("too many POM files")
            try:
                self._spend()
                if isinstance(wanted, Path):
                    self._keep(wanted, read_source(wanted, MAX_FILE))
                else:
                    self._keep(wanted, self.fetch(wanted))
            except ValueError as exc:
                self._nodes[wanted] = exc
            except OSError as exc:
                self._nodes[wanted] = ValueError(str(exc))
        found = self._nodes[wanted]
        if isinstance(found, ValueError):
            raise found
        return found

    def _effective(
        self, wanted: Coordinates | Path, importing: tuple[Coordinates | Path, ...]
    ) -> Pom:
        node = self._node(wanted)
        path = wanted if isinstance(wanted, Path) else None
        chain, top = [node], path
        while parent := chain[-1].find("parent"):
            if len(chain) > MAX_DEPTH:
                raise ValueError("too many parents")
            above, path = self._parent(parent, path)
            chain.append(above)
            top = path or top
        self._spend(work=sum(_length(level) for level in chain))
        properties: dict[str, str] = {}
        for item in reversed(chain):
            _add_properties(properties, item)
        own = node.value("version") or node.value("parent", "version")
        group = node.value("groupId") or node.value("parent", "groupId")
        for prefix in ("project.", "pom.", ""):
            properties[f"{prefix}version"] = own
            properties[f"{prefix}groupId"] = group
            properties[f"{prefix}artifactId"] = node.value("artifactId")
        properties["project.parent.version"] = node.value("parent", "version")
        properties["project.parent.groupId"] = node.value("parent", "groupId")

        def fill(text: str) -> str:
            return _fill(text, properties)

        def read(item: Node) -> Required:
            return Required(
                fill(item.value("groupId")),
                fill(item.value("artifactId")),
                fill(item.value("version")),
                fill(item.value("scope")),
                fill(item.value("type")) or "jar",
                fill(item.value("classifier")),
            )

        managed: Managed = {}
        imported: dict[Coordinates, None] = {}
        for level in chain:
            for part in (*_profiles(level)[0], level):
                for item in part.all("dependencyManagement", "dependencies"):
                    entry = read(item)
                    if entry.scope == "import":
                        imported[Coordinates(entry.group, entry.artifact, entry.version)] = None
                    else:
                        managed.setdefault(_key(entry), (entry.version, entry.scope))
        broken: ValueError | None = None
        for bom in imported:
            try:
                near = self._module(bom, top) if top and bom.version == fill(own) else None
                if (near or bom) in importing:
                    continue
                found = self._pom(near or bom, importing)
            except ValueError as exc:
                broken = _worse(broken, exc)
                continue
            self._spend(work=len(found.managed) // 10)
            for key, value in found.managed.items():
                # The BOM that is missing came first, and could have another version.
                managed.setdefault(key, (UNCLEAR, value[1]) if broken else value)
            broken = _worse(broken, found.broken)
        dependencies: dict[Key, Required] = {}
        for level in chain:
            here: dict[Key, Required] = {}
            for part in (level, *_profiles(level)[0]):
                for item in part.all("dependencies"):
                    entry = read(item)
                    version, scope = managed.get(_key(entry), (UNCLEAR if broken else "", ""))
                    here[_key(entry)] = replace(  # The last one counts.
                        entry,
                        version=entry.version or version,
                        scope=entry.scope or scope or "compile",
                    )
            for key, entry in here.items():
                dependencies.setdefault(key, entry)
        return Pom(
            Coordinates(fill(group), fill(node.value("artifactId")), fill(own)),
            fill(node.value("packaging")) or "jar",
            properties,
            managed,
            list(dependencies.values()),
            node,
            broken,
        )

    def _module(self, wanted: Coordinates, top: Path) -> Path | None:
        """The pom.xml of a module that belongs to the project below ``top``."""
        if self._nearby is None:
            self._nearby = {}
            count = 0
            for folder, folders, names in os.walk(top.parent):
                folders[:] = [
                    f
                    for f in folders
                    if f not in ("src", "target")
                    and f[0] != "."
                    and not Path(folder, f).is_junction()
                ]
                if "pom.xml" in names:
                    path = Path(folder).resolve() / "pom.xml"
                    count += 1
                    try:
                        node = parse_xml(read_source(path, MAX_FILE))
                    except (OSError, ValueError):
                        continue
                    group = node.value("groupId") or node.value("parent", "groupId")
                    self._nearby.setdefault(node.value("artifactId"), []).append((group, path))
                if count >= MAX_NEARBY:
                    break
        for group, path in self._nearby.get(wanted.artifact, ()):
            if group == wanted.group or "${" in group:
                return path
        return None

    def _parent(self, parent: Node, path: Path | None) -> tuple[Node, Path | None]:
        wanted = Coordinates(*(parent.value(t) for t in ("groupId", "artifactId", "version")))
        if path:
            relative = parent.find("relativePath")
            where = local(relative.text.strip() if relative else "../pom.xml")
            near = path.parent / where if where else None
            if near and near.is_dir():
                near /= "pom.xml"
            if near and near.is_file():
                near = near.resolve()
                node = self._node(near)
                if _is_called(node, wanted):
                    return node, near
        return self._node(wanted), None


def _length(node: Node) -> int:
    parts = (node, *node.all("profiles"))
    kinds = ("properties",), ("dependencies",), ("dependencyManagement", "dependencies")
    return sum(len(part.all(*kind)) for part in parts for kind in kinds)


def _is_called(node: Node, wanted: Coordinates) -> bool:
    if node.value("artifactId") != wanted.artifact:
        return False
    properties: dict[str, str] = {}
    _add_properties(properties, node)
    for tag, expected in (("groupId", wanted.group), ("version", wanted.version)):
        found = _fill(node.value(tag) or node.value("parent", tag), properties)
        is_range = tag == "version" and expected.startswith(("[", "("))
        if found != expected and not is_range and "${" not in found + expected:
            return False
    return True


def _profiles(node: Node) -> tuple[list[Node], list[Node]]:
    """Those that are active by default, and those that depend on the computer."""
    default, other = [], []
    for profile in node.all("profiles"):
        if activation := profile.find("activation"):
            if activation.value("activeByDefault") == "true":
                default.append(profile)
            if any(c.tag != "activeByDefault" for c in activation.children):
                other.append(profile)
    return default, other


def _add_properties(properties: dict[str, str], node: Node) -> None:
    default, other = _profiles(node)
    for item in node.all("properties"):
        properties[item.tag] = item.text.strip()
    # Those that are active by default are not if another one is.
    for profiles, certain in ((default, not other), (other, False)):
        for profile in profiles:
            for item in profile.all("properties"):
                if certain:
                    properties[item.tag] = item.text.strip()
                elif properties.get(item.tag) != item.text.strip():
                    properties[item.tag] = UNCLEAR


def _worse(old: ValueError | None, new: ValueError | None) -> ValueError | None:
    """An error of the registry says more than that something does not exist."""
    return new if old is None or isinstance(new, UnreachableError) else old


def _key(item: Required) -> Key:
    return item.group, item.artifact, item.type, item.classifier


def _fill(text: str, properties: dict[str, str], limit: int = MAX_LENGTH) -> str:
    """Replace ``${name}``. What is not known stays, and what is too long is unclear."""
    for _ in range(8):
        if len(text) > limit:
            return UNCLEAR
        parts, size, end = [], 0, 0
        for match in PROPERTY.finditer(text):
            value = properties.get(match[1], match[0])
            parts += [text[end : match.start()], value]
            size += len(parts[-2]) + len(value)
            end = match.end()
            if size > limit:
                return UNCLEAR
        filled = "".join([*parts, text[end:]])
        if filled == text:
            break
        text = filled
    return text if len(text) <= limit else UNCLEAR
