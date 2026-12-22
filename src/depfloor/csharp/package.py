"""Answer whether a release of a NuGet package has a public type or a member of it."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from ..api import State
from ..pinned import Name
from .metadata import Assembly, TypeInfo, read_assembly

MAX_ABOVE = 100
MAX_SIZE = 256 * 1024 * 1024
# Namespaces of .NET itself. What it has now is often left out of packages.
OF_NET = (
    "System.", "Windows.", "Microsoft.Win32.", "Microsoft.CSharp.", "Microsoft.VisualBasic.",
    "Microsoft.SqlServer.Server.",
)  # fmt: skip
# Types that the compiler makes for ``extension(Thing) { ... }`` have a name like this.
EXTENSION = ("<G>$", "<>E__")
# These bring nothing that code would use through another type, except for ``ALWAYS``.
PLAIN = {"System.Object", "System.ValueType", "System.Enum", "System.Attribute"}
ALWAYS = {"Equals", "ReferenceEquals", "ToString", "GetHashCode", "GetType", "TypeId", "Match"}
OF_ENUM = {"Parse", "TryParse", "GetName", "GetNames", "GetValues", "IsDefined", "Format"}

# Whether a package that this release depends on may have a type.
Elsewhere = Callable[[str], bool]


def _size(types: Iterable[TypeInfo]) -> int:
    total = 0
    for item in types:
        total += 1200 + 2 * len(item.name)
        for names in (item.bases, item.static, item.instance, item.hidden):
            total += 100 * len(names) + sum(map(len, names))
    return total


class NugetPackage:
    def __init__(
        self,
        assemblies: Iterable[bytes | None],
        elsewhere: Elsewhere = lambda name: False,
        framework: bool = False,
    ) -> None:
        self._framework = framework
        self._elsewhere = elsewhere
        self._known: dict[str, bool] = {}
        self.types: dict[str, TypeInfo] = {}
        self.forwards: set[str] = set()
        self.extended: set[str] = set()  # members that are added to other types
        self.complete = True  # everything could be read
        self.size = 0  # roughly the bytes of memory that this takes
        for data in assemblies:
            try:
                assembly = read_assembly(data) if data is not None else None
                self.complete &= data is not None
            except ValueError:
                self.complete = False
                continue
            if assembly:
                self._add(assembly)
                self.size = _size(self.types.values()) + 100 * len(self.forwards)
            if self.size > MAX_SIZE:
                self.types.clear()
                self.complete, self.size = False, 0
                break

    def _add(self, assembly: Assembly) -> None:
        """A package has an assembly for each version of .NET; what any of them has counts."""
        self.forwards |= assembly.forwards
        for item in assembly.types:
            if any(mark in item.name for mark in EXTENSION):
                self.extended |= item.static | item.instance | item.hidden
            known = self.types.setdefault(item.name, item)
            if known is not item:
                known.visible |= item.visible
                known.is_interface |= item.is_interface
                known.bases |= item.bases
                known.static |= item.static
                known.instance |= item.instance
                known.hidden |= item.hidden

    def declares(self, name: str) -> bool:
        return name in self.types

    def has(self, name: str) -> bool:
        """Whether the package may have a type, without a look at those that it depends on."""
        return self._own(name) in (State.EXISTS, State.UNKNOWN)

    def in_framework(self, name: str) -> bool:
        """Whether the type may be in a part of .NET that comes with this package."""
        return self._framework and name.startswith("Microsoft.")

    def _own(self, name: str) -> State | None:
        """None if neither the type nor one around it is here."""
        if item := self.types.get(name):
            return State.EXISTS if item.visible else State.UNKNOWN
        if name in self.forwards:
            return State.UNKNOWN
        parts = name.split(".")
        for count in range(len(parts) - 1, 0, -1):
            around = ".".join(parts[:count])
            if around in self.forwards:
                return State.UNKNOWN
            if item := self.types.get(around):
                # Types in a base class can be used as if they were in this one.
                state = self._member(item, parts[count]) if item.visible else State.UNKNOWN
                is_all = count == len(parts) - 1
                return state if is_all or state is State.MISSING else State.UNKNOWN
        return None

    def state(self, symbol: Name) -> State:
        item = self.types.get(symbol.owner)
        if item is None:
            return self._if_gone(symbol.owner)
        if not item.visible:
            return State.UNKNOWN  # It may be visible to the project all the same.
        return self._member(item, symbol.member) if symbol.member else State.EXISTS

    def elsewhere(self, name: str) -> bool:
        """Whether a package that this one needs may have the type."""
        if name not in self._known:
            self._known[name] = self._elsewhere(name)
        return self._known[name]

    def is_static(self, symbol: Name) -> bool:
        """Whether ``Type.Member`` works without an object."""
        return any(symbol.member in item.static for item in self._above(symbol.owner))

    def _above(self, name: str) -> Iterable[TypeInfo]:
        pending, seen = [name], {name}
        while pending and len(seen) < MAX_ABOVE:
            item = self.types.get(pending.pop())
            if item:
                yield item
                pending += sorted(item.bases - seen)
                seen |= item.bases

    def _member(self, item: TypeInfo, member: str) -> State:
        above = list(self._above(item.name))
        if any(member in a.static or member in a.instance for a in above):
            return State.EXISTS
        outside = {base for a in above for base in a.bases} - self.types.keys() - PLAIN
        hidden = any(member in a.hidden for a in above)
        if outside or hidden or member in ALWAYS or member in OF_ENUM or not self.complete:
            return State.UNKNOWN
        if member in self.extended:
            return State.UNKNOWN
        return State.MISSING if len(above) < MAX_ABOVE - 1 else State.UNKNOWN

    def _if_gone(self, name: str) -> State:
        if name.startswith(OF_NET) or self.in_framework(name) or not self.complete:
            return State.UNKNOWN
        own = self._own(name)
        if own is not None:
            return own
        return State.UNKNOWN if self.elsewhere(name) else State.MISSING
