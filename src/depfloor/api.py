"""Model a released package's API by parsing its archive, never importing it.

Every question has three possible answers. ``MISSING`` is only given when the
source leaves no room for doubt; anything dynamic, compiled or defined in another
distribution is ``UNKNOWN``.
"""

from __future__ import annotations

import abc
import ast
import builtins
import enum
import gzip
import io
import re
import tarfile
import warnings
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import NamedTuple, TypeGuard

from .deprecated import note

# Limits for hostile archives. Larger source files are treated like compiled ones.
MAX_SOURCE = 2 * 1024 * 1024
MAX_TOTAL_SOURCE = 100 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_FILES = 100_000
MAX_PATH = 500
MAX_PAX_HEADERS = 100
MAX_STEPS = 5_000
MAX_WORDS = 1_000_000  # different ones in a compiled module
# Python needs up to about 1 kB of memory for each token that it parses.
MAX_TOKENS = 400_000  # in a module
MAX_TOTAL_TOKENS = 1_500_000  # in all modules of a package that are looked at
SOURCE = (".py", ".pyi")
COMPILED = (".so", ".pyd", ".pyx", ".dylib")

MAX_COMPILED = 64 * 1024 * 1024  # of one compiled module, to look for names
MAX_TOTAL_COMPILED = 256 * 1024 * 1024
TOKEN = re.compile(
    rb"(?s:'{3}.*?'{3}|\"{3}.*?\"{3}|'(?:[^'\\\n]|\\.)*+'?|\"(?:[^\"\\\n]|\\.)*+\"?)"
    rb"|#[^\n]*|\w+|[^\w\s]"
)
WORDS = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{2,}")
# Cython may compress names, and these can add names that the file does not have.
# The modules of mypyc only load others, which have the names.
HIDES_NAMES = (b"decompress", b"__getattr__", b"import_star", b"__mypyc")
# Attributes whose names are not written out, set on any object.
COMPUTED = re.compile(
    rb"""\bsetattr\(\s*(?!self\b|cls\b)[^,()\n]{1,100},\s*(?!["'])
    | (?<!\bself)\.__dict__\s*(?:\.\s*update\b|\[|\|?=(?!=))
    | \bvars\((?!\s*self\b)[^()\n]{1,100}\)\s*(?:\.\s*update\b|\[)""",
    re.VERBOSE,
)
# Attributes set on anything but `self`, and what setattr() is given.
SET_NAMES = re.compile(rb"(?<!\bself)(?<!\bcls)\.([^\W\d]\w*)(?=\s*(?:=(?!=)|:[^=\n]{0,200}=|,))")
SETATTR = re.compile(rb"setattr\((?=([^\n]{0,300}))")
QUOTED = re.compile(rb"[\"']([^\W\d]\w*)(?=[\"'])")
READS_CLASSES = {b"isinstance", b"issubclass", b"super", b"cast"}
REEXPORTS = re.compile(  # __all__ of some other module, or of this one, changes
    rb"""\.__all__\s*(?:\.\s*(?:append|extend|insert|remove)\b | \+?=(?!=) | \[)
    | ["']__all__["']\s*\]""",
    re.VERBOSE,
)
SHARED_LIBRARY = re.compile(r"\.(?:dll|dylib|so(?:\.\d+)*)$")

Path = tuple[str, ...]
# In `attrs`: an instance of the class so far, and what `with` makes of it.
CALL = "()"
ENTER = "with"
AENTER = "async with"


class State(enum.Enum):
    EXISTS = "exists"
    MISSING = "missing"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Call:
    """How something is called: with how many positional arguments, and which names."""

    positional: int
    names: frozenset[str]


@dataclass(frozen=True)
class Symbol:
    """``attrs`` looked up on ``module``, optionally called with ``keyword``.

    ``lib.Client().get`` has the attrs ``("Client", CALL, "get")``.
    """

    module: Path
    attrs: Path = ()
    keyword: str | Call | None = None

    @property
    def path(self) -> Path:
        return self.module + tuple(a for a in self.attrs if a not in (ENTER, AENTER))

    def __str__(self) -> str:
        path = ".".join(self.path).replace(".()", "()")
        if isinstance(self.keyword, Call):
            return f"{path}()"
        return f"{path}({self.keyword}=)" if self.keyword else path


@dataclass(frozen=True)
class Target:
    """Something imported into a module: a module, or a name from one."""

    module: Path
    name: str | None = None


class _NamedTuple(NamedTuple):
    pass


KNOWN_BASES: dict[tuple[Path, str], type] = {
    (("abc",), "ABC"): abc.ABC,
    (("typing",), "Generic"): object,
    (("typing",), "NamedTuple"): _NamedTuple,
}

# Decorators that return the class itself, without changing how it is called.
PLAIN_DECORATORS = {
    (("typing",), "final"), (("typing_extensions",), "final"),
    (("typing",), "runtime_checkable"), (("typing_extensions",), "runtime_checkable"),
    (("functools",), "total_ordering"),
}  # fmt: skip
DATACLASS = (("dataclasses",), "dataclass")
# Decorators whose functions do not touch `self`.
PLAIN_WRAPPERS = {
    "property", "setter", "getter", "deleter", "cached_property", "overload", "override", "final",
    "abstractmethod", "abstractproperty", "contextmanager", "asynccontextmanager", "deprecated",
    "lru_cache", "cache", "singledispatchmethod", "wraps", "coroutine", "no_type_check",
}  # fmt: skip
READS_OBJECTS = {
    "super", "isinstance", "type", "id", "repr", "str", "len", "hash", "iter", "bool", "list",
    "tuple", "hasattr", "getattr", "callable",
}  # fmt: skip
# Their __new__ accepts anything, so that only __init__ matters.
PLAIN_EXCEPTIONS = {
    BaseException, Exception, ArithmeticError, LookupError, KeyError, IndexError,
    RuntimeError, NotImplementedError, TypeError, ValueError,
}  # fmt: skip

# None: bound to a value we do not model.
Binding = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | Target | None


@dataclass
class Module:
    name: Path
    bindings: dict[str, list[Binding]] = field(default_factory=dict)
    stars: list[Path] = field(default_factory=list)
    exports: set[str] | None = None  # the names in __all__, if nothing can change it
    type_only: set[str] = field(default_factory=set)  # bound under `if TYPE_CHECKING:`
    dynamic: bool = False
    compiled: bytes | None = None
    patches_classes: bool = False
    handed_on: set[str] = field(default_factory=set)  # C in the statement `add_methods(C)`
    patched: set[str] = field(default_factory=set)  # x in `anything.x = ...`

    def bind(self, name: str, value: Binding) -> None:
        values = self.bindings.setdefault(name, [])
        if values and _is_overload(values[-1]):
            values.pop()
        # Two different bindings already mean that we cannot tell which one wins.
        if len(values) < 2 and value not in values:
            values.append(value)


@dataclass
class ClassRef:
    module: Module
    node: ast.ClassDef


@dataclass
class FunctionRef:
    module: Module
    node: ast.FunctionDef | ast.AsyncFunctionDef


@dataclass
class InstanceRef:
    of: ClassRef


# ``object`` stands for a member that every class inherits from it.
Resolved = Module | ClassRef | InstanceRef | FunctionRef | type | None


class ArchiveError(Exception):
    """The archive cannot be read; the message is meant for the user."""


class _TooComplexError(Exception):
    """Answering takes too long, which real packages never cause."""


class Compiled(bytes):
    """All words in a compiled module, separated by zero bytes.

    The names that it defines are among them, as Python needs them as text.
    """


def read_compiled(path: str, data: bytes) -> Compiled | None:
    """None if the module might define names that cannot be found in it."""
    stem = path.rsplit("/", 1)[-1].split(".", 1)[0]
    if b"PyInit_" + stem.encode() not in data or any(w in data for w in HIDES_NAMES):
        return None
    words: set[bytes] = set()
    for match in WORDS.finditer(data):
        words.add(match[0])
        if len(words) > MAX_WORDS:
            return None
    return Compiled(b"\0".join([b"", *sorted(words), b""]))


class Package:
    def __init__(self, files: dict[str, bytes | None], complete: bool = True) -> None:
        """``files`` maps archive paths to source; ``None`` marks compiled modules.

        Compiled modules can also be ``Compiled``, if their names are known.

        ``complete`` is false for sdists, whose build may generate more modules.
        """
        self.complete = complete
        self._sources: dict[Path, list[bytes]] = {}
        self._directories: set[Path] = set()
        self._opaque: set[Path] = set()
        self._compiled: dict[Path, Compiled] = {}
        self._modules: dict[Path, Module] = {}
        self._steps = 0
        self._tokens = 0
        self._bodies: dict[ast.ClassDef, Module] = {}
        # Roughly how much memory this takes.
        self.size = sum(len(data) for data in files.values() if data is not None)
        self._changes_exports: bool | None = None
        self._sets_computed: bool | None = None
        self._set_names: set[bytes] | None = None
        self._given: dict[str, bool] = {}
        self._own: dict[int, set[str] | None] = {}  # see _assigned
        real = set()
        # .py before .pyi, so that real definitions are seen first.
        for path in sorted(files, key=lambda p: (p.endswith(".pyi"), p)):
            *parents, filename = path.split("/")
            stem = filename.split(".", 1)[0]
            name = tuple(parents) if stem == "__init__" else (*parents, stem)
            if not name:
                continue
            self._directories.update(name[:i] for i in range(1, len(parents) + 1))
            data = files[path]
            if isinstance(data, Compiled):
                self._compiled[name] = data
                data = None
            if data is not None:
                self._sources.setdefault(name, []).append(data)
            if data is not None and path.endswith(".py"):
                real.add(name)
            else:
                self._opaque.add(name)
        # A stub beside real source is harmless; alone it may be incomplete.
        self._opaque -= real
        found = {*self._sources, *self._opaque}
        self.top_level = {name[0] for name in found}
        # Regular packages, which cannot be shared with other distributions.
        self.regular = {n[0] for n in found & self._directories if len(n) == 1}

    # -- modules -----------------------------------------------------------

    @property
    def sets_computed(self) -> bool:
        """Whether any code sets attributes on objects without spelling out their names."""
        if self._sets_computed is None:
            every = (source for sources in self._sources.values() for source in sources)
            self._sets_computed = any(COMPUTED.search(s) for s in every)
        return self._sets_computed

    def _is_given(self, name: str) -> bool:
        """Whether code of the package passes the class to something that may add to it."""
        if name not in self._given:
            word = re.escape(name.encode())
            passed = re.compile(
                rb"(?<!\bclass )\b(\w+)\((?:[^()\n]{0,200}[,=])?\s*(?:\w+\.)?%b\s*[,)]"
                rb"|\bin\s*[\[(][^\])]{0,500}\b%b\b" % (word, word)
            )
            self._given[name] = any(
                name.encode() in source and m[1] not in READS_CLASSES
                for sources in self._sources.values()
                for source in sources
                for m in passed.finditer(source)
            )
        return self._given[name]

    @property
    def changes_exports(self) -> bool:
        """Whether any code changes the ``__all__`` of a module from outside."""
        if self._changes_exports is None:
            every = (source for sources in self._sources.values() for source in sources)
            self._changes_exports = any(b"__all__" in s and REEXPORTS.search(s) for s in every)
        return self._changes_exports

    def has_module(self, name: Path) -> bool:
        return name in self._sources or name in self._opaque or name in self._directories

    def module(self, name: Path) -> Module:
        if name not in self._modules:
            self._modules[name] = self._parse(name)
        return self._modules[name]

    def _parse(self, name: Path) -> Module:
        if name in self._compiled and name in self._opaque and name not in self._directories:
            module = Module(name, compiled=self._compiled[name])
        else:
            is_open = name in self._opaque or name not in self._sources
            module = Module(name, dynamic=is_open)
        # A directory without __init__.py may be shared with other distributions.
        for data in self._sources.get(name, []):
            tokens = count_tokens(data)
            self._tokens += tokens
            if tokens > MAX_TOKENS or self._tokens > MAX_TOTAL_TOKENS:
                module.dynamic = True
                continue
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    tree = ast.parse(data)
                _collect(tree.body, module, name in self._directories)
                _collect_dynamic(tree, module)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                module.dynamic = True
        if len(self._sources.get(name, [])) > 1:
            module.exports = None  # A stub may be older than the module.
        return module

    def _lookup(self, module: Module, name: str, seen: set[Path]) -> tuple[State, Resolved]:
        """Find ``name`` in ``module`` and what it refers to, if we can tell."""
        self._spend()
        if module.name in seen:
            return State.MISSING, None
        seen.add(module.name)
        unclear_star = False
        starred: list[Resolved] = []
        for star in module.stars:
            if not self.has_module(star):
                unclear_star = True
                continue
            source = self.module(star)
            is_listed = source.exports is None or name in source.exports
            if not is_listed and not self.changes_exports:
                continue
            state, resolved = self._lookup(source, name, seen)
            if state is State.EXISTS:
                starred.append(resolved)
            unclear_star |= state is State.UNKNOWN
        submodule = (*module.name, name)
        if name in module.bindings and (module.bindings[name] or not starred):
            resolved = self._follow(module, name)
            # Do not guess whether the name, a star import or a submodule wins.
            if starred or unclear_star or self.has_module(submodule):
                resolved = resolved if isinstance(resolved, Module) else None
            return State.EXISTS, resolved
        if starred:
            unsure = unclear_star or module.dynamic or self.has_module(submodule)
            return State.EXISTS, starred[0] if len(starred) == 1 and not unsure else None
        if self.has_module(submodule):
            return State.EXISTS, self.module(submodule)
        if module.compiled is not None:
            word = name.encode()
            if b"\0" + word + b"\0" in module.compiled:
                return State.EXISTS, None  # If it is not a name, nothing depends on it.
            # Names may be joined to other text, and short ones to anything.
            unclear_star |= word in module.compiled or len(word) < 4 or not name.isascii()
            unclear_star |= self._is_set_somewhere(name)
        unknown = module.dynamic or unclear_star or name in module.type_only
        unknown |= self._is_patched(module.name, name)
        # The build of an sdist may generate the module that seems to be missing.
        unknown |= not self.complete and module.name in self._directories
        return (State.UNKNOWN if unknown else State.MISSING), None

    def _is_patched(self, module: Path, name: str) -> bool:
        """Whether the module or a parent package contains `something.name = ...`."""
        parents = (module[:i] for i in range(1, len(module) + 1))
        return any(p in self._sources and name in self.module(p).patched for p in parents)

    def _follow(self, module: Module, name: str) -> Resolved:
        options = module.bindings[name]
        if len(options) != 1:
            return None
        binding = options[0]
        if isinstance(binding, ast.ClassDef):
            return ClassRef(module, binding)
        if isinstance(binding, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return FunctionRef(module, binding)
        if binding is None or not self.has_module(binding.module):
            return None
        if binding.name is None:
            return self.module(binding.module)
        if binding.module == module.name:  # `from . import submodule`
            submodule = (*binding.module, binding.name)
            return self.module(submodule) if self.has_module(submodule) else None
        return self._lookup(self.module(binding.module), binding.name, set())[1]

    # -- questions ---------------------------------------------------------

    def state(self, symbol: Symbol) -> State:
        self._steps = 0
        try:
            state, resolved = self._resolve(symbol)
            if state is not State.EXISTS or symbol.keyword is None:
                return state
            if isinstance(symbol.keyword, Call):
                problem = self._refuses(symbol, resolved, symbol.keyword)
                if problem is None:
                    return State.UNKNOWN
                return State.MISSING if problem else State.EXISTS
            if self._may_be_replaced(symbol, resolved):
                return State.UNKNOWN
            return self._accepts(resolved, symbol.keyword)
        except (_TooComplexError, RecursionError):
            return State.UNKNOWN

    def problem(self, symbol: Symbol) -> str:
        """Why the call does not work, if that is certain."""
        self._steps = 0
        try:
            state, resolved = self._resolve(symbol)
            if state is State.EXISTS and isinstance(symbol.keyword, Call):
                return self._refuses(symbol, resolved, symbol.keyword) or ""
        except (_TooComplexError, RecursionError):
            pass
        return ""

    def deprecated(self, symbol: Symbol) -> str | None:
        """What the source says about it, or None if it is not surely deprecated."""
        self._steps = 0
        try:
            state, resolved = self._resolve(symbol)
        except (_TooComplexError, RecursionError):
            return None
        if state is not State.EXISTS or not isinstance(resolved, (ClassRef, FunctionRef)):
            return None
        return None if resolved.module.dynamic else note(resolved.node)

    def _refuses(self, symbol: Symbol, resolved: Resolved, call: Call) -> str | None:
        """What is wrong with the call: nothing (""), or None if that is unclear."""
        bound = False
        if self._may_be_replaced(symbol, resolved):
            return None
        if isinstance(resolved, ClassRef):
            if not self._is_built_plainly(resolved):
                return None
            resolved, bound = self._class_member(resolved, "__init__")[1], True
        elif symbol.attrs:
            parent = Symbol(symbol.module, symbol.attrs[:-1])
            bound = isinstance(self._resolve(parent)[1], InstanceRef)
        if not isinstance(resolved, FunctionRef):
            return None
        if any(map(self._is_set_somewhere, {resolved.node.name, *symbol.attrs[-1:]})):
            return None
        for decorator in resolved.node.decorator_list:
            match dotted(decorator):
                case ("classmethod",):
                    bound = True
                case ("staticmethod",):
                    bound = False
                case _:
                    return None
        return _mismatch(resolved.node.args, call, bound)

    def _may_be_replaced(self, symbol: Symbol, resolved: Resolved) -> bool:
        """Whether something else may be called than the function that the source defines."""
        if isinstance(resolved, (ClassRef, FunctionRef)) and resolved.module.dynamic:
            return True
        owner = resolved if isinstance(resolved, ClassRef) else None
        if owner is None and symbol.attrs:
            parent = self._resolve(Symbol(symbol.module, symbol.attrs[:-1]))[1]
            if isinstance(parent, InstanceRef):
                owner = parent.of
                if self._defines(owner, "__getattribute__"):
                    return True
            elif isinstance(parent, ClassRef):
                owner = parent
        # A base class can change each class that is made from it.
        return owner is not None and self._defines(owner, "__init_subclass__")

    def _defines(self, ref: ClassRef, name: str) -> bool:
        """Whether the source of the class, or of one above it, has a method of this name."""
        self._spend()
        if any(isinstance(s, ast.FunctionDef) and s.name == name for s in ref.node.body):
            return True
        return any(isinstance(b, ClassRef) and self._defines(b, name) for b in self._bases(ref))

    def _is_built_plainly(self, ref: ClassRef) -> bool:
        """Whether calling the class only passes the arguments to ``__init__``."""
        self._spend()
        dataclass, plain = self._decorators(ref)
        if dataclass is not None or not plain or ref.node.keywords:
            return False
        if self._class_member(ref, "__new__")[1] is not object:
            return False
        return all(
            self._is_built_plainly(base)
            if isinstance(base, ClassRef)
            else base is object or base in PLAIN_EXCEPTIONS
            for base in self._bases(ref)
        )

    def _spend(self) -> None:
        self._steps += 1
        if self._steps > MAX_STEPS:
            raise _TooComplexError

    def _resolve(self, symbol: Symbol) -> tuple[State, Resolved]:
        name = symbol.module
        if name[0] not in self.top_level:
            return (State.MISSING if self.complete else State.UNKNOWN), None
        for i in range(2, len(name) + 1):
            if self.has_module(name[:i]):
                continue
            state, _ = self._lookup(self.module(name[: i - 1]), name[i - 1], set())
            # A name that exists without being a module may be injected at runtime.
            certain = state is State.MISSING and self.complete
            return (State.MISSING if certain else State.UNKNOWN), None

        current: Resolved = self.module(name)
        for attr in symbol.attrs:
            if isinstance(current, Module):
                if attr.startswith("__"):  # __file__, __path__ and friends
                    return State.UNKNOWN, None
                state, current = self._lookup(current, attr, set())
            elif isinstance(current, InstanceRef):
                state, current = self._instance_member(current, attr)
            elif isinstance(current, ClassRef) and attr == CALL:
                custom = self._class_member(current, "__new__")[1] is not object
                state, current = State.EXISTS, None if custom else InstanceRef(current)
            elif attr in (CALL, ENTER, AENTER):
                return State.UNKNOWN, None
            elif isinstance(current, ClassRef):
                state, current = self._class_member(current, attr)
            else:
                return State.UNKNOWN, None
            if state is not State.EXISTS:
                return state, None
        return State.EXISTS, current

    def _bases(self, ref: ClassRef) -> Iterator[ClassRef | type | None]:
        for base in ref.node.bases:
            path = dotted(base.value if isinstance(base, ast.Subscript) else base)
            if path is None:
                yield None
                continue
            known = _python_class(ref.module, path)
            if known is not None:
                yield known
                continue
            current: Resolved = ref.module
            for part in path:
                if isinstance(current, Module):
                    current = self._lookup(current, part, set())[1]
                else:
                    current = None
            yield current if isinstance(current, ClassRef) else None

    def _class_member(self, ref: ClassRef, name: str) -> tuple[State, Resolved]:
        self._spend()
        if ref.node not in self._bodies:
            self._bodies[ref.node] = Module(ref.module.name)
            _collect(ref.node.body, self._bodies[ref.node], False)
        body = self._bodies[ref.node]
        if name in body.bindings:
            options = body.bindings[name]
            only = options[0] if len(options) == 1 else None
            if isinstance(only, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return State.EXISTS, FunctionRef(ref.module, only)
            return State.EXISTS, None
        dataclass, plain = self._decorators(ref)
        unknown = bool(
            not plain
            or name in body.type_only
            or (dataclass is not None and name.startswith("__"))
            or ref.node.keywords
            or ref.module.dynamic
            or ref.module.patches_classes
            or name in ref.module.patched
            or ref.node.name in ref.module.handed_on
            or (self.sets_computed and self._is_given(ref.node.name))
        )
        bases = [b for b in self._bases(ref) if b is not object]
        for base in bases:
            if base is None:
                unknown = True
            elif isinstance(base, type) and base in PLAIN_EXCEPTIONS and name == "__new__":
                continue
            elif isinstance(base, type):
                if getattr(base, name, None) is not getattr(object, name, None):
                    return State.EXISTS, None
            else:
                state, resolved = self._class_member(base, name)
                if state is State.EXISTS and resolved is not object:
                    # With several bases, the method resolution order decides.
                    return state, resolved if len(bases) == 1 and not unknown else None
                unknown |= state is State.UNKNOWN
        if unknown:
            return State.UNKNOWN, None
        if hasattr(object, name) or hasattr(type, name):
            return State.EXISTS, object
        return State.MISSING, None

    def _instance_member(self, ref: InstanceRef, name: str) -> tuple[State, Resolved]:
        if name in (ENTER, AENTER):
            method = "__enter__" if name == ENTER else "__aenter__"
            enter = self._class_member(ref.of, method)[1]
            same = isinstance(enter, FunctionRef) and _returns_self(enter.node)
            return State.EXISTS, ref if same else None
        if name == CALL:
            return State.EXISTS, None
        state, resolved = self._class_member(ref.of, name)
        own = self._instance_state(ref.of, name)
        if state is State.EXISTS:
            # An instance may hide what its class has.
            return state, resolved if own is State.MISSING else None
        if own is State.EXISTS or state is State.UNKNOWN:
            return own if own is State.EXISTS else state, None
        mangled = name.startswith("_") and "__" in name  # self.__x is _Client__x elsewhere
        if own is State.UNKNOWN or mangled or self.sets_computed:
            return State.UNKNOWN, None
        if self._is_set_somewhere(name):
            return State.UNKNOWN, None
        dynamic = self._class_member(ref.of, "__getattr__")[0]
        custom = self._class_member(ref.of, "__getattribute__")[1]
        if dynamic is not State.MISSING or custom is not object:
            return State.UNKNOWN, None
        return State.MISSING, None

    def _instance_state(self, ref: ClassRef, name: str) -> State:
        """Whether methods of the class or its bases assign the attribute."""
        self._spend()
        key = id(ref.node)
        if key not in self._own:
            self._own[key] = _assigned(ref)
        own = self._own[key]
        if own is not None and name in own:
            return State.EXISTS
        states = [
            self._instance_state(base, name)
            for base in self._bases(ref)
            if isinstance(base, ClassRef)
        ]
        if State.EXISTS in states:
            return State.EXISTS
        return State.UNKNOWN if own is None or State.UNKNOWN in states else State.MISSING

    def _is_set_somewhere(self, name: str) -> bool:
        """Whether any code may set the attribute on an object that it was given."""
        if self._set_names is None:
            self._set_names = set()
            for source in (source for sources in self._sources.values() for source in sources):
                self._set_names.update(SET_NAMES.findall(source))
                for arguments in SETATTR.findall(source):
                    self._set_names.update(QUOTED.findall(arguments))
        return name.encode() in self._set_names or not name.isascii()

    def _accepts(self, resolved: Resolved, keyword: str) -> State:
        if isinstance(resolved, ClassRef):
            dataclass, plain = self._decorators(resolved)
            if not plain or resolved.node.keywords:
                return State.UNKNOWN
            if dataclass is not None:
                state = self._dataclass_accepts(resolved, dataclass, keyword)
                if state is not None:
                    return state
            elif self._class_member(resolved, "__new__")[1] is not object:
                return State.UNKNOWN
            resolved = self._class_member(resolved, "__init__")[1]
        if not isinstance(resolved, FunctionRef):
            return State.UNKNOWN
        for decorator in resolved.node.decorator_list:
            if dotted(decorator) not in (("classmethod",), ("staticmethod",)):
                return State.UNKNOWN
        args = resolved.node.args
        if any(a.arg == keyword for a in (*args.args, *args.kwonlyargs)):
            return State.EXISTS
        return State.UNKNOWN if args.kwarg else State.MISSING

    def _decorators(self, ref: ClassRef) -> tuple[ast.expr | None, bool]:
        """The dataclass decorator, and whether all decorators are understood."""
        dataclass = None
        plain = True
        for decorator in ref.node.decorator_list:
            function = decorator.func if isinstance(decorator, ast.Call) else decorator
            target = _imported(ref.module, dotted(function))
            if target == DATACLASS:
                dataclass = decorator
            elif target not in PLAIN_DECORATORS:
                plain = False
        return dataclass, plain

    def _dataclass_accepts(self, ref: ClassRef, decorator: ast.expr, keyword: str) -> State | None:
        """What a generated __init__ accepts, or None if the class has its own."""
        if isinstance(decorator, ast.Call) and any(
            k.arg in (None, "init") for k in decorator.keywords
        ):
            return State.UNKNOWN
        if ref.module.patches_classes:
            return State.UNKNOWN
        fields: dict[str, State] = {}
        for stmt in ref.node.body:
            match stmt:
                case ast.FunctionDef(name="__init__"):
                    return None
                case ast.AnnAssign(target=ast.Name(id=name), annotation=kind, value=value):
                    # ClassVar and field(init=False) are not parameters.
                    special = isinstance(value, ast.Call) or "ClassVar" in ast.unparse(kind)
                    fields[name] = State.UNKNOWN if special else State.EXISTS
                case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef() | ast.Pass():
                    pass
                case ast.Expr(value=ast.Constant()):
                    pass
                case ast.Assign(targets=[ast.Name(id=name)]) if name != "__init__":
                    pass
                case _:
                    return State.UNKNOWN  # It may define __init__ or more fields.
        if keyword in fields:
            return fields[keyword]
        return State.UNKNOWN if ref.node.bases else State.MISSING


# -- reading source --------------------------------------------------------


def _mismatch(args: ast.arguments, call: Call, bound: bool) -> str | None:
    """Why a function with these parameters refuses the call, or "" if it does not."""
    every = [*args.posonlyargs, *args.args]
    if bound and not every:
        return None  # It takes itself from *args.
    optional = {a.arg for a in every[len(every) - len(args.defaults) :]}
    accepted = every[int(bound) :]
    only_positional = {a.arg for a in args.posonlyargs}
    names = [a.arg for a in accepted]
    if call.positional > len(names) and not args.vararg:
        count = f"{len(names)} positional argument{'s' * (len(names) != 1)}"
        return f"it takes at most {count}, not {call.positional}"
    given = names[: call.positional]
    for name in given:
        if name in call.names and name not in only_positional:
            return f"`{name}` is given twice"
    known = {*names, *(a.arg for a in args.kwonlyargs)} - only_positional
    if not args.kwarg and (unknown := sorted(call.names - known)):
        return f"it has no parameter `{unknown[0]}`"
    needed = [n for n in names[call.positional :] if n not in optional]
    needed += [a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True) if d is None]
    if absent := [n for n in needed if n not in call.names or n in only_positional]:
        return f"it requires `{absent[0]}`"
    return ""


def _returns_self(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    returned = [n.value for n in ast.walk(function) if isinstance(n, ast.Return)]
    plain = not function.decorator_list and bool(function.args.args)
    return (
        plain
        and bool(returned)
        and all(isinstance(v, ast.Name) and v.id == function.args.args[0].arg for v in returned)
    )


def _hands_on(method: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether other code gets ``self`` from the method, and could give it attributes."""
    every = [*method.args.posonlyargs, *method.args.args]
    if not every:
        return bool(method.args.vararg)
    own = every[0].arg
    harmless: set[ast.AST] = set()
    for child in ast.walk(method):
        match child:
            case ast.Attribute(value=ast.Name() as value):
                harmless.add(value)
            case ast.Return(value=ast.Name() as value) | ast.Yield(value=ast.Name() as value):
                harmless.add(value)
            case ast.Compare(left=left, comparators=others):
                harmless.update([left, *others])
            case ast.FormattedValue(value=value):
                harmless.add(value)
            case ast.Call(func=ast.Name(id=name), args=args) if name in READS_OBJECTS:
                harmless.update(args)
    return any(
        isinstance(n, ast.Name) and n.id == own and n not in harmless for n in ast.walk(method)
    )


def _assigned(ref: ClassRef) -> set[str] | None:
    """The attributes that methods assign on ``self``, or None if some have unclear names."""
    node = ref.node
    found = set()
    for stmt in node.body:
        match stmt:
            case ast.FunctionDef() | ast.AsyncFunctionDef():
                functions = [d.func if isinstance(d, ast.Call) else d for d in stmt.decorator_list]
                names = {(dotted(f) or ("",))[-1] for f in functions}
                if names & {"staticmethod", "classmethod"}:
                    continue
                if names - PLAIN_WRAPPERS or _hands_on(stmt):
                    return None
            case ast.Assign(value=ast.Name(id=name)):
                # `__init__ = _init`, with a function from elsewhere.
                options = ref.module.bindings.get(name, [])
                if any(isinstance(o, (ast.FunctionDef, Target)) for o in options):
                    return None
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute):
            if child.attr in ("__dict__", "__setattr__", "__setstate__"):
                return None
            if isinstance(child.ctx, ast.Store):
                found.add(child.attr)
        elif (
            isinstance(child, ast.Name)
            and child.id in ("setattr", "vars")
            or isinstance(child, ast.FunctionDef)
            and child.name in ("__setattr__", "__setstate__")
        ):
            return None
    return found


def dotted(node: ast.expr) -> Path | None:
    """``a.b.c`` as a tuple, or None for any other expression."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return (node.id, *reversed(parts))


def is_type_checking(node: ast.AST) -> TypeGuard[ast.If]:
    """Whether the body of this ``if`` never runs."""
    return isinstance(node, ast.If) and (dotted(node.test) or ("",))[-1] == "TYPE_CHECKING"


def names_in(node: ast.AST) -> Iterator[str]:
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            yield child.id


def _is_overload(binding: Binding) -> bool:
    return isinstance(binding, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        (dotted(d) or ("",))[-1] == "overload" for d in binding.decorator_list
    )


def _python_class(module: Module, path: Path) -> type | None:
    """Base classes whose members we know because they are Python's own."""
    options = module.bindings.get(path[0])
    found: object = None
    if options is None:
        if len(path) == 1 and not module.stars:
            found = getattr(builtins, path[0], None)
    elif len(options) == 1 and isinstance(options[0], Target):
        target = options[0]
        attrs = path[1:] if target.name is None else (target.name, *path[1:])
        if len(attrs) == 1:
            if target.module == ("enum",):
                found = getattr(enum, attrs[0], None)
            else:
                found = KNOWN_BASES.get((target.module, attrs[0]))
    return found if isinstance(found, type) else None


def _imported(module: Module, path: Path | None) -> tuple[Path, str] | None:
    """Where a name used in ``module`` was imported from."""
    options = module.bindings.get(path[0], []) if path else []
    if not path or len(options) != 1 or not isinstance(options[0], Target):
        return None
    target = options[0]
    names = path[1:] if target.name is None else (target.name, *path[1:])
    return (target.module, names[0]) if len(names) == 1 else None


def _is_main(node: ast.stmt) -> TypeGuard[ast.If]:
    """Whether the body only runs for a script, which nobody can import from."""
    return isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"


def _absolute(package: Path, level: int, module: str | None) -> Path | None:
    """Resolve an import statement found inside ``package``."""
    if level > len(package):
        return None
    base = package[: len(package) - level + 1] if level else ()
    return base + (tuple(module.split(".")) if module else ())


STRING_BINDINGS = (("__all__",), ("__slots__",))


def _collect(body: Iterable[ast.stmt], module: Module, is_package: bool) -> None:
    """Record every name the statements bind, whichever branch would run."""
    package = module.name if is_package else module.name[:-1]
    stack = list(body)[::-1]
    while stack:
        stmt = stack.pop()
        match stmt:
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                module.bind(stmt.name, stmt)
                continue
            case ast.Import():
                for alias in stmt.names:
                    parts = tuple(alias.name.split("."))
                    if alias.asname:
                        module.bind(alias.asname, Target(parts))
                    else:
                        module.bind(parts[0], Target(parts[:1]))
                continue
            case ast.ImportFrom():
                source = _absolute(package, stmt.level, stmt.module)
                for alias in stmt.names:
                    if alias.name == "*":
                        module.stars.append(source or ("?",))
                    else:
                        target = Target(source, alias.name) if source else None
                        module.bind(alias.asname or alias.name, target)
                continue
            case ast.If() if is_type_checking(stmt):
                types = Module(module.name)
                _collect(stmt.body, types, is_package)
                module.type_only.update(types.bindings)
                stack += stmt.orelse[::-1]
                continue
            case ast.If() if _is_main(stmt):
                stack += stmt.orelse[::-1]
                continue
            case ast.Assign(targets=targets, value=value):
                if any(dotted(t) in STRING_BINDINGS for t in targets):
                    _collect_exports(value, module)
            case ast.AugAssign(target=target) | ast.AnnAssign(target=target):
                if stmt.value and dotted(target) in STRING_BINDINGS:
                    _collect_exports(stmt.value, module)
        nested: list[ast.stmt] = []
        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, ast.stmt):
                nested.append(child)
            elif isinstance(child, (ast.ExceptHandler, ast.match_case)):
                nested += child.body
                if isinstance(child, ast.ExceptHandler) and child.name:
                    module.bind(child.name, None)
                if isinstance(child, ast.match_case):
                    module.dynamic = True
            else:
                _collect_stores(child, module)
        stack += nested[::-1]


def _collect_stores(node: ast.AST, module: Module) -> None:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            module.bind(child.id, None)
        elif isinstance(child, (ast.Attribute, ast.Subscript)) and isinstance(child.ctx, ast.Store):
            # `Class.method = ...` means that Class is not only what its body says.
            for name in names_in(child.value):
                module.bind(name, None)


def _collect_exports(value: ast.expr, module: Module) -> None:
    """Names listed in ``__all__`` or ``__slots__`` exist, even without a definition."""
    for node in ast.walk(value):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            module.bindings.setdefault(node.value, [])


def _collect_dynamic(tree: ast.Module, module: Module) -> None:
    """Spot modules that gain names in ways that reading cannot see."""
    # Packages with a __path__ of their own share it with other distributions.
    if "__path__" in module.bindings:
        module.dynamic = True
    if "__getattr__" in module.bindings:
        names = _getattr_names(tree, module)
        if names is None:
            module.dynamic = True
        else:
            for name in names:
                module.bind(name, None)
    mentions = sum(isinstance(n, ast.Name) and n.id == "__all__" for n in ast.walk(tree))
    for stmt in tree.body:
        match stmt:
            case ast.Assign(targets=[ast.Name(id="__all__")], value=ast.List() | ast.Tuple()):
                if mentions == 1 and len(module.bindings["__all__"]) == 1:
                    module.exports = _strings(stmt.value)
            case ast.Expr(value=ast.Call(args=args)):
                module.handed_on.update(a.id for a in args if isinstance(a, ast.Name))
    harmless = _read_only_namespaces(tree)
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, in_function = stack.pop()
        if isinstance(node, ast.Global):
            for name in node.names:
                module.bind(name, None)
        elif isinstance(node, ast.Attribute):
            if isinstance(node.ctx, ast.Store) and dotted(node.value) != ("self",):
                module.patched.add(node.attr)
            if node.attr in ("modules", "declare_namespace"):
                module.dynamic = True
            elif node.attr in ("items", "keys", "values", "get", "copy"):
                harmless.add(node.value)  # `locals().items()` only reads.
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            function = node.func.id
            namespace = function == "globals" or (
                function in ("vars", "locals") and not node.args and not in_function
            )
            if function == "exec" or (namespace and node not in harmless):
                module.dynamic = True
            elif function == "setattr" and not _only_describes(node):
                module.patches_classes = True
                module.dynamic |= not in_function
        in_function |= isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        stack += [(child, in_function) for child in ast.iter_child_nodes(node)]


def count_tokens(data: bytes) -> int:
    """About how many there are, for which comments and strings count once."""
    return sum(1 for _ in TOKEN.finditer(data))


def _read_only_namespaces(tree: ast.Module) -> set[ast.AST]:
    """``locals()`` in ``f(locals())`` where the function ``f`` only reads it."""
    functions: dict[str, list[ast.FunctionDef]] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            functions.setdefault(stmt.name, []).append(stmt)
    harmless: set[ast.AST] = set()
    readers: dict[str, bool] = {}
    names: dict[str, set[ast.expr]] | None = None
    reads: set[ast.expr] = set()
    for stmt in tree.body:
        match stmt:
            case ast.Expr(value=ast.Call(func=ast.Name(id=name), args=[argument], keywords=[])):
                defined = functions.get(name, [])
                if name not in readers:
                    readers[name] = len(defined) == 1 and _only_reads_argument(defined[0])
                if readers[name]:
                    harmless.add(argument)
            case ast.Assign(
                targets=[ast.Name(id=name)],
                value=ast.Call(func=ast.Name(id="locals" | "globals" | "vars")) as call,
            ):
                # `names = locals()`, and then only `names["x"]`.
                if names is None:
                    names = {}
                    for n in ast.walk(tree):
                        if isinstance(n, ast.Name):
                            names.setdefault(n.id, set()).add(n)
                        elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load):
                            reads.add(n.value)
                if names[name] - reads == {stmt.targets[0]}:
                    harmless.add(call)
    return harmless


def _only_describes(call: ast.Call) -> bool:
    """Whether this is ``setattr(x, "__module__", ...)`` or similar."""
    name = call.args[1] if len(call.args) == 3 else None
    described = ("__module__", "__name__", "__qualname__", "__doc__")
    return isinstance(name, ast.Constant) and name.value in described


def _only_reads_argument(function: ast.FunctionDef) -> bool:
    if len(function.args.args) != 1 or function.decorator_list:
        return False
    name = function.args.args[0].arg
    uses = {n for n in ast.walk(function) if isinstance(n, ast.Name) and n.id == name}
    reads = {
        n.value
        for n in ast.walk(function)
        if isinstance(n, ast.Attribute) and n.attr in ("items", "keys", "values", "get", "copy")
    }
    return uses <= reads


def _getattr_names(tree: ast.Module, module: Module) -> set[str] | None:
    """The names that a module's ``__getattr__`` provides, or None if that is unclear.

    Understands functions that compare the name with constants, or look it up in a
    literal of the same module, and otherwise raise an exception.
    """
    function = module.bindings["__getattr__"][0] if module.bindings["__getattr__"] else None
    if (
        len(module.bindings["__getattr__"]) != 1
        or not isinstance(function, ast.FunctionDef)
        or function not in tree.body
        or len(function.args.args) != 1
        or function.decorator_list
    ):
        return None
    parameter = function.args.args[0].arg
    literals: dict[str, set[str] | None] = {}
    for stmt in tree.body:
        match stmt:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ):
                literals[name] = None if name in literals else _strings(value)
    # Only trust literals that nothing else in the file can change.
    reads: set[ast.AST] = set()
    for node in ast.walk(tree):
        match node:
            case ast.Compare(ops=[ast.In() | ast.NotIn()], comparators=[other]):
                reads.add(other)
            case ast.Subscript(value=other) | ast.Attribute(value=other):
                reads.add(other)  # The others of these are sorted out below.
            case ast.For(iter=other) | ast.comprehension(iter=other) | ast.Starred(value=other):
                reads.add(other)
            case ast.Call(func=ast.Name(id="dict" | "len" | "list" | "set" | "sorted" | "tuple")):
                reads.update(node.args)
    stored: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in literals:
            if not isinstance(node.ctx, ast.Load):
                stored[node.id] = stored.get(node.id, 0) + 1
            elif node not in reads:
                literals[node.id] = None
    for name in literals:
        if stored.get(name) != 1 or len(module.bindings.get(name, [])) != 1:
            literals[name] = None
    for node in ast.walk(tree):
        match node:
            case ast.Attribute(value=ast.Name(id=name), attr=attr) if attr not in (
                "get", "items", "keys", "values",
            ):  # fmt: skip
                literals.pop(name, None)
            case ast.Subscript(value=ast.Name(id=name), ctx=ast.Store() | ast.Del()):
                literals.pop(name, None)
            case ast.AugAssign(target=ast.Name(id=name)):
                literals.pop(name, None)
            case ast.Global(names=changed):
                for name in changed:
                    literals.pop(name, None)

    def is_name(node: ast.expr) -> bool:
        return isinstance(node, ast.Name) and node.id == parameter

    def known(node: ast.expr) -> set[str] | None:
        return literals.get(node.id) if isinstance(node, ast.Name) else _strings(node)

    found: set[str] = set()

    def allowed(test: ast.expr, operator: type[ast.cmpop], many: type[ast.cmpop]) -> bool:
        """Whether the test is ``name == "x"`` or ``name in NAMES``; remembers the names."""
        match test:
            case ast.Compare(left=left, ops=[op], comparators=[other]) if is_name(left):
                # `name in "xyz"` would look for a part of the string.
                expected = operator if isinstance(other, ast.Constant) else many
                names = known(other) if isinstance(op, expected) else None
                if names is not None:
                    found.update(names)
                    return True
            case ast.BoolOp(op=ast.Or(), values=values) if operator is ast.Eq:
                return all(allowed(v, operator, many) for v in values)
            case ast.BoolOp(op=ast.And(), values=values) if operator is ast.Eq:
                return any(allowed(v, operator, many) for v in values)
        return False

    def check(body: list[ast.stmt]) -> bool:
        """Whether ``body`` only returns a value for the names in ``found``."""
        for stmt in body:
            if isinstance(stmt, ast.Raise):
                return True
            if isinstance(stmt, ast.If):
                if allowed(stmt.test, ast.Eq, ast.In):
                    if not check(stmt.orelse):
                        return False
                    continue
                if (
                    allowed(stmt.test, ast.NotEq, ast.NotIn)
                    and stmt.body
                    and isinstance(stmt.body[-1], ast.Raise)
                ):
                    return True
            if not isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Expr, ast.Pass)) or any(
                is_name(n) for n in ast.walk(stmt) if isinstance(n, ast.expr)
            ):
                return False
        return True

    # Falling off the end would return None for every other name.
    guarded = any(
        isinstance(s, ast.If)
        and isinstance(s.body[-1], ast.Raise)
        and allowed(s.test, ast.NotEq, ast.NotIn)
        for s in function.body
    )
    ends = guarded or _ends_in_raise(function.body)
    return found if ends and check(function.body) else None


def _ends_in_raise(body: list[ast.stmt]) -> bool:
    """Whether a name that no condition selects leads to an exception."""
    if not body:
        return False
    last = body[-1]
    return isinstance(last, ast.Raise) or (isinstance(last, ast.If) and _ends_in_raise(last.orelse))


def _strings(node: ast.expr) -> set[str] | None:
    """The strings in a literal, or the keys of a dictionary."""
    if isinstance(node, ast.Dict):
        items: list[ast.expr | None] = list(node.keys)
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = list(node.elts)
    else:
        items = [node]
    found = {
        item.value
        for item in items
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    }
    return found if len(found) == len(items) else None


# -- reading archives ------------------------------------------------------


def _unreadable(exc: Exception) -> ArchiveError:
    """Without the message, as it can quote any text that the archive's author chose."""
    return ArchiveError(f"unreadable archive ({type(exc).__name__})")


class _Files:
    """Collects sources while bounding how much a hostile archive can unpack."""

    def __init__(
        self,
        source: tuple[str, ...] = SOURCE,
        listed: tuple[str, ...] | None = SOURCE + COMPILED,
        limit: int = MAX_TOTAL_SOURCE,
    ) -> None:
        """Reads files ending in ``source``, and records names ending in ``listed``."""
        self.source = source
        self.listed = listed
        self.limit = limit
        self.files: dict[str, bytes | None] = {}
        self.total = 0

    def wants_data(self, path: str, size: int) -> bool:
        """Record the file and return whether its content should be read."""
        if self.listed is not None and not path.endswith(self.listed):
            return False
        if len(path) > MAX_PATH or len(self.files) >= MAX_FILES:
            raise ArchiveError("archive has too many files or too long paths")
        self.files[path] = None
        return path.endswith(self.source) and size <= MAX_SOURCE

    def add(self, path: str, data: bytes) -> None:
        self.total += len(data)
        if self.total > self.limit:
            raise ArchiveError("archive contains too much source code")
        self.files[path] = data


def open_zip(data: bytes) -> zipfile.ZipFile:
    """Refuses archives with so many files that only listing them takes much memory."""
    if data.count(b"PK\x01\x02") > 2 * MAX_FILES:
        raise ArchiveError("archive has too many files or too long paths")
    return zipfile.ZipFile(io.BytesIO(data))


def read_zip(
    data: bytes, source: tuple[str, ...], limit: int = MAX_TOTAL_SOURCE
) -> dict[str, bytes | None]:
    """The content of the files that end with ``source``."""
    found = _Files(source, source, limit)
    try:
        with open_zip(data) as archive:
            for info in archive.infolist():
                known = info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                if found.wants_data(info.filename, info.file_size) and known:
                    with archive.open(info) as handle:
                        found.add(info.filename, handle.read(info.file_size))
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, EOFError, ValueError) as exc:
        raise _unreadable(exc) from exc
    return found.files


def _read_zip(data: bytes) -> dict[str, bytes | None]:
    found = _Files()
    compiled = 0
    try:
        with open_zip(data) as archive:
            # Modules may get names from libraries, except from those of other projects.
            libraries = any(
                SHARED_LIBRARY.search(n) and not re.search(r"\.(?:libs|dylibs)/", n)
                for n in archive.namelist()
                if not re.search(r"\.(?:cpython-|cp|abi3|pypy)[^/]*$", n)
            )
            for info in archive.infolist():
                compiled += info.file_size if info.filename.endswith((".so", ".pyd")) else 0
                # The other methods cannot be unpacked in bounded steps.
                known = info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                if found.wants_data(info.filename, info.file_size) and known:
                    with archive.open(info) as handle:
                        found.add(info.filename, handle.read(info.file_size))
                elif (
                    info.filename.endswith((".so", ".pyd"))
                    and known
                    and not libraries
                    and info.file_size <= MAX_COMPILED
                    and compiled <= MAX_TOTAL_COMPILED
                ):
                    with archive.open(info) as handle:
                        words = read_compiled(info.filename, handle.read(info.file_size))
                    if words is not None:
                        found.add(info.filename, words)
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, EOFError, ValueError) as exc:
        raise _unreadable(exc) from exc
    return found.files


class _BoundedGzip(gzip.GzipFile):
    """tarfile trusts the sizes in headers, so refuse unreasonable reads here.

    It seeks before each member, and may read one header in many small pieces.
    """

    since_seek = 0

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0 or self.since_seek + size > 2 * MAX_SOURCE:
            raise ArchiveError("archive has an oversized header")
        self.since_seek += size
        return super().read(size)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if offset > MAX_UNPACKED:
            raise ArchiveError("archive is too large when unpacked")
        self.since_seek = 0
        return super().seek(offset, whence)


def read_tar(
    data: bytes,
    source: tuple[str, ...] = SOURCE,
    listed: tuple[str, ...] | None = SOURCE + COMPILED,
    limit: int = MAX_TOTAL_SOURCE,
) -> dict[str, bytes | None]:
    found = _Files(source, listed, limit)
    try:
        with (
            _BoundedGzip(fileobj=io.BytesIO(data)) as stream,
            tarfile.open(fileobj=stream, mode="r:") as archive,
        ):
            for count, member in enumerate(archive):
                # What is in a global header is copied for each file.
                if count > MAX_FILES or len(archive.pax_headers) > MAX_PAX_HEADERS:
                    raise ArchiveError("archive has too many files or too long paths")
                if member.isfile() and found.wants_data(member.name, member.size):
                    handle = archive.extractfile(member)
                    if handle:
                        found.add(member.name, handle.read())
    except ArchiveError:
        raise
    except (tarfile.TarError, zlib.error, OSError, EOFError, ValueError, RecursionError) as exc:
        raise _unreadable(exc) from exc
    return found.files


def wheel_package(files: dict[str, bytes | None]) -> Package:
    installed = {
        re.sub(r"^[^/]+\.data/(purelib|platlib)/", "", path): content
        for path, content in files.items()
        if path.endswith(SOURCE + COMPILED)
    }
    return Package({p: c for p, c in installed.items() if ".data/" not in p})


def read_wheel(data: bytes) -> Package:
    return wheel_package(_read_zip(data))


def read_sdist(data: bytes, filename: str) -> Package:
    raw = _read_zip(data) if filename.endswith(".zip") else read_tar(data)
    # Drop the "name-version/" directory and a source root such as "src/".
    inner = {p.split("/", 1)[1]: content for p, content in raw.items() if "/" in p}
    roots = [r for r in ("src/", "lib/", "python/") if f"{r}__init__.py" not in inner]
    files = {}
    for path, content in inner.items():
        root = next((r for r in roots if path.startswith(r)), "")
        files[path[len(root) :]] = content
    files.pop("setup.py", None)
    return Package(files, complete=False)
