"""R: packages on CRAN, whose file NAMESPACE says what others can use."""

from __future__ import annotations

import bz2
import lzma
import re
import zlib
from collections.abc import Iterable
from html import unescape
from pathlib import Path
from typing import Any

from ..api import ArchiveError, State, read_tar
from ..check import Result
from ..index import MAX_INDEX, PackageIndexError, TooLargeError, cache_dir, get
from ..metadata import ProjectError
from ..ruby.version import GemVersion, Requirement
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import Dependency, Item, TextProject, TextReleases, closing, hide, split_top

DEFAULT_REGISTRY = "https://cran.r-project.org/"
MANIFEST = "DESCRIPTION"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]")
# They come with R, and have its version.
OF_R = {
    "base", "compiler", "datasets", "grDevices", "graphics", "grid", "methods", "parallel",
    "splines", "stats", "stats4", "tcltk", "tools", "utils",
}  # fmt: skip
_RAW = "|".join(
    rf"{a}(?:(?!{b}(?P=dashes)(?P=quote)).)*+(?:{b}(?P=dashes)(?P=quote))?"
    for a, b in ((r"\(", r"\)"), (r"\[", r"\]"), (r"\{", r"\}"))
)
RAW = rf"(?<![\w.])[rR](?P<quote>[\"'])(?P<dashes>-*)(?:{_RAW})"
HIDDEN = re.compile(
    rf"#[^\n]*|{RAW}"
    r'|"(?:[^"\\]|\\.)*+"?|\'(?:[^\'\\]|\\.)*+\'?|(?P<keep>`[^`\n]*+`)',
    re.DOTALL,
)
COMMENT = re.compile(
    rf"(?P<keep>{RAW}|\"(?:[^\"\\]|\\.)*+\"?|'(?:[^'\\]|\\.)*+'?|`[^`\n]*+`?)|#[^\n]*", re.DOTALL
)
QUALIFIED = re.compile(
    r"(?<![\w.:])([A-Za-z][A-Za-z0-9.]*)[ \t]*(?<!:)::(?!:)[ \t]*(`[^`\n]+`|[A-Za-z.][\w.]*)"
)
DIRECTIVE = re.compile(r"(?<![\w.])([A-Za-z]\w*)\s*\(")
WORD = re.compile(r"[\w.%<>\[\]$@!+*/^&|=:-]+")
IMPORTED = {"importFrom", "importClassesFrom", "importMethodsFrom"}
MAX_DATA = 20 * 1024 * 1024
DATA = (".rda", ".RData", ".rdata")
TABLES = (".csv", ".tab", ".txt", ".csv.gz", ".csv.bz2", ".csv.xz", ".txt.gz", ".tab.gz")


def is_project(root: Path) -> bool:
    try:
        text = engine.read_manifest(root, MANIFEST)
    except ProjectError:
        return False
    return bool(re.search(r"^Package:", text, re.MULTILINE))


def fields(text: str) -> dict[str, str]:
    """The fields of a DESCRIPTION, whose values can go on in indented lines."""
    found: dict[str, str] = {}
    last = ""
    for line in text.splitlines():
        if line[:1] in (" ", "\t"):
            if last:
                found[last] += "\n" + line
        elif ":" in line:
            last, _, value = line.partition(":")
            found[last] = value
    return {k: v.strip() for k, v in found.items()}


def load_project(root: Path) -> TextProject:
    config = engine.read_config(root)
    about = fields(engine.read_manifest(root, MANIFEST))
    if "Package" not in about:
        raise ProjectError(f"{MANIFEST} does not name a package")
    found: dict[str, list[str]] = {}
    skipped = []
    for key in ("Depends", "Imports"):
        for part in about.get(key, "").split(","):
            match = re.fullmatch(
                r"([A-Za-z][\w.]*)\s*(?:\(\s*([<>=!]+)\s*([^\s)]+)\s*\))?", part.strip()
            )
            if not match:
                if part.strip():
                    skipped.append((part.strip()[:80], "is declared in a way that is not known"))
                continue
            name = match[1]
            if name == "R" or name in OF_R:
                continue
            found.setdefault(name, [])
            if match[2]:
                found[name].append(f"{match[2].replace('==', '=')} {match[3]}")
    dependencies = []
    for name, conditions in found.items():
        try:
            dependencies.append(Dependency(name, requirement(conditions)))
        except ValueError:
            skipped.append((name, "is declared with something that is not a range of versions"))
    sources, links = engine.find_sources(root, config, ["R"], (".R", ".r"))
    if (root / "NAMESPACE").is_file():
        sources.append(root / "NAMESPACE")
    return TextProject(root, dependencies, sources, config.ignore, skipped + links)


def requirement(conditions: list[str]) -> Requirement:
    # A dash is only another dot in R.
    parsed = Requirement.parse(re.sub(r"[-_]", ".", c) for c in conditions)
    return Requirement(", ".join(conditions) or "any version", parsed.conditions)


# -- releases --------------------------------------------------------------


class RRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()

    def releases(self, name: str) -> dict[GemVersion, str]:
        if not NAME.fullmatch(name):
            raise PackageIndexError(f"invalid package name {name!r}")
        try:
            about = get(f"{self.url}web/packages/{name}/DESCRIPTION", MAX_INDEX)[0]
        except PackageIndexError as exc:
            if str(exc).startswith("HTTP 404"):
                raise ValueError("not on CRAN") from exc
            raise
        newest = fields(about.decode("utf-8", "replace")).get("Version", "")
        try:
            listing = get(f"{self.url}src/contrib/Archive/{name}/", MAX_INDEX)[0]
        except PackageIndexError as exc:
            if not str(exc).startswith("HTTP 404"):  # There is only one release.
                raise
            listing = b""
        found = {}
        files = re.findall(r'href="([^"/]+)\.tar\.gz"', listing.decode("utf-8", "replace"))
        for text in (unescape(f).partition("_") for f in files):
            if text[0] == name and re.fullmatch(r"[0-9][0-9.-]*", text[2]):
                url = f"{self.url}src/contrib/Archive/{name}/{name}_{text[2]}.tar.gz"
                found[engine.dotted(text[2])] = url
        if not re.fullmatch(r"[0-9][0-9.-]*", newest):
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}")
        found[engine.dotted(newest)] = f"{self.url}src/contrib/{name}_{newest}.tar.gz"
        return dict(sorted(found.items()))

    def package(self, name: str, version: Any, release: str) -> RPackage:
        try:
            data = engine.fetch(release, self.cache)
        except PackageIndexError as exc:
            if not str(exc).startswith("HTTP 404"):
                raise
            # The newest one moves when there is another.
            archive = f"{self.url}src/contrib/Archive/{name}/{release.rpartition('/')[2]}"
            data = engine.fetch(archive, self.cache)
        return read_package(name, data)


def read_package(name: str, data: bytes) -> RPackage:
    try:
        endings = ("/NAMESPACE", ".R", ".r", ".S", ".q", "/datalist", *DATA, *TABLES)
        raw = read_tar(data, endings, None, engine.MAX_SOURCES)
    except ArchiveError as exc:
        if "too " in str(exc):
            raise TooLargeError(str(exc)) from exc
        raise
    return RPackage(name, {p.partition("/")[2]: d for p, d in raw.items() if "/" in p})


class RPackage:
    def __init__(self, name: str, files: dict[str, bytes | None]) -> None:
        self.name = name
        self.size = sum(len(d or b"") for d in files.values())
        self.exports: set[str] = set()
        self.unclear: set[str] = set()  # exported only under a condition
        self.patterns: list[str] = []
        self.is_clear = files.get("NAMESPACE") is not None
        self._data = {p.partition("/")[2]: d for p, d in files.items() if p.startswith("data/")}
        self._unpacked: dict[str, bytes | None] = {}
        code = [
            (d or b"").decode("utf-8", "replace") for p, d in files.items() if p.startswith("R/")
        ]
        self._code = code
        self._defined: set[str] | None = None
        # What gives names to things in ways that the text does not show.
        self._makes_names = "R/sysdata.rda" in files or any(
            re.search(r"\b(?:assign|makeActiveBinding|delayedAssign|list2env|eval)\s*\(", c)
            for c in code
        )
        self._read_whole = all(d is not None for p, d in files.items() if p.startswith("R/"))
        self._namespace(hide(COMMENT, (files.get("NAMESPACE") or b"").decode("utf-8", "replace")))

    def _namespace(self, text: str) -> None:
        self._mentioned = set(re.split(r"[\s,()\"'`]+", text))
        shape = _shape(text)
        end = 0
        until = 0  # the end of what depends on a condition
        for match in DIRECTIVE.finditer(shape):
            if match.start() < end:
                continue
            start = match.end() - 1
            stop = closing(shape, start)
            if match[1] == "if":
                # What follows is only there for some versions of R or systems.
                block = re.compile(r"\s*\{").match(shape, stop + 1)
                last = closing(shape, block.end() - 1) if block else text.find("\n", stop)
                until = max(until, last if last >= 0 else len(text))
                end = stop
                continue
            end = stop
            names = [_plain(part) for _, part in _parts(text, shape, start + 1, stop)]
            is_sure = match.start() >= until
            target = self.exports if is_sure else self.unclear
            if match[1] in ("export", "exportClasses", "exportMethods", "exportClass"):
                for item in names:
                    if re.search(r"[(]|^except\s*=", item):
                        self.is_clear = False
                    target.add(item)
            elif match[1] in ("exportPattern", "exportClassPattern"):
                self.patterns += names
        if re.search(r"(?<![\w.])(?:for|while|eval|do\.call|lapply)\s*\(", shape):
            self.is_clear = False

    def state(self, symbol: Item) -> State:
        if not symbol.parts:
            return State.EXISTS
        name = symbol.parts[0]
        if name in self.exports:
            return State.EXISTS
        if not self.is_clear or name in self.unclear:
            return State.UNKNOWN
        data = self._in_data(name)
        if data is not State.MISSING:
            return data
        if self.patterns and self._may_match(name):
            return State.UNKNOWN if not self._defines(name) else State.EXISTS
        # Nothing there should have the name, unless it is not what it looks like.
        return State.UNKNOWN if name in self._mentioned else State.MISSING

    def _may_match(self, name: str) -> bool:
        """Whether a pattern exports the name, if anything could define it."""
        if self._read_whole and not self._makes_names and not self._mentions(name):
            return False
        for pattern in self.patterns:
            # Those of R differ a little from those of Python, so only trust the usual ones.
            if not re.fullmatch(r"\^?(?:\[\^?[\\.\w:\[\]-]*\]|[\w.])\+?\*?", pattern):
                return True
            simple = pattern.replace("[[:alpha:]]", "[a-zA-Z]").replace("[:alpha:]", "a-zA-Z")
            try:
                if "[:" in simple or re.search(simple, name):
                    return True
            except re.error:
                return True
        return False

    def _mentions(self, name: str) -> bool:
        if self._defined is None:
            self._defined = {w.strip("`") for c in self._code for w in _names(c)}
        return name in self._defined

    def _defines(self, name: str) -> bool:
        pattern = re.compile(rf"^[ \t]*[`\"']?{re.escape(name)}[`\"']?\s*(?:<-|=)", re.MULTILINE)
        return any(pattern.search(code) for code in self._code)

    def _in_data(self, name: str) -> State:
        """Data sets are not in NAMESPACE. A file can have several, with other names."""
        for path, data in self._data.items():
            stem = path.partition(".")[0]
            if stem == name:
                return State.EXISTS
            if path == "datalist" or path.lower().endswith(".r"):
                text = (data or b"").decode("utf-8", "replace")
                if data is None or name in re.split(r"[^\w.]+", text):
                    return State.UNKNOWN
            elif path.endswith(DATA):
                content = self._unpack(path)
                # How R stores a name: its length, and then the text.
                wanted = len(name.encode()).to_bytes(4, "big") + name.encode()
                if content is None or wanted in content:
                    return State.UNKNOWN
        return State.MISSING

    def _unpack(self, path: str) -> bytes | None:
        if path not in self._unpacked:
            total = sum(len(d or b"") for d in self._unpacked.values())
            is_small = total < MAX_DATA
            self._unpacked[path] = unpack_data(self._data[path] or b"") if is_small else None
        return self._unpacked[path]


def unpack_data(data: bytes) -> bytes | None:
    """What is in a file of saved objects, or None if it is not understood."""
    try:
        if data[:2] == b"\x1f\x8b":
            found = zlib.decompressobj(31).decompress(data, MAX_DATA + 1)
        elif data[:3] == b"BZh":
            found = bz2.BZ2Decompressor().decompress(data, MAX_DATA + 1)
        elif data[:6] == b"\xfd7zXZ\0":
            found = lzma.LZMADecompressor(memlimit=512 * 1024 * 1024).decompress(data, MAX_DATA + 1)
        else:
            found = data
    except (zlib.error, OSError, lzma.LZMAError, EOFError, ValueError):
        return None
    return found if len(found) <= MAX_DATA and found[:5] in (b"RDX2\n", b"RDX3\n") else None


def _names(code: str) -> set[str]:
    return set(re.findall(r"`[^`\n]+`|[\w.]+", code))


def _shape(text: str) -> str:
    """Without what is in quotes, which may have brackets."""
    return hide(HIDDEN, text, keep="")


def _parts(text: str, shape: str, start: int, stop: int) -> list[tuple[int, str]]:
    return [
        (start + at, text[start + at : start + at + len(part)])
        for at, part in split_top(shape[start:stop])
    ]


def _plain(text: str) -> str:
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'`":
        return re.sub(r"\\(.)", r"\1", text[1:-1])
    return text


# -- usages ----------------------------------------------------------------


def find_usages(texts: list[engine.Text], known: dict[str, str]) -> Iterable[Usage]:
    asks = re.compile(
        r"(?:packageVersion|is_installed|getNamespaceExports|check_installed|asNamespace"
        r"|getNamespace|packageDescription)\s*\(\s*(?:pkg\s*=\s*)?[\"']([\w.]+)[\"']"
    )
    checked = {m[1] for t in texts for m in asks.finditer(hide(COMMENT, t.raw))}
    for text in texts:
        if text.path.name == "NAMESPACE":
            yield from _imports(text, known, checked)
            continue
        here = {m[1] for m in asks.finditer(hide(COMMENT, text.raw))}
        for match in QUALIFIED.finditer(hide(HIDDEN, text.raw)):
            if match[1] in known:
                name = match[2].strip("`")
                item = Item(match[1], (name,), f"{match[1]}::{name}")
                yield text.usage(item, match.start(), match[1] in here)


def _imports(text: engine.Text, known: dict[str, str], checked: set[str]) -> Iterable[Usage]:
    code = hide(COMMENT, text.raw)
    shape = _shape(code)
    # Where a condition is, somebody has thought of it.
    is_conditional = bool(re.search(r"(?<![\w.])if\s*\(", code))
    end = 0
    for match in DIRECTIVE.finditer(shape):
        if match[1] not in IMPORTED or match.start() < end:
            continue
        end = closing(shape, match.end() - 1)
        parts = _parts(code, shape, match.end(), end)
        package = _plain(parts[0][1])
        for start, part in parts[1:]:
            name = _plain(part)
            if package in known and name and "=" not in name.strip("=<>!"):
                place = start + len(part) - len(part.lstrip())
                item = Item(package, (name,), f"{package}::{name}")
                yield text.usage(item, place, is_conditional)


def check(
    project: TextProject,
    registry: RRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    texts = engine.read_all(project)
    names = {d.name: d.name for d in project.dependencies}
    used = {u.symbol.package for u in find_usages(texts, names) if not u.guarded}

    def read(ready: list[TextReleases], result: Result) -> Iterable[Usage]:
        found = engine.read_all(project, result)
        return find_usages(found, {r.name: r.name for r in ready})

    result = engine.check(
        project, registry, read, lambda d: d.name in used, locate, between, upgrade
    )
    whole = _imported_whole(texts)
    for name in [n for n in result.unused if n in whole]:
        result.unused.remove(name)
        result.skipped.append((name, "is imported as a whole, so what is used is not known"))
    return result


def _imported_whole(texts: list[engine.Text]) -> set[str]:
    found = set()
    for text in texts:
        if text.path.name == "NAMESPACE":
            code = hide(COMMENT, text.raw)
            for inner in re.findall(r"(?<![\w.])import\s*\(([^()]*)\)", code):
                found |= set(re.findall(r"[\w.]+", inner))
    return found
