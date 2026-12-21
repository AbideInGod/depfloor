"""Find what a CommonJS module exports.

Any code can add to the exports, so what is found here is right but may not be all. Only
a list that a bundler wrote for others to read is ``complete``.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field

from .tokens import Tokens, closing, names_in_braces

MAX_OBJECTS = 20
STAR_HELPERS = {"__exportStar", "__export", "__reExport", "_exportStar", "_export_star"}


@dataclass
class CommonJs:
    names: set[str] = field(default_factory=set)
    stars: list[str] = field(default_factory=list)  # modules whose exports are passed on
    complete: bool = False


def read_commonjs(tokens: Tokens, bundled: bool) -> CommonJs:
    return _Reader(tokens, bundled).found


class _Reader:
    def __init__(self, tokens: Tokens, bundled: bool) -> None:
        self.tokens = tokens
        self.texts = [t.text for t in tokens] + [""] * 12
        self.bundled = bundled
        self.found = CommonJs()
        self.objects: set[str] = set()  # variables that become the exports
        self.exports = [i for i, text in enumerate(self.texts) if text == "exports"]
        self.required = self._required_modules()
        self.flagged = self._flagged()
        self._run()
        done: set[str] = set()
        while todo := self.objects - done:
            if len(self.objects) > MAX_OBJECTS:
                return
            done |= todo
            for name in sorted(todo):
                self._object(name)

    def _matches(self, index: int, *expected: str) -> bool:
        return self.texts[index : index + len(expected)] == list(expected)

    def _string(self, index: int) -> str | None:
        if index < len(self.tokens) and self.tokens[index].kind == "string":
            return self.tokens[index].value
        return None

    def _required(self, index: int) -> str | None:
        """The module in ``require("x")``, which may be wrapped in helper functions."""
        for _ in range(4):
            if self._matches(index, "require", "("):
                return self._string(index + 2)
            # helper(require("x")) or tslib.__importStar(require("x"))
            while self._matches(index + 1, "."):
                index += 2
            if not self._matches(index + 1, "("):
                return None
            index += 2
        return None

    def _required_modules(self) -> dict[str, str]:
        found = {}
        for index, token in enumerate(self.tokens):
            if token.kind == "name" and self._matches(index + 1, "="):
                module = self._required(index + 2)
                if module:
                    found[token.text] = module
        return found

    def _flagged(self) -> set[int]:
        """The tokens in ``if (enableSomething) { ... }``, which may never run."""
        found: set[int] = set()
        index = 0
        while index < len(self.tokens):
            if self._matches(index, "if", "("):
                name = index + 2 + (self.texts[index + 2] == "!")
                if self._matches(name + 1, ")", "{") and self.tokens[name].kind == "name":
                    end = closing(self.tokens, name + 2)
                    found.update(range(name + 2, end))
                    index = end
            index += 1
        return found

    def _add(self, name: str, index: int) -> None:
        if index not in self.flagged:
            self.found.names.add(name)

    def _run(self) -> None:
        depth = 0
        index = -1
        while (index := index + 1) < len(self.tokens):
            token = self.tokens[index]
            if token.kind == "sign":
                depth += (token.text in "([{") - (token.text in ")]}")
                continue
            if token.kind != "name":
                continue
            if self._matches(index, "module", ".", "exports", "=") and (
                self.texts[max(0, index - 3) : index] == ["0", "&&", "("]
            ):
                # esbuild lists the names like this for others to read.
                self.found.complete = self._literal(index + 4) and self.tokens.reliable
                index = closing(self.tokens, index - 1)
                depth -= 1
                continue
            if self.bundled and depth:
                continue
            skip = self._helper(index)
            if skip:
                index = skip
            elif token.text in ("exports", "module") and self.texts[index - 1] not in (".", "?."):
                index = self._use(index)

    def _helper(self, index: int) -> int:
        """The last token of a known piece of code that passes on names, or 0."""
        text = self.texts[index]
        if text == "Object" and self._matches(index + 1, ".", "keys", "("):
            # Object.keys(_x).forEach(function (key) { ... exports[key] = _x[key] ... })
            module = self.required.get(self.texts[index + 4])
            if self._matches(index + 5, ")", ".", "forEach", "("):
                end = closing(self.tokens, index + 8)
                position = bisect_left(self.exports, index)
                if module and self.exports[position : position + 1] < [end]:
                    self.found.stars.append(module)
                    return end
        if text in STAR_HELPERS:
            if self._matches(index + 1, "("):
                if self.texts[index - 1] == "function":  # function __export(m) { ... }
                    return closing(self.tokens, closing(self.tokens, index + 1) + 1)
                end = closing(self.tokens, index + 1)
                module = self._required(index + 2) or self.required.get(self.texts[index + 2])
                if module:
                    self.found.stars.append(module)
                    return end
            elif self._matches(index + 1, "="):  # var __exportStar = ... function ...;
                end = index + 2
                while end < len(self.tokens) and self.texts[end] != ";":
                    end = closing(self.tokens, end) if self.texts[end] in ("(", "{", "[") else end
                    end += 1
                return end
        return 0

    def _use(self, index: int) -> int:
        """Understand one use of ``exports`` or ``module``, and return its last token."""
        before = self.texts[index - 1] if index else ""
        if before == "typeof":
            return index
        end = index
        if self.texts[index] == "module":
            if not self._matches(index + 1, ".", "exports"):
                return index
            end = index + 2
        after = self.texts[end + 1]
        if after == ".":
            if self._matches(end + 3, "="):
                self._add(self.texts[end + 2], end)
            return end + 2
        name = self._string(end + 2)
        if after == "[" and name and self._matches(end + 3, "]"):
            if self._matches(end + 4, "="):
                self.found.names.add(name)
            return end + 3
        if after == "=":
            return self._assigned(end + 2)
        if self._matches(index - 3, "Object", ".", "defineProperty") or (
            before == "(" and self.texts[index - 2] in ("defineProperty", "_export", "__defProp")
        ):
            if after == "," and name:
                self.found.names.add(name)
        elif self._matches(index - 4, "Object", ".", "assign", "(") and after == ",":
            module = self._required(end + 2) or self.required.get(self.texts[end + 2])
            if module:
                self.found.stars.append(module)
        return end

    def _assigned(self, index: int) -> int:
        """Understand the value of ``module.exports = value``."""
        if index >= len(self.tokens):
            return index
        text = self.texts[index]
        if text == "module" or text == "exports":
            return index - 1  # exports = module.exports = value
        if text == "{":
            self._literal(index)
            return closing(self.tokens, index)
        if text in ("void", "null", "undefined"):
            return index
        if self._matches(index, "process", ".", "env", ".", "NODE_ENV"):
            # process.env.NODE_ENV === "production" ? require("a") : require("b")
            middle = index + 7
            first, second = self._required(middle + 1), self._required(middle + 6)
            if self._matches(middle, "?", "require") and first and second:
                self.found.stars += [first, second]
                return middle + 9
        module = self._required(index) if self._matches(index, "require") else None
        after = self.texts[index + 4]
        if module and after not in (".", "(", "["):
            self.found.stars.append(module)
            return index + 3
        ends = self.texts[index + 1] in (";", "", "}", ",") or self._new_line(index + 1)
        if ends and self.tokens[index].kind == "name":
            self.objects.add(text)
        return index

    def _new_line(self, index: int) -> bool:
        """Whether a statement starts here, though nothing ends the one before."""
        return index < len(self.tokens) and self.texts[index] in (
            "module", "exports", "Object", "function", "class", "var", "let", "const", "if",
        )  # fmt: skip

    def _literal(self, index: int) -> bool:
        """Read the keys of an object. Returns whether they could all be read."""
        if self.texts[index] != "{":
            return False
        end = closing(self.tokens, index)
        self.found.names.update(name for name, _, _ in names_in_braces(self.tokens, index))
        complete = True
        position = index + 1
        while position < end:
            if self.texts[position] == "...":
                name = self.texts[position + 1]
                module = self._required(position + 1) or self.required.get(name)
                if module:
                    self.found.stars.append(module)
                else:
                    complete = False
            elif self.texts[position] == "[" and self.texts[position - 1] in ("{", ","):
                complete = False  # A computed key.
            if self.texts[position] in ("(", "[", "{"):
                position = closing(self.tokens, position)
            position += 1
        return complete

    def _aliases(self, index: int) -> set[str]:
        """The variables that the value of another one may be, as in ``(b && c) || a``."""
        if self._matches(index, "Object", ".", "freeze", "(", "{", "default", ":"):
            is_all = self._matches(index + 8, "}", ")", ";")
            return {self.texts[index + 7]} if is_all else set()
        found: set[str] = set()
        for position in range(index, min(index + 20, len(self.tokens))):
            text, after = self.texts[position], self.texts[position + 1]
            if text == ";":
                return found
            if self.tokens[position].kind == "name":
                if after not in (".", "||", "&&", ")", ";"):
                    return set()
                if after != "&&" and self.texts[position - 1] != ".":
                    found.add(text)
                elif self.texts[position - 1] == "." and text != "default":
                    return set()
            elif text not in (".", "||", "&&", "(", ")"):
                return set()
        return set()

    def _object(self, name: str) -> None:
        """Find the members of a variable that is exported as a whole."""
        if name in self.required:
            self.found.stars.append(self.required[name])
        declared = sum(
            self.texts[i] in ("const", "var", "let", "function") and self.texts[i + 1] == name
            for i in range(len(self.tokens))
        )
        if declared != 1:
            return  # It may stand for different things.
        for index in range(len(self.tokens)):
            if self.texts[index] != name or self.texts[index - 1] in (".", "?."):
                continue
            if self._matches(index + 1, ".") and self._matches(index + 3, "="):
                self._add(self.texts[index + 2], index)
            elif self.texts[index - 1] in ("const", "var", "let") and self._matches(index + 1, "="):
                if self.texts[index + 2] == "{":
                    self._literal(index + 2)
                else:
                    self.objects |= self._aliases(index + 2)
