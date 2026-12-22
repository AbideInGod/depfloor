"""Find out in which release of a package something was added or removed."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from .api import CALL, ArchiveError, Package, Path, State, Symbol
from .check import PythonReleases, last_of_each_minor
from .index import DEFAULT_INDEX, Index, PackageIndexError
from .javascript.check import NpmReleases
from .javascript.package import JsSymbol
from .javascript.project import JsDependency
from .javascript.registry import DEFAULT_REGISTRY as DEFAULT_NPM
from .javascript.registry import Registry
from .javascript.semver import Range
from .metadata import ProjectError
from .php.check import PhpReleases
from .php.package import PhpSymbol
from .php.project import PhpDependency
from .php.registry import DEFAULT_REGISTRY as DEFAULT_PACKAGIST
from .php.registry import PhpRegistry
from .php.version import Constraint
from .project import PYTHON_MINORS
from .rust.check import CrateReleases
from .rust.crate import RustSymbol
from .rust.project import RustDependency
from .rust.registry import DEFAULT_REGISTRY as DEFAULT_CRATES
from .rust.registry import CrateRegistry
from .upgrade import is_stable

MAX_JUDGED = 80  # releases to look at for one answer
MAX_PROBES = 12  # releases to try at each end if some cannot be judged
WORD = r"[^\W\d]\w*"
PYTHON_NAME = re.compile(rf"({WORD}(?:\.{WORD})*)(?:\(({WORD})?=?\))?")
PHP_NAME = re.compile(rf"\\?({WORD}(?:\\{WORD})*)(?:::(\$?{WORD}))?(\(\))?")
RUST_NAME = re.compile(rf"{WORD}(?:::{WORD})*!?")
LANGUAGES = ("python", "javascript", "rust", "php")


@dataclass
class History:
    package: str
    symbol: str
    # "added", "always", "removed", "brief" (added and removed), "never" or "unsure"
    kind: str
    oldest: Any  # the first and last releases that could be judged
    newest: Any
    added: Any | None = None  # the first release with it
    before: Any | None = None  # the last one without it
    removed: Any | None = None  # the first release without it again
    last: Any | None = None  # the last one with it
    # Whether nothing lies between ``before`` and ``added``, or ``last`` and ``removed``.
    exact: bool = True


def when(package: str, name: str, language: str, url: str | None = None) -> History:
    """Raises ``ProjectError`` if the question makes no sense."""
    try:
        releases, symbols = _open(package, name, language, url)
        releases.versions = [v for v in releases.versions if is_stable(v)] or releases.versions
        if not releases.versions:
            raise ProjectError(f"{package} has no releases to look at")
        answers = []
        for symbol in symbols(releases):
            answer = _Search(releases, symbol).run()
            if answer.kind not in ("never", "unsure"):
                return answer
            answers.append(answer)
        return next((a for a in answers if a.kind == "unsure"), answers[0])
    except (PackageIndexError, ArchiveError) as exc:
        raise ProjectError(str(exc)) from exc


class _Search:
    def __init__(self, releases: Any, symbol: Any) -> None:
        self.releases = releases
        self.symbol = symbol
        self.versions = releases.versions
        self.states: dict[int, State] = {}

    def state(self, position: int) -> State:
        if position not in self.states:
            try:
                package = self.releases.package(self.versions[position])
                self.states[position] = self.ask(package)
            except (PackageIndexError, ArchiveError):
                self.states[position] = State.UNKNOWN
        return self.states[position]

    def ask(self, package: Any) -> State:
        state: State = package.state(self.symbol)
        symbol = self.symbol
        if state is State.EXISTS or not isinstance(symbol, Symbol) or len(symbol.attrs) < 2:
            return state
        if CALL in symbol.attrs:
            return state
        # Methods may set it on the objects, although the class does not have it.
        path = (*symbol.attrs[:-1], CALL, symbol.attrs[-1])
        found: State = package.state(Symbol(symbol.module, path, symbol.keyword))
        return found if found is State.EXISTS or state is State.MISSING else state

    def first_known(self, positions: list[int], limit: int = MAX_PROBES) -> int | None:
        return next((p for p in positions[:limit] if self.state(p) is not State.UNKNOWN), None)

    def run(self) -> History:
        count = len(self.versions)
        newest = self.first_known(list(range(count - 1, -1, -1)))
        # Very old releases are often unlike the others, so soon look further on.
        oldest = self.first_known([*range(min(3, count)), *range(3, count, count // 20 + 1)])
        ends = self.versions[oldest or 0], self.versions[-1 if newest is None else newest]
        answer = History(self.releases.name, str(self.symbol), "unsure", *ends)
        if oldest is None or newest is None or oldest > newest:
            return answer
        has = State.EXISTS
        first, last = self.state(oldest), self.state(newest)
        if first is has and last is has:
            answer.kind = "always"
        elif last is has:
            answer.kind = "added"
            self.add(answer, oldest, newest)
        elif first is has:
            answer.kind = "removed"
            self.remove(answer, oldest, newest)
        else:
            some = [self.versions.index(v) for v in last_of_each_minor(self.versions)]
            between = [p for p in some if oldest < p < newest]
            middle = next((p for p in reversed(between) if self.state(p) is has), None)
            answer.kind = "never" if middle is None else "brief"
            if middle is not None:
                self.add(answer, oldest, middle)
                self.remove(answer, middle, newest)
        return answer

    def add(self, answer: History, low: int, high: int) -> None:
        low, high = self.narrow(low, high)
        answer.exact &= high == low + 1
        answer.before, answer.added = self.versions[low], self.versions[high]

    def remove(self, answer: History, low: int, high: int) -> None:
        low, high = self.narrow(low, high)
        answer.exact &= high == low + 1
        answer.last, answer.removed = self.versions[low], self.versions[high]

    def narrow(self, low: int, high: int) -> tuple[int, int]:
        """Two releases that differ, with as few unclear ones between them as possible."""
        before = self.state(low)
        while high - low > 1 and len(self.states) < MAX_JUDGED:
            nearby = sorted(range(low + 1, high), key=lambda i: abs(2 * i - low - high))
            middle = self.first_known(nearby, MAX_JUDGED - len(self.states))
            if middle is None:
                break
            if self.state(middle) is before:
                low = middle
            else:
                high = middle
        return low, high


Symbols = Callable[[Any], list[Any]]


def _open(package: str, name: str, language: str, url: str | None) -> tuple[Any, Symbols]:
    if language == "python":
        match = PYTHON_NAME.fullmatch(name)
        if not match:
            raise ProjectError(f"cannot read the name {name!r}; write for example httpx.Client")
        parts, keyword = tuple(match[1].split(".")), match[2]
        pythons = [f"3.{minor}.99" for minor in PYTHON_MINORS]
        dependency = _python_dependency(package, pythons)
        releases = PythonReleases(dependency, Index(url or DEFAULT_INDEX))
        return releases, lambda found: _python_symbols(found, parts, keyword)
    if language == "javascript":
        # `react/jsx-runtime.jsx` is a name from another file of the package.
        file, separator, rest = name.rpartition(".")
        is_file = bool(separator) and (file == package or file.startswith(package + "/"))
        specifier, member = (file, rest) if is_file else (package, name)
        if name.startswith(package + "/") and not is_file:
            specifier, member = name, ""
        npm = Registry(url or DEFAULT_NPM)
        found = NpmReleases(JsDependency(package, [Range.parse("*")]), npm)
        return found, lambda _: [JsSymbol(specifier, member or None)]
    if language == "rust":
        crate = package.replace("-", "_")
        if not RUST_NAME.fullmatch(name):
            raise ProjectError(f"cannot read the name {name!r}; write for example tokio::spawn")
        path = tuple(name.rstrip("!").split("::"))
        path = path if path[0] == crate else (crate, *path)
        wanted = RustDependency(crate, package, [Range.parse("*")], package)
        crates = CrateReleases(wanted, CrateRegistry(url or DEFAULT_CRATES))
        return crates, lambda _: [RustSymbol(path)]
    if language == "php":
        names = PHP_NAME.fullmatch(name)
        if not names:
            raise ProjectError(rf"cannot read the name {name!r}; write for example Monolog\Logger")
        php = PhpDependency(package.lower(), Constraint.parse("*"))
        packagist = PhpReleases(php, PhpRegistry(url or DEFAULT_PACKAGIST))
        return packagist, lambda _: _php_symbols(names[1], names[2], bool(names[3]))
    raise ProjectError(f"this works for {', '.join(LANGUAGES)}, not for {language}")


def _python_dependency(name: str, pythons: list[str]) -> Any:
    from .project import Dependency

    return Dependency(canonicalize_name(name), [SpecifierSet()], pythons)


def _python_symbols(releases: Any, parts: Path, keyword: str | None) -> list[Symbol]:
    """The name may be a module or in one, and may lack the name of the package."""
    found: list[Symbol] = []
    ends = {releases.versions[-1], releases.versions[0]}
    for version in sorted(ends, reverse=True):
        try:
            package: Package = releases.package(version)
        except (PackageIndexError, ArchiveError):
            continue
        roots = [()] if parts[0] in package.top_level else _roots(package)
        for root in roots[:3]:
            path = (*root, *parts)
            size = next((n for n in range(len(path), 0, -1) if package.has_module(path[:n])), 1)
            symbol = Symbol(path[:size], path[size:], keyword)
            if symbol not in found:
                found.append(symbol)
    return found or [Symbol(parts[:1], parts[1:], keyword)]


def _roots(package: Package) -> list[Path]:
    names = package.regular or {name for name in package.top_level if name[0] != "_"}
    return [(name,) for name in sorted(names)]


def _php_symbols(name: str, member: str | None, is_called: bool) -> list[PhpSymbol]:
    if not member:
        kinds = ("function",) if is_called else ("class", "function")
        return [PhpSymbol(name, kind=kind) for kind in kinds]
    if member.startswith("$"):
        return [PhpSymbol(name, member[1:], "property")]
    kinds = ("method",) if is_called else ("constant", "method")
    return [PhpSymbol(name, member, kind) for kind in kinds]
