"""Elixir and Erlang: packages on Hex, whose modules have functions."""

from __future__ import annotations

import io
import re
import tarfile
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..api import ArchiveError, State, read_tar
from ..check import Result
from ..index import MAX_ARCHIVE, MAX_INDEX, PackageIndexError, cache_dir, get
from ..javascript.registry import Budget
from ..ruby.version import GemVersion, Requirement
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import AnyOf, Dependency, Item, TextProject, TextReleases, closing, hide, split_top

DEFAULT_REGISTRY = "https://repo.hex.pm/"
NAME = re.compile(r"[a-z][a-z0-9_]{0,100}")
SOURCES = (".ex", ".erl", ".hrl", ".xrl", ".yrl", ".erl.src")
_QUOTED = (
    r'"""(?:[^"\\]|\\.|"(?!""))*+(?:""")?'
    r"|'''(?:[^'\\]|\\.|'(?!''))*+(?:''')?"
    # What is in #{} can have texts of its own.
    r'|"(?:[^"\\#]|\\.|#\{(?:[^{}"\\]|\\.|"(?:[^"\\]|\\.)*+"|\{[^{}]*\})*+\}|#)*+"?'
    r"|(?<![\w?])'(?:[^'\\]|\\.)*+'?"
)
_SIGIL = (
    r'~[a-zA-Z]+(?:"""(?:[^"]|"(?!""))*+(?:""")?|\'\'\'(?:[^\']|\'(?!\'\'))*+(?:\'\'\')?'
    r"|\((?:[^)\\]|\\.)*+\)?|\[(?:[^\]\\]|\\.)*+\]?|\{(?:[^}\\]|\\.)*+\}?|<(?:[^>\\]|\\.)*+>?"
    r"|\|(?:[^|\\]|\\.)*+\|?|/(?:[^/\\\n]|\\.)*+/?|\"(?:[^\"\\]|\\.)*+\"?|'(?:[^'\\]|\\.)*+'?)"
)
ELIXIR = re.compile(rf"(?<!\w)\?\\?.|{_SIGIL}|{_QUOTED}|#[^\n]*", re.DOTALL)
ERLANG = re.compile(
    r'\$\\?.|%[^\n]*|"(?:[^"\\]|\\.)*+"?|(?P<keep>\'(?:[^\'\\\n]|\\.)*+\'?)', re.DOTALL
)
NOTES = re.compile(r'"""(?:[^"\\]|\\.|"(?!""))*+(?:""")?|(?<![\w"\'?{])#[^\n{][^\n]*', re.DOTALL)
ALIAS = r"[A-Z]\w*(?:\.[A-Z]\w*)*"
FUNCTION = r"[a-z_]\w*[?!]?"
# Those that add no functions of names that could surprise.
KNOWN_USES = {
    "GenServer", "Supervisor", "DynamicSupervisor", "Agent", "Task", "Application", "Bitwise",
    "GenEvent", "PartitionSupervisor", "Registry", "ExUnit.Case", "Mix.Task", "Protocol",
}  # fmt: skip
OF_KNOWN = {
    "child_spec", "init", "handle_call", "handle_cast", "handle_info", "terminate", "code_change",
    "start", "stop", "band", "bor", "bxor", "bnot", "bsl", "bsr",
}  # fmt: skip
EVERYWHERE = {"module_info", "__info__", "__struct__", "behaviour_info", "impl_for", "__impl__"}
MAX_NEEDED = 40


# -- projects --------------------------------------------------------------


def load_project(root: Path, language: str) -> TextProject:
    config = engine.read_config(root)
    if language == "elixir":
        found, skipped = _mix(engine.read_manifest(root, "mix.exs"))
    else:
        found, skipped = _rebar(engine.read_manifest(root, "rebar.config"))
    folders = ["lib", "src", "web", "apps"] if language == "elixir" else ["src", "apps", "include"]
    endings = (".ex", ".erl", ".hrl") if language == "elixir" else (".erl", ".hrl")
    sources, links = engine.find_sources(root, config, folders, endings)
    dependencies = []
    for name, declared in found.items():
        try:
            dependencies.append(Dependency(name, requirement(declared)))
        except ValueError:
            skipped.append((name, "is declared with something that is not a range of versions"))
    return TextProject(root, dependencies, sources, config.ignore, skipped + links)


def _mix(text: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Tuples such as ``{:jason, "~> 1.0", optional: true}``, wherever they are."""
    shape, code = (
        hide(ELIXIR, text),
        hide(re.compile(r'(?P<keep>"(?:[^"\\]|\\.)*+")|#[^\n]*'), text),
    )
    found: dict[str, str] = {}
    skipped: dict[str, str] = {}
    for match in re.finditer(r"\{\s*:([a-z]\w*)\s*,", shape):
        end = closing(shape, match.start())
        if end - match.start() > 2000:
            continue  # Not a dependency.
        inner = code[match.end() : end]
        parts = [
            inner[at : at + len(part)].strip() for at, part in split_top(shape[match.end() : end])
        ]
        name = match[1]
        rest = ", ".join(parts[1:] if parts[0].startswith('"') else parts)
        if renamed := re.search(r"\bhex:\s*:?\"?(\w+)", rest):
            name = renamed[1]
        first = parts[0].strip('"') if re.fullmatch(r'"[^"\\#]*"', parts[0]) else None
        only = re.search(r"\bonly:\s*(\[[^\]]*\]|:\w+)", rest)
        if only and ":prod" not in only[1]:
            continue  # For tests and the like, which are not read.
        if re.search(r"\b(?:git|github|path|in_umbrella):", rest) and first is None:
            skipped[name] = "is not from Hex"
            continue
        if first is None or not re.match(r"\s*(?:~>|[<>=!]|\d)", first):
            if re.search(r"\b(?:git|github|path|in_umbrella|organization):", rest):
                skipped[name] = "is not from Hex"
            continue
        if "organization:" in rest or "repo:" in rest:
            skipped[name] = "is not from the public Hex"
        else:
            found[name] = first
    return found, list(skipped.items())


def _rebar(text: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    code = hide(re.compile(r'(?P<keep>"(?:[^"\\]|\\.)*+")|%[^\n]*'), text)
    shape = hide(re.compile(r'"(?:[^"\\]|\\.)*+"'), code)
    found: dict[str, str] = {}
    skipped: list[tuple[str, str]] = []
    match = re.search(r"^[ \t]*\{\s*deps\s*,\s*(?=\[)", shape, re.MULTILINE)
    if not match:
        return found, skipped
    end = closing(shape, match.end())
    for at, part in split_top(shape[match.end() + 1 : end]):
        start = match.end() + 1 + at
        item = code[start : start + len(part)].strip()
        if exact := re.fullmatch(r'\{\s*(\w+)\s*,\s*"([^"]+)"\s*\}', item):
            found[exact[1]] = exact[2]
        elif package := re.fullmatch(
            r'\{\s*(\w+)\s*,\s*"([^"]+)"\s*,\s*\{\s*pkg\s*,\s*(\w+)\s*\}\s*\}', item
        ):
            found[package[3]] = package[2]
        elif name := re.match(r"\{?\s*(\w+)", item):
            skipped.append((name[1], "is not from Hex, or without a version"))
    return found, skipped


def requirement(text: str) -> engine.Constraint:
    """Raises ``ValueError`` if it is none. A plain version means only that one."""
    parts = tuple(
        Requirement.parse(re.split(r"\s+and\s+|,", part.strip().replace("==", "=")))
        for part in re.split(r"\s+or\s+", text.strip())
    )
    if len(parts) == 1 and len(parts[0].conditions) == 1 and parts[0].exact:
        return engine.Exactly(parts[0].exact)
    return AnyOf(text.strip(), parts)


# -- releases --------------------------------------------------------------


@dataclass(frozen=True)
class Release:
    name: str
    version: str
    sha256: str
    needs: tuple[str, ...]  # other packages


class HexRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self.budget = Budget(MAX_NEEDED)
        self._modules: dict[str, set[str] | None] = {}
        self._needs: dict[str, tuple[str, ...]] = {}

    def releases(self, name: str) -> dict[GemVersion, Release]:
        """The site of Hex allows few requests, but its files have all of this, too."""
        if not NAME.fullmatch(name):
            raise PackageIndexError(f"invalid package name {name!r}")
        try:
            body = get(f"{self.url}packages/{name}", MAX_INDEX)[0]
        except PackageIndexError as exc:
            # The storage behind it says 403 for what is not there.
            if str(exc).startswith(("HTTP 404", "HTTP 403")):
                raise ValueError("not on Hex") from exc
            raise
        try:
            if body[:2] == b"\x1f\x8b":
                body = zlib.decompressobj(31).decompress(body, MAX_INDEX)
            payload = next(v for k, v in messages(body) if k == 1)
            releases = [_release(name, v) for k, v in messages(payload) if k == 1]
        except (ValueError, StopIteration, zlib.error) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        found = {GemVersion.parse(r.version.partition("+")[0]): r for r in releases if r}
        return dict(sorted(found.items()))

    def package(self, name: str, version: Any, release: Release) -> BeamPackage:
        url = f"{self.url}tarballs/{release.name}-{release.version}.tar"
        files = read_archive(engine.fetch(url, self.cache, sha256=release.sha256))
        return BeamPackage(files, lambda module: self._elsewhere(release.needs, module))

    def _elsewhere(self, needed: Iterable[str], module: str) -> bool:
        """Whether a package that comes with a release may have the module."""
        waiting, seen = list(needed), set(needed)
        while waiting:
            name = waiting.pop()
            modules = self.modules(name)
            if modules is None or module in modules:
                return True
            for other in self._needs.get(name, ()):
                if other not in seen:
                    seen.add(other)
                    waiting.append(other)
        return False

    def modules(self, name: str) -> set[str] | None:
        """The modules in the newest release of a package, or None if that is unclear."""
        if name not in self._modules:
            self._modules[name] = None
            if self.budget.allows_another():
                try:
                    releases = {v: r for v, r in self.releases(name).items() if v.is_stable}
                    if releases:
                        newest = max(releases)
                        self._needs[name] = releases[newest].needs
                        package = self.package(name, newest, releases[newest])
                        self._modules[name] = set(package.modules) if package.is_clear else None
                except (PackageIndexError, ArchiveError, ValueError):
                    pass
        return self._modules[name]


def _release(name: str, data: bytes) -> Release | None:
    version = digest = ""
    needs = []
    for key, value in messages(data):
        if key == 1:
            version = value.decode("utf-8")
        elif key == 3:
            needs += [v.decode("utf-8") for k, v in messages(value) if k == 1]
        elif key == 4:
            return None  # Its author says not to use it.
        elif key == 5:
            digest = value.hex()
    if not re.fullmatch(r"\d+\.\d+\.\d+[\w.+-]*", version) or len(digest) != 64:
        return None
    return Release(name, version, digest, tuple(n for n in needs if NAME.fullmatch(n)))


def messages(data: bytes) -> Iterator[tuple[int, bytes]]:
    """The fields of a message of Protocol Buffers that are texts or other messages."""
    place = 0

    def number() -> int:
        nonlocal place
        found = shift = 0
        while True:
            if place >= len(data) or shift > 63:
                raise ValueError("invalid message")
            byte = data[place]
            place += 1
            found |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return found

    while place < len(data):
        key = number()
        if key & 7 == 0:
            number()
        elif key & 7 == 2:
            size = number()
            if place + size > len(data):
                raise ValueError("invalid message")
            yield key >> 3, data[place : place + size]
            place += size
        else:
            raise ValueError("invalid message")


def read_archive(data: bytes) -> engine.Files:
    """The outer archive has an inner one with the files."""
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for count, member in enumerate(archive):
                if count > 20:
                    break
                if member.name == "contents.tar.gz" and member.size <= MAX_ARCHIVE:
                    handle = archive.extractfile(member)
                    return _inner(handle.read() if handle else b"")
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        raise ArchiveError(f"unreadable archive: {exc}") from exc
    raise ArchiveError("archive has no contents.tar.gz")


def _inner(data: bytes) -> engine.Files:
    raw = read_tar(data, SOURCES, SOURCES, engine.MAX_SOURCES)
    found = engine.Files({p: (d or b"").decode("utf-8", "replace") for p, d in raw.items()})
    found.is_complete = None not in raw.values()
    return found


@dataclass
class Module:
    functions: set[str]
    words: set[str]  # in the same file
    is_clear: bool = True


class BeamPackage:
    def __init__(
        self, files: engine.Files, elsewhere: Callable[[str], bool] = lambda module: False
    ) -> None:
        self.size = files.size
        self.is_clear = files.is_complete and bool(files)
        self.modules: dict[str, Module] = {}
        self._elsewhere = elsewhere
        self._known: dict[str, bool] = {}
        self._last: set[str] = set()  # how the names of its modules end, wherever they are
        headers = " ".join(t for p, t in files.items() if p.endswith(".hrl"))
        for path, text in files.items():
            if path.startswith(("test/", "priv/templates", "installer/templates")):
                continue
            if path.endswith(".ex"):
                self._elixir(text)
            elif path.endswith((".erl", ".erl.src")):
                self._erlang(text, headers)
            elif path.endswith((".xrl", ".yrl")):
                name = ":" + path.rpartition("/")[2].rpartition(".")[0]
                self.modules[name] = Module(set(), set(), False)

    def _add(self, name: str, module: Module) -> None:
        if known := self.modules.get(name):
            known.functions |= module.functions
            known.words |= module.words
            known.is_clear &= module.is_clear
        else:
            self.modules[name] = module

    def _elixir(self, text: str) -> None:
        code = hide(ELIXIR, text)
        for name in re.findall(r"\bdef(?:module|protocol)[ \t]++[\w.]*?:?(\w+)(?![\w.])", text):
            self._last.add(name)
        words = set(re.findall(r"\w+[?!]?", hide(NOTES, text)))
        if "Module.create" in code or re.search(r"\bdefmodule\s+(?:unquote|[a-z(])", code):
            self.is_clear = False
        for name, body in modules_of(code):
            functions = {
                m[1]
                for m in re.finditer(
                    rf"(?<![\w.:@])def(?:macro|guard|delegate|callback)?[ \t]++\(?({FUNCTION})",
                    body,
                )
            }
            # Types and callbacks have names, too.
            functions |= set(
                re.findall(
                    rf"@(?:type|typep|opaque|callback|macrocallback)[ \t]++({FUNCTION})", body
                )
            )
            uses = set(re.findall(rf"(?<![\w.:@])use[ \t]*\(?({ALIAS}|\w+)", body))
            module = Module(functions, words)
            if re.search(r"(?<![\w.:])defexception\b", body):
                module.functions |= {"exception", "message"}
            if (
                re.search(
                    r"\bdef\w*+[ \t]*+\(?[ \t]*+unquote|@before_compile|@after_compile|\bCode\.eval"
                    r"|\bModule\.eval|\bquote\b",
                    body,
                )
                or uses - KNOWN_USES
            ):
                module.is_clear = False
            self._add(name, module)

    def _erlang(self, text: str, headers: str) -> None:
        code = hide(ERLANG, text)
        match = re.search(r"^[ \t]*-\s*module\s*\(\s*('[^']+'|\w+)", code, re.MULTILINE)
        if not match:
            return
        functions = set()
        for export in re.finditer(
            r"^[ \t]*-\s*export(?:_type)?\s*\(\s*\[([^\[\]]*)\]", code, re.MULTILINE
        ):
            functions |= {
                n.strip("'") for n in re.findall(r"('[^']+'|[a-z][\w@]*)\s*/\s*\d", export[1])
            }
        is_clear = "parse_transform" not in code
        # What is only there under conditions is at least mentioned.
        is_open = re.search(r"export_all|^[ \t]*-\s*(?:ifdef|ifndef|if)\b", code, re.MULTILINE)
        words = set(re.findall(r"[a-z][\w@]*", code)) if is_open else set()
        if "-export" in headers:
            words |= set(re.findall(r"\w+", headers))
        module = Module(functions, words, is_clear)
        self._add(":" + match[1].strip("'"), module)

    def state(self, symbol: Item) -> State:
        if not symbol.parts:
            return State.EXISTS
        name = symbol.parts[0]
        module = self.modules.get(name)
        if module is None:
            if not self.is_clear or name.lstrip(":").rpartition(".")[2] in self._last:
                return State.UNKNOWN
            if name not in self._known:
                self._known[name] = self._elsewhere(name)
            return State.UNKNOWN if self._known[name] else State.MISSING
        if len(symbol.parts) == 1:
            return State.EXISTS
        function = symbol.parts[1]
        if function in module.functions:
            return State.EXISTS
        if not module.is_clear or not self.is_clear or function in EVERYWHERE | OF_KNOWN:
            return State.UNKNOWN
        return State.UNKNOWN if function in module.words else State.MISSING


def modules_of(code: str) -> Iterator[tuple[str, str]]:
    """Each module with its own code, without that of modules inside of it."""
    token = re.compile(
        rf"(?<![\w.:@])(defmodule|defprotocol)[ \t]++(__MODULE__\.)?({ALIAS}|:[a-z]\w*)"
        r"|(?<![\w.:@])(do|fn|end)\b(?![:?!])"
    )
    stack: list[str] = []  # the module that each block belongs to
    bodies: dict[str, list[str]] = defaultdict(list)
    waiting: str | None = None
    last = 0

    for match in token.finditer(code):
        if owner := stack[-1] if stack else "":
            bodies[owner].append(code[last : match.start()])
        last = match.end()
        if match[1]:
            is_inner = owner and match[3][0] != ":"
            waiting = f"{owner}.{match[3]}" if is_inner else match[3]
        elif match[4] == "end":
            if stack:
                stack.pop()
        else:
            stack.append(waiting if match[4] == "do" and waiting else owner)
            if match[4] == "do":
                if waiting:
                    bodies[waiting].append("")
                waiting = None
    for name, parts in bodies.items():
        yield name, " ".join(parts)


# -- usages ----------------------------------------------------------------


@dataclass
class Use:
    module: str
    function: str
    text: engine.Text
    position: int
    guarded: bool

    @property
    def parts(self) -> tuple[str, ...]:
        return (self.module, self.function) if self.function else (self.module,)


def find_uses(texts: list[engine.Text]) -> list[Use]:
    found: list[Use] = []
    own: set[str] = set()
    for text in texts:
        if text.path.suffix == ".ex":
            code = hide(ELIXIR, text.raw)
            own |= {name for name, _ in modules_of(code)}
            found += _in_elixir(text, code)
        else:
            code = hide(ERLANG, text.raw)
            if match := re.search(r"-\s*module\s*\(\s*('[^']+'|\w+)", code):
                own.add(":" + match[1].strip("'"))
            found += _in_erlang(text, code)
    return [u for u in found if u.module not in own]


def _in_elixir(text: engine.Text, code: str) -> Iterator[Use]:
    names: dict[str, str | None] = {}  # as a module is called here -> in full

    def add(name: str, full: str) -> None:
        names[name] = full if names.get(name, full) == full else None

    # Modules inside of others can be called by their last name.
    for name, _ in modules_of(code):
        names[name.rpartition(".")[2]] = None if "." in name else name
    statements = set()
    for match in re.finditer(
        rf"(?<![\w.:@])(?:alias|require)[ \t]++({ALIAS})"
        rf"(\.\{{([^{{}}]*)\}})?(?:,\s*as:\s*({ALIAS}))?",
        code,
    ):
        statements.add(match.start(1))
        if match[2]:
            for inner in re.finditer(ALIAS, match[3]):
                full = f"{match[1]}.{inner[0]}"
                add(inner[0].rpartition(".")[2], full)
                statements.add(match.start(3) + inner.start())
                yield Use(full, "", text, match.start(3) + inner.start(), False)
        elif match[4] or match[0].startswith("alias"):
            add(match[4] or match[1].rpartition(".")[2], match[1])

    asked = {
        m[1]
        for m in re.finditer(
            rf"(?:ensure_loaded\??|ensure_compiled!?|function_exported\?|macro_exported\?"
            rf"|ensure_loaded!)\s*\(?\s*({ALIAS}|:\w+)",
            code,
        )
    }

    def full_name(written: str) -> str | None:
        first, dot, rest = written.partition(".")
        full = names.get(first, first)
        return f"{full}{dot}{rest}" if full else None

    checked = {full_name(a) if a[0] != ":" else a for a in asked}
    for match in re.finditer(rf"(?<![\w.:@])(?:%)?({ALIAS})(?:\.({FUNCTION})(?!\w))?", code):
        place = match.start(1)
        module = match[1] if place in statements else full_name(match[1])
        if place in statements and "{" in code[match.end() : match.end() + 2]:
            continue  # Only the beginning of others.
        if module and code[match.end() : match.end() + 1] != ":":
            yield Use(module, match[2] or "", text, place, module in checked)
    for match in re.finditer(
        rf"(?<![\w.:@])import[ \t]++({ALIAS}),\s*only:\s*\[([^\[\]]*)\]", code
    ):
        module = full_name(match[1])
        for inner in re.finditer(rf"({FUNCTION}):", match[2]):
            if module:
                yield Use(module, inner[1], text, match.start(2) + inner.start(), module in checked)
    for match in re.finditer(rf"(?<![\w:])(:[a-z]\w*)\.({FUNCTION})\s*\(", code):
        yield Use(match[1], match[2], text, match.start(), match[1] in checked)


def _in_erlang(text: engine.Text, code: str) -> Iterator[Use]:
    asked = set(re.findall(r"(?:function_exported|ensure_loaded)\(\s*(\w+)", code))
    for match in re.finditer(r"(?<![\w:'?@.])([a-z][\w@]*):([a-z][\w@]*)\s*\(", code):
        yield Use(f":{match[1]}", match[2], text, match.start(), match[1] in asked)
    for match in re.finditer(r"\bfun\s+([a-z][\w@]*):([a-z][\w@]*)/\d", code):
        yield Use(f":{match[1]}", match[2], text, match.start(1), match[1] in asked)


def check(
    project: TextProject,
    registry: HexRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    def read(ready: list[TextReleases], result: Result) -> Iterable[Usage]:
        # A module can have any name, so see which package has it.
        owners: dict[str, set[str]] = defaultdict(set)
        for releases in ready:
            for package in releases.ends_of():
                for module in getattr(package, "modules", {}):
                    owners[module].add(releases.name)
        for use in find_uses(engine.read_all(project, result)):
            packages = owners.get(use.module, set())
            if len(packages) == 1:
                shown = use.module + (f".{use.function}" if use.function else "")
                if use.module.startswith(":") and use.text.path.suffix != ".ex":
                    shown = f"{use.module[1:]}:{use.function}"
                item = Item(next(iter(packages)), use.parts, shown)
                yield use.text.usage(item, use.position, use.guarded)

    return engine.check(project, registry, read, locate=locate, between=between, upgrade=upgrade)
