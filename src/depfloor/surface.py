"""List what a Python package offers to others, and compare how functions are called."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field

from .api import (
    CALL,
    Call,
    ClassRef,
    FunctionRef,
    Module,
    Package,
    Path,
    Resolved,
    State,
    Symbol,
    Target,
    _assigned,
    _TooComplexError,
)

NOT_PUBLIC = {"tests", "test", "testing", "conftest", "vendor", "vendored", "extern", "__main__"}
MAX_SHOWN = 40  # characters of a default value
Function = ast.FunctionDef | ast.AsyncFunctionDef


def resolve(package: Package, symbol: Symbol) -> Resolved:
    package._steps = 0
    try:
        return package._resolve(symbol)[1]
    except (_TooComplexError, RecursionError):
        return None


def state(package: Package, symbol: Symbol) -> State:
    """Like ``Package.state``, but an attribute may also be one of the objects of a class."""
    found = package.state(symbol)
    if found is State.EXISTS or symbol.keyword or len(symbol.attrs) < 2 or CALL in symbol.attrs:
        return found
    of_object = Symbol(symbol.module, (*symbol.attrs[:-1], CALL, symbol.attrs[-1]))
    other = package.state(of_object)
    return other if other is State.EXISTS or found is State.MISSING else found


def public(package: Package) -> list[tuple[Symbol, int]]:
    """What others may use, each with a number that is the same for the same thing.

    Without ``__all__``, what a module only imports is not taken for a part of it, unless a
    package imports it from its own modules.
    """
    found: list[tuple[Symbol, int]] = []
    classes: dict[int, tuple[Symbol, ClassRef]] = {}
    for name in sorted(package._sources):
        if any(part[0] == "_" or part in NOT_PUBLIC or _is_test(part) for part in name):
            continue
        found.append((Symbol(name), hash(name)))
        for word in sorted(_names(package, name, set())):
            symbol = Symbol(name, (word,))
            if package.state(symbol) is not State.EXISTS:
                continue
            what = resolve(package, symbol)
            if isinstance(what, Module):
                continue  # It is in the list by its own name, if that is public.
            if isinstance(what, (ClassRef, FunctionRef)):
                found.append((symbol, id(what.node)))
                if isinstance(what, ClassRef):
                    known = classes.get(id(what.node))
                    if known is None or length(symbol) < length(known[0]):
                        classes[id(what.node)] = symbol, what
            else:
                found.append((symbol, hash(symbol)))
    for symbol, ref in classes.values():
        for member in sorted(_members(package, ref, set(classes), set())):
            path = (*symbol.attrs, member)
            found.append((Symbol(symbol.module, path), hash((id(ref.node), member))))
    return found


def _is_test(part: str) -> bool:
    return part.startswith("test_") or part.endswith(("_test", "_tests"))


def length(symbol: Symbol) -> tuple[int, Path]:
    return len(symbol.path), symbol.path


def _names(package: Package, name: Path, seen: set[Path]) -> set[str]:
    if name in seen:
        return set()
    seen.add(name)
    module = package.module(name)
    if module.exports is not None:
        return {word for word in module.exports if word[:1] != "_"}
    is_package = name in package._directories
    found = set()
    for word, bindings in module.bindings.items():
        if word in ("globals", "locals", "vars") and bindings == [None]:
            continue  # From globals()["name"] = ...
        # T is usually a TypeVar.
        if word[:1] == "_" or (len(word) == 1 and bindings == [None] and word.isupper()):
            continue
        targets = [b for b in bindings if isinstance(b, Target)]
        own = is_package and all(t.name and t.module[0] == name[0] for t in targets)
        if bindings and (not targets or own):
            found.add(word)
    for star in module.stars:
        if package.has_module(star) and star[0] == name[0]:
            found |= _names(package, star, seen)
    return found - module.type_only


def _members(package: Package, ref: ClassRef, listed: set[int], seen: set[int]) -> set[str]:
    """Those of the class, and of classes above it that are not in the list themselves."""
    if id(ref.node) in seen or len(seen) > 50:
        return set()
    seen.add(id(ref.node))
    package._steps = 0
    try:
        package._class_member(ref, "")  # reads the body
        found = {w for w, bound in package._bodies[ref.node].bindings.items() if bound}
        found |= _assigned(ref) or set()
        bases = [b for b in package._bases(ref) if isinstance(b, ClassRef)]
    except (_TooComplexError, RecursionError):
        return set()
    for base in bases:
        if id(base.node) not in listed:
            found |= _members(package, base, listed, seen)
    return {word for word in found if word[:1] != "_"}


# -- calls -----------------------------------------------------------------


@dataclass
class Differences:
    breaking: list[str] = field(default_factory=list)
    defaults: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    is_unclear: bool = False  # it is written differently, but that may not matter


def differences(old: Package, new: Package, symbol: Symbol) -> Differences:
    """What breaks calls of the function or class, which defaults are others, and what is new."""
    if not isinstance(resolve(old, symbol), (ClassRef, FunctionRef)) and len(symbol.attrs) < 2:
        return Differences(is_unclear=_options(old, symbol) != _options(new, symbol))
    for candidate in _callables(old, symbol):
        before, after = _function(old, candidate), _function(new, candidate)
        if before and after:
            found = _compare(old, new, candidate, before, after)
            is_judged = (
                old.state(Symbol(candidate.module, candidate.attrs, PROBE)) is not State.UNKNOWN
                and new.state(Symbol(candidate.module, candidate.attrs, PROBE)) is not State.UNKNOWN
            )
            found.is_unclear = (
                not is_judged and not found.breaking and _heading(before) != _heading(after)
            )
            return found
    shapes = [_shape(package, symbol) for package in (old, new)]
    return Differences(is_unclear=shapes[0] != shapes[1])


def _options(package: Package, symbol: Symbol) -> list[str]:
    """The functions that a name may stand for, such as one in a module and in its stub."""
    found = package.module(symbol.module).bindings.get(symbol.attrs[0], [])
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    return sorted(str(_heading(b)) for b in found if isinstance(b, functions))


PROBE = Call(0, frozenset())


def _heading(function: Function) -> tuple[str, list[str]]:
    """What decides how it can be called, without annotations."""
    args = function.args
    every = (args.posonlyargs, args.args, args.kwonlyargs)
    names = [[a.arg for a in group] for group in every]
    ends = [bool(args.vararg), bool(args.kwarg), len(args.defaults)]
    needed = [d is None for d in args.kw_defaults]
    return f"{names} {ends} {needed}", [ast.unparse(d) for d in function.decorator_list]


def _shape(package: Package, symbol: Symbol) -> str:
    """What is known about something that is not a plain function in both versions."""
    what = resolve(package, symbol)
    if what is None and len(symbol.attrs) == 2:
        what = resolve(package, Symbol(symbol.module, (symbol.attrs[0], CALL, symbol.attrs[1])))
    if isinstance(what, FunctionRef):
        return f"function {_heading(what.node)}"
    if not isinstance(what, ClassRef):
        return type(what).__name__
    found = _function(package, symbol)
    if found:
        return f"class {_heading(found)}"
    fields = [
        (s.target.id, s.value is not None)
        for s in what.node.body
        if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)
    ]
    # Without these, annotated names say nothing about how the class is called.
    is_plain = not what.node.decorator_list and not what.node.bases and not what.node.keywords
    return "class" if is_plain else f"class {fields}"


def _callables(package: Package, symbol: Symbol) -> Iterator[Symbol]:
    if len(symbol.attrs) == 2:
        # As called on an object; static methods and class methods are the same on both.
        yield Symbol(symbol.module, (symbol.attrs[0], CALL, symbol.attrs[1]))
    yield symbol


def _function(package: Package, symbol: Symbol) -> Function | None:
    what = resolve(package, symbol)
    if isinstance(what, ClassRef):
        package._steps = 0
        try:
            what = package._class_member(what, "__init__")[1]
        except (_TooComplexError, RecursionError):
            return None
    return what.node if isinstance(what, FunctionRef) else None


def _compare(
    old: Package, new: Package, symbol: Symbol, before: Function, after: Function
) -> Differences:
    def ask(package: Package, how: str | Call) -> State:
        return package.state(Symbol(symbol.module, symbol.attrs, how))

    breaking = []
    ordered = [*before.args.posonlyargs, *before.args.args]
    itself = {ordered[0].arg} if ordered and (symbol.attrs[1:] or before.name == "__init__") else ()
    itself = {name for name in itself if name in ("self", "cls")}
    names = [a.arg for a in (*before.args.args, *before.args.kwonlyargs) if a.arg[:1] != "_"]
    names = [name for name in names if name not in itself]
    gone = [n for n in names if ask(old, n) is State.EXISTS and ask(new, n) is State.MISSING]
    breaking += [f"no longer takes `{name}`" for name in gone]

    # Calls that worked: with as little as possible, and with all that has a position.
    needed = ordered[: len(ordered) - len(before.args.defaults)]
    needed_names = {
        a.arg
        for a, default in zip(before.args.kwonlyargs, before.args.kw_defaults, strict=True)
        if default is None
    }
    for count, is_least in ((len(needed), True), (len(ordered), False)):
        for call in (
            Call(count, frozenset(needed_names)),
            Call(count - 1, frozenset(needed_names)),
        ):
            if call.positional < 0 or ask(old, call) is not State.EXISTS:
                continue
            if ask(new, call) is State.MISSING:
                problem = new.problem(Symbol(symbol.module, symbol.attrs, call))
                if problem.startswith("it requires"):
                    breaking.append(problem.replace("it requires", "now requires"))
                elif problem.startswith("it takes at most") and not gone:
                    breaking.append(problem.replace("it takes", "now takes").rpartition(",")[0])
            break
        if is_least and len(breaking) > len(gone):
            break

    order = [a.arg for a in ordered if a.arg not in ("self", "cls")]
    both = (*after.args.posonlyargs, *after.args.args)
    later = [a.arg for a in both if a.arg not in ("self", "cls")]
    plain = ask(new, Call(0, frozenset())) is not State.UNKNOWN
    if plain and ask(old, Call(0, frozenset())) is not State.UNKNOWN and not gone:
        moved = [n for i, n in enumerate(order) if n in later and later.index(n) != i]
        if moved and len(breaking) == 0:
            breaking.append(f"`{moved[0]}` is in another position")
    if not before.decorator_list and not after.decorator_list and before.name != "__init__":
        was, now = (isinstance(f, ast.AsyncFunctionDef) for f in (before, after))
        may_wait = not now and _may_return_awaitable(after)
        if was != now and not may_wait and not _yields(before) and not _yields(after):
            breaking.append("is now async" if now else "is no longer async")

    if not plain:
        return Differences(breaking)
    defaults, others = _defaults(before), _defaults(after)
    notes = [
        f"`{name}` is {others[name]} by default, not {defaults[name]}"
        for name in defaults
        if name in others and defaults[name] != others[name] and name[0] != "_"
    ]
    known = {a.arg for a in (*ordered, *before.args.kwonlyargs)}
    new_ones = [
        a.arg
        for a in (*after.args.args, *after.args.kwonlyargs)
        if a.arg not in known and a.arg[:1] != "_" and a.arg not in ("self", "cls")
    ]
    added = [
        f"now also takes `{name}`"
        for name in new_ones
        if ask(new, name) is State.EXISTS and ask(old, name) is State.MISSING
    ]
    return Differences(breaking, notes, [] if breaking else added)


def _may_return_awaitable(function: Function) -> bool:
    plain = (ast.Constant, ast.List, ast.Dict, ast.Tuple, ast.Set, ast.JoinedStr, ast.Compare)
    return any(
        isinstance(node, ast.Return) and node.value and not isinstance(node.value, plain)
        for node in ast.walk(function)
    )


def _yields(function: Function) -> bool:
    return any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(function))


def _defaults(function: Function) -> dict[str, str]:
    """The default values that are written out, not computed."""
    args = function.args
    ordered = [*args.posonlyargs, *args.args]
    pairs = [
        *zip(ordered[len(ordered) - len(args.defaults) :], args.defaults, strict=True),
        *zip(args.kwonlyargs, args.kw_defaults, strict=True),
    ]
    found = {}
    for argument, value in pairs:
        plain = value.operand if isinstance(value, ast.UnaryOp) else value
        if value is not None and isinstance(plain, ast.Constant):
            text = ast.unparse(value)
            found[argument.arg] = text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN] + "…"
    return found
