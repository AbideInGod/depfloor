"""Swift: packages on GitHub, as the Swift Package Manager gets them."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..api import State
from ..check import Result
from ..javascript.semver import Range, SemVer
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import Dependency, Item, TextProject, TextReleases, closing, hide
from .github import GitHub, has_submodules, repository
from .swift_names import NAMES

MANIFEST = "Package.swift"
STRING = (
    r'(?<!#)(?P<hash>#+)"(?:(?!"(?P=hash)).)*+"(?P=hash)|"""(?:[^"\\]|\\.|"(?!""))*+(?:""")?'
    r'|"(?:[^"\\\n]|\\.)*+"?'
)
NOTE = r"//[^\n]*|/\*(?:(?!\*/).)*+(?:\*/)?"
HIDDEN = re.compile(f"{STRING}|{NOTE}", re.DOTALL)
COMMENT = re.compile(f"(?P<keep>{STRING})|{NOTE}", re.DOTALL)
KINDS = r"(?:struct|class|enum|protocol|actor|typealias|associatedtype|macro|extension)"
MODIFIERS = r"(?:(?:\w+(?:\([^()\n]*\))?|@\w+(?:\([^()\n]*\))?)\s+){0,8}?"
TYPE = re.compile(
    rf"\b(?:public|open|package)\s+{MODIFIERS}({KINDS})\s+(?:\w+\.)*([A-Z]\w*)"
    r"[ \t]*+(?:<[^>\n{]{0,500}>)?\s*+(?::([^{]{0,500}))?"
)
ANY_TYPE = re.compile(rf"\b{KINDS}\s+(?:\w+\.)*([A-Z]\w*)")
MEMBER = re.compile(r"\b(?:func|var|let|case|class|struct|enum|typealias)\s+`?([A-Za-z_]\w*)")
CASES = re.compile(r"\bcase\s+([^:\n{]+)")
IMPORT = re.compile(
    r"^[ \t]*(?:@\w+(?:\([^)\n]*\))?[ \t]+)*"
    r"(?:(?:public|package|internal|private|fileprivate)[ \t]+)?"
    r"import[ \t]+(?:(?:struct|class|enum|protocol|func|var|let|typealias|actor)[ \t]+)?(\w+)",
    re.MULTILINE,
)
# Those of the system that packages also may have, although Swift itself does not have them.
OF_SYSTEM = set(
    [
        "Animation",
        "AnyCancellable",
        "AnyPublisher",
        "AnyView",
        "App",
        "AsyncImage",
        "AttributedString",
        "Axis",
        "Binding",
        "Bindable",
        "Bundle",
        "Button",
        "ButtonStyle",
        "ByteCountFormatter",
        "Calendar",
        "Canvas",
        "Capsule",
        "CharacterSet",
        "Circle",
        "Color",
        "ColorScheme",
        "CompletionStream",
        "Context",
        "CoordinateSpace",
        "Data",
        "Date",
        "DateComponents",
        "DateFormatter",
        "DateInterval",
        "Decimal",
        "Dimension",
        "DispatchQueue",
        "Divider",
        "Edge",
        "EdgeInsets",
        "Ellipse",
        "EmptyView",
        "Environment",
        "EnvironmentKey",
        "EnvironmentObject",
        "EnvironmentValues",
        "Event",
        "FileHandle",
        "FileManager",
        "FocusState",
        "Font",
        "ForEach",
        "Form",
        "Formatter",
        "FormatStyle",
        "Future",
        "Gesture",
        "Geometry",
        "GeometryProxy",
        "GeometryReader",
        "Gradient",
        "Grid",
        "GridItem",
        "Group",
        "HStack",
        "HTTPURLResponse",
        "Host",
        "Image",
        "IndexPath",
        "IndexSet",
        "InputStream",
        "JSONDecoder",
        "JSONEncoder",
        "JSONSerialization",
        "Just",
        "Label",
        "Layout",
        "LazyHStack",
        "LazyVStack",
        "Link",
        "List",
        "Locale",
        "Lock",
        "LocalizedError",
        "Logger",
        "Material",
        "Measurement",
        "Menu",
        "Message",
        "Model",
        "ModifiedContent",
        "NavigationLink",
        "NavigationPath",
        "NavigationStack",
        "NavigationView",
        "Notification",
        "NotificationCenter",
        "Observable",
        "ObservableObject",
        "Operation",
        "OperationQueue",
        "OSAllocatedUnfairLock",
        "OutputStream",
        "Package",
        "Path",
        "Picker",
        "Pipe",
        "PreferenceKey",
        "PreviewProvider",
        "Process",
        "ProcessInfo",
        "Progress",
        "ProgressView",
        "PropertyListDecoder",
        "PropertyListEncoder",
        "Published",
        "Publisher",
        "Publishers",
        "Query",
        "Rectangle",
        "RoundedRectangle",
        "RunLoop",
        "Scene",
        "ScenePhase",
        "Schema",
        "ScrollView",
        "Section",
        "SecureField",
        "Settings",
        "Shape",
        "Slider",
        "Spacer",
        "State",
        "StateObject",
        "Stepper",
        "Stream",
        "Style",
        "Subject",
        "Subscriber",
        "Subscribers",
        "Subscription",
        "Suite",
        "Symbol",
        "Table",
        "TabView",
        "TaskGroup",
        "Test",
        "Text",
        "TextEditor",
        "TextField",
        "Thread",
        "TimeInterval",
        "TimeZone",
        "Timer",
        "Toggle",
        "Tab",
        "Toolbar",
        "Transaction",
        "Transition",
        "UnitPoint",
        "Unit",
        "URL",
        "URLComponents",
        "URLQueryItem",
        "URLRequest",
        "URLResponse",
        "URLSession",
        "UserDefaults",
        "UUID",
        "VStack",
        "View",
        "ViewBuilder",
        "ViewModifier",
        "Window",
        "WindowGroup",
        "XMLDocument",
        "XMLElement",
        "XMLNode",
        "XMLParser",
        "ZStack",
        "Zip",
    ]
)
# Protocols that give a type no members of its own.
PLAIN = {
    "Equatable", "Hashable", "Comparable", "Codable", "Encodable", "Decodable", "Sendable", "Error",
    "CustomStringConvertible", "CustomDebugStringConvertible", "Identifiable", "CaseIterable",
    "RawRepresentable", "LocalizedError", "String", "Int", "UInt", "UInt8", "UInt16", "UInt32",
    "AnyObject", "Any", "Actor", "Never", "class", "unchecked", "where",
}  # fmt: skip
# What a function or a type declares in angle brackets, as in ``func f<T: Equatable>``.
PARAMETERS = re.compile(
    r"\b(?:func\s+[^\s(<]+|init|subscript|(?:struct|class|enum|actor|typealias)\s+\w+)"
    r"\s*[?!]?\s*<([^>\n]{0,500})>"
)
USED = re.compile(r"(?<![\w.@#$`])([A-Z]\w*)(?:\.(?!\.)`?([A-Za-z_]\w*))?")
# Modules that come with the system, whose types packages do not have as well.
SYSTEM = {
    "Swift", "Foundation", "FoundationEssentials", "FoundationNetworking", "FoundationXML",
    "Dispatch", "Darwin", "Glibc", "Musl", "Android", "WinSDK", "ucrt", "CRT", "Bionic", "WASILibc",
    "UIKit", "AppKit", "SwiftUI", "Combine", "CoreGraphics", "CoreData", "CoreFoundation",
    "QuartzCore", "CoreImage", "CoreText", "CoreLocation", "MapKit", "AVFoundation", "WebKit",
    "Security", "CryptoKit", "Network", "os", "OSLog", "ObjectiveC", "XCTest", "Testing",
    "UserNotifications", "StoreKit", "WidgetKit", "Photos", "Metal", "SpriteKit", "SceneKit",
    "Observation", "Synchronization", "RegexBuilder", "Distributed", "Accelerate", "Cocoa",
    "SystemConfiguration", "MobileCoreServices", "UniformTypeIdentifiers", "CommonCrypto",
    "CoreServices", "IOKit", "zlib", "simd", "SwiftData", "Charts", "AuthenticationServices",
    "SafariServices", "LocalAuthentication", "CoreMotion", "CoreBluetooth", "MessageUI",
    "PackageDescription", "PackagePlugin", "CompilerPluginSupport", "DeveloperToolsSupport",
}  # fmt: skip
INHERITED = {
    "self", "Type", "Protocol", "init", "allCases", "rawValue", "none", "some", "default",
    "RawValue", "Element", "ID", "Body", "Value", "Index",
}  # fmt: skip


# -- projects --------------------------------------------------------------


def load_project(root: Path) -> TextProject:
    config = engine.read_config(root)
    text = hide(COMMENT, engine.read_manifest(root, MANIFEST))
    shape = hide(HIDDEN, text)
    dependencies: list[Dependency] = []
    skipped = []
    end = 0
    for match in re.finditer(r"\.package\s*\(", shape):
        if match.start() < end:
            continue
        end = closing(shape, match.end() - 1)
        inner = text[match.end() : end]
        address = re.search(r'\burl:\s*"([^"]*)"', inner)
        if not address:
            local = re.search(r'\b(?:path|id|name):\s*"([^"]*)"', inner)
            if local:
                skipped.append((local[1], "is not declared with an address"))
            continue
        name = repository(address[1])
        if not name:
            skipped.append((address[1].rpartition("@")[2][:100], "is not on GitHub"))
            continue
        try:
            dependencies.append(Dependency(name, _constraint(inner[address.end() :])))
        except ValueError:
            skipped.append((name, "is not declared with a range of versions"))
    folders = ["Sources", "Source", "src"]
    sources, links = engine.find_sources(root, config, folders, (".swift",))
    sources = [
        s for s in sources if s.name != MANIFEST and "Tests" not in s.relative_to(root).parts
    ]
    return TextProject(root, dependencies, sources, config.ignore, skipped + links)


def _constraint(text: str) -> engine.Constraint:
    version = r'"\s*([^"\s]+)\s*"'
    if exact := re.search(rf"\bexact\s*(?:\(|:)\s*{version}", text):
        return engine.Exactly(SemVer.parse(exact[1]))
    if minor := re.search(rf"upToNextMinor\s*\(\s*from:\s*{version}", text):
        first = SemVer.parse(minor[1])
        major_, minor_, _ = first.release
        return _between(minor[0], first, SemVer((major_, minor_ + 1, 0)))
    if start := re.search(rf"\bfrom:\s*{version}", text):
        first = SemVer.parse(start[1])
        return _between(f"from: {first}", first, SemVer((first.release[0] + 1, 0, 0)))
    if both := re.search(rf"{version}\s*(\.\.<|\.\.\.)\s*{version}", text):
        first, last = SemVer.parse(both[1]), SemVer.parse(both[3])
        if both[2] == "...":
            wanted = Range.parse(f">={first} <={last}")
            return Range(f"{first}...{last}", wanted.alternatives)
        return _between(both[0], first, last)
    raise ValueError("no range")


def _between(text: str, first: SemVer, last: SemVer) -> Range:
    shown = re.sub(r'[\s"]+', " ", text).strip()
    return Range(shown, Range.parse(f">={first} <{last}-0").alternatives)


# -- releases --------------------------------------------------------------


class SwiftRegistry(GitHub):
    def releases(self, name: str) -> dict[SemVer, str]:
        found = {}
        for tag, commit in self.tags(name).items():
            try:
                found[SemVer.parse(tag.removeprefix("v"))] = commit
            except ValueError:
                continue
        return dict(sorted(found.items()))

    def package(self, name: str, version: Any, release: str) -> SwiftPackage:
        return SwiftPackage(
            self.files(name, release, (".swift", ".h", ".modulemap", ".gitmodules"))
        )


class SwiftPackage:
    def __init__(self, files: engine.Files) -> None:
        self.size = files.size
        manifests = [t for p, t in files.items() if re.fullmatch(r"Package(@[^/]*)?\.swift", p)]
        manifest = "\n".join(hide(COMMENT, m) for m in manifests)
        self._manifest = set(re.findall(r"\w+", manifest))
        self.modules = set(
            re.findall(
                r"\.(?:target|library|systemLibrary|binaryTarget|macro|executableTarget|plugin)"
                r"\s*\(\s*name:\s*\"([\w.-]+)\"",
                manifest,
            )
        )
        self.is_clear = True  # unless something is not source code, or not there
        self._words: set[str] = set()
        self._types: set[str] = set()  # not those inside of others
        self._parents: dict[str, set[str]] = {}
        self._members: set[str] = set()
        self.passes_on: set[str] = set()  # modules whose names are also here
        for path, text in files.items():
            if path == ".gitmodules":
                self.is_clear &= not has_submodules(text)
                continue
            if path in manifests or re.match(r"(?:Tests?|Examples?|Benchmarks?)/", path):
                continue
            code = hide(HIDDEN, text)
            self._words |= set(re.findall(r"[^\W\d]\w*", code))
            if path.endswith(".swift"):
                self._read_types(code)
                self._members |= _members(code)
                self.passes_on |= set(re.findall(r"@_exported\s+import\s+(?:\w+\s+)?(\w+)", code))
        self.passes_on -= self.modules | SYSTEM
        self.is_clear &= files.is_complete and bool(manifests) and ".binaryTarget" not in manifest

    def _read_types(self, code: str) -> None:
        depth = 0
        place = 0
        for match in TYPE.finditer(code):
            depth += code.count("{", place, match.start()) - code.count("}", place, match.start())
            place = match.start()
            kind, name, parents = match.groups()
            if depth <= 0 and kind != "extension":
                self._types.add(name)
            found = self._parents.setdefault(name, set())
            found |= set(re.findall(r"[A-Za-z_]\w*", parents or ""))
            if kind in ("typealias", "macro", "associatedtype"):
                found.add("?")  # Its members are those of something else.

    def _is_whole(self, name: str) -> bool:
        """Whether all the members of a type are in this package."""
        parents = self._parents.get(name)
        return parents is not None and all(p in self._parents or p in PLAIN for p in parents)

    def state(self, symbol: Item) -> State:
        if not symbol.parts:
            return State.EXISTS
        if symbol.parts[0] == "import":
            name = symbol.parts[1]
            if name in self.modules:
                return State.EXISTS
            return State.UNKNOWN if name in self._manifest | self._words else State.MISSING
        last = symbol.parts[-1]
        is_member = len(symbol.parts) > 1
        if last in self._types or (is_member and (last in self._members or last in self._parents)):
            return State.EXISTS
        if is_member and not self._is_whole(symbol.parts[0]):
            return State.UNKNOWN
        if last in self._words or not self.is_clear or self.passes_on:
            return State.UNKNOWN
        return State.MISSING


def _members(code: str) -> set[str]:
    found = set(MEMBER.findall(code))
    for line in CASES.findall(code):
        found |= set(re.findall(r"(?:^|,)\s*`?([A-Za-z_]\w*)", re.sub(r"\([^()]*\)", "", line)))
    return found


# -- usages ----------------------------------------------------------------


@dataclass
class _File:
    text: engine.Text
    code: str
    imports: dict[str, int]
    asked: set[str]  # modules that the file can do without


def _read(project: TextProject, result: Result | None) -> list[_File]:
    found = []
    for text in engine.read_all(project, result):
        code = hide(HIDDEN, text.raw)
        imports = {m[1]: m.start(1) for m in reversed(list(IMPORT.finditer(code)))}
        asked = set(re.findall(r"\bcanImport\s*\(\s*(\w+)", code))
        found.append(_File(text, code, imports, asked))
    return found


def _usages(project: TextProject, ready: list[TextReleases], result: Result) -> Iterator[Usage]:
    files = _read(project, result)
    own = {s.relative_to(project.root).parts[1] for s in project.sources
           if len(s.relative_to(project.root).parts) > 2}  # fmt: skip
    declared: set[str] = set()
    members: set[str] = set()
    for file in files:
        declared |= {m[1] for m in ANY_TYPE.finditer(file.code) if not m[0].startswith("extension")}
        for inner in PARAMETERS.findall(file.code):
            declared |= set(re.findall(r"(?:^|,)\s*(?:each\s+)?([A-Z]\w*)", inner))
        end = 0
        for match in re.finditer(r"\bextension\s+[\w.]+[^{\n]*\{", file.code):
            if match.start() >= end:
                end = closing(file.code, match.end() - 1)
                members |= _members(file.code[match.end() : end])
    owners: dict[str, list[TextReleases]] = defaultdict(list)
    for releases in ready:
        for module in {
            m for p in releases.ends_of() if isinstance(p, SwiftPackage) for m in p.modules
        }:
            owners[module].append(releases)
    for file in files:
        sources: list[TextReleases] = []
        is_known = True
        for module, position in file.imports.items():
            if module in SYSTEM or module in own:
                continue
            found = owners.get(module, [])
            if len(found) != 1:
                is_known = False
                continue
            item = Item(found[0].name, ("import", module), f"module {module}")
            yield file.text.usage(item, position, module in file.asked)
            if found[0] not in sources and module not in file.asked:
                sources.append(found[0])
        if not is_known or not sources:
            continue  # A type may come from what is not read.
        has_system = any(m in SYSTEM - {"Swift"} for m in file.imports)
        chosen: dict[str, TextReleases | None] = {}
        for match in USED.finditer(file.code):
            name = match[1]
            if name in declared or name in NAMES or name in owners:
                continue
            if has_system and name in OF_SYSTEM:
                continue
            if name not in chosen:
                having = [r for r in sources if r.exists(Item(r.name, (name,)))]
                chosen[name] = having[0] if len(having) == 1 else None
            releases_ = chosen[name]
            if releases_ is None:
                continue
            yield file.text.usage(Item(releases_.name, (name,)), match.start())
            member = match[2]
            if member and member not in INHERITED | members:
                item = Item(releases_.name, (name, member))
                yield file.text.usage(item, match.start())


def check(
    project: TextProject,
    registry: SwiftRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    def read(ready: list[TextReleases], result: Result) -> Iterable[Usage]:
        return _usages(project, ready, result)

    return engine.check(project, registry, read, locate=locate, between=between, upgrade=upgrade)
