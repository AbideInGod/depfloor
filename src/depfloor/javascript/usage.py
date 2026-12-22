"""Find what a JavaScript or TypeScript file imports from packages."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from pathlib import Path

from ..files import read_source
from ..usage import IGNORE_COMMENT, Usage
from .package import JsSymbol
from .tokens import Ranges, closing, names_in_braces, tokenize

IGNORE = re.compile(IGNORE_COMMENT.pattern.replace("#", "(?://|/\\*)", 1))
VERSION = re.compile(r"version", re.IGNORECASE)
CHECKS_AFTER = {"&&", "||", "??", "?", "?.", "===", "!==", "==", "!=", "&&=", "||=", "??="}
CHECKS_BEFORE = {"typeof", "!", "&&", "||", "??", "in"}

CONTINUES = {"as", "satisfies", "instanceof", "in"}
ACCESS = {"public", "private", "protected", "readonly", "..."}

MAX_FILE = 4 * 1024 * 1024


@dataclass
class _Binding:
    """A local name for a module, or for one name from a module."""

    symbol: JsSymbol
    is_module: bool
    is_checked: bool = False  # by the import statement, so that only options are left


def find_usages(path: Path) -> list[Usage]:
    return _Finder(path, read_source(path, MAX_FILE).decode("utf-8", "replace")).usages


def before_new(texts: list[str], index: int) -> bool:
    return index > 0 and texts[index - 1] == "new"


class _Finder:
    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.lines = [0, *(m.end() for m in re.finditer(r"\n", source))]
        self.ignored = {
            number for number, line in enumerate(source.split("\n"), 1) if IGNORE.search(line)
        }
        self.tokens = tokenize(source)
        self.texts = [t.text for t in self.tokens] + [""] * 8
        self.positions = self.tokens.names
        self.braces = [i for i, token in enumerate(self.tokens) if token.text == "{"]
        self.usages: list[Usage] = []
        self.bindings: dict[str, _Binding] = {}
        self.ambiguous: set[str] = set()
        self.made: set[str] = set()  # names of objects that were looked at
        conditions, versions = self._conditions()
        self.conditions = Ranges((start + 1, end - 1) for start, end in conditions)
        self.imports: set[int] = set()  # tokens that belong to import statements
        self.handled = Ranges([*self._try_blocks(), *versions])
        for index, token in enumerate(self.tokens):
            previous = self.texts[index - 1] if index else ""
            if token.kind != "name" or previous in (".", "?."):
                continue
            if token.text == "import":
                self._import(index)
            elif token.text == "export":
                self._export_from(index)
            elif token.text == "require" and self.texts[index + 1] == "(":
                self._require(index)
        for name, binding in self.bindings.items():
            if name not in self.ambiguous:
                self._members(name, binding)

    # -- recording ---------------------------------------------------------

    def _record(self, symbol: JsSymbol, index: int, guarded: bool = False) -> None:
        position = self.tokens[index].position
        line = bisect_right(self.lines, position)
        column = position - self.lines[line - 1] + 1
        guarded |= line in self.ignored or index in self.handled
        self.usages.append(Usage(symbol, self.path, line, column, guarded))

    def _bind(self, name: str, symbol: JsSymbol, is_module: bool, is_checked: bool = False) -> None:
        binding = _Binding(symbol, is_module, is_checked)
        if self.bindings.setdefault(name, binding) != binding:
            self.ambiguous.add(name)  # Different things in different functions.

    def _try_blocks(self) -> list[tuple[int, int]]:
        found: list[tuple[int, int]] = []
        for index, token in enumerate(self.tokens):
            if found and index <= found[-1][1]:
                continue  # Inside the last one.
            if token.text == "try" and token.kind == "name" and self.texts[index + 1] == "{":
                found.append((index, closing(self.tokens, index + 1)))
        return found

    def _conditions(self) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        """What is in the parentheses of each ``if``, and all branches of those about versions."""
        found, versions = [], []
        ends: dict[int, int] = {}  # of the last branch
        for index in reversed(self.positions.get("if", [])):
            if self.texts[index + 1] != "(":
                continue
            end = closing(self.tokens, index + 1)
            found.append((index + 1, end))
            last = end + 1
            while self.texts[last] == "{":
                last = closing(self.tokens, last)
                if self.texts[last + 1] != "else":
                    break
                last += 2
                if last in ends:  # else if (...)
                    last = ends[last]
                    break
            ends[index] = last
            if any(VERSION.search(t) for t in self.texts[index + 1 : min(end, index + 100)]):
                versions.append((index, last))
        return found, versions

    # -- imports -----------------------------------------------------------

    def _import(self, start: int) -> None:
        index = start + 1
        if self.texts[index] in ("(", "."):
            return
        if self.texts[index] == "type" and self.texts[index + 1] not in ("from", ","):
            return  # import type
        if index < len(self.tokens) and self.tokens[index].kind == "string":
            self._record(JsSymbol(self.tokens[index].value), index)
            return
        default = namespace = None
        braces = -1
        while index < len(self.tokens) and self.texts[index] != "from":
            text = self.texts[index]
            if text == "{" and braces < 0:
                braces = index
                index = closing(self.tokens, index)
            elif text == "*" and namespace is None:
                namespace = self.texts[index + 2]
                index += 2
            elif self.tokens[index].kind == "name" and default is None:
                default = text
            elif text != ",":
                return  # Such as TypeScript's `import x = require("x")`.
            index += 1
        if index + 1 >= len(self.tokens) or self.tokens[index + 1].kind != "string":
            return
        specifier = self.tokens[index + 1].value
        has_names = braces >= 0 and self.texts[braces + 1] != "}"
        is_only_types = has_names and not list(names_in_braces(self.tokens, braces))
        if is_only_types and not default and not namespace:
            return  # import { type A }
        self.imports.update(range(start, index + 2))
        self._record(JsSymbol(specifier), index + 1)
        if default:
            self._record(JsSymbol(specifier, "default"), index + 1)
            self._bind(default, JsSymbol(specifier, of_default=True), True)
        if namespace:
            self._bind(namespace, JsSymbol(specifier), True)
        if braces >= 0:
            self._named(specifier, braces)
            for name, local, _ in names_in_braces(self.tokens, braces):
                self._bind(local, JsSymbol(specifier, name), False, True)

    def _named(self, specifier: str, braces: int) -> None:
        end = closing(self.tokens, braces)
        positions = {self.texts[i]: i for i in range(end - 1, braces, -1)}
        for name, _, _ in names_in_braces(self.tokens, braces):
            self._record(JsSymbol(specifier, name), positions.get(name, braces))

    def _export_from(self, start: int) -> None:
        index = start + 1
        if self.texts[index] == "{":
            end = closing(self.tokens, index)
        elif self.texts[index] == "*":
            end = index + 2 if self.texts[index + 1] == "as" else index
        else:
            return
        if self.texts[end + 1] != "from" or end + 2 >= len(self.tokens):
            return
        if self.tokens[end + 2].kind == "string":
            specifier = self.tokens[end + 2].value
            self._record(JsSymbol(specifier), end + 2)
            if self.texts[index] == "{":
                self._named(specifier, index)

    def _require(self, index: int) -> None:
        if index + 3 >= len(self.tokens) or self.tokens[index + 2].kind != "string":
            return
        if self.texts[index + 3] != ")":
            return
        specifier = self.tokens[index + 2].value
        self._record(JsSymbol(specifier), index + 2)
        if self.texts[index + 4] == "." and self.texts[index + 6] == "(":
            self._record(JsSymbol(specifier, self.texts[index + 5]), index + 5)
        if self.texts[index + 4] in (".", "?.", "(", "[") or self.texts[index - 1] != "=":
            return
        target = index - 2
        if target < 1:
            return
        if self.tokens[target].kind == "name" and self.texts[target - 1] in (
            "const", "let", "var", "import", ",",
        ):  # fmt: skip
            self.imports.add(target)
            self._bind(self.texts[target], JsSymbol(specifier), True)
        elif self.texts[target] == "}":
            brace = bisect_left(self.braces, target) - 1
            start = self.braces[brace] if brace >= 0 else 0
            if self.texts[start - 1] in ("const", "let", "var"):
                self.imports.update(range(start, target + 1))
                for name, local, has_default in names_in_braces(self.tokens, start):
                    if not has_default:
                        self._bind(local, JsSymbol(specifier, name), False)

    # -- uses --------------------------------------------------------------

    def _members(self, name: str, binding: _Binding) -> None:
        """Record what is called, constructed or rendered, unless the code checks for it."""
        places = [
            i
            for i in self.positions.get(name, ())
            if i not in self.imports and self.texts[i - 1] not in (".", "?.")
        ]
        if any(self._declares(i) for i in places):
            return
        checked = {
            self.tokens[i - 2].value
            for i in places
            if self.texts[i - 1] == "in" and i > 1 and self.tokens[i - 2].kind == "string"
        }
        # lib["g"] and Object.hasOwn(lib, "g")
        checked |= {
            self.tokens[i + 2].value
            for i in places
            if self.texts[i + 1] in ("[", ",")
            and i + 2 < len(self.tokens)
            and self.tokens[i + 2].kind == "string"
        }
        used: list[tuple[JsSymbol, int]] = []
        for index in places:
            end = index
            symbol = binding.symbol
            if binding.is_module:
                if self.texts[index + 1] not in (".", "?."):
                    if binding.symbol.of_default and before_new(self.texts, index):
                        self._made(binding.symbol, index, False)
                    continue
                end = index + 2
                member = self.texts[end]
                symbol = JsSymbol(symbol.specifier, member, symbol.of_default)
                if self.texts[index + 1] == "?.":
                    checked.add(member)
                if VERSION.search(member):
                    return  # The code knows which version it has.
            attribute = symbol.name or ""
            before, after = self.texts[index - 1] if index else "", self.texts[end + 1]
            if (
                after in CHECKS_AFTER
                or before in CHECKS_BEFORE
                or (before == "(" and after == ")" and self.texts[index - 2] in ("if", "Boolean"))
            ):
                checked.add(attribute)
            elif after == "=":
                checked.add(attribute)  # The project provides it itself.
            elif after == "(" or before in ("new", "extends") or self._is_element(index):
                used.append((symbol, end))
            elif index in self.conditions:
                checked.add(attribute)  # if (isFunction(lib.g))
        for symbol, index in used:
            guarded = symbol.name in checked
            self._made(symbol, index, guarded)
            if not binding.is_checked:
                self._record(symbol, index, guarded)
            if self.texts[index + 1] == "(" and symbol.name and not symbol.of_default:
                self._options(symbol, index + 1, guarded)

    def _made(self, symbol: JsSymbol, index: int, guarded: bool) -> None:
        """Record what is called on the object in ``const name = new Class(...)``."""
        if not symbol.name:
            if not symbol.of_default:
                return
            symbol = JsSymbol(symbol.specifier, "default")
        elif symbol.of_default:
            return
        start = index - 2 if self.texts[index - 1] == "." else index
        if start < 4 or self.texts[start - 1] != "new" or self.texts[start - 2] != "=":
            return
        place = start - 3
        if self.tokens[place].kind != "name" or self.texts[place - 1] not in ("const", "let"):
            return
        end = index + 1
        if self.texts[end] == "<":  # new Map<string, number>()
            while end < min(len(self.tokens), index + 100) and self.texts[end] != "(":
                end += 1
        if self.texts[end] != "(" or not self._ends_after(closing(self.tokens, end)):
            return
        name = self.texts[place]
        if name in self.made:
            return  # Made twice, so that the first time was in vain, too.
        self.made.add(name)
        places = [
            i
            for i in self.positions.get(name, ())
            if i != place and self.texts[i - 1] not in (".", "?.")
        ]
        if name in self.bindings or any(map(self._may_declare, places)):
            return
        called, checked = [], set()
        for i in places:
            if self.texts[i - 1] == "in" and i > 1 and self.tokens[i - 2].kind == "string":
                checked.add(self.tokens[i - 2].value)
            if self.texts[i + 1] not in (".", "?."):
                continue
            member, after = self.texts[i + 2], self.texts[i + 3]
            before = self.texts[i - 1]
            if after == "(" and before not in CHECKS_BEFORE - {"&&", "||", "??", "!"}:
                called.append((member, i + 2))
            elif (
                after in CHECKS_AFTER
                or before in CHECKS_BEFORE
                or after == "="
                or i in self.conditions
            ):
                checked.add(member)
        for member, i in called:
            self._record(replace(symbol, member=member), i, guarded or member in checked)

    def _ends_after(self, index: int) -> bool:
        """Whether the statement ends there: ``new A() as B`` or ``new A() ?? b`` is no A."""
        after = self.texts[index + 1]
        if after in ("", ";", ",", "}"):
            return True
        is_word = self.tokens[index + 1].kind == "name" and after not in CONTINUES
        return is_word and self.tokens.on_new_line(index + 1)

    def _may_declare(self, index: int) -> bool:
        if self.texts[index + 1] == ":" and self.texts[index - 1] in ("(", ",", *ACCESS):
            return True  # (name: Type), or a key of an object
        return self._declares(index)

    def _options(self, symbol: JsSymbol, start: int, guarded: bool) -> None:
        """Record the keys of objects that are written out in the arguments."""
        end = closing(self.tokens, start)
        position = 0
        index = start + 1
        while index < end:
            text = self.texts[index]
            is_whole = self.texts[index - 1] in ("(", ",")
            if text == ",":
                position += 1
            elif text in ("(", "[", "{"):
                last = closing(self.tokens, index)
                if text == "{" and is_whole and self.texts[last + 1] in (",", ")"):
                    names = {name for name, _, _ in names_in_braces(self.tokens, index)}
                    for name in sorted(names):
                        option = replace(symbol, keyword=name, position=position)
                        self._record(option, index, guarded)
                index = last
            index += 1

    def _is_element(self, index: int) -> bool:
        """Whether this is ``<name`` in JSX, and not ``Array<name>``."""
        if index < 1 or self.texts[index - 1] != "<":
            return False
        before = self.tokens[index - 2] if index > 1 else None
        return before is None or before.text == "return" or before.kind != "name"

    def _declares(self, index: int) -> bool:
        """Whether the name may stand for something else in a part of the file."""
        if self.texts[index - 1] in ("const", "let", "var", "function", "class", "catch"):
            return True
        if self.texts[index + 1] in ("=>", "=", "||=", "??=", "&&="):
            return True  # Also if it is only assigned again.
        # Inside parentheses that may be parameters: "(a, name) =>" or "f(name) {".
        if self.texts[index + 1] not in (",", ")", ":", "}", "]", "?"):
            return False
        depth = 0
        for position in range(index + 1, min(index + 400, len(self.tokens))):
            text = self.texts[position]
            if self.tokens[position].kind != "sign":
                continue
            if text in "([{":
                depth += 1
            elif text in ")]}":
                depth -= 1
                if depth < 0 and text == ")":
                    if self.texts[position + 1] == "=>":
                        return True
                    if self.texts[position + 1] not in ("{", ":"):
                        return False
                    opening = self.tokens.opening.get(position, 0)
                    return self.texts[opening - 1] not in ("if", "while", "for", "switch")
                if depth < 0 and self.texts[position + 1] in ("=", "of", "in"):
                    return True  # const { name } = ... or for (const [name] of ...)
            elif text == ";" and depth <= 0:
                return False
        return False
