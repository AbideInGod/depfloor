"""Compare what a Ruby project uses with both ends of each range."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..api import ArchiveError, State
from ..check import Finding, Loaded, Result, compare
from ..index import PackageIndexError, TooLargeError
from ..upgrade import Upgrade
from ..usage import Usage
from .package import INHERITED, GemPackage, RubySymbol
from .package import Path as Names
from .project import RubyDependency, RubyProject
from .registry import GemRegistry
from .usage import Found, Place, read_file
from .version import GemVersion

MAX_HOMES = 3

# What Ruby itself has. A gem that also adds to these cannot be blamed for what is not there.
RUBY = {
    "ARGF", "ARGV", "Array", "BasicObject", "BasicSocket", "Benchmark", "BigDecimal", "Binding",
    "Bundler", "CGI", "CSV", "Class", "Comparable", "Complex", "ConditionVariable", "Coverage",
    "DRb", "Data", "Date", "DateTime", "Delegator", "Digest", "Dir", "ENV", "ERB", "Encoding",
    "English", "Enumerable", "Enumerator", "Errno", "Etc", "Exception", "FalseClass", "Fcntl",
    "Fiber", "File", "FileTest", "FileUtils", "Find", "Float", "Forwardable", "GC", "Gem",
    "GetoptLong", "Hash", "IO", "IPAddr", "IPSocket", "IRB", "Integer", "JSON", "Kernel",
    "Logger", "Marshal", "MatchData", "Math", "Method", "Module", "Monitor", "MonitorMixin",
    "Mutex", "Net", "NilClass", "Numeric", "Object", "ObjectSpace", "Observable", "Open3",
    "OpenSSL", "OpenStruct", "OptionParser", "PP", "PStore", "PTY", "Pathname", "PrettyPrint",
    "Proc", "Process", "Psych", "Queue", "RDoc", "RUBY_VERSION", "Racc", "Ractor", "Random",
    "Range", "Rational", "RbConfig", "Readline", "Refinement", "Regexp", "Reline", "Resolv",
    "Rinda", "Ripper", "RubyVM", "SecureRandom", "Set", "Shellwords", "Signal", "SimpleDelegator",
    "Singleton", "SizedQueue", "Socket", "StandardError", "String", "StringIO", "StringScanner",
    "Struct", "Symbol", "Syslog", "TCPServer", "TCPSocket", "TSort", "Tempfile", "Thread",
    "ThreadGroup", "Time", "Timeout", "TracePoint", "TrueClass", "UDPSocket", "UNIXServer",
    "UNIXSocket", "URI", "UnboundMethod", "WIN32OLE", "Warning", "WeakRef", "YAML", "Zlib",
}  # fmt: skip
# Asking which version of one of these there is answers it for all of them.
RAILS = {
    "Rails", "ActiveRecord", "ActiveSupport", "ActiveModel", "ActiveJob", "ActiveStorage",
    "ActionController", "ActionDispatch", "ActionView", "ActionMailer", "ActionCable",
    "ActionPack", "ActionText", "ActionMailbox", "AbstractController", "Arel",
}  # fmt: skip


class RubyReleases(Loaded[GemVersion, GemPackage]):
    """The versions of one dependency that its declared range allows."""

    def __init__(
        self, dependency: RubyDependency, registry: GemRegistry, upgrade: Upgrade | None = None
    ) -> None:
        super().__init__()
        self.pinned = upgrade is not None
        self.name = dependency.name
        self.declared = dependency.declared
        self.registry = registry
        self.archives = registry.releases(dependency.name)
        self.versions = dependency.filter(self.archives)
        if upgrade and self.versions:
            self.versions = upgrade.choose(self.name, self.versions, self.archives)
        self._roots: set[str] | None = None

    def load(self, version: GemVersion) -> GemPackage:
        return self.registry.package(self.archives[version])

    def roots_of(self, version: GemVersion) -> set[str]:
        """The first names of the constants that this version has, without those of Ruby."""
        package = self.package(version)
        roots = {root for part in (package, *package.parts) for root in part.roots}
        # The gem json has JSON, and net-http has Net.
        own = {self.name.replace("_", "").lower(), self.name.partition("-")[0].lower()}
        return {r for r in roots if r not in RUBY or r.lower() in own}

    @property
    def roots(self) -> set[str]:
        if self._roots is None:
            self._roots = self.roots_of(self.versions[0]) | self.roots_of(self.versions[-1])
        return self._roots

    def may_have(self, symbol: RubySymbol) -> bool:
        return symbol.names[0] in self.roots

    def owns(self, symbol: RubySymbol) -> bool:
        package = self.package(self.versions[-1])
        root = symbol.names[0]
        return root in self.roots and any(root in p.main_roots for p in (package, *package.parts))

    def states(self, symbol: RubySymbol) -> set[State]:
        if not self.may_have(symbol):
            return {State.MISSING}
        return {self.package(v).state(symbol) for v in (self.versions[0], self.versions[-1])}


def check(
    project: RubyProject,
    registry: GemRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    result = Result(skipped=list(project.skipped))
    dependencies = [d for d in project.dependencies if d.name not in project.ignore]
    files: dict[Path, Found] = {}
    for path in project.sources:
        try:
            files[path] = read_file(path)
        except (OSError, RecursionError, MemoryError) as exc:
            result.unparsed.append((path, str(exc)))
    # A name in a module can mean something in one of the modules around it.
    mentioned = {
        name
        for found in files.values()
        for place in found.places
        if not place.guarded
        for name in (
            place.used.reference.names[0],
            *(around[0] for around in place.used.reference.nesting),
        )
    }

    def load(dependency: RubyDependency) -> RubyReleases | Exception | str | None:
        try:
            releases = RubyReleases(dependency, registry, upgrade)
            if not releases.versions:
                return "no matching release on RubyGems"
            newest = releases.roots_of(releases.versions[-1])
            if not dependency.has_floor and not upgrade:
                return None if mentioned.isdisjoint(newest) else "no lower bound declared"
            return None if mentioned.isdisjoint(releases.roots) else releases
        except (TooLargeError, ValueError) as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    if upgrade:
        upgrade.require(d.name for d in dependencies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, dependencies))
    ready = result.sort(zip((d.name for d in dependencies), loaded, strict=True))
    gems = [releases for releases in ready if isinstance(releases, RubyReleases)]
    by_symbol = _Resolver(files, gems, project.root).symbols()
    compare(by_symbol, ready, result, project.ignore, locate, between)
    unread = [d for d in dependencies if d.name in {n for n, _ in result.skipped + result.failed}]
    findings, result.findings = result.findings, []
    for finding in findings:
        if _is_unread(finding, project) or _may_be_elsewhere(finding, gems, unread, registry):
            result.unsure.append((finding.package, str(finding.symbol)))
        else:
            result.findings.append(finding)
    result.unsure.sort()
    result.only(upgrade)
    return result


def _is_unread(finding: Finding, project: RubyProject) -> bool:
    """Whether a gem that is not on RubyGems, or has no clear name, may have the constant."""
    first = finding.symbol.names[0].lower()
    for name, _ in project.skipped:
        if " " in name or name == "eval_gemfile":
            if finding.kind == "removed":
                return True
        elif name.replace("-", "").replace("_", "").lower().startswith(first):
            return True
    return False


def _may_be_elsewhere(
    finding: Finding, gems: list[RubyReleases], unread: list[RubyDependency], registry: GemRegistry
) -> bool:
    """Whether another gem may have what is missing. Constants move from gem to gem."""
    symbol = finding.symbol
    first = symbol.names[0].lower()
    asked = [(d.name, d.requirement) for d in unread]
    for releases in gems:
        if releases.name == finding.package:
            # The first release without it may still need the gem that it moved to.
            boundary = [finding.boundary] if finding.boundary else []
            for version in {finding.broken, *finding.where, *boundary}:
                if registry.elsewhere(releases.package(version), symbol):
                    return True
            continue
        if releases.states(symbol) != {State.MISSING}:
            return True
        # Not everything that the other gems need, but what belongs to the same module.
        newest = releases.package(releases.versions[-1])
        asked += [
            (name, requirement)
            for part in (newest, *newest.parts)
            for name, requirement in part.requires.items()
            if name.replace("-", "").replace("_", "").lower().startswith(first)
            and name != finding.package
        ]
    for name, requirement in dict(asked).items():
        other = registry.newest(name, requirement)
        if other is None or other.may_add(symbol):
            return True
    return False


class _Resolver:
    """Finds out which constant of a gem each name means, and where versions are handled."""

    def __init__(self, files: dict[Path, Found], gems: list[RubyReleases], root: Path) -> None:
        self.files = files
        self.gems = gems
        self.declared = {name for found in files.values() for name in found.declared}
        # What must be there for ``class A::B``, too.
        self.declared |= {name[:i] for name in self.declared for i in range(1, len(name))}
        self.exact = {name for found in files.values() for name in found.exact}
        self.states: dict[RubySymbol, set[State]] = {}
        self.at = {path: self._gems(found.asked) for path, found in files.items()}
        paths = {path: path.relative_to(root).with_suffix("").as_posix() for path in files}
        home: dict[str, set[Path]] = defaultdict(set)
        for path, found in files.items():
            for name in found.declared:
                home[name[-1]].add(path)
        by_stem: dict[str, list[Path]] = defaultdict(list)
        for path, text in paths.items():
            by_stem[text.rpartition("/")[2]].append(path)
        for found in files.values():
            for asked, loaded, named in found.choices:
                chosen = {
                    p
                    for name in loaded
                    for p in by_stem[name.rpartition("/")[2]]
                    if f"/{paths[p]}".endswith(f"/{name}")
                }
                for name in named:
                    places = home.get(name[-1], set())
                    # A module that many files open only is a namespace.
                    chosen |= places if len(places) <= MAX_HOMES else set()
                for path in chosen:
                    self.at[path] = self.at[path] | self._gems({asked})

    def _gems(self, asked: set[str]) -> set[str]:
        """The gems whose version matters where the code asks about these names."""
        names = asked | (RAILS if asked & RAILS else set())
        return {g.name for g in self.gems if "" in asked or not names.isdisjoint(g.roots)}

    def _states(self, symbol: RubySymbol) -> set[State]:
        if symbol not in self.states:
            self.states[symbol] = {s for g in self.gems for s in g.states(symbol)}
        return self.states[symbol]

    def symbols(self) -> dict[RubySymbol, list[Usage]]:
        found: dict[RubySymbol, list[Usage]] = defaultdict(list)
        for path, file in self.files.items():
            for place in file.places:
                names = self._names(place)
                if names is None:
                    continue
                symbols = [RubySymbol("::".join(names[:i])) for i in range(1, len(names) + 1)]
                member = place.used.member
                is_value = names[-1].isupper()  # It is rather a method of an object.
                if member and member not in INHERITED and not is_value:
                    symbols.append(RubySymbol(symbols[-1].name, member))
                owners = {g.name for g in self.gems if names[0] in g.roots}
                guarded = (
                    place.guarded
                    or not owners.isdisjoint(self.at[path])
                    or any(names[:i] in self.exact for i in range(2, len(names) + 1))
                )
                for symbol in symbols:
                    found[symbol].append(Usage(symbol, path, place.line, place.column, guarded))
        return found

    def _names(self, place: Place) -> Names | None:
        """The full name, or None if it belongs to the project or that is not clear."""
        reference = place.used.reference
        names = reference.names
        for around in () if reference.absolute else reversed(reference.nesting):
            first = (*around, names[0])
            known = State.EXISTS in self._states(RubySymbol("::".join(around)))
            states = self._states(RubySymbol("::".join(first))) if known else set()
            if State.EXISTS in states:
                return self._unless_own((*around, *names))
            if first in self.declared:
                return None
            if State.UNKNOWN in states:
                return None
        if reference.nesting and place.used.inherits and not reference.absolute:
            # It could be a constant of a class or module that this one inherits from.
            always = [g for g in self.gems if g.states(RubySymbol(names[0])) == {State.EXISTS}]
            if not always:
                return None
        return self._unless_own(names)

    def _unless_own(self, names: Names) -> Names | None:
        if not any(names[0] in g.roots for g in self.gems):
            return None
        for end in range(len(names), 1, -1):
            if names[:end] in self.declared:
                return None
        return names
