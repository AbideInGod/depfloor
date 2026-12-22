"""Model the public items of a crate by reading its source, never compiling it.

``MISSING`` is only given for names that no module, glob import or macro can provide.
"""

from __future__ import annotations

import posixpath
import re
import tomllib
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from ..api import State
from .tokens import Tokens, closing, tokenize, use_tree

Path = tuple[str, ...]
MAX_DEPTH = 3  # crates that pass on names of other crates
MAX_STEPS = 5_000
MAX_NESTED = 50

STANDARD = {"std", "core", "alloc", "proc_macro", "test"}
# Text in these can make names that are written nowhere.
COMPOSERS = re.compile(rb"\b(?:paste|concat_idents|format_ident)\b")
COMMENT = re.compile(rb"//[^\n]*")
NOT_LIBRARY = ("tests/", "benches/", "examples/", "build.rs")
# Attributes and derives that add no items.
PLAIN_ATTRIBUTES = {
    "cfg", "doc", "derive", "inline", "must_use", "deprecated", "allow", "warn", "deny",
    "expect", "forbid", "non_exhaustive", "repr", "macro_export", "macro_use", "path",
    "rustfmt", "clippy", "diagnostic", "async_trait", "track_caller", "cold", "no_mangle",
    "link", "link_name", "link_section", "target_feature", "automatically_derived",
    "global_allocator", "test", "ignore", "should_panic", "proc_macro", "proc_macro_derive",
    "proc_macro_attribute", "unsafe", "export_name", "used", "default", "error", "serde",
    "feature", "no_std", "recursion_limit", "type_length_limit", "crate_type", "crate_name",
    "stable", "unstable", "rustc_diagnostic_item", "fundamental", "tracing", "instrument",
    "pin_project", "pin", "cfg_attr", "doc_cfg", "no_core", "windows_subsystem",
}  # fmt: skip
PLAIN_DERIVES = {
    "Debug", "Clone", "Copy", "PartialEq", "Eq", "PartialOrd", "Ord", "Hash", "Default",
    "Serialize", "Deserialize", "Error", "Display", "From", "Into", "Zeroize", "ZeroizeOnDrop",
    "Arbitrary", "JsonSchema", "derive", "serde", "thiserror", "std", "core", "fmt", "cmp",
    "clone", "marker", "hash", "default", "Pod", "Zeroable", "FromPrimitive", "ToTokens",
}  # fmt: skip
PLAIN_MACROS = {
    "cfg_if", "bitflags", "lazy_static", "thread_local", "pin_project", "pin_project_lite",
    "compile_error", "const_assert", "assert_impl_all", "assert_not_impl_any", "doc_comment",
    "doctest", "static_assertions", "assert_obj_safe",
}  # fmt: skip
# Traits whose methods are all in TRAIT_METHODS, or that have none.
PLAIN_TRAITS = {
    "Debug", "Display", "Clone", "Copy", "PartialEq", "Eq", "PartialOrd", "Ord", "Hash",
    "Default", "From", "Into", "TryFrom", "TryInto", "FromStr", "ToString", "FromIterator",
    "IntoIterator", "Extend", "Deref", "DerefMut", "Drop", "AsRef", "AsMut", "Borrow",
    "BorrowMut", "ToOwned", "Index", "IndexMut", "Add", "Sub", "Mul", "Div", "Rem", "Neg", "Not",
    "Send", "Sync", "Unpin", "Sized", "UnwindSafe", "RefUnwindSafe",
}  # fmt: skip
# What types may have from the traits of the standard library.
TRAIT_METHODS = set(
    [
        "default",
        "from",
        "into",
        "try_from",
        "try_into",
        "from_str",
        "to_string",
        "from_iter",
        "into_iter",
        "clone",
        "clone_from",
        "eq",
        "ne",
        "cmp",
        "partial_cmp",
        "lt",
        "le",
        "gt",
        "ge",
        "max",
        "min",
        "clamp",
        "hash",
        "hash_slice",
        "fmt",
        "deref",
        "deref_mut",
        "drop",
        "next",
        "size_hint",
        "borrow",
        "borrow_mut",
        "as_ref",
        "as_mut",
        "to_owned",
        "type_id",
        "index",
        "index_mut",
        "add",
        "sub",
        "mul",
        "div",
        "rem",
        "neg",
        "not",
        "extend",
        "read",
        "write",
        "flush",
        "seek",
        "poll",
        "source",
        "description",
        "cause",
        "Err",
        "Error",
        "Item",
        "Output",
        "Target",
        "Owned",
        "call",
        "sum",
        "product",
        "map",
        "filter",
        "collect",
        "fold",
        "count",
        "new_unchecked",
    ]
)


@dataclass
class Item:
    kind: str  # "mod", "use", or the keyword that defines the item
    public: bool
    module: Module | None = None  # if it is a module
    target: Path = ()  # if it is imported
    members: set[str] = field(default_factory=set)  # variants, or methods of a trait


@dataclass
class Module:
    path: Path
    folder: str  # where the files of modules inside are
    parent: Module | None = None
    items: dict[str, list[Item]] = field(default_factory=lambda: defaultdict(list))
    globs: list[tuple[Path, bool]] = field(default_factory=list)
    macros: bool = False  # Macros may add any name that is written in the crate.
    dynamic: bool = False  # Anything may add any name.


@dataclass(frozen=True)
class RustSymbol:
    path: Path
    keyword: None = None

    def __str__(self) -> str:
        return "::".join(self.path)


@dataclass
class Foreign:
    path: Path


@dataclass
class Definition:
    name: str
    item: Item


Entity = Module | Definition | Foreign | None
Resolver = Callable[[str, str], "Crate | None"]


class _TooComplexError(Exception):
    pass


class Crate:
    def __init__(
        self, files: dict[str, bytes | None], resolver: Resolver = lambda name, declared: None
    ) -> None:
        self.files = files
        self.resolver = resolver
        self.manifest = _manifest(files.get("Cargo.toml") or b"")
        sources = [
            COMMENT.sub(b"", d)
            for p, d in files.items()
            if d and p.endswith(".rs") and not p.startswith(NOT_LIBRARY)
        ]
        self.unread = any(d is None and p.endswith(".rs") for p, d in files.items())
        self.composes = self.unread or any(COMPOSERS.search(d) for d in sources)
        self.includes = any(b"include!" in d for d in sources)
        self.words = {w for d in sources for w in re.findall(rb"[^\W\d]\w*", d)}
        self.macros = {
            m.decode() for d in sources for m in re.findall(rb"macro_rules!\s*([^\W\d]\w*)", d)
        }
        self.traits: dict[str, set[str]] = defaultdict(set)  # that types implement
        self.own_traits: set[str] = set()
        self.made: set[str] = set()  # types in calls of macros
        self.is_in_macro = False
        self.members: dict[str, set[str]] = defaultdict(set)  # of types, from impl blocks
        self.dependencies = self._dependencies()
        self._steps = 0
        library = self.manifest.get("lib")
        library = library if isinstance(library, dict) else {}
        main = posixpath.normpath(str(library.get("path") or "src/lib.rs"))
        package = self.manifest.get("package")
        edition = package.get("edition") if isinstance(package, dict) else None
        self.is_2015 = edition in (None, "2015")
        self.root = Module((), posixpath.dirname(main))
        self._load(self.root, main)

    # -- reading -----------------------------------------------------------

    def _dependencies(self) -> dict[str, tuple[str, str]]:
        """The package and the range behind the name of each dependency."""
        found = {}
        targets = self.manifest.get("target")
        tables = [self.manifest]
        if isinstance(targets, dict):
            tables += [t for t in targets.values() if isinstance(t, dict)]
        for table in tables:
            entries = table.get("dependencies")
            for name, value in entries.items() if isinstance(entries, dict) else ():
                details = value if isinstance(value, dict) else {"version": value}
                package = str(details.get("package", name))
                found[name.replace("-", "_")] = package, str(details.get("version", ""))
        return found

    def _load(self, module: Module, path: str) -> None:
        data = self.files.get(path)
        tokens = tokenize(data.decode("utf-8", "replace")) if data is not None else None
        if tokens is None or not tokens.reliable:
            module.dynamic = True
            return
        if len(module.path) < MAX_NESTED:
            self._items(tokens, 0, len(tokens), module)

    def _items(self, tokens: Tokens, index: int, end: int, module: Module) -> None:
        while index < end:
            index = _Statement(self, tokens, index, end, module).read()

    def add_module(
        self, module: Module, name: str, public: bool, tokens: Tokens, index: int, path: str | None
    ) -> int:
        """Read ``mod name;`` or ``mod name { ... }``. Returns the next index."""
        folder = posixpath.join(module.folder, name)
        inner = Module((*module.path, name), folder, module)
        module.items[name].append(Item("mod", public, inner))
        if index < len(tokens) and tokens[index].text == "{":
            end = closing(tokens, index)
            self._items(tokens, index + 1, end, inner)
            return end + 1
        candidates = [f"{folder}.rs", f"{folder}/mod.rs"]
        if path:
            candidates = [posixpath.normpath(posixpath.join(module.folder, path))]
            candidates.append(
                posixpath.normpath(posixpath.join(posixpath.dirname(module.folder), path))
            )
        file = next((c for c in candidates if c in self.files), None)
        if file is None:
            inner.dynamic = True
        else:
            if path:
                inner.folder = posixpath.dirname(file)
            self._load(inner, file)
        return index + 1

    # -- questions ---------------------------------------------------------

    def state(self, symbol: RustSymbol) -> State:
        self._steps = 0
        try:
            return self._state(symbol.path[1:], 0)
        except (_TooComplexError, RecursionError):
            return State.UNKNOWN

    def _state(self, path: Path, depth: int) -> State:
        current: Entity = self.root
        for position, name in enumerate(path):
            if isinstance(current, Module):
                state, current = self._lookup(current, name, True, depth, set())
            elif isinstance(current, Definition):
                state, current = self._member(current, name), None
            elif isinstance(current, Foreign):
                return self._foreign((*current.path, *path[position:]), depth)
            else:
                return State.UNKNOWN
            if state is not State.EXISTS:
                return state
        return State.EXISTS

    def _foreign(self, path: Path, depth: int) -> State:
        crate = self._other(path[0], depth)
        return crate._state(path[1:], depth + 1) if crate else State.UNKNOWN

    def _other(self, name: str, depth: int) -> Crate | None:
        if name in STANDARD or name not in self.dependencies or depth >= MAX_DEPTH:
            return None
        return self.resolver(*self.dependencies[name])

    def _lookup(
        self, module: Module, name: str, public: bool, depth: int, seen: set[int]
    ) -> tuple[State, Entity]:
        self._steps += 1
        if self._steps > MAX_STEPS:
            raise _TooComplexError
        if id(module) in seen:
            return State.MISSING, None
        seen.add(id(module))
        options = [i for i in module.items.get(name, []) if i.public or not public]
        if options:
            return State.EXISTS, self._follow(module, name, options, depth)
        unclear = module.dynamic
        for target, is_public in module.globs:
            if public and not is_public:
                continue
            state, entity = self._from_glob(module, target, name, depth, seen)
            if state is State.EXISTS:
                return state, entity
            unclear |= state is State.UNKNOWN
        if module.macros:
            unclear |= self.composes or name.encode() in self.words
        return (State.UNKNOWN if unclear else State.MISSING), None

    def _from_glob(
        self, module: Module, target: Path, name: str, depth: int, seen: set[int]
    ) -> tuple[State, Entity]:
        entity = self._resolve(module, target, depth)
        if isinstance(entity, Module):
            inside = module.path[: len(entity.path)] == entity.path
            return self._lookup(entity, name, not inside, depth, seen)
        if isinstance(entity, Foreign):
            crate = self._other(entity.path[0], depth)
            if crate is None:
                return State.UNKNOWN, None
            path = (*entity.path, name)
            return crate._state(path[1:], depth + 1), Foreign(path)
        if isinstance(entity, Definition) and entity.item.kind == "enum":
            state = State.EXISTS if name in entity.item.members else State.MISSING
            return state, None
        return State.UNKNOWN, None

    def _follow(self, module: Module, name: str, options: list[Item], depth: int) -> Entity:
        if len(options) != 1:
            modules = [o for o in options if o.module]
            # A function may have the name of a module.
            if len(modules) != 1 or any(o.kind in ("use", "macro") for o in options):
                return None
            options = modules
        item = options[0]
        if item.module:
            return item.module
        if item.kind == "use":
            self._steps += 1
            if self._steps > MAX_STEPS or item.target == (name,):
                return Foreign(item.target) if name in self.dependencies else None
            return self._resolve(module, item.target, depth, name)
        return Definition(name, item)

    def _resolve(self, module: Module, path: Path, depth: int, alias: str = "") -> Entity:
        """What a path in ``module`` means."""
        start: Module | None = module
        rest = path
        if path[:1] == ("crate",):
            start, rest = self.root, path[1:]
        elif path[:1] == ("self",):
            rest = path[1:]
        else:
            while rest[:1] == ("super",):
                start, rest = (start.parent if start else None), rest[1:]
            if rest == path:
                head = path[0] if path else ""
                local = [i for i in module.items.get(head, []) if i.target != path or alias != head]
                if not local and self.is_2015 and head in self.root.items:
                    start = self.root
                elif not local and (head in self.dependencies or head in STANDARD):
                    return Foreign(path)
        current: Entity = start
        for position, name in enumerate(rest):
            if isinstance(current, Module):
                state, current = self._lookup(current, name, False, depth, set())
                if state is not State.EXISTS:
                    return None
            elif isinstance(current, Foreign):
                return Foreign((*current.path, *rest[position:]))
            else:
                return None
        return current

    def _member(self, definition: Definition, name: str) -> State:
        """An associated item, such as ``Type::new``, or a variant."""
        if name in definition.item.members or name in self.members[definition.name]:
            return State.EXISTS
        known = definition.item.kind in ("struct", "enum", "union", "trait")
        if (
            not known
            or self.composes
            or self.includes
            or name in TRAIT_METHODS
            or self.root.dynamic
        ):
            return State.UNKNOWN
        if definition.name in self.made:
            return State.UNKNOWN  # Macros such as bitflags! add methods.
        # Constants and functions of traits are not spelled like variants.
        is_variant = definition.item.kind == "enum" and re.fullmatch(r"[A-Z]\w*[a-z]\w*", name)
        for trait in () if is_variant else self.traits[definition.name] - PLAIN_TRAITS:
            if not self._is_own_trait(trait):
                return State.UNKNOWN  # The trait may have a method with this name.
        return State.UNKNOWN if name.encode() in self.words else State.MISSING

    def _is_own_trait(self, name: str, depth: int = 0) -> bool:
        """Whether the crate, or the standard library, defines the trait and those it needs."""
        needed = self.traits[name] - PLAIN_TRAITS
        return (
            name in self.own_traits
            and depth < MAX_DEPTH
            and all(self._is_own_trait(n, depth + 1) for n in needed)
        )


KINDS = {"struct", "enum", "union", "trait", "type", "static", "const", "fn"}
QUALIFIERS = {"unsafe", "async", "default", "extern", "safe", "auto", "gen"}


class _Statement:
    """Reads one item of a module."""

    def __init__(self, crate: Crate, tokens: Tokens, index: int, end: int, module: Module) -> None:
        self.crate = crate
        self.tokens = tokens
        self.index = index
        self.end = end
        self.module = module
        self.is_test = False
        self.is_exported = False  # with #[macro_export]
        self.has_paths = False  # The path depends on the platform.
        self.derives: set[str] = set()
        self.path: str | None = None

    def _text(self, offset: int = 0) -> str:
        position = self.index + offset
        return self.tokens[position].text if position < self.end else ""

    def read(self) -> int:
        while self._text() == "#":
            self._attribute()
        public = self._visibility()
        text = self._text()
        if text == "mod" and self._text(1):
            name = self._text(1)
            if self.is_test:
                return self._skip(self.index + 2)
            end = self.crate.add_module(
                self.module, name, public, self.tokens, self.index + 2, self.path
            )
            added = self.module.items[name][-1].module
            if added and self.has_paths:
                added.dynamic = True
            return end
        if text == "use":
            found, end = use_tree(self.tokens, self.index + 1)
            for path, name, _ in found:
                if name == "*":
                    self.module.globs.append((path, public))
                else:
                    self.module.items[name].append(Item("use", public, target=path))
            return end + 1
        if text == "extern" and self._text(1) == "crate":
            name = self._text(4) if self._text(3) == "as" else self._text(2)
            self.module.items[name].append(Item("use", public, target=(self._text(2),)))
            return self._skip(self.index)
        if text == "impl" or (text == "unsafe" and self._text(1) == "impl"):
            return self._implementation()
        if text == "macro_rules" and self._text(1) == "!":
            if self.is_exported:
                self.crate.root.items[self._text(2)].append(Item("macro", True))
            self.module.items[self._text(2)].append(Item("macro", False))
            return self._skip(self.index + 3)
        if text == "macro":
            self.module.items[self._text(1)].append(Item("macro", public))
            return self._skip(self.index + 2)
        return self._definition(public)

    def _definition(self, public: bool) -> int:
        start = self.index
        while self._text() in QUALIFIERS or self._is_string():
            self.index += 1
        if self._text() == "{" and self.index > start:  # extern "C" { ... }
            end = closing(self.tokens, self.index)
            self.crate._items(self.tokens, self.index + 1, end, self.module)
            return end + 1
        if self._text() == "const" and self._text(1) in ("fn", "unsafe", "async", "extern"):
            self.index += 1
            while self._text() in QUALIFIERS or self._is_string():
                self.index += 1
        kind = self._text()
        if kind in KINDS:
            name = self._text(2) if self._text(1) == "mut" else self._text(1)
            item = Item(kind, public)
            self.module.items[name].append(item)
            self.crate.traits[name] |= self.derives
            if self.crate.is_in_macro:
                self.crate.made.add(name)
            start = self.index + 2
            end = self._skip(start, has_value=kind in ("type", "static", "const"))
            if kind == "trait":
                self.crate.own_traits.add(name)
                self.crate.traits[name].update(self._supertraits(start, end))
            if kind == "enum":
                item.members.update(self._variants(end - 1))
            elif kind == "trait" and self.tokens[min(end, len(self.tokens)) - 1].text == "}":
                item.members.update(self._functions(end - 1))
            return end
        return self._macro(start)

    def _is_string(self) -> bool:
        return self.index < self.end and self.tokens[self.index].kind == "string"

    def _macro(self, start: int) -> int:
        """Read ``name! { items }``, or go on after something that is not understood."""
        self.index = start
        if start >= self.end:
            return self.end
        text = self._text()
        if self.tokens[start].kind == "name":
            position = 0
            while self._text(position + 1) == "::":
                position += 2
            if self._text(position + 1) == "!" and self._text(position + 2) in ("{", "(", "["):
                name = self._text(position)
                self.module.macros = True
                known = name in PLAIN_MACROS or name in self.crate.macros
                self.module.dynamic |= not known or name == "include"
                opening = start + position + 2
                end = closing(self.tokens, opening)
                before = self.crate.is_in_macro
                self.crate.is_in_macro |= name != "cfg_if"
                self.crate._items(self.tokens, opening + 1, end, self.module)
                self.crate.is_in_macro = before
                return end + 1
        if text == "{":  # In cfg_if! { if #[cfg(x)] { items } }
            end = closing(self.tokens, start)
            self.crate._items(self.tokens, start + 1, end, self.module)
            return end + 1
        return start + 1

    def _attribute(self) -> None:
        bracket = self.index + 1 + (self._text(1) == "!")
        if bracket >= self.end or self.tokens[bracket].text != "[":
            self.index += 1
            return
        end = closing(self.tokens, bracket)
        inside = self.tokens[bracket + 1 : end]
        names = [t.text for t in inside if t.kind == "name"]
        name = names[0] if names else ""
        if name == "cfg" and [t.text for t in inside[1:4]] == ["(", "test", ")"]:
            self.is_test = True
        elif name == "macro_export":
            self.is_exported = True
        elif name == "path" and inside[-1].kind == "string":
            self.path = inside[-1].value
        elif name in ("proc_macro_derive",) and len(names) > 1:
            self.crate.root.items[names[1]].append(Item("macro", True))
        elif name == "derive" or (name == "cfg_attr" and "derive" in names):
            derives = names[names.index("derive") + 1 :]
            self.derives.update(derives)
            self.module.dynamic |= not PLAIN_DERIVES.issuperset(derives)
        elif name == "cfg_attr" and "path" in names:
            self.has_paths = True
        elif name not in PLAIN_ATTRIBUTES:
            self.module.dynamic = True
        self.index = end + 1

    def _visibility(self) -> bool:
        if self._text() == "crate" and self._text(1) != "::":
            self.index += 1
            return False
        if self._text() != "pub":
            return False
        self.index += 1
        if self._text() == "(" and self._text(1) in ("crate", "super", "self", "in"):
            self.index = closing(self.tokens, self.index) + 1
            return False
        return True

    def _skip(self, index: int, has_value: bool = False) -> int:
        """The index after the ``;`` or ``{ ... }`` that ends an item."""
        while index < self.end:
            text = self.tokens[index].text
            if text == ";":
                return index + 1
            if text in ("(", "[", "{") and self.tokens[index].kind == "sign":
                index = closing(self.tokens, index)
                if text == "{" and not has_value:
                    return index + 1
            index += 1
        return self.end

    def _variants(self, last: int) -> Iterator[str]:
        index = self.tokens.opening.get(last, last) + 1
        expects = True
        while index < last:
            token = self.tokens[index]
            if token.text == "#" and self.tokens[index + 1].text == "[":
                index = closing(self.tokens, index + 1)
            elif token.kind == "name" and expects:
                yield token.text
                expects = False
            elif token.text == ",":
                expects = True
            elif token.kind == "sign" and token.text in "([{":
                index = closing(self.tokens, index)
            index += 1

    def _functions(self, last: int) -> Iterator[str]:
        """The names of all functions, constants and types in the braces that end here."""
        index = self.tokens.opening.get(last, last) + 1
        while index < last:
            token = self.tokens[index]
            if token.text in ("fn", "const", "type") and self.tokens[index + 1].kind == "name":
                yield self.tokens[index + 1].text
            elif token.kind == "sign" and token.text in "([{":
                before = self.tokens[index - 1].text
                if before == "!" or self.tokens[index - 2].text == "!":
                    # Macros may define functions, too.
                    yield from (
                        self.tokens[i + 1].text
                        for i in range(index, closing(self.tokens, index))
                        if self.tokens[i].text == "fn"
                    )
                index = closing(self.tokens, index)
            index += 1

    def _implementation(self) -> int:
        end = self._skip(self.index)
        last = end - 1
        brace = self.tokens.opening.get(last)
        if brace is None:
            return end
        depth = 0
        name = trait = ""
        for index in range(self.index + 1, brace):
            text = self.tokens[index].text
            depth += (text == "<") - (text == ">")
            if depth == 0 and text == "for":
                name, trait = "", name
            elif depth == 0 and text == "where":
                break
            elif depth == 0 and self.tokens[index].kind == "name" and text not in ("dyn", "mut"):
                name = text
        self.crate.members[name].update(self._functions(last))
        if trait:
            self.crate.traits[name].add(trait)
        return end

    def _supertraits(self, index: int, end: int) -> Iterator[str]:
        """The last name of each path in ``trait Name: a::B<C> + D where Self: E {``."""
        depth = 0
        while index < end and self.tokens[index].text != "{":
            token = self.tokens[index]
            depth += (token.text == "<") - (token.text == ">")
            is_last = index + 1 >= end or self.tokens[index + 1].text != "::"
            if depth == 0 and token.kind == "name" and is_last and token.text != "where":
                yield token.text
            index += 1


def _manifest(data: bytes) -> dict[str, Any]:
    try:
        return tomllib.loads(data.decode("utf-8", "replace"))
    except (tomllib.TOMLDecodeError, RecursionError):
        return {}
