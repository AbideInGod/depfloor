"""Versions and ranges as npm understands them (node-semver)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import total_ordering

NUMBER = r"(?:0|[1-9]\d{0,15})"
VERSION = re.compile(
    rf"({NUMBER})\.({NUMBER})\.({NUMBER})(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?"
)
PARTIAL = re.compile(
    rf"[v=\s]*({NUMBER}|[xX*])(?:\.({NUMBER}|[xX*])(?:\.({NUMBER}|[xX*])"
    r"(?:-?([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?)?)?"
)
MAX_CONDITIONS = 200  # in one range
OPERATOR = re.compile(r"(\^|~>?|[<>]=?|=)?\s*(.*)")


@total_ordering
@dataclass(frozen=True)
class SemVer:
    release: tuple[int, int, int]
    prerelease: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> SemVer:
        """Raises ``ValueError`` if ``text`` is not a complete version."""
        match = VERSION.fullmatch(text)
        if not match:
            raise ValueError(f"invalid version {text!r}")
        release = int(match[1]), int(match[2]), int(match[3])
        return cls(release, tuple(match[4].split(".")) if match[4] else ())

    @property
    def _key(self) -> tuple[tuple[int, int, int], bool, tuple[tuple[bool, int, str], ...]]:
        parts = tuple(
            (False, int(p), "") if p.isdigit() and len(p) < 100 else (True, 0, p)
            for p in self.prerelease
        )
        return self.release, not self.prerelease, parts

    def __lt__(self, other: SemVer) -> bool:
        return self._key < other._key

    def __str__(self) -> str:
        text = ".".join(map(str, self.release))
        return f"{text}-{'.'.join(self.prerelease)}" if self.prerelease else text


@dataclass(frozen=True)
class Comparator:
    operator: str
    version: SemVer

    def allows(self, version: SemVer) -> bool:
        match self.operator:
            case ">=":
                return version >= self.version
            case ">":
                return version > self.version
            case "<":
                return version < self.version
            case "<=":
                return version <= self.version
        return version == self.version


@dataclass(frozen=True)
class Range:
    """Alternatives, each a list of conditions that must all hold."""

    text: str
    alternatives: list[list[Comparator]] = field(hash=False)

    @classmethod
    def parse(cls, text: str) -> Range:
        """Raises ``ValueError`` for tags, URLs and other things that are not ranges."""
        parts = text.split("||", MAX_CONDITIONS)
        alternatives = [_alternative(part.strip()) for part in parts[:MAX_CONDITIONS]]
        if len(parts) > MAX_CONDITIONS or sum(map(len, alternatives)) > MAX_CONDITIONS:
            raise ValueError("too many conditions")
        return cls(text, alternatives)

    @property
    def has_floor(self) -> bool:
        return all(
            any(c.operator in (">", ">=", "=") and c.version.release != (0, 0, 0) for c in part)
            for part in self.alternatives
        )

    def allows(self, version: SemVer) -> bool:
        return any(_allows(part, version) for part in self.alternatives)

    def filter(self, versions: Iterable[SemVer]) -> list[SemVer]:
        return sorted(v for v in versions if self.allows(v))

    def __str__(self) -> str:
        return self.text


def _allows(part: list[Comparator], version: SemVer) -> bool:
    if not all(c.allows(version) for c in part):
        return False
    # A prerelease must be asked for, with a prerelease of the same version.
    return not version.prerelease or any(
        c.version.prerelease and c.version.release == version.release for c in part
    )


def _alternative(text: str) -> list[Comparator]:
    if hyphen := re.fullmatch(r"(\S+)\s+-\s+(\S+)", text):
        low, high = _partial(hyphen[1]), _partial(hyphen[2])
        found = [Comparator(">=", _lowest(*low))]
        if None in high[0]:
            found += _below(_next(high[0]))
        else:
            found.append(Comparator("<=", _lowest(*high)))
        return found
    # "> = 1" is not valid, but "> 1" and "^ 1" are.
    joined = re.sub(r"(\^|~>?|[<>]=?|=)\s+", r"\1", text)
    return [c for token in joined.split() for c in _comparators(token)]


Parts = tuple[int | None, int | None, int | None]


def _partial(text: str) -> tuple[Parts, tuple[str, ...]]:
    match = PARTIAL.fullmatch(text)
    if not match:
        raise ValueError(f"invalid range {text!r}")
    numbers: list[int | None] = []
    for part in match.groups()[:3]:
        # Everything after a wildcard is a wildcard, too.
        wild = part is None or part in "xX*" or (numbers and numbers[-1] is None)
        numbers.append(None if wild else int(part))
    prerelease = tuple(match[4].split(".")) if match[4] and None not in numbers else ()
    return (numbers[0], numbers[1], numbers[2]), prerelease


def _lowest(parts: Parts, prerelease: tuple[str, ...] = ()) -> SemVer:
    return SemVer((parts[0] or 0, parts[1] or 0, parts[2] or 0), prerelease)


def _next(parts: Parts) -> Parts | None:
    """The first version after everything that ``parts`` stands for."""
    if parts[0] is None:
        return None
    if parts[1] is None:
        return parts[0] + 1, 0, 0
    if parts[2] is None:
        return parts[0], parts[1] + 1, 0
    return parts[0], parts[1], parts[2] + 1


def _below(parts: Parts | None) -> list[Comparator]:
    return [Comparator("<", _lowest(parts, ("0",)))] if parts else []


def _comparators(token: str) -> list[Comparator]:
    match = OPERATOR.fullmatch(token)
    operator, rest = (match[1] or "=", match[2]) if match else ("=", token)
    parts, prerelease = _partial(rest)
    major, minor, patch = parts
    low = _lowest(parts, prerelease)
    if operator == "^":
        if major is None:
            return [Comparator(">=", low)]
        upper: Parts | None
        if major or minor is None:
            upper = (major + 1, 0, 0)
        elif minor or patch is None:
            upper = (0, minor + 1, 0)
        else:
            upper = (0, 0, patch + 1)
        return [Comparator(">=", low), *_below(upper)]
    if operator in ("~", "~>"):
        return [Comparator(">=", low), *_below(_next((major, minor, None)))]
    if None not in parts:
        return [Comparator(operator, low)]
    if operator == "=":
        return [Comparator(">=", low), *_below(_next(parts))]
    if major is None:
        # ">*" and "<*" allow nothing.
        nothing = Comparator("<", SemVer((0, 0, 0), ("0",)))
        return [nothing] if operator in ("<", ">") else [Comparator(">=", low)]
    after = _next(parts)
    if operator == ">" and after:
        return [Comparator(">=", _lowest(after))]
    if operator == "<=":
        return _below(after)
    return [Comparator(operator, SemVer(low.release, ("0",)) if operator == "<" else low)]
