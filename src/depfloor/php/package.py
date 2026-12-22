"""Answer whether a release of a Composer package has a class, a member or a function.

``MISSING`` is only given if no file of the release declares or even names it, and if no
package that the release requires could have it instead.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from ..api import State
from .declared import ClassLike, Declarations, Function, read_declarations

MAX_ABOVE = 200  # classes and interfaces that one class can have above it
# These bring no static members, constants or constructors.
PLAIN = {
    "jsonserializable", "countable", "iteratoraggregate", "arrayaccess", "stringable",
    "throwable", "traversable", "iterator", "serializable", "unitenum", "backedenum",
}  # fmt: skip
ENUM_METHODS = {"cases", "from", "tryfrom"}
DECLARES = re.compile(
    rb"\b(?:(class|interface|trait|enum)\s++|function\s*+(?:&\s*+)?)(?=([\w\x80-\xff]++))",
    re.IGNORECASE,
)
COMMENT_BEFORE_NAME = re.compile(
    rb"\b(?:class|interface|trait|enum|function)\s*+(?:&\s*+)?(?:/\*|//|\#)", re.IGNORECASE
)
EVAL = re.compile(rb"\beval\s*+\(", re.IGNORECASE)
# Full names in code, strings and comments, and words in quotes.
MENTIONS = re.compile(
    rb"(?<![\w\x80-\xff])[\w\x80-\xff]++(?:\\{1,2}[\w\x80-\xff]++)++"
    rb"|(?<=['\"])[\w\x80-\xff]++(?=['\"])"
)
# Other names for classes. If code composes them, they cannot be known.
ALIAS = re.compile(rb"\bclass_alias\s*\(([^;]*)", re.IGNORECASE)
ALIAS_OF_CLASS = re.compile(rb"(?<![\w\x80-\xff])([\w\x80-\xff]++)\s*+::\s*+class\b", re.IGNORECASE)
# Where extensions of PHP have classes. A package may only have them for old versions.
EXTENSIONS = (
    "random\\",
    "dom\\",
    "pdo\\",
    "uri\\",
    "bcmath\\",
    "ffi\\",
    "mongodb\\bson\\",
    "mongodb\\driver\\",
)
COMPOSED_ALIAS = re.compile(rb",\s*+(?:\$|[^,;]*(?:\$|\.\s*['\"]|['\"]\s*\.))")


@dataclass(frozen=True)
class PhpSymbol:
    """A class or function by its full name, or something in a class."""

    name: str
    member: str | None = None
    kind: str = "class"  # class, function, method, constant or property
    keyword: str | None = None  # a named argument, of the function or of the constructor

    @property
    def path(self) -> tuple[str, ...]:
        return (self.name, self.member) if self.member else (self.name,)

    def __str__(self) -> str:
        text = self.name
        if self.member:
            text += "::" + ("$" if self.kind == "property" else "") + self.member
        if self.keyword:
            return f"{text}({self.keyword}:)"
        return text + ("()" if self.kind in ("function", "method") else "")


@dataclass
class Autoload:
    """Where Composer finds the classes of a package."""

    psr4: list[tuple[str, str]] = field(default_factory=list)  # prefix and directory
    psr0: list[tuple[str, str]] = field(default_factory=list)
    classmap: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, declared: Any) -> Autoload:
        found = cls()
        if not isinstance(declared, dict):
            return found
        for key, target in (("psr-4", found.psr4), ("psr-0", found.psr0)):
            entries = declared.get(key)
            for prefix, folders in entries.items() if isinstance(entries, dict) else ():
                for folder in folders if isinstance(folders, list) else [folders]:
                    if isinstance(folder, str):
                        target.append((str(prefix).strip("\\"), _folder(folder)))
        for key, paths in (("classmap", found.classmap), ("files", found.files)):
            entries = declared.get(key)
            for path in entries if isinstance(entries, list) else ():
                if isinstance(path, str):
                    paths.append(_folder(path))
        return found

    def may_have(self, name: str) -> bool:
        """Whether a class of this name fits into one of the namespaces."""
        lowered = name.lower()
        return any(
            not prefix or lowered.startswith((prefix.lower() + "\\", prefix.lower() + "_"))
            for prefix, _ in (*self.psr4, *self.psr0)
        )

    def loads(self, name: str, path: str) -> bool:
        """Whether asking for the class loads this file."""
        for prefix, folder in self.psr4:
            if not prefix or name.lower().startswith(prefix.lower() + "\\"):
                rest = name[len(prefix) :].strip("\\").replace("\\", "/")
                if _join(folder, rest + ".php").lower() == path.lower():
                    return True
        namespace, _, short = name.rpartition("\\")
        rest = _join(namespace.replace("\\", "/"), short.replace("_", "/")) + ".php"
        for prefix, folder in self.psr0:
            fits = not prefix or name.lower().startswith(prefix.lower())
            if fits and _join(folder, rest).lower() == path.lower():
                return True
        listed = (*self.classmap, *self.files)
        return any(not p or path == p or path.startswith(p + "/") for p in listed)


def _folder(path: str) -> str:
    path = posixpath.normpath(path.replace("\\", "/")).strip("/")
    return "" if path == "." else path


def _join(*parts: str) -> str:
    return "/".join(part for part in parts if part)


# Whether a package that this release requires, directly or not, may have a class.
Elsewhere = Callable[[list[str], str], bool]


class PhpPackage:
    def __init__(
        self,
        files: dict[str, bytes | None],
        autoload: Autoload,
        requires: list[str],
        elsewhere: Elsewhere = lambda names, name: False,
    ) -> None:
        self.files = files
        self.size = sum(len(data) for data in files.values() if data)  # roughly, in memory
        self.autoload = autoload
        self.requires = requires
        self.elsewhere = elsewhere
        self._read: dict[str, Declarations] = {}
        self._classes: dict[str, tuple[State, ClassLike | None]] = {}
        self._functions: dict[str, tuple[State, Function | None]] = {}
        self._classes_in: dict[bytes, set[str]] = {}  # the files that seem to declare them
        self._functions_in: dict[bytes, set[str]] = {}
        self._odd: set[str] = set()  # files to always look into
        self._aliased: set[bytes] = set()  # from class_alias(A::class, B::class), without namespace
        self._mentioned: set[bytes] | None = None
        for path, data in files.items():
            if data and COMMENT_BEFORE_NAME.search(data):
                self._odd.add(path)
            for alias in ALIAS.finditer(data or b""):
                self._aliased.update(n.lower() for n in ALIAS_OF_CLASS.findall(alias[1]))
            for kind, name in DECLARES.findall(data or b""):
                target = self._classes_in if kind else self._functions_in
                target.setdefault(name.lower(), set()).add(path)
        content = [data for data in files.values() if data is not None]
        self._open = len(content) < len(files) or any(
            COMPOSED_ALIAS.search(m[1]) for data in content for m in ALIAS.finditer(data)
        )

    def state(self, symbol: PhpSymbol) -> State:
        try:
            state = self._state(symbol)
        except RecursionError:
            return State.UNKNOWN
        if state is State.MISSING and _may_be_in_php(symbol):
            return State.UNKNOWN
        return state

    def _state(self, symbol: PhpSymbol) -> State:
        if symbol.kind == "function":
            state, function = self._function(symbol.name)
            return self._accepts(function, symbol) if symbol.keyword else state
        state, item = self._class(symbol.name)
        if state is not State.EXISTS or item is None:
            return state
        if symbol.keyword:
            # Without a constructor, PHP refuses named arguments; but that is another mistake.
            name = symbol.member or "__construct"
            found = self._find(item, replace(symbol, member=name, kind="method"))
            if isinstance(found, Function):
                return self._accepts(found, symbol)
            return found if symbol.member and found is State.MISSING else State.UNKNOWN
        if not symbol.member:
            return state
        found = self._find(item, symbol)
        return found if isinstance(found, State) else State.EXISTS

    def _accepts(self, function: Function | None, symbol: PhpSymbol) -> State:
        if function is None or function.takes_any:
            return State.UNKNOWN
        return State.EXISTS if symbol.keyword in function.parameters else State.MISSING

    # -- members -----------------------------------------------------------

    def _find(self, item: ClassLike, symbol: PhpSymbol) -> Function | State:
        """The method; or whether the member is there."""
        name = symbol.member or ""
        pending, seen = [item], set()
        certain = True
        above_known = True  # and so it is clear which of several methods counts
        while pending:
            current = pending.pop(0)
            if current.name.lower() in seen:
                continue
            seen.add(current.name.lower())
            if len(seen) > MAX_ABOVE:
                return State.UNKNOWN
            if symbol.kind == "method":
                if name.lower() in current.methods:
                    known = above_known or current is item
                    return current.methods[name.lower()] if known else Function(takes_any=True)
                certain &= "__callstatic" not in current.methods
                if current.kind == "enum" and name.lower() in ENUM_METHODS:
                    if name.lower() == "cases" or current.is_backed:
                        return Function(takes_any=True)
                    certain = False
            elif name in (current.constants if symbol.kind == "constant" else current.properties):
                return State.EXISTS
            following = []
            for above in (*current.traits, *current.above):
                if above.lower() in PLAIN:
                    continue
                state, found = self._class(above) if above else (State.UNKNOWN, None)
                if state is State.EXISTS and found:
                    following.append(found)
                else:
                    certain = above_known = False
            pending[:0] = following
        return State.MISSING if certain else State.UNKNOWN

    # -- classes and functions ---------------------------------------------

    def _class(self, name: str) -> tuple[State, ClassLike | None]:
        key = name.lower()
        if key not in self._classes:
            self._classes[key] = self._find_class(name)
        return self._classes[key]

    def _find_class(self, name: str) -> tuple[State, ClassLike | None]:
        found: list[tuple[str, ClassLike]] = []
        unsure = False
        for path, declared in self._declaring(self._classes_in, name):
            item = declared.classes.get(name.lower())
            if item:
                found.append((path, item))
            elif path in self._classes_in.get(_short(name), ()):
                unsure |= bool(EVAL.search(self.files[path] or b""))
            unsure |= not declared.reliable
        loaded = [item for path, item in found if self.autoload.loads(item.name, path)]
        if len(loaded) == 1 and not unsure:
            return State.EXISTS, loaded[0]
        if loaded:
            return State.EXISTS, None
        if found or unsure or self._mentions(name):
            return State.UNKNOWN, None
        return self._if_gone(name), None

    def _function(self, name: str) -> tuple[State, Function | None]:
        key = name.lower()
        if key not in self._functions:
            found, unsure = [], False
            for _, declared in self._declaring(self._functions_in, name):
                if key in declared.functions:
                    found.append(declared.functions[key])
                unsure |= not declared.reliable
            if found:
                self._functions[key] = State.EXISTS, found[0] if len(found) == 1 else None
            elif unsure or self._mentions(name):
                self._functions[key] = State.UNKNOWN, None
            else:
                self._functions[key] = self._if_gone(name), None
        return self._functions[key]

    def _declaring(
        self, index: dict[bytes, set[str]], name: str
    ) -> Iterator[tuple[str, Declarations]]:
        for path in sorted(self._odd | index.get(_short(name), set())):
            if path not in self._read:
                data = self.files[path] or b""
                self._read[path] = read_declarations(data.decode("utf-8", "replace"))
            yield path, self._read[path]

    def _mentions(self, name: str) -> bool:
        """Whether a file names it in full, for example to define an alias."""
        if self._mentioned is None:
            self._mentioned = {
                found.replace(b"\\\\", b"\\").lower()
                for data in self.files.values()
                for found in MENTIONS.findall(data or b"")
            }
        return name.encode().lower() in self._mentioned or _short(name) in self._aliased

    def _if_gone(self, name: str) -> State:
        """What it means that no file has the name."""
        if self._open or self.elsewhere(self.requires, name):
            return State.UNKNOWN
        return State.MISSING


def _short(name: str) -> bytes:
    return name.rpartition("\\")[2].encode().lower()


def _may_be_in_php(symbol: PhpSymbol) -> bool:
    """Whether PHP or an extension may have it, so that some releases need not bring it."""
    name = symbol.name.lower()
    if "\\" in name:
        return name.startswith(EXTENSIONS)
    return symbol.kind == "function" or "_" not in name.strip("_")
