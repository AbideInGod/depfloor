"""Split Ruby into tokens. Where that is not certain, the result says so."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_NESTED = 40  # code in strings in code
MAX_NAME = 300
PAIRS = {")": "(", "]": "[", "}": "{"}
CLOSERS = {"(": ")", "[": "]", "{": "}", "<": ">"}

SPACE = re.compile(r"(?:[ \t\r\f\v]|\\\r?\n)+")
NAME = re.compile(r"[A-Za-z_\x80-\U0010ffff][\w\x80-\U0010ffff]*")
NUMBER = re.compile(r"\d\w*(?:\.\d\w*)?(?:(?<=[eE])[+-]\d+)?")
VARIABLE = re.compile(r"@{1,2}[^\W\d]\w*|\$(?:\w+|-\w|[^\w\s])")
OPERATOR = re.compile(
    r"\*\*=|<=>|===|\.\.\.|<<=|>>=|&&=|\|\|=|&\.|\*\*|==|!=|>=|<=|&&|\|\||=~|!~|\.\.|::|"
    r"\+=|-=|\*=|/=|%=|&=|\|=|\^=|<<|>>|=>|->|[^\w\s]"
)
METHOD = re.compile(
    r"[A-Za-z_\x80-\U0010ffff][\w\x80-\U0010ffff]*(?:[?!](?![=~])|[?!](?===)|=(?![=~>]))?|"
    r"\[\]=?|<=>|===?|=~|![=~]?|\*\*|[+-]@?|~@?|<<|>>|<=|>=|[*/%<>&|^`]"
)
SYMBOL = re.compile(
    r":(?:@{0,2}|\$)[A-Za-z_\x80-\U0010ffff][\w\x80-\U0010ffff]*(?:[?!](?![=~])|=(?![=~>]))?|"
    r":(?:\[\]=?|<=>|===?|=~|![=~]?|\*\*|[+-]@?|~@?|<<|>>|<=|>=|[*/%<>&|^`])"
)
HEREDOC = re.compile(
    r"<<([~-]?)(?:([\"'`])([^\"'`\n]{1,100})\2|([A-Za-z_\x80-\U0010ffff][\w\x80-\U0010ffff]*))"
)
PERCENT = re.compile(r"%([wWiIqQrsx]?)([^\w\s])")
CHARACTER = re.compile(r"\?(?:\\(?:u\{[^}\n]{0,20}\}|u\w{4}|[CM]-.|.)|[^\s\\])(?!\w)")
IGNORED_LINE = re.compile(r"[ \t\r]*(?:#[^\n]*)?\n")
FOLLOWED = re.compile(r"(?:[ \t\r]*(?:#[^\n]*)?\n)*+[ \t]*(?:\.(?!\.)|&\.)")
BLOCK_COMMENT = re.compile(r"=begin\b(?:(?!\n=end\b).)*+\n=end\b[^\n]*", re.DOTALL)

KEYWORDS = {
    "alias", "and", "begin", "BEGIN", "break", "case", "class", "def", "do", "else", "elsif",
    "end", "END", "ensure", "false", "for", "if", "in", "module", "next", "nil", "not", "or",
    "redo", "rescue", "retry", "return", "self", "super", "then", "true", "undef", "unless",
    "until", "when", "while", "yield",
}  # fmt: skip
VALUES = {"end", "self", "true", "false", "nil", "super", "redo", "retry"}
# A value can follow, but an ``if`` belongs to what is before it.
MIDDLE = {"return", "break", "next", "yield"}
OPENERS = {"class", "module", "def", "begin", "case", "for"}
MODIFIERS = {"if", "unless", "while", "until"}


@dataclass(slots=True)
class Token:
    # key, name, const, label, method (after a dot or def), symbol, string, regex, variable,
    # number, sign or line
    kind: str
    text: str
    position: int
    begins: bool = False  # a value could start here
    dynamic: bool = False  # a string with code in it


@dataclass
class Tokens:
    items: list[Token] = field(default_factory=list)
    closing: dict[int, int] = field(default_factory=dict)  # from what opens to what closes
    reliable: bool = True

    def text(self, index: int) -> str:
        if 0 <= index < len(self.items) and self.items[index].kind not in ("string", "regex"):
            return self.items[index].text
        return ""

    def kind(self, index: int) -> str:
        return self.items[index].kind if 0 <= index < len(self.items) else ""

    def is_key(self, index: int, *words: str) -> bool:
        return self.kind(index) == "key" and self.items[index].text in words

    def is_sign(self, index: int, *signs: str) -> bool:
        return self.kind(index) == "sign" and self.items[index].text in signs

    def end(self, index: int) -> int:
        return self.closing.get(index, len(self.items))


class _UnclearError(Exception):
    pass


def tokenize(text: str) -> Tokens:
    lexer = _Lexer(text)
    try:
        lexer.read(0, 0)
        if lexer.heredocs:
            raise _UnclearError
        _match(lexer.found)
    except (_UnclearError, RecursionError):
        lexer.found.reliable = False
    return lexer.found


class _Lexer:
    def __init__(self, text: str) -> None:
        self.source = text
        self.found = Tokens()
        self.items = self.found.items
        self.heredocs: list[tuple[Token, str, bool, bool]] = []
        self.endings: dict[str, int] = {}  # where the next one is, by label; -1 for nowhere

    def _add(self, kind: str, text: str, position: int, begins: bool = False) -> Token:
        token = Token(kind, text[:MAX_NAME] if kind != "string" else text, position, begins)
        if kind not in ("string", "regex") and len(text) > MAX_NAME:
            raise _UnclearError
        self.items.append(token)
        return token

    def _before(self) -> tuple[bool, bool, bool]:
        """Whether a value may start, a modifier may not, and a command's argument may start."""
        if not self.items:
            return True, True, False
        last = self.items[-1]
        if last.kind == "key":
            if last.text in MIDDLE:
                return True, False, False
            return last.text not in VALUES, last.text not in VALUES, False
        if last.kind in ("name", "method"):
            return False, False, True
        if last.kind == "sign":
            begins = last.text not in (")", "]", "}")
            return begins, begins, False
        begins = last.kind in ("line", "label")
        # ``Given /a/ do``, but not ``A /b``.
        command = last.kind == "const" and (len(self.items) < 2 or self.items[-2].kind == "line")
        return begins, begins, command

    def read(self, position: int, nested: int) -> int:
        """Up to the end, or in a string up to the bracket that ends the code in it."""
        if nested > MAX_NESTED:
            raise _UnclearError
        text, size, depth = self.source, len(self.source), 0
        while position < size:
            spaces = SPACE.match(text, position)
            if spaces:
                position = spaces.end()
                if position >= size:
                    break
            char = text[position]
            at_line_start = position == 0 or text[position - 1] == "\n"
            if at_line_start and char == "=" and text.startswith("=begin", position):
                comment = BLOCK_COMMENT.match(text, position)
                if not comment:
                    raise _UnclearError
                position = comment.end()
                continue
            if at_line_start and re.compile(r"__END__\r?(?:\n|\Z)").match(text, position):
                if nested:
                    raise _UnclearError
                return size
            if char == "#":
                newline = text.find("\n", position)
                position = size if newline < 0 else newline
                continue
            if char == "\n":
                position = self._line(position, nested)
                continue
            if char == "}" and nested and not depth:
                return position + 1
            if char in "{}":
                depth += 1 if char == "{" else -1
            position = self._token(position, char, bool(spaces), nested)
        if nested:
            raise _UnclearError
        return position

    def _line(self, position: int, nested: int) -> int:
        start, position = position, position + 1
        if self.heredocs:
            pending, self.heredocs = self.heredocs, []
            for heredoc in pending:
                position = self._body(position, *heredoc, nested)
        # A line that starts with a dot continues the one before.
        if (
            self.items
            and self.items[-1].kind != "line"
            and not FOLLOWED.match(self.source, position)
        ):
            last = self.items[-1]
            continues = last.kind == "sign" and last.text in (",", ".", "&.", "&&", "||", "=", "::")
            if not continues:
                self._add("line", "\n", start)
        return position

    def _body(
        self, position: int, token: Token, label: str, indented: bool, raw: bool, nested: int
    ) -> int:
        text = self.source
        ending = re.compile(
            rf"^{'[ \t]*' if indented else ''}{re.escape(label)}\r?$", re.MULTILINE
        ).search(text, position)
        if not ending:
            raise _UnclearError
        token.text = text[position : ending.start()]
        if not raw:
            self._code(position, ending.start(), token, nested)
        return ending.end()

    def _code(self, position: int, end: int, token: Token, nested: int) -> None:
        """Read the code in the text of a heredoc."""
        piece = re.compile(r"\\.|#\{", re.DOTALL)
        while (match := piece.search(self.source, position, end)) is not None:
            position = match.end()
            if match[0] == "#{":
                token.dynamic = True
                position = self._inside(position, nested)
                if position > end:
                    raise _UnclearError

    def _inside(self, position: int, nested: int) -> int:
        self._add("sign", "(", position - 1)
        heredocs, self.heredocs = self.heredocs, []
        position = self.read(position, nested + 1)
        if self.heredocs:
            raise _UnclearError
        self.heredocs = heredocs
        self._add("sign", ")", position - 1)
        return position

    def _quoted(
        self, position: int, opening: str, closing: str, raw: bool, token: Token, nested: int
    ) -> int:
        """``position`` is after the opening quote. Returns where the string ends."""
        stops = {re.escape(closing), re.escape(opening)}
        piece = re.compile(rf"\\.|{'' if raw else '#\\{|'}{'|'.join(sorted(stops))}", re.DOTALL)
        depth, start = 0, position
        while (match := piece.search(self.source, position)) is not None:
            position = match.end()
            if match[0] == "#{" and not raw:
                token.dynamic = True
                position = self._inside(position, nested)
            elif match[0] == closing:
                if not depth:
                    token.text = self.source[start : match.start()]
                    return position
                depth -= 1
            elif match[0] == opening:
                depth += 1
        raise _UnclearError

    def _string(
        self, start: int, position: int, opening: str, raw: bool, nested: int, kind: str = "string"
    ) -> int:
        token = self._add(kind, "", start)
        count = len(self.items)
        position = self._quoted(
            position, opening, CLOSERS.get(opening, opening), raw, token, nested
        )
        if kind == "regex":
            flags = re.compile(r"[a-z]*").match(self.source, position)
            position = flags.end() if flags else position
        elif (
            opening in "\"'"
            and self.source.startswith(":", position)
            and not self.source.startswith("::", position)
            and self.items[count - 2 : count - 1]
            and (self.items[count - 2].text in ("{", ",", "(", "\n"))
        ):
            self._add("label", "", position)  # "a": 1
            return position + 1
        if len(self.items) > count and self.items[-1].text != ")":
            raise _UnclearError
        return position

    def _token(self, position: int, char: str, spaced: bool, nested: int) -> int:
        text, items = self.source, self.items
        begins, may_open, command = self._before()
        last = items[-1] if items else None
        before = items[-2] if len(items) > 1 else None
        following = text[position + 1 : position + 2]
        # An argument without parentheses: ``puts /a/``, but not ``a / b`` or ``a/b``.
        starts = begins or (command and spaced and following not in (" ", "\t", "\n", "=", ""))
        after_dot = last is not None and last.kind == "sign" and last.text in (".", "&.")
        after_def = last is not None and last.kind == "key" and last.text == "def"
        if after_dot and before and last and before.kind in ("key", "const", "name", "method"):
            third = items[-3] if len(items) > 2 else None
            after_def = bool(third and third.kind == "key" and third.text == "def")
        named = any(t and t.kind == "key" and t.text in ("alias", "undef") for t in (last,)) or (
            before is not None
            and before.kind == "key"
            and before.text == "alias"
            and last is not None
            and last.kind != "line"
        )
        if after_def or (named and char != ":" and char != "$"):
            match = METHOD.match(text, position)
            if match:
                word, end = match[0], match.end()
                # def self.a, def A.b
                if after_def and not after_dot and text.startswith(".", len(word) + position):
                    kind = "const" if word[0].isupper() else "key" if word == "self" else "name"
                    self._add(kind, word, position)
                    return end
                if (
                    word[-1] == "="
                    and word[0].isalpha()
                    and not re.match(r"[(\s]", text[end : end + 1])
                ):
                    word, end = word[:-1], end - 1
                self._add("method", word, position)
                return end
        if after_dot:
            match = METHOD.match(text, position)
            if match and char != "(":
                word = match[0]
                word = word[:-1] if word[-1] == "=" and NAME.match(word) else word
                self._add("method", word, position)
                return position + len(word)
        match = NAME.match(text, position)
        if match:
            return self._name(match, begins, may_open)
        if char.isdigit():
            match = NUMBER.match(text, position)
            self._add("number", match[0][:MAX_NAME] if match else char, position)
            return match.end() if match else position + 1
        if char in "@$":
            match = VARIABLE.match(text, position)
            if not match:
                raise _UnclearError
            self._add("variable", match[0], position)
            return match.end()
        if char in '"`':
            return self._string(position, position + 1, char, False, nested)
        if char == "'":
            return self._string(position, position + 1, char, True, nested)
        if char == ":" and following != ":":
            if following in ('"', "'") and (begins or spaced or not last):
                return self._string(position, position + 2, following, following == "'", nested)
            match = SYMBOL.match(text, position)
            if match:
                self._add("symbol", match[0][1:], position)
                return match.end()
        if char == "/" and starts:
            return self._string(position, position + 1, "/", False, nested, "regex")
        if char == "%" and starts and (match := PERCENT.match(text, position)):
            kind = "regex" if match[1] == "r" else "string"
            raw = match[1] in ("w", "i", "q", "s")
            return self._string(position, match.end(), match[2], raw, nested, kind)
        if char == "?" and starts and (match := CHARACTER.match(text, position)):
            self._add("string", match[0][1:], position)
            return match.end()
        if char == "<" and not (last and last.kind == "key" and last.text == "class"):
            match = HEREDOC.match(text, position)
            if match and (starts or (match[1] and (match[2] or match[4].isupper()))):
                label = match[3] or match[4]
                known = self.endings.get(label, 0)
                if 0 <= known < match.end():
                    ending = re.compile(rf"^[ \t]*{re.escape(label)}\r?$", re.MULTILINE)
                    found = ending.search(text, match.end())
                    known = self.endings[label] = found.start() if found else -1
                if known >= 0:
                    token = self._add("string", "", position)
                    self.heredocs.append((token, label, bool(match[1]), match[2] == "'"))
                    return match.end()
        match = OPERATOR.match(text, position)
        if not match:
            raise _UnclearError
        sign = ";" if match[0] == ";" else match[0]
        self._add("line" if sign == ";" else "sign", sign, position, begins)
        return match.end()

    def _name(self, match: re.Match[str], begins: bool, may_open: bool) -> int:
        text, word, end = self.source, match[0], match.end()
        last = self.items[-1] if self.items else None
        if end < len(text) and text[end] in "?!" and text[end + 1 : end + 2] not in ("=", "~"):
            # ``a ?b`` has a space; ``a?b:c`` is not worth the trouble.
            word, end = word + text[end], end + 1
        elif text.startswith(("?==", "!==", "?=~", "?=>"), end):
            word, end = word + text[end], end + 1
        is_label = text.startswith(":", end) and not text.startswith("::", end)
        if is_label and not (last and last.kind == "sign" and last.text == "?"):
            self._add("label", word, match.start(), begins)
            return end + 1
        if last and last.kind == "sign" and last.text == "::" and not word[0].isupper():
            self._add("method", word, match.start())
        elif word in KEYWORDS:
            self._add("key", word, match.start(), may_open)
        else:
            is_const = word[0].isupper() and word[-1] not in "?!"
            self._add("const" if is_const else "name", word, match.start(), begins)
        return end


def _match(found: Tokens) -> None:
    """Find the ``end`` of everything, and give up if anything is left over."""
    stack: list[int] = []
    waiting: set[int] = set()  # loops whose ``do`` does not need an ``end`` of its own
    for index, token in enumerate(found.items):
        if token.kind == "sign":
            if token.text in ("(", "[", "{"):
                stack.append(index)
            elif token.text in PAIRS:
                if not stack or found.items[stack[-1]].text != PAIRS[token.text]:
                    raise _UnclearError
                found.closing[stack.pop()] = index
        elif token.kind == "key":
            word = token.text
            if word == "end":
                if not stack or found.items[stack[-1]].kind != "key":
                    raise _UnclearError
                found.closing[stack.pop()] = index
            elif word == "do":
                if stack and stack[-1] in waiting:
                    waiting.discard(stack[-1])
                else:
                    stack.append(index)
            elif word in OPENERS or (word in MODIFIERS and token.begins):
                if word == "def" and _is_endless(found, index):
                    continue
                stack.append(index)
                if word in ("while", "until", "for"):
                    waiting.add(index)
        elif token.kind == "line" and stack:
            waiting.discard(stack[-1])
    if stack:
        raise _UnclearError


def _is_endless(found: Tokens, index: int) -> bool:
    """``def a(b) = c``"""
    index += 1
    while found.kind(index) != "method":
        if found.kind(index) not in ("key", "const", "name", "sign", "variable"):
            raise _UnclearError
        index += 1
    index += 1
    if found.is_sign(index, "("):
        depth = 0
        while index < len(found.items):
            if found.items[index].kind == "sign":
                depth += {"(": 1, ")": -1}.get(found.items[index].text, 0)
            index += 1
            if not depth:
                break
    return found.is_sign(index, "=")
