"""Which constants and class methods the source code of a gem defines.

Ruby can define anything while it runs. What cannot be followed here is unknown, and so is
every name that may be defined somewhere, even if that is in another place.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from ..api import ArchiveError, State
from .tokens import Tokens, tokenize
from .version import Requirement

NATIVE = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".rs", ".java", ".y", ".rl")
COMPILED = (".so", ".bundle", ".dll", ".jar")
MAX_TOKENS = 6_000_000  # in one gem
MAX_DEPTH = 25  # from one parent or alias to the next
MAX_PATH = 20
NOT_LOADED = re.compile(
    r"(?:^|/)(?:spec|specs|test|tests|features|examples?|benchmarks?|vendor|docs?|samples?)/"
)
WORDS = re.compile(r"[A-Z]\w*")
METHOD_WORDS = re.compile(r"[a-z_]\w*[?!]?")
PARTS = re.compile(r"[A-Za-z]\w{2,60}")
PIECES = re.compile(r"\b([A-Z]\w*)#\{|\}([A-Z]\w*)")
# Another look at the text, which does not depend on tokens.
DEFINED = re.compile(
    r"\b(?:class|module)[ \t]+(?:<<[ \t]*)?([\w: \t]+)|"
    r"\b([A-Z]\w*)[ \t]*(?:,[^=\n]{0,200})?(?:\|\||&&)?=(?![=~>])|"
    r"(?<!:):([A-Z]\w*)"
)
# Code in a string that defines something with a name that is only known later.
COMPUTED = re.compile(r"\b(?:class|module)[ \t]+[\w:]*#\{|::\w*#\{[^}\n]*\}\w*[ \t]*=")
MAYBE_COMPUTED = re.compile(r"^[ \t]*(?:[A-Z]\w*)?#\{[^}\n]*\}\w*[ \t]*=", re.MULTILINE)
# These have no constants that anybody would look for in a class that inherits from them.
PLAIN = {
    "Object", "BasicObject", "Kernel", "Comparable", "Enumerable", "Module", "Class", "Hash",
    "Array", "String", "Symbol", "Numeric", "Proc", "Set", "Exception", "StandardError",
    "RuntimeError", "ArgumentError", "TypeError", "NameError", "NoMethodError", "IOError",
    "EOFError", "KeyError", "IndexError", "RangeError", "StopIteration", "ScriptError",
    "LoadError", "NotImplementedError", "SecurityError", "FrozenError", "ZeroDivisionError",
    "SystemCallError", "EncodingError", "RegexpError", "FiberError", "ThreadError",
    "LocalJumpError", "FloatDomainError", "UncaughtThrowError", "Interrupt", "SignalException",
    "SystemExit", "SystemStackError", "NoMemoryError", "SyntaxError", "Singleton", "Forwardable",
    "SingleForwardable", "MonitorMixin", "Observable", "Timeout::Error", "SocketError",
    "ActiveSupport::Concern", "ActiveSupport::Autoload", "ActiveModel::Naming", "T::Sig",
}  # fmt: skip
# Every class or module has these.
INHERITED = {
    "Array", "Complex", "Float", "Hash", "Integer", "Rational", "String", "__send__", "abort",
    "alias_method", "allocate", "ancestors", "at_exit", "attr", "attr_accessor", "attr_reader",
    "attr_writer", "autoload", "autoload?", "binding", "blank?", "caller", "catch", "class",
    "class_eval", "class_exec", "clone", "const_defined?", "const_get", "const_missing",
    "const_set", "const_source_location", "constants", "define_method", "define_singleton_method",
    "deprecate_constant", "display", "dup", "enum_for", "exec", "exit", "extend", "fork",
    "format", "freeze", "frozen?", "gets", "hash", "include", "included_modules", "inspect",
    "instance", "instance_eval", "instance_exec", "instance_method", "instance_methods",
    "instance_of?", "instance_variable_get", "instance_variable_set", "instance_variables",
    "is_a?", "itself", "json_create", "keyword_init?", "kind_of?", "lambda", "load", "loop",
    "members", "method", "method_defined?", "methods", "module_eval", "module_exec", "name",
    "new", "nil?", "object_id", "open", "p", "prepend", "presence", "present?", "print",
    "private_class_method", "private_constant", "proc", "public_class_method", "public_constant",
    "public_instance_methods", "public_send", "puts", "raise", "rand", "refine", "remove_method",
    "require", "respond_to?", "select", "send", "singleton_class", "singleton_methods", "sleep",
    "sprintf", "srand", "subclasses", "superclass", "system", "tap", "test", "then", "throw",
    "to_enum", "to_json", "to_param", "to_query", "to_s", "to_yaml", "trap", "try", "try!",
    "undef_method", "using", "warn",
}  # fmt: skip

Path = tuple[str, ...]


@dataclass(frozen=True)
class RubySymbol:
    name: str  # Foo::Bar
    member: str | None = None  # a method of the class or module itself
    keyword: str | None = None  # not used, but other languages have it

    @property
    def names(self) -> Path:
        return tuple(self.name.split("::"))

    @property
    def path(self) -> Path:
        return (*self.names, self.member) if self.member else self.names

    def __str__(self) -> str:
        return f"{self.name}.{self.member}" if self.member else self.name


@dataclass(frozen=True)
class Reference:
    """A constant as it is written, and the modules around it."""

    names: Path
    nesting: tuple[Path, ...]
    absolute: bool = False


@dataclass
class Space:
    """A constant, which can have others in it if it is a class or a module."""

    parents: list[Reference | None] = field(default_factory=list)  # None: cannot be followed
    alias: Reference | None = None
    is_module: bool = False
    value: bool = False  # what is in it cannot be known
    opaque: bool = False  # more constants may be added
    opens: bool = False  # it adds something to what includes it
    private: bool = False
    methods: set[str] = field(default_factory=set)
    instance_methods: set[str] = field(default_factory=set)
    extends_self: bool = False
    extended: bool = False  # has class methods from elsewhere
    extends: list[Reference] = field(default_factory=list)


@dataclass(frozen=True)
class Used:
    reference: Reference
    member: str | None
    index: int  # of the token
    inherits: bool  # it is in a class that may get constants from others


class Names:
    """What some files define."""

    def __init__(self) -> None:
        self.spaces: dict[Path, Space] = {}
        self.everything = False  # anything may be defined
        self.computed = False  # names made of parts may be defined somewhere
        self.before: set[str] = set()  # what comes before and after computed parts of names
        self.after: set[str] = set()
        self.words: set[str] = set()  # in strings, in lower case and without underscores
        self.loose: set[str] = set()  # names that may be defined anywhere
        self.loose_methods: set[str] = set()
        self.compounds: list[tuple[Path, str, Path]] = []
        self.opened: list[Reference] = []  # get constants with names that are computed
        self.tokens = 0
        self._resolved: dict[Reference, Path | None] = {}
        self.autoloads: set[Path] = set()
        self.written: set[Path] = set()  # those with a definition that was read

    def space(self, path: Path) -> Space:
        return self.spaces.setdefault(path[:MAX_PATH], Space())

    def finish(self) -> None:
        """Find out what ``class A::B`` in a module means: A can be in it or outside."""
        for path in self.autoloads - self.written:
            self.space(path).value = True
        moved: dict[Path, Path] = {}
        for around, first, _ in self.compounds:
            if (*around, first) in moved:
                continue
            target: Path = (first,)
            for end in range(len(around), 0, -1):
                if (*around[:end], first) in self.spaces:
                    target = (*around[:end], first)
                    break
            moved[*around, first] = target
        moved = {old: new for old, new in moved.items() if old != new}
        if moved:
            spaces, self.spaces = self.spaces, {}
            for path, space in spaces.items():
                for end in range(len(path), 0, -1):
                    if path[:end] in moved:
                        path = (*moved[path[:end]], *path[end:])
                        break
                _merge(self.space(path), space)
        for path in list(self.spaces):
            for end in range(1, len(path)):
                self.space(path[:end])  # It must exist for this to work.
        for reference in self.opened:
            found = self.resolve(reference)
            if found:
                self.space(found).opaque = True
            elif reference.names[0] in ("Object", "Kernel"):
                self.everything = True

    def resolve(self, reference: Reference, depth: int = 0) -> Path | None:
        """Where a constant is defined, if that is here."""
        if reference not in self._resolved:
            # What leads back to itself has no answer, which counts as unclear.
            self._resolved[reference] = None
            self._resolved[reference] = self._resolve(reference, depth)
        return self._resolved[reference]

    def _resolve(self, reference: Reference, depth: int) -> Path | None:
        first, *rest = reference.names
        start: Path | None = None
        for around in () if reference.absolute else reversed(reference.nesting):
            if (*around, first) in self.spaces:
                start = (*around, first)
                break
        if start is None and not reference.absolute and reference.nesting and depth < MAX_DEPTH:
            state, found = self._member(reference.nesting[-1], first, depth + 1)
            start = found if state is State.EXISTS else None
        if start is None and (first,) in self.spaces:
            start = (first,)
        if start is None:
            return None
        for name in rest:
            state, found = self._member(start, name, depth + 1)
            if state is not State.EXISTS or found is None:
                return None
            start = found
        return start

    def _member(self, path: Path, name: str, depth: int) -> tuple[State, Path | None]:
        """Whether a constant is in a class or module, or in what that inherits from."""
        pending, seen = [path], {path}
        clear = True
        while pending:
            path = pending.pop(0)
            if (*path, name) in self.spaces:
                return State.EXISTS, (*path, name)
            space = self.spaces.get(path)
            if space is None or len(seen) > 200 or depth > MAX_DEPTH:
                clear = False
                break
            clear &= not (space.value or space.opaque)
            for reference in (*space.parents, *([space.alias] if space.alias else [])):
                if reference is None:
                    clear = False
                    continue
                found = self.resolve(reference, depth + 1)
                if found is None:
                    clear &= "::".join(reference.names) in PLAIN
                elif found not in seen:
                    seen.add(found)
                    pending.append(found)
                    clear &= not self.spaces[found].opens
            for reference in space.extends:
                found = self.resolve(reference, depth + 1)
                if found is None:
                    clear &= "::".join(reference.names) in PLAIN
                else:
                    clear &= not self.spaces[found].opens
        return (State.MISSING if clear else State.UNKNOWN), None

    def state(self, names: Path) -> State:
        """Without what is only known from other files, such as those in C."""
        path: Path = names[:1]
        if path not in self.spaces:
            return State.MISSING
        for name in names[1:]:
            state, found = self._member(path, name, 0)
            if state is not State.EXISTS or found is None:
                return state
            path = found
        return State.UNKNOWN if self.spaces[path].private else State.EXISTS

    def method(self, names: Path, method: str) -> State:
        """Whether a class or module itself has the method."""
        found = self.resolve(Reference(names, (), absolute=True))
        if found is None:
            return State.UNKNOWN
        pending, seen, clear = [found], {found}, True
        while pending:
            path = pending.pop(0)
            space = self.spaces[path]
            if method in space.methods:
                return State.EXISTS
            if space.extends_self and method in space.instance_methods:
                return State.EXISTS
            clear &= not (space.value or space.opaque or space.extended or space.opens)
            clear &= "method_missing" not in space.methods
            for reference in (*space.parents, *([space.alias] if space.alias else [])):
                parent = self.resolve(reference) if reference else None
                if parent is None:
                    clear &= bool(reference and "::".join(reference.names) in PLAIN)
                elif parent not in seen:
                    seen.add(parent)
                    pending.append(parent)
            for reference in space.extends:
                parent = self.resolve(reference)
                if parent is None:
                    clear = False
                    continue
                other = self.spaces[parent]
                if method in other.instance_methods:
                    return State.EXISTS
                clear &= "method_missing" not in other.instance_methods
                clear &= not (other.parents or other.opens or other.value or other.opaque)
        return State.MISSING if clear else State.UNKNOWN


def _merge(target: Space, other: Space) -> None:
    target.parents += other.parents
    target.extends += other.extends
    target.alias = target.alias or other.alias
    target.methods |= other.methods
    target.instance_methods |= other.instance_methods
    for name in ("is_module", "value", "opaque", "opens", "private", "extends_self", "extended"):
        setattr(target, name, getattr(target, name) or getattr(other, name))


class Reader:
    """Reads one file into ``names``."""

    def __init__(self, tokens: Tokens, names: Names, collect: bool = False) -> None:
        self.tokens = tokens
        self.names = names
        self.used: list[Used] | None = [] if collect else None
        self.declared: list[tuple[Path, int]] = []
        # Where each part ends, the modules around it, whether it is ``class << self``, and
        # whether it is a method.
        self.scopes: list[tuple[int, tuple[Path, ...], bool, bool]] = []
        self.functions: set[Path] = set()  # after ``module_function``

    @property
    def nesting(self) -> tuple[Path, ...]:
        return self.scopes[-1][1] if self.scopes else ()

    @property
    def here(self) -> Path:
        return self.nesting[-1] if self.nesting else ()

    @property
    def is_singleton(self) -> bool:
        return bool(self.scopes) and self.scopes[-1][2]

    @property
    def in_method(self) -> bool:
        return bool(self.scopes) and self.scopes[-1][3]

    def read(self) -> None:
        tokens, index = self.tokens, 0
        while index < len(tokens.items):
            while self.scopes and index > self.scopes[-1][0]:
                self.scopes.pop()
            token = tokens.items[index]
            if token.kind == "key" and token.text in ("class", "module"):
                index = self._class(index)
            elif token.kind == "key" and token.text == "def":
                index = self._def(index)
            elif token.kind == "const":
                index = self._const(index)
            elif token.kind in ("name", "method"):
                self._call(index, token.text)
                index += 1
            else:
                index += 1

    def _path(self, index: int) -> tuple[Path, bool, int]:
        """The names from here on, whether ``::`` is before them, and what is after them."""
        tokens, names = self.tokens, []
        absolute = tokens.is_sign(index, "::")
        index += absolute
        while tokens.kind(index) == "const":
            names.append(tokens.text(index))
            index += 1
            if not (tokens.is_sign(index, "::") and tokens.kind(index + 1) == "const"):
                break
            index += 1
        return tuple(names), absolute, index

    def _define(self, names: Path, absolute: bool, index: int) -> Path | None:
        if self.is_singleton and not absolute:
            self.names.loose.update(names)
            return None
        path = names if absolute else (*self.here, *names)
        if len(names) > 1 and not absolute and self.here:
            self.names.compounds.append((self.here, names[0], names))
        self.names.space(path)
        self.names.written.add(path[:MAX_PATH])
        self.declared.append((path, index))
        return path[:MAX_PATH]

    def _use(self, names: Path, absolute: bool, index: int, member: str | None = None) -> None:
        if self.used is None:
            return
        reference = Reference(names, self.nesting, absolute)
        inherits = any(self.names.space(p).parents for p in self.nesting)
        self.used.append(Used(reference, member, index, inherits))

    def _class(self, index: int) -> int:
        tokens, start = self.tokens, index
        end = tokens.end(index)
        if tokens.is_sign(index + 1, "<<"):
            is_self = tokens.is_key(index + 2, "self")
            self.scopes.append((end, self.nesting, True, False))
            if not is_self:
                self._open_other(index + 2)
            return index + 3 if is_self else index + 2
        names, absolute, index = self._path(index + 1)
        if not names:  # class self::A
            self.names.everything = True
            self.scopes.append((end, self.nesting, self.is_singleton, False))
            return index + 1
        path = self._define(names, absolute, start)
        nesting = (*self.nesting, path) if path else self.nesting
        if path and tokens.text(start) == "module":
            self.names.space(path).is_module = True
        if tokens.is_sign(index, "<"):
            parent, parent_absolute, after = self._path(index + 1)
            space = self.names.space(path) if path else Space()
            if parent and tokens.kind(after) == "line":
                space.parents.append(Reference(parent, self.nesting, parent_absolute))
                self._use(parent, parent_absolute, index + 1 + parent_absolute)
                index = after
            elif parent in (("Struct",), ("Data",)) and tokens.text(after) == ".":
                space.extended = True
                index = after
            else:
                space.parents.append(None)
                index += 1
        self.scopes.append((end, nesting, False, False))
        return index

    def _open_other(self, index: int) -> None:
        names, absolute, _ = self._path(index)
        if names and self.here:
            self.names.space(self.here).extended = True

    def _def(self, index: int) -> int:
        tokens, end = self.tokens, self.tokens.closing.get(index)
        name = index + 1
        own = self.is_singleton
        if tokens.is_sign(name + 1, "."):
            receiver = tokens.text(name)
            own = receiver == "self" or (bool(self.here) and receiver == self.here[-1])
            name += 2
            if not own and tokens.kind(name - 2) == "const":
                self.names.loose_methods.add(tokens.text(name))
        method = tokens.text(name)
        if self.here:
            space = self.names.space(self.here)
            if own or self.here in self.functions:
                space.methods.add(method)
            if not own:
                space.instance_methods.add(method)
            if method == "const_missing":
                space.opaque |= own
                space.opens = True
        elif method == "const_missing":
            self.names.everything = True
        self.names.loose_methods.add(method)
        if end is not None:
            self.scopes.append((end, self.nesting, self.is_singleton, True))
        return name + 1

    def _const(self, index: int) -> int:
        tokens, start = self.tokens, index
        names, _, index = self._path(index)
        absolute = tokens.is_sign(start - 1, "::")
        if absolute and start > 1:
            before = tokens.items[start - 2]
            is_value = before.kind in ("name", "method", "variable", "string", "symbol") or (
                before.text in ("self", "end", ")", "]", "}")
            )
            if is_value and not (
                before.kind == "name"
                and tokens.items[start - 1].position > before.position + len(before.text)
            ):
                if tokens.is_sign(index, "=", "||="):
                    self.names.loose.update(names)
                return index
        if tokens.is_sign(index, "=", "||="):
            path = self._define(names, absolute, start)
            if path:
                self._value(path, index + 1)
            return index + 1
        member = None
        if tokens.is_sign(index, ".") and tokens.kind(index + 1) == "method":
            member = tokens.text(index + 1)
            if tokens.is_sign(index + 2, "=") and member not in ("new",):
                member = None
        self._use(names, absolute, start, member)
        return index

    def _value(self, path: Path, index: int) -> None:
        """What ``A = ...`` makes of A."""
        tokens, space = self.tokens, self.names.space(path)
        names, absolute, after = self._path(index)
        if names and tokens.kind(after) in ("line", ""):
            space.alias = Reference(names, self.nesting, absolute)
        elif names in (("Class",), ("Module",)) and tokens.text(after + 1) == "new":
            space.is_module = names == ("Module",)
            space.extended = True
            if tokens.is_sign(after + 2, "("):
                parent, parent_absolute, end = self._path(after + 3)
                plain = parent and tokens.is_sign(end, ")")
                space.parents.append(
                    Reference(parent, self.nesting, parent_absolute) if plain else None
                )
        elif names in (("Struct",), ("Data",)) and tokens.is_sign(after, "."):
            space.extended = True
        else:
            space.value = True

    def _argument(self, index: int) -> int:
        return index + 1 + self.tokens.is_sign(index + 1, "(")

    def _receiver(self, index: int) -> tuple[Reference | None, bool]:
        """The constant that a method is called on, and whether it is called on ``self``."""
        tokens = self.tokens
        if tokens.kind(index) == "name" or tokens.is_key(index - 2, "self"):
            return None, True
        start = index - 2
        if tokens.kind(start) != "const" or not tokens.is_sign(index - 1, ".", "&."):
            return None, False
        while tokens.is_sign(start - 1, "::") and tokens.kind(start - 2) == "const":
            start -= 2
        names, _, _ = self._path(start)
        return Reference(names, self.nesting, tokens.is_sign(start - 1, "::")), False

    def _call(self, index: int, word: str) -> None:
        tokens, names = self.tokens, self.names
        space = names.space(self.here) if self.here else Space()
        if word in ("include", "prepend", "extend"):
            self._include(index, word, space)
        elif word == "autoload":
            _, own = self._receiver(index)
            name = (
                tokens.items[self._argument(index)]
                if self._argument(index) < len(tokens.items)
                else None
            )
            if name and name.kind in ("symbol", "string") and WORDS.fullmatch(name.text):
                if own and not self.is_singleton:
                    names.autoloads.add((*self.here, name.text)[:MAX_PATH])
                    names.space((*self.here, name.text))
            elif name and not self.in_method:
                space.opaque = True
        elif word == "module_function" and tokens.kind(index + 1) == "line":
            self.functions.add(self.here)
        elif word in ("private_constant", "remove_const"):
            position = self._argument(index)
            while tokens.kind(position) in ("symbol", "string", "sign"):
                name = tokens.items[position]
                if WORDS.fullmatch(name.text) and not self.is_singleton:
                    names.space((*self.here, name.text)).private = True
                position += 1
        elif word == "const_set":
            self._const_set(index, space)
        elif word in ("eval", "class_eval", "module_eval"):
            self._eval(index, space)
        elif word in ("send", "public_send", "__send__") and tokens.kind(index) == "method":
            first = self._argument(index)
            if tokens.kind(first) == "symbol":
                if tokens.text(first) in ("include", "prepend"):
                    space.opens = True
                elif tokens.text(first) == "const_set":
                    names.computed |= tokens.kind(first + 2) not in ("symbol", "string")
                    space.opaque = space.opens = True

    def _include(self, index: int, word: str, space: Space) -> None:
        tokens = self.tokens
        receiver, own = self._receiver(index)
        if not own or self.in_method:
            if receiver and receiver.absolute is False and word != "extend":
                self.names.opened.append(receiver)
            elif word != "extend":
                space.opens = True
            else:
                space.extended = True
            return
        if word == "extend" or self.is_singleton:
            position = self._argument(index)
            if tokens.is_key(position, "self"):
                space.extends_self = True
                return
        position = self._argument(index)
        while True:
            names, absolute, after = self._path(position)
            plain = names and (
                tokens.kind(after) in ("line", "") or tokens.is_sign(after, ")", ",")
            )
            plain = plain or (names and tokens.kind(after) == "key")
            reference = Reference(names, self.nesting, absolute) if plain else None
            if word != "extend" and not self.is_singleton:
                space.parents.append(reference)
            elif reference:
                space.extends.append(reference)
            else:
                space.extended = space.opaque = True
            if not plain or not tokens.is_sign(after, ","):
                break
            position = after + 1

    def _const_set(self, index: int, space: Space) -> None:
        tokens, position = self.tokens, self._argument(index)
        receiver, own = self._receiver(index)
        name = tokens.items[position] if position < len(tokens.items) else None
        if name and name.kind in ("symbol", "string") and not name.dynamic:
            if own and self.here and not self.in_method and WORDS.fullmatch(name.text):
                self.names.space((*self.here, name.text)).value = True
        elif receiver:
            self.names.opened.append(receiver)
        elif own and self.here:
            space.opaque = space.opens = self.names.computed = True
        else:
            space.opaque = space.opens = self.names.computed = True

    def _eval(self, index: int, space: Space) -> None:
        tokens, position = self.tokens, self._argument(index)
        has_brackets = tokens.is_sign(index + 1, "(")
        token = tokens.items[position] if position < len(tokens.items) else None
        if token is None or token.kind == "line" or token.text in ("do", "{", "&", ")", ".", ","):
            return
        if token.kind == "sign" and not has_brackets:
            return
        if token.kind == "string":
            if COMPUTED.search(token.text):
                self.names.everything = True
            elif MAYBE_COMPUTED.search(token.text):
                space.opaque = space.opens = self.names.computed = True
            return
        receiver, own = self._receiver(index)
        if receiver:
            self.names.opened.append(receiver)
        else:
            space.opaque = space.opens = self.names.computed = True


def loose_words(tokens: Tokens) -> Iterator[str]:
    """The text of the strings and symbols, in which names can be."""
    for token in tokens.items:
        if token.kind in ("string", "symbol", "label"):
            yield token.text


class GemPackage:
    def __init__(
        self,
        files: dict[str, bytes | None],
        folders: list[str] | None = None,
        requires: dict[str, Requirement] | None = None,
    ) -> None:
        self.requires = requires or {}
        self.parts: list[GemPackage] = []
        self.unread = False  # one of the parts could not be read
        self.unreliable: list[str] = []
        self.names = names = Names()
        self.size = sum(len(content or b"") for content in files.values())
        self.spelled: set[str] = set()  # names of files, for those who load by name
        roots = [f.removeprefix("./").strip("/") for f in folders or ["lib"]] + ["app"]
        roots = ["" if r == "." else r + "/" for r in roots if r]
        for path, content in files.items():
            if path.endswith(NATIVE):
                self._native(content)
                continue
            loaded = any(path.startswith(root) for root in roots)
            in_root = "" in roots and "/" in path and NOT_LOADED.search(path)
            if path.endswith(COMPILED):
                names.everything |= loaded
            elif loaded and not in_root:
                self._ruby(path, content)
            elif content and not NOT_LOADED.search(path):
                self._loose(content.decode("utf-8", "replace"))
        if names.tokens > MAX_TOKENS:
            raise ArchiveError("the gem has too much source code")
        self._native_names()
        names.finish()
        counts = Counter(path[0] for path in names.spaces)
        self.roots = set(counts)
        # Many gems add a little to the modules of others.
        self.main_roots = {r for r, count in counts.items() if count * 4 >= len(names.spaces)}

    def _loose(self, text: str) -> None:
        for around, assigned, symbol in DEFINED.findall(text):
            self.names.loose.update(WORDS.findall(around) if around else (assigned or symbol,))

    def _ruby(self, path: str, content: bytes | None) -> None:
        names = self.names
        for part in path.removesuffix(".rb").split("/"):
            self.spelled.add(part.replace("_", "").lower())
        if content is None:
            names.everything = True
            return
        text = content.decode("utf-8", "replace").removeprefix("\ufeff")
        self._loose(text)
        # Generators have templates of Ruby files in them, which nothing loads.
        if "<%" in text and "templates/" in path:
            names.loose.update(WORDS.findall(text))
            return
        if names.tokens > MAX_TOKENS:
            return
        tokens = tokenize(text)
        names.tokens += len(tokens.items)
        if not tokens.reliable:
            names.loose.update(WORDS.findall(text))
            self.unreliable.append(path)
            names.everything = True
            return
        for words in loose_words(tokens):
            for before, after in PIECES.findall(words):
                (names.before if before else names.after).add(before or after)
            names.loose.update(WORDS.findall(words))
            names.loose_methods.update(METHOD_WORDS.findall(words))
            names.words.update(w.replace("_", "").lower() for w in PARTS.findall(words))
        Reader(tokens, names).read()

    _defines: list[tuple[str, str, str, str]] | None = None

    def _native(self, content: bytes | None) -> None:
        """Classes that are written in C, or another language, are only partly understood."""
        if content is None:
            self.names.everything = True
            return
        text = content.decode("utf-8", "replace")
        self.names.loose.update(WORDS.findall(text))
        self.names.loose_methods.update(METHOD_WORDS.findall(text))
        if self._defines is None:
            self._defines = []
        self._defines += DEFINE.findall(text)

    def _native_names(self) -> None:
        known: dict[str, Path] = {"rb_cObject": (), "rb_mKernel": ()}
        pending = self._defines or []
        for _ in range(6):
            left = []
            for variable, call, under, name in pending:
                around = known.get(under) if "_under" in call or call.endswith("const") else ()
                if around is None:
                    left.append((variable, call, under, name))
                    continue
                space = self.names.space((*around, name))
                space.opaque = space.extended = True
                space.value |= call.endswith("const")
                if around:
                    self.names.space(around).opaque = True
                if variable:
                    known[variable] = (*around, name)
            if len(left) == len(pending):
                break
            pending = left

    def may_add(self, symbol: RubySymbol) -> bool:
        return symbol.names[0] in self.roots and self._own(symbol) is not State.MISSING

    def state(self, symbol: RubySymbol) -> State:
        packages = [self, *self.parts]
        having = [p for p in packages if symbol.names[0] in p.roots]
        states = {p._own(symbol) for p in having or packages}
        if State.EXISTS in states:
            return State.EXISTS
        return State.UNKNOWN if self.unread or State.UNKNOWN in states else State.MISSING

    def _own(self, symbol: RubySymbol) -> State:
        names = self.names
        state = names.state(symbol.names)
        if state is State.MISSING and self._may_be_defined(symbol.names):
            state = State.UNKNOWN
        if symbol.member is None or state is not State.EXISTS:
            return state
        state = names.method(symbol.names, symbol.member)
        if state is not State.MISSING:
            return state
        method = symbol.member
        unclear = method in INHERITED or names.everything or method in names.loose_methods
        return State.UNKNOWN if unclear else State.MISSING

    def _may_be_defined(self, path: Path) -> bool:
        names = self.names
        if names.everything:
            return True
        for end in range(1, len(path) + 1):
            if end < len(path) and names.state(path[:end]) is State.EXISTS:
                continue
            name = path[end - 1]
            plain = name.replace("_", "").lower()
            if name in names.loose or plain in self.spelled:
                return True
            if names.computed and (
                plain in names.words
                or any(name.startswith(b) for b in names.before)
                or any(name.endswith(a) for a in names.after)
                or any(
                    plain[:i] in names.words and plain[i:] in names.words
                    for i in range(1, len(plain))
                )
            ):
                return True
        return False


DEFINE = re.compile(
    r"(?:\b(\w+)\s*=\s*)?\b(rb_define_(?:class|module|class_under|module_under|const|global_const))"
    r"\s*\(\s*(?:(\w+)\s*,\s*)?\"([A-Z]\w*)\""
)
