"""Find out what to use instead of something that a newer release does not have.

Only what the newer release surely has is suggested. ``is_sure`` tells whether the maker says
so, or whether it is the same code in another place; everything else is only similar.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from difflib import get_close_matches
from typing import Any

from .api import (
    CALL,
    ArchiveError,
    ClassRef,
    FunctionRef,
    InstanceRef,
    Package,
    State,
    Symbol,
    _TooComplexError,
)
from .check import Finding, Releases, Result, is_call
from .index import PackageIndexError
from .javascript.package import JsPackage, JsSymbol
from .surface import NOT_PUBLIC, _function, _heading, _is_test, _members, _names, length, resolve
from .surface import state as state_of

QUOTED = re.compile(r"(?:`+|'|\"|:\w+:`)~?([A-Za-z_][\w.]*)(?:\([^`'\"]{0,80}\))?(?:`|'|\")")
USE = re.compile(r"\b[Uu]se:? +(?:the +)?([A-Za-z_][\w.]*[\w])(?=[ (,.;]|$)")
DOTTED = re.compile(r"\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\b")
MIN_LENGTH = 4  # Shorter names are in many places.
CLOSE = 0.75


@dataclass(frozen=True)
class Suggestion:
    symbol: Any  # what there is in the newer release
    is_sure: bool
    works_before: bool  # the older release has it, too

    @property
    def text(self) -> str:
        if isinstance(self.symbol.keyword, str):
            return f"{self.symbol.keyword}="
        return str(self.symbol)


def advise(result: Result) -> None:
    """Add a suggestion to each finding about something that was removed."""
    for finding in result.findings:
        releases = result.releases.get(finding.package)
        if finding.kind != "removed" or releases is None or is_call(finding.symbol):
            continue
        try:
            last = _last_with(releases, finding)
            old, new = releases.package(last), _newest(releases, finding)
            in_use = releases.package(finding.works)
            ask = getattr(old, "deprecated", None)
            if ask and not finding.symbol.keyword and (said := ask(finding.symbol)):
                finding.warned, finding.warned_in = said, last
            if isinstance(old, Package) and isinstance(new, Package):
                finding.instead = _python(old, new, finding.symbol)
            elif isinstance(old, JsPackage) and isinstance(new, JsPackage):
                finding.instead = _javascript(old, new, finding.symbol, finding.package)
            if finding.instead and finding.instead.works_before and last != finding.works:
                works = in_use.state(finding.instead.symbol) is State.EXISTS
                finding.instead = replace(finding.instead, works_before=works)
        except (PackageIndexError, ArchiveError, _TooComplexError, RecursionError):
            continue


def _newest(releases: Releases, finding: Finding) -> Any:
    return releases.package(finding.broken)


def _last_with(releases: Releases, finding: Finding) -> Any:
    """The last release before it was removed, which often says what to use."""
    if finding.boundary is None:
        return finding.works
    earlier = [v for v in releases.versions if v < finding.boundary]
    return earlier[-1] if earlier else finding.works


# -- Python ----------------------------------------------------------------


def _python(old: Package, new: Package, symbol: Symbol) -> Suggestion | None:
    def exists(candidate: Symbol) -> bool:
        return candidate != symbol and state_of(new, candidate) is State.EXISTS

    def made(candidate: Symbol, is_sure: bool) -> Suggestion:
        return Suggestion(candidate, is_sure, state_of(old, candidate) is State.EXISTS)

    if isinstance(symbol.keyword, str):
        found = _keyword(old, new, symbol)
        return made(found[0], found[1]) if found else None
    if not symbol.attrs:
        return _module(new, symbol, made)
    if named := _named(old.deprecated(symbol), new, symbol, exists):
        return made(named, True)
    if len(symbol.attrs) == 1:
        if moved := _moved(old, new, symbol):
            return made(*moved)
        if not new.has_module(symbol.module):
            return None
        fresh = _names(new, symbol.module, set()) - _names(old, symbol.module, set())
    else:
        parent = Symbol(symbol.module, symbol.attrs[:-1])
        fresh = _inside(new, parent) - _inside(old, parent)
    candidates = [replace(symbol, attrs=(*symbol.attrs[:-1], name)) for name in sorted(fresh)]
    candidates = [c for c in candidates if exists(c)]
    code = _code(old, symbol)
    same = [c for c in candidates if code and _code(new, c) == code]
    if len(same) == 1:
        return made(same[0], True)
    return _closest(symbol.attrs[-1], {c.attrs[-1]: c for c in candidates}, made)


def _closest(
    name: str, candidates: dict[str, Symbol], made: Callable[[Symbol, bool], Suggestion]
) -> Suggestion | None:
    close = get_close_matches(name, candidates, 1, CLOSE)
    return made(candidates[close[0]], False) if close and len(name) >= MIN_LENGTH else None


def _module(
    new: Package, symbol: Symbol, made: Callable[[Symbol, bool], Suggestion]
) -> Suggestion | None:
    name = symbol.module[-1]
    same = [
        m
        for m in new._sources
        if m[-1] in (name, name.lstrip("_"))
        and m != symbol.module
        and m[0] == symbol.module[0]
        and not any(part.startswith("_") for part in m)
    ]
    return made(Symbol(same[0]), False) if len(same) == 1 and len(name) >= MIN_LENGTH else None


def _words(note: str) -> Iterator[str]:
    """Names in a note. Only those after "use", in quotes or with a dot are surely names."""
    seen = set()
    for pattern in (QUOTED, USE, DOTTED):
        for match in pattern.finditer(note):
            word = match[1].strip(".")
            if word and word not in seen:
                seen.add(word)
                yield word


def _named(
    note: str | None, new: Package, symbol: Symbol, exists: Callable[[Symbol], bool]
) -> Symbol | None:
    """What the maker says to use, if it is clear which name that is."""
    if not note:
        return None
    # In "x is deprecated, use y instead", only what comes after "use" counts.
    start = re.search(r"\b(?:use|instead|replaced|renamed|favou?r of|moved to)\b", note, re.I)
    if start is None:
        return None
    if start[0].lower() != "instead":
        note = note[start.start() :]
    found: dict[Symbol, None] = {}
    for word in _words(note):
        parts = tuple(word.split("."))
        if parts[-1] == symbol.attrs[-1] and len(parts) == 1:
            continue
        options = []
        if parts[0] in new.top_level:
            cut = next((i for i in range(len(parts), 0, -1) if new.has_module(parts[:i])), 0)
            if 0 < cut < len(parts):
                options.append(Symbol(parts[:cut], parts[cut:]))
        else:
            owner = symbol.attrs[:-1]
            options += [Symbol(symbol.module, (*owner, *parts)), Symbol(symbol.module, parts)]
            if owner and parts[0] == owner[0] and CALL in owner:  # Client.get for an object
                options.insert(0, Symbol(symbol.module, (*owner, *parts[1:])))
        if match := next((o for o in options if exists(o)), None):
            found[match] = None
    return next(iter(found)) if len(found) == 1 else None


def _moved(old: Package, new: Package, symbol: Symbol) -> tuple[Symbol, bool] | None:
    """The function or class of the same name in another module."""
    name = symbol.attrs[0]
    if len(name) < MIN_LENGTH:
        return None
    word = re.compile(rb"\b" + re.escape(name.encode()) + rb"\b")
    places: dict[int, Symbol] = {}
    for module, sources in new._sources.items():
        hidden = any(p[0] == "_" or p in NOT_PUBLIC or _is_test(p) for p in module)
        if hidden or module == symbol.module or not any(map(word.search, sources)):
            continue
        candidate = Symbol(module, (name,))
        if name not in _names(new, module, set()) or new.state(candidate) is not State.EXISTS:
            continue
        what = resolve(new, candidate)
        number = id(what.node) if isinstance(what, (ClassRef, FunctionRef)) else hash(candidate)
        known = places.get(number)
        if known is None or length(candidate) < length(known):
            places[number] = candidate
    if len(places) != 1:
        return None
    found = next(iter(places.values()))
    if not isinstance(resolve(new, found), (ClassRef, FunctionRef)):
        return None
    was = resolve(old, symbol)
    if not isinstance(was, (ClassRef, FunctionRef)):
        return found, False
    before, now = _function(old, symbol), _function(new, found)
    is_same = type(was) is type(resolve(new, found)) and (
        _heading(before) == _heading(now) if before and now else before is now
    )
    return found, is_same


def _inside(package: Package, parent: Symbol) -> set[str]:
    owner = resolve(package, parent)
    if isinstance(owner, InstanceRef):
        owner = owner.of
    return _members(package, owner, set(), set()) if isinstance(owner, ClassRef) else set()


def _code(package: Package, symbol: Symbol) -> str | None:
    """What a function does, without its name and description, or None if that is little."""
    what = resolve(package, symbol)
    if not isinstance(what, (FunctionRef, ClassRef)):
        return None
    body = what.node.body
    if ast.get_docstring(what.node, clean=False) is not None:
        body = body[1:]
    if len(body) < 2 and not any(isinstance(n, ast.Call) for s in body for n in ast.walk(s)):
        return None
    head = str(_heading(what.node)) if isinstance(what, FunctionRef) else ""
    return head + "\n".join(map(ast.unparse, body))


def _keyword(old: Package, new: Package, symbol: Symbol) -> tuple[Symbol, bool] | None:
    plain = replace(symbol, keyword=None)
    before, after = _function(old, plain), _function(new, plain)
    if before is None or after is None:
        return None
    earlier = [a.arg for a in (*before.args.args, *before.args.kwonlyargs)]
    later = [a.arg for a in (*after.args.args, *after.args.kwonlyargs)]
    gone = [n for n in earlier if n not in later]
    fresh = [
        n
        for n in later
        if n not in earlier
        and new.state(replace(symbol, keyword=n)) is State.EXISTS
        and old.state(replace(symbol, keyword=n)) is State.MISSING
    ]
    # The only difference is a name, which is in the same place.
    if len(gone) == 1 and len(fresh) == 1 and symbol.keyword == gone[0]:
        position = earlier.index(gone[0])
        if len(earlier) == len(later) and later.index(fresh[0]) == position:
            same_kind = (position < len(before.args.args)) == (position < len(after.args.args))
            related = get_close_matches(gone[0], fresh, 1, 0.5)
            is_sure = (
                same_kind
                and bool(related)
                and _default(before, gone[0]) == _default(after, fresh[0])
            )
            return replace(symbol, keyword=fresh[0]), is_sure
    close = get_close_matches(str(symbol.keyword), fresh, 1, 0.6)
    return (replace(symbol, keyword=close[0]), False) if close else None


def _default(function: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> str:
    args = function.args
    ordered = [*args.posonlyargs, *args.args]
    pairs = [
        *zip(ordered[len(ordered) - len(args.defaults) :], args.defaults, strict=True),
        *zip(args.kwonlyargs, args.kw_defaults, strict=True),
    ]
    return next((ast.unparse(value) for a, value in pairs if a.arg == name and value), "")


# -- JavaScript ------------------------------------------------------------


def _javascript(
    old: JsPackage, new: JsPackage, symbol: JsSymbol, package: str
) -> Suggestion | None:
    if symbol.name in (None, "default") or symbol.keyword or symbol.member or symbol.of_default:
        return None

    def made(candidate: JsSymbol, is_sure: bool) -> Suggestion:
        return Suggestion(candidate, is_sure, old.state(candidate) is State.EXISTS)

    after = [s for s in new.public(package) if s.name and new.state(s) is State.EXISTS]
    here = {s.name: s for s in after if s.specifier == symbol.specifier and s.name}
    note = old.deprecated(symbol)
    if note and (
        start := re.search(r"\b(?:use|instead|replaced|renamed|favou?r of)\b", note, re.I)
    ):
        text = note if start[0].lower() == "instead" else note[start.start() :]
        named = {w for w in _words(text) if w in here and w != symbol.name}
        if len(named) == 1:
            return made(here[named.pop()], True)
    moved = [s for s in after if s.name == symbol.name and s.specifier != symbol.specifier]
    if len(moved) == 1 and len(str(symbol.name)) >= MIN_LENGTH:
        return made(moved[0], False)
    known = {s.name for s in old.public(package) if s.specifier == symbol.specifier}
    fresh = {n: s for n, s in here.items() if n not in known}
    close = get_close_matches(str(symbol.name), fresh, 1, CLOSE)
    return made(fresh[close[0]], False) if close and len(str(symbol.name)) >= MIN_LENGTH else None
