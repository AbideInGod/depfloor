"""Read pom.xml files, and what they inherit from parents and import from BOMs."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.parsers import expat

from ..metadata import local

MAX_DEPTH = 12  # parents of parents, and BOMs in BOMs
MAX_XML_DEPTH = 60
MAX_NEARBY = 500  # modules of one project
MAX_POMS = 600  # to read in one run
MAX_MANAGED = 1_000_000  # versions from BOMs, to keep in one run
MAX_LENGTH = 300  # of a group, a version, and so on
MAX_SETTING = 10_000
UNCLEAR = "?"  # stands for a version that is not known
PROPERTY = re.compile(r"\$\{([^${}]{1,200})\}")


@dataclass
class Node:
    tag: str
    text: str = ""
    children: list[Node] = field(default_factory=list)

    def find(self, *path: str) -> Node | None:
        node: Node | None = self
        for tag in path:
            node = next((c for c in node.children if c.tag == tag), None) if node else None
        return node

    def value(self, *path: str) -> str:
        node = self.find(*path)
        return node.text.strip() if node else ""

    def all(self, *path: str) -> list[Node]:
        node = self.find(*path)
        return node.children if node else []


def parse_xml(data: bytes) -> Node:
    """Raises ``ValueError``. Definitions of entities are refused, as they can explode."""
    root = Node("")
    stack = [root]
    parser = expat.ParserCreate()

    def start(tag: str, attributes: dict[str, str]) -> None:
        if len(stack) > MAX_XML_DEPTH:
            raise ValueError("too deeply nested")
        node = Node(tag.rpartition(":")[2])
        stack[-1].children.append(node)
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
        self._poms: dict[Coordinates | Path, Pom] = {}
        self._kept = 0
        self._nearby: dict[str, list[tuple[str, Path]]] | None = None  # the modules here

    def remote(self, wanted: Coordinates) -> Pom:
        """Raises ``ValueError`` if it cannot be understood."""
        return self._pom(replace(wanted, classifier=""), ())

    def local(self, path: Path) -> Pom:
        # Another project, or the same one after a change.
        self._nodes = {k: v for k, v in self._nodes.items() if isinstance(k, Coordinates)}
        self._poms = {k: v for k, v in self._poms.items() if isinstance(k, Coordinates)}
        self._nearby = None
        return self._pom(path.resolve(), ())

    def _pom(self, wanted: Coordinates | Path, importing: tuple[Coordinates | Path, ...]) -> Pom:
        if wanted not in self._poms:
            if len(importing) > MAX_DEPTH:
                raise ValueError("too many BOMs in BOMs")
            pom = self._effective(wanted, (*importing, wanted))
            self._kept += len(pom.managed)
            if self._kept > MAX_MANAGED:
                raise ValueError("too many managed versions")
            self._poms[wanted] = pom
        return self._poms[wanted]

    def _node(self, wanted: Coordinates | Path) -> Node:
        """Also remembers what cannot be read, as many files can ask for it."""
        if wanted not in self._nodes:
            if len(self._nodes) >= MAX_POMS:
                raise ValueError("too many POM files")
            try:
                data = wanted.read_bytes() if isinstance(wanted, Path) else self.fetch(wanted)
                self._nodes[wanted] = parse_xml(data)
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
            for key, (version, scope) in found.managed.items():
                # The BOM that is missing came first, and could have another version.
                managed.setdefault(key, (UNCLEAR if broken else version, scope))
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
                folders[:] = [f for f in folders if f not in ("src", "target") and f[0] != "."]
                if "pom.xml" in names:
                    path = Path(folder).resolve() / "pom.xml"
                    count += 1
                    try:
                        node = self._node(path)
                    except ValueError:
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
