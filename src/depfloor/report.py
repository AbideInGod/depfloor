"""Render results for people, scripts and GitHub Actions."""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from typing import Any

from .check import Finding, Result, suggested_floors
from .fix import Change
from .history import History


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def printable(line: str) -> str:
    """Names may come from anywhere: keep them from controlling a terminal or CI."""
    text = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in line)
    # GitHub takes these for commands, the second even in the middle of a line.
    return re.sub(r"^(\s*):(?=:)", r"\1: ", text).replace("##[", "# #[")


def _some(versions: list[Any]) -> str:
    more = f" and {len(versions) - 3} more" if len(versions) > 3 else ""
    return ", ".join(map(str, versions[:3])) + more


def _explain(finding: Finding) -> str:
    if finding.kind == "undefined":
        text = f"{finding.symbol} is not one of the {finding.declared} of {finding.package}"
        return f"{text}; what it does depends on the interpreter; {finding.works} is similar"
    where = f"{finding.package} {finding.broken}"
    if finding.reason:
        text = f"{finding.symbol} cannot be called like this in {where}: {finding.reason}"
        text += (
            f"; you use {finding.works}" if finding.pinned else f"; `{finding.declared}` allows it"
        )
        if finding.boundary:
            return f"{text}; changed in {finding.boundary}"
        return text
    if finding.kind == "too-new":
        text = f"{finding.symbol} does not exist in {where}, which `{finding.declared}` allows"
        if finding.floor and not finding.boundary:
            return text + f"; added in {finding.floor} or earlier"
        return text + (f"; added in {finding.boundary}" if finding.boundary else "")
    if finding.kind == "gap":
        text = f"{finding.symbol} does not exist in {finding.package} {_some(finding.where)}"
        return f"{text}, which `{finding.declared}` allows; older and newer releases have it"
    if finding.kind == "passing":
        text = f"{finding.symbol} exists in {finding.package} {_some(finding.where)}, but neither"
        return f"{text} in the oldest nor in the newest release that `{finding.declared}` allows"
    text = f"{finding.symbol} no longer exists in {where}"
    if finding.pinned:
        text += f"; you use {finding.works}"
    else:
        text += f", which `{finding.declared}` allows"
    return text + (f"; removed in {finding.boundary}" if finding.boundary else "")


def text(result: Result, root: Path, verbose: bool = False) -> str:
    lines = []
    for finding in result.findings:
        lines.append(_explain(finding))
        shown = finding.usages if verbose else finding.usages[:3]
        lines += [f"    {_relative(u.path, root)}:{u.line}:{u.column}" for u in shown]
        if len(shown) < len(finding.usages):
            lines.append(f"    ... and {len(finding.usages) - len(shown)} more")
        lines.append("")
    floors = suggested_floors(result)
    if floors:
        lines.append("Raise these lower bounds, or guard the newer API:")
        for name, version in sorted(floors.items()):
            lines.append("    HAI 1.3" if name == "LOLCODE" else f"    {name}>={version}")
        lines.append("")
    if verbose:
        lines += [f"checked {name} {low} .. {high}" for name, low, high in result.checked]
        for name, versions in sorted(result.between.items()):
            if versions:
                lines.append(f"also checked {name} {', '.join(map(str, versions))}")
        lines += [f"not imported, or only with a guard: {name}" for name in result.unused]
    lines += [f"skipped {name}: {reason}" for name, reason in result.skipped]
    lines += [f"failed {name}: {reason}" for name, reason in result.failed]
    lines += [f"failed {_relative(p, root)}: {reason}" for p, reason in result.unparsed]
    if result.unsure:
        names = [name for _, name in result.unsure]
        listed = ", ".join(names if verbose else names[:3])
        more = "" if verbose or len(names) <= 3 else f" and {len(names) - 3} more"
        lines.append(f"not sure about {len(names)} of {result.names} names: {listed}{more}")
    if result.unused and not result.checked and not verbose:
        lines.append(f"not imported, or only with a guard: {', '.join(result.unused)}")
    if result.is_upgrade:
        lines.append(result.origin)
        for name, low, high in result.checked:
            if low == high:
                lines.append(f"{name} {low} is the newest already")
            else:
                gone = sum(f.package == name for f in result.findings)
                unsure = sum(package == name for package, _ in result.unsure)
                lines.append(f"{name} {low} -> {high}: {_problems(gone, unsure)}")
    count = len(result.findings)
    summary = "no problems found" if not count else f"{count} problem{'s' * (count != 1)} found"
    if result.known:
        summary = summary.replace("no problems", "no new problems") + f", {result.known} known"
    checked = len(result.checked)
    lines.append(f"{summary}; {checked} dependenc{'y' if checked == 1 else 'ies'} checked")
    return "\n".join(map(printable, lines))


def _problems(count: int, unsure: int) -> str:
    if count:
        return f"{count} problem{'s' * (count != 1)}"
    return "no problems, but see above" if unsure else "all that you use is still there"


REGISTRIES = {"python": "PyPI", "javascript": "npm", "rust": "crates.io", "php": "Packagist"}


def history(answer: History, language: str) -> str:
    name, package = answer.symbol, answer.package
    added = f"added in {answer.added} ({answer.before} does not have it)"
    removed = f"removed in {answer.removed} ({answer.last} still had it)"
    if not answer.exact:
        # Some releases between the two cannot be judged.
        added = f"added after {answer.before}, in {answer.added} or earlier"
        removed = f"removed after {answer.last}, in {answer.removed} or earlier"
    match answer.kind:
        case "added":
            text = f"{name} was {added}; {package} {answer.newest} has it"
        case "always":
            text = (
                f"{name} is in {package} since {answer.oldest} or earlier; {answer.newest} has it"
            )
        case "removed":
            text = f"{name} was {removed}; {package} {answer.newest} does not have it"
        case "brief":
            text = f"{name} was {added} and {removed}"
        case "never":
            text = f"{name} is neither in {package} {answer.oldest} nor in {answer.newest}"
        case _:
            text = f"cannot tell for sure whether {package} has {name}"
    return printable(f"{text} [{REGISTRIES.get(language, language)}]")


def history_as_json(answer: History, language: str) -> str:
    fields: dict[str, str | None] = {"language": language}
    fields |= {k: None if v is None else str(v) for k, v in vars(answer).items()}
    return json.dumps({**fields, "exact": answer.exact}, indent=2)


def fixed(changes: list[Change], left: list[str], root: Path) -> str:
    lines = [
        f"fixed {_relative(c.path, root)}:{c.line}: {c.name}: {c.before} -> {c.after}"
        for c in changes
    ]
    lines += [f"could not raise {name}: please edit it yourself" for name in left]
    if any(c.name != "HAI" for c in changes):
        lines.append("If you have a lock file, update it now.")
    return "\n".join(map(printable, [*lines, ""]))


def as_json(result: Result, root: Path) -> str:
    return json.dumps(as_dict(result, root), indent=2)


def as_dict(result: Result, root: Path) -> dict[str, Any]:
    return {
        **({"upgrade": True} if result.is_upgrade else {}),
        "findings": [
            {
                "package": f.package,
                "declared": f.declared,
                "symbol": str(f.symbol),
                "kind": f.kind,
                "reason": f.reason or None,
                "broken_version": str(f.broken),
                "working_version": str(f.works),
                "boundary_version": str(f.boundary) if f.boundary else None,
                "floor_version": str(f.floor) if f.floor else None,
                "pinned": f.pinned,
                "versions_between": [str(v) for v in f.where],
                "usages": [
                    {"path": _relative(u.path, root), "line": u.line, "column": u.column}
                    for u in f.usages
                ],
            }
            for f in result.findings
        ],
        "suggested_floors": {n: str(v) for n, v in sorted(suggested_floors(result).items())},
        "checked": [
            {"package": n, "floor": str(low), "newest": str(high)}
            for n, low, high in result.checked
        ],
        "names": result.names,
        "unsure": [{"package": p, "symbol": s} for p, s in result.unsure],
        "not_imported": result.unused,
        "skipped": [{"name": n, "reason": r} for n, r in result.skipped],
        "failed": [{"name": n, "reason": r} for n, r in result.failed]
        + [{"name": _relative(p, root), "reason": r} for p, r in result.unparsed],
        "known": result.known,
    }


def _escape(value: str, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if prop else value


def github(result: Result, root: Path) -> str:
    lines = [
        f"::error file={_escape(_relative(u.path, root), True)},line={u.line},col={u.column},"
        f"title=depfloor::{_escape(_explain(f))}"
        for f in result.findings
        for u in f.usages
    ]
    token = secrets.token_hex(16)  # Nothing in the text can be taken for a command.
    return "\n".join([*lines, f"::stop-commands::{token}", text(result, root), f"::{token}::"])
