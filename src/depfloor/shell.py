"""Does a Bash script need a newer Bash than it may get?

macOS still has Bash 3.2 from 2007, as newer ones have another licence. The versions are those
in the file CHANGES of Bash.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from pathlib import Path

from .api import Symbol
from .check import Finding, Result
from .files import line_and_column, line_starts, read_source
from .metadata import ProjectError
from .usage import Usage

MAX_FILE = 1024 * 1024
MAX_FILES = 10_000
NEWEST = "5.3"
OLDEST = "3.2"
SUFFIXES = (".sh", ".bash", ".bats")
NOT_CODE = {"node_modules", "vendor", "third_party", "venv", "dist", "build", "target"}
SHEBANG = re.compile(r"#![ \t]*(\S+)(?:[ \t]+(?:-\S+[ \t]+)*(\S+))?")
SAID = re.compile(
    r"^[ \t]*#[ \t]*depfloor:[ \t]*bash[ \t]*>=[ \t]*(\d{1,3})\.(\d{1,3})\b", re.MULTILINE
)
IGNORE = re.compile(r"\bdepfloor:[ \t]*ignore\b")
# What begins or ends something, or cannot because of what is before it.
TOKEN = re.compile(r"\\.|\$\(|\$\{|[\"'`(){}]|(?<![^\s;|&(])#[^\n]*", re.DOTALL)
SINGLE = re.compile(r"[^']*'?")
ESCAPED = re.compile(r"(?:[^'\\]|\\.)*+'?", re.DOTALL)  # $'...'
HERE = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(?:\"([^\"\n]+)\"|'([^'\n]+)'|\\?([^\s\"'<>;|&()`$\\]+))")
START = r"(?:^|(?<=[;&|({!`])|(?<=\bthen)|(?<=\bdo)|(?<=\belse))[ \t]*"
DECLARE = rf"{START}(?:declare|typeset|local)(?:[ \t]+-[a-zA-Z]+)*[ \t]+-[a-zA-Z]*"
VARIABLE = r"\$\{!?\w+(?:\[[^\]\n]{0,200}\])?"
SURE = r"(?![^\n]*(?:\|\||2>|&>))"  # an older Bash may refuse it, and that is all right
# What is new, and since when.
NEW: list[tuple[str, str, str]] = [
    ("4.0", "declare -A", DECLARE + r"A"),
    ("4.0", "mapfile", START + r"mapfile\b"),
    ("4.0", "readarray", START + r"readarray\b"),
    ("4.0", "coproc", START + r"coproc\b"),
    ("4.0", "${name^}", VARIABLE + r"\^"),
    ("4.0", "${name,}", VARIABLE + r","),
    ("4.0", "|&", r"(?<![|&<>])\|&(?![&|])"),
    ("4.0", "&>>", r"(?<!&)&>>"),
    ("4.0", ";;&", r";;&"),
    ("4.0", ";&", r"(?<![;\w]);&(?=\s|$)"),
    ("4.0", "shopt -s globstar", START + r"shopt[ \t]+-s[ \t][^\n;|&]*\bglobstar\b" + SURE),
    ("4.0", "BASHPID", r"\$\{?BASHPID\b(?!:?[-+?=])"),
    ("4.1", "{name}>", r"(?:^|(?<=\s))\{[A-Za-z_]\w*\}(?:[<>])"),
    ("4.2", "declare -g", DECLARE + r"g"),
    ("4.2", "[[ -v", r"\[\[[ \t]+(?:![ \t]+)?-v[ \t]"),
    ("4.2", "printf %()T", rf"{START}printf\b[^\n]{0, 300}?%-?\d{0, 9}\([^)\n]*\)T"),
    ("4.2", "shopt -s lastpipe", START + r"shopt[ \t]+-s[ \t][^\n;|&]*\blastpipe\b" + SURE),
    ("4.2", "${name:0:-1}", VARIABLE + r":[^:}\n?=+-][^:}\n]*:[ \t]*-\d"),
    ("4.3", "declare -n", DECLARE + r"n"),
    ("4.3", "wait -n", START + r"wait[ \t]+-n\b"),
    ("4.4", "${name@Q}", VARIABLE + r"@[QEPAa]\}"),
    ("4.4", "mapfile -d", START + r"(?:mapfile|readarray)[ \t]+(?:-t[ \t]+)?-[t]?d\b"),
    ("4.4", "local -", START + r"local[ \t]+-(?=[ \t]*(?:;|$))"),
    (
        "4.4",
        "shopt -s inherit_errexit",
        START + r"shopt[ \t]+-s[ \t][^\n;|&]*\binherit_errexit\b" + SURE,
    ),
    ("5.0", "EPOCHSECONDS", r"\$\{?EPOCHSECONDS\b(?!:?[-+?=])"),
    ("5.0", "EPOCHREALTIME", r"\$\{?EPOCHREALTIME\b(?!:?[-+?=])"),
    ("5.0", "wait -f", START + r"wait[ \t]+-f\b"),
    ("5.1", "SRANDOM", r"\$\{?SRANDOM\b(?!:?[-+?=])"),
    ("5.1", "${name@U}", VARIABLE + r"@[UuLK]\}"),
    ("5.1", "wait -p", START + r"wait[ \t]+(?:-n[ \t]+)?-[n]?p\b"),
    ("5.2", "${name@k}", VARIABLE + r"@k\}"),
    ("5.3", "${ command; }", r"\$\{[ \t\n|]"),
    ("5.3", "GLOBSORT", r"\$?\bGLOBSORT="),
    ("5.3", "BASH_MONOSECONDS", r"\$\{?BASH_MONOSECONDS\b(?!:?[-+?=])"),
]
FEATURES = [(since, name, re.compile(pattern, re.MULTILINE)) for since, name, pattern in NEW]
ASKED = re.compile(
    r"BASH_VERSINFO(?:\[0\])?\}?[\"']?[ \t]*"
    r"(?P<sign><=?|>=?|-lt|-le|-ge|-gt)[ \t]*[\"']?(?P<n>\d{1,3})\b"
)


def find_scripts(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    found: list[Path] = []
    waiting = [root]
    while waiting and len(found) < MAX_FILES:
        try:
            inside = sorted(waiting.pop().iterdir())
        except OSError:
            continue
        for path in inside:
            if path.is_symlink() or path.is_junction() or path.is_fifo():
                continue
            if path.is_dir():
                if not path.name.startswith(".") and path.name not in NOT_CODE:
                    waiting.append(path)
            elif path.suffix in SUFFIXES or (not path.suffix and _is_for_bash(path)):
                found.append(path)
    return sorted(found)


def _is_for_bash(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            first = handle.read(200).split(b"\n")[0]
    except OSError:
        return False
    return bool(re.match(rb"#![^\n]*\bbash\b", first))


def _spaces(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _without_documents(text: str) -> str:
    """Without what follows ``<<END``, up to a line that only says END."""
    lines = text.split("\n")
    places: dict[str, list[int]] = {}
    for number, line in enumerate(lines):
        places.setdefault(line.strip("\t "), []).append(number)
    number = 0
    while number < len(lines):
        last = number
        for match in HERE.finditer(lines[number]):
            ends = places.get(match[1] or match[2] or match[3], [])
            after = bisect_right(ends, last)
            if after < len(ends):  # Or else it is something else, such as a shift of bits.
                for inner in range(last + 1, ends[after] + 1):
                    lines[inner] = " " * len(lines[inner])
                last = ends[after]
        number = last + 1
    return "\n".join(lines)


def read_code(text: str) -> tuple[str, str] | None:
    """The code without comments and what is in single quotes, and the same without other texts.

    None if the quotes in it cannot be followed.
    """
    both: list[str] = []
    plain: list[str] = []
    waiting: list[str] = []  # what has begun: a quote, a bracket, or # for ${ in quotes
    place = 0

    def add(end: int, in_both: bool = True) -> None:
        nonlocal place
        part = text[place:end]
        both.append(part if in_both else _spaces(part))
        is_text = bool(waiting) and waiting[-1] in ('"', "#")
        plain.append(part if in_both and not is_text else _spaces(part))
        place = end

    while match := TOKEN.search(text, place):
        piece, top = match[0], waiting[-1] if waiting else ""
        add(match.start())
        in_text = top in ('"', "#")
        if piece[0] == "\\":
            add(match.end(), False)
        elif piece[0] == "#":
            if in_text or top == "{":
                add(match.start() + 1)
            else:
                add(match.end(), False)
        elif piece == "'":
            if in_text:
                add(match.end())
            else:
                is_escaped = text[match.start() - 1 : match.start()] == "$"
                rest = (ESCAPED if is_escaped else SINGLE).match(text, match.end())
                add(rest.end() if rest else len(text), False)
        elif piece in ('"', "`"):
            if top == piece:
                add(match.end())
                waiting.pop()
            else:
                waiting.append(piece)
                add(match.end())
        elif piece in ("$(", "("):
            if piece == "(" and in_text:
                add(match.end())
            else:
                waiting.append("(")
                add(match.end())
        elif piece == "${":
            waiting.append("#" if in_text else "{")
            add(match.end())
        elif (piece == ")" and top == "(") or (piece == "}" and top in ("{", "#")):
            waiting.pop()
            add(match.end())
        else:
            add(match.end())
    add(len(text))
    return ("".join(both), "".join(plain)) if not waiting else None


def declared(text: str, code: str, suffix: str) -> tuple[str, str] | str:
    """The oldest Bash that the script may get and what says so, or why that is not known."""
    if said := SAID.search(text):
        return f"{int(said[1])}.{int(said[2])}", f"bash >= {said[1]}.{said[2]}"
    shebang = SHEBANG.match(text)
    shown = f"bash >= {OLDEST}"
    if shebang:
        program = shebang[1].rpartition("/")[2]
        if program == "env":
            program = (shebang[2] or "").rpartition("/")[2]
        if program not in ("bash", "bats"):
            return f"it is for {program or 'another program'}, not for Bash"
        shown = shebang[0].strip()
    elif suffix == ".sh":
        return "it does not say which shell it is for"
    if "BASH_VERSINFO" in code or "BASH_VERSION" in code:
        asked = ASKED.search(code)
        # With the minor version, it is too much to follow.
        if not asked or re.search(r"BASH_VERSINFO\[[1-9@*]", code):
            return "it asks for the version of Bash itself"
        number = int(asked["n"]) + (asked["sign"] in ("<=", "-le", ">", "-gt"))
        return f"{number}.0", f"bash >= {number}.0"
    return OLDEST, shown


def _uses(code: str, plain: str) -> Iterator[tuple[str, str, int]]:
    """Variables also work in quotes, but nothing else does."""
    # A script can have a function that does the same as a newer command.
    own = set(re.findall(r"(?:^|[;&|{ \t])(\w+)[ \t]*\([ \t]*\)", plain, re.MULTILINE))
    own |= set(re.findall(r"\bfunction[ \t]+(\w+)", plain))
    # What follows =~ is a regular expression.
    plain = re.sub(r"(?<==~)[ \t]+[^\s]+", lambda m: _spaces(m[0]), plain)
    for since, name, pattern in FEATURES:
        if name.split()[0] in own:
            continue
        for match in pattern.finditer(code if pattern.pattern.startswith(r"\$") else plain):
            yield since, name, match.start() + len(match[0]) - len(match[0].lstrip())


def _number(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def check(root: Path) -> Result:
    scripts = find_scripts(root)
    if not scripts:
        raise ProjectError("no .sh or .bash files found")
    result = Result()
    findings: dict[tuple[str, str], Finding] = {}
    base = root if root.is_dir() else root.parent
    for path in scripts:
        name = path.relative_to(base).as_posix()
        try:
            text = read_source(path, MAX_FILE).decode("utf-8", "replace").replace("\r\n", "\n")
        except OSError as exc:
            result.unparsed.append((path, str(exc)))
            continue
        both = read_code(_without_documents(text))
        found = declared(text, both[0] if both else "", path.suffix)
        if isinstance(found, str):
            result.skipped.append((name, found))
            continue
        if both is None:
            result.skipped.append((name, "its quotes and brackets cannot be followed"))
            continue
        floor, shown = found
        result.checked.append((name, floor, NEWEST))
        starts = line_starts(text)
        ignored = {
            number
            for number, line in enumerate(text.split("\n"), 1)
            if (said := IGNORE.search(line)) and "#" in line[: said.start()]
        }
        for since, feature, position in _uses(*both):
            if _number(since) <= _number(floor):
                continue
            line, column = line_and_column(starts, position)
            if line in ignored:
                continue
            symbol = Symbol((feature,))
            finding = findings.setdefault(
                (floor, feature),
                Finding("Bash", shown, symbol, "too-new", floor, NEWEST, since, [], since),
            )
            finding.usages.append(Usage(symbol, path, line, column))
    result.findings = sorted(findings.values(), key=lambda f: _number(str(f.boundary)))
    return result
