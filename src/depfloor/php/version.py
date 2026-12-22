"""Versions and constraints as Composer understands them."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import total_ordering

STABILITIES = ("dev", "alpha", "beta", "rc", "", "patch")
STABLE = STABILITIES.index("")
SUFFIX = r"(?:[._-]?(dev|alpha|a|beta|b|rc|stable|patch|pl|p)[.-]?(\d{0,9}))?"
MAX_CONDITIONS = 200  # in one constraint
VERSION = re.compile(rf"v?(\d{{1,15}}(?:\.\d{{1,15}}){{0,3}}){SUFFIX}(?:\+[\w.-]+)?", re.IGNORECASE)
WILDCARD = re.compile(r"v?(\d{1,15}(?:\.\d{1,15}){0,2})(?:\.[*xX])+")
FLAG = re.compile(r"@(dev|alpha|beta|rc|stable)$", re.IGNORECASE)
SPELLED = {"a": "alpha", "b": "beta", "pl": "patch", "p": "patch", "stable": ""}

Release = tuple[int, int, int, int]


@total_ordering
@dataclass(frozen=True)
class PhpVersion:
    release: Release
    stability: int = STABLE  # position in STABILITIES
    number: int = 0
    text: str = field(default="", compare=False)

    @classmethod
    def parse(cls, text: str) -> PhpVersion:
        """Raises ``ValueError`` for branches and anything else that is not a version."""
        match = VERSION.fullmatch(text)
        if not match:
            raise ValueError(f"invalid version {text!r}")
        numbers = [int(part) for part in match[1].split(".")] + [0, 0, 0]
        word = (match[2] or "").lower()
        return cls(
            (numbers[0], numbers[1], numbers[2], numbers[3]),
            STABILITIES.index(SPELLED.get(word, word)),
            int(match[3] or 0),
            text.removeprefix("v"),
        )

    def __lt__(self, other: PhpVersion) -> bool:
        mine = self.release, self.stability, self.number
        return mine < (other.release, other.stability, other.number)

    def __str__(self) -> str:
        if self.text:
            return self.text
        numbers = self.release if self.release[3] else self.release[:3]
        suffix = STABILITIES[self.stability]
        shown = ".".join(map(str, numbers))
        return f"{shown}-{suffix}{self.number or ''}" if suffix else shown


@dataclass(frozen=True)
class Condition:
    operator: str
    version: PhpVersion

    def allows(self, version: PhpVersion) -> bool:
        match self.operator:
            case ">=":
                return version >= self.version
            case ">":
                return version > self.version
            case "<":
                return version < self.version
            case "<=":
                return version <= self.version
            case "!=":
                return version != self.version
        return version == self.version


@dataclass(frozen=True)
class Constraint:
    """Alternatives, each a list of conditions that must all hold."""

    text: str
    alternatives: list[list[Condition]] = field(hash=False)
    stability: int = STABLE  # the least stable releases that it asks for

    @classmethod
    def parse(cls, text: str) -> Constraint:
        """Raises ``ValueError`` for branches and other things that are not ranges."""
        parts = [part.strip() for part in re.split(r"\|\|?", text)]
        found = [_alternative(part) for part in parts[: MAX_CONDITIONS + 1]]
        if sum(len(conditions) for conditions, _ in found) > MAX_CONDITIONS:
            raise ValueError("too many conditions")
        return cls(text, [c for c, _ in found], min(s for _, s in found))

    @property
    def has_floor(self) -> bool:
        return all(
            any(c.operator in (">", ">=", "=") and any(c.version.release) for c in part)
            for part in self.alternatives
        )

    def allows(self, version: PhpVersion) -> bool:
        return version.stability >= self.stability and self.matches(version)

    def matches(self, version: PhpVersion) -> bool:
        """The same, but whatever its stability."""
        return any(all(c.allows(version) for c in part) for part in self.alternatives)

    def overlaps(self, other: Constraint) -> bool:
        """Whether some version fits both."""
        bounds = [c.version for r in (self, other) for part in r.alternatives for c in part]
        probes = [PhpVersion((0, 0, 0, 0)), *bounds]
        for major, minor, patch, build in [b.release for b in bounds]:
            probes += [PhpVersion((major, minor, patch, b)) for b in (build, build + 1)]
        return any(self.matches(v) and other.matches(v) for v in probes)

    def __str__(self) -> str:
        return self.text


def _alternative(text: str) -> tuple[list[Condition], int]:
    if hyphen := re.fullmatch(r"(\S+)\s+-\s+(\S+)", text):
        low, high = _parse(hyphen[1]), _parse(hyphen[2])
        conditions = [Condition(">=", _earliest(low))]
        if high.stability == STABLE and _count(hyphen[2]) < 3:
            conditions.append(Condition("<", _after(high.release, _count(hyphen[2]))))
        else:
            conditions.append(Condition("<=", high))
        return conditions, min(low.stability, high.stability, STABLE)
    # "> = 1" is not valid, but "> 1" is.
    joined = re.sub(r"([<>=!~^])\s+(?=[\dv])", r"\1", text)
    conditions, stability = [], STABLE
    pieces = [piece for piece in re.split(r"[,\s]+", joined) if piece]
    if not pieces:
        raise ValueError(f"invalid constraint {text!r}")
    for piece in pieces:
        if flag := FLAG.search(piece):
            word = flag[1].lower()
            stability = min(stability, STABILITIES.index(SPELLED.get(word, word)))
            piece = piece[: flag.start()] or "*"
        conditions += _conditions(piece)
        named = VERSION.fullmatch(piece.lstrip("<>=!~^"))
        if named and named[2]:
            stability = min(stability, _parse(named[0]).stability)
    return conditions, stability


def _parse(text: str) -> PhpVersion:
    version = PhpVersion.parse(text)
    return PhpVersion(version.release, version.stability, version.number)


def _count(text: str) -> int:
    """How many numbers a version has."""
    match = VERSION.fullmatch(text)
    return match[1].count(".") + 1 if match else 0


def _earliest(version: PhpVersion) -> PhpVersion:
    """Where a range begins that does not name a stability: before all prereleases."""
    return PhpVersion(version.release, 0) if version.stability == STABLE else version


def _after(release: Release, count: int) -> PhpVersion:
    """The first version after everything that starts with ``count`` of the numbers."""
    numbers = [*release[: count - 1], release[count - 1] + 1, 0, 0, 0]
    return PhpVersion((numbers[0], numbers[1], numbers[2], numbers[3]), 0)


def _conditions(piece: str) -> list[Condition]:
    if re.fullmatch(r"v?[*xX](?:\.[*xX])*", piece):
        return [Condition(">=", PhpVersion((0, 0, 0, 0), 0))]
    if wild := WILDCARD.fullmatch(piece):
        low = _parse(wild[1])
        return [
            Condition(">=", _earliest(low)),
            Condition("<", _after(low.release, _count(wild[1]))),
        ]
    match = re.fullmatch(r"(\^|~|[<>!=]=|<>|[<>=])?(.*)", piece)
    if not match:
        raise ValueError(f"invalid constraint {piece!r}")
    operator, rest = match[1] or "=", match[2]
    version, count = _parse(rest), _count(rest)
    if operator == "~":
        return [
            Condition(">=", _earliest(version)),
            Condition("<", _after(version.release, max(1, count - 1))),
        ]
    if operator == "^":
        major, minor, patch, _ = version.release
        fixed = 1 if major or count < 2 else 2 if minor or count < 3 else 3
        if fixed == 3 and not patch and count == 4:
            fixed = 4
        return [Condition(">=", _earliest(version)), Condition("<", _after(version.release, fixed))]
    if operator in (">=", "<"):
        return [Condition(operator, _earliest(version))]
    return [Condition({"==": "=", "<>": "!="}.get(operator, operator), version)]
