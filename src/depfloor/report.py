"""Render results for people, scripts and GitHub Actions."""

from __future__ import annotations

import html
import json
import re
import secrets
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .check import Finding, Result, suggested_floors
from .diff import Diff
from .fix import Change
from .guards import guard
from .history import History
from .suite import Run
from .usage import Usage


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


def _warnings(result: Result, root: Path, verbose: bool) -> list[str]:
    lines = []
    for text, usages in _warned(result):
        lines.append(f"warning: {text}")
        shown = usages if verbose else usages[:3]
        lines += [f"    {_relative(u.path, root)}:{u.line}:{u.column}" for u in shown]
        if len(shown) < len(usages):
            lines.append(f"    ... and {len(usages) - len(shown)} more")
        lines.append("")
    return lines


def _warned(result: Result) -> list[tuple[str, list[Usage]]]:
    """What works today, but may not for long."""
    found = []
    for old in result.deprecated:
        note = f": {old.note}" if old.note else ""
        text = f"{old.symbol} is deprecated in {old.package} {old.version}{note}"
        found.append((text, old.usages))
    for entry in result.unlisted:
        text = f"{entry.name} is imported, but not in the list of dependencies"
        if entry.via:
            text += f"; it is only there because {entry.via} needs it"
        found.append((text, entry.usages))
    return found


def text(result: Result, root: Path, verbose: bool = False, guards: bool = False) -> str:
    lines = []
    for finding in result.findings:
        lines.append(_explain(finding))
        shown = finding.usages if verbose else finding.usages[:3]
        lines += [f"    {_relative(u.path, root)}:{u.line}:{u.column}" for u in shown]
        if len(shown) < len(finding.usages):
            lines.append(f"    ... and {len(finding.usages) - len(shown)} more")
        lines.append("")
        if guards and (code := guard(finding)):
            both = f"To keep the older versions of {finding.package}"
            if finding.kind == "removed":
                both = f"To allow both old and new versions of {finding.package}"
            lines += [f"    {both}:", "", *(f"        {c}".rstrip() for c in code.split("\n")), ""]
    lines += _warnings(result, root, verbose)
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
    warned = len(result.deprecated) + len(result.unlisted)
    if warned:
        summary += f", {warned} warning{'s' * (warned != 1)}"
    checked = len(result.checked)
    lines.append(f"{summary}; {checked} dependenc{'y' if checked == 1 else 'ies'} checked")
    return "\n".join(map(printable, lines))


def _problems(count: int, unsure: int) -> str:
    if count:
        return f"{count} problem{'s' * (count != 1)}"
    return "no problems, but see above" if unsure else "all that you use is still there"


REGISTRIES = {
    "python": "PyPI",
    "javascript": "npm",
    "rust": "crates.io",
    "php": "Packagist",
    "java": "Maven Central",
}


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


def _places(usages: list[Usage], root: Path) -> list[dict[str, Any]]:
    return [{"path": _relative(u.path, root), "line": u.line, "column": u.column} for u in usages]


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
                "guard": guard(f) or None,
                "versions_between": [str(v) for v in f.where],
                "usages": _places(f.usages, root),
            }
            for f in result.findings
        ],
        "deprecated": [
            {
                "package": d.package,
                "version": str(d.version),
                "symbol": str(d.symbol),
                "note": d.note or None,
                "usages": _places(d.usages, root),
            }
            for d in result.deprecated
        ],
        "unlisted": [
            {"name": u.name, "comes_with": u.via or None, "usages": _places(u.usages, root)}
            for u in result.unlisted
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


MAX_ROWS = 50


def _plain(text: str) -> str:
    """Names may come from anywhere, so they must not become links, images or cells."""
    text = html.escape(printable(text), quote=False)
    text = re.sub(r"([\\`*_\[\]|~@#])", r"\\\1", text)
    return text.replace("://", ":&#47;&#47;").replace("www.", "www&#46;")


def _cell(text: str) -> str:
    return _code(text).replace("|", "\\|")


def summary(result: Result, root: Path, title: str = "") -> str:
    """Markdown, for the page of a workflow run on GitHub."""
    lines = [f"### depfloor{': ' * bool(title)}{_plain(title)}", ""]
    if result.findings:
        lines += ["| Package | Allowed | Problem | Where |", "| --- | --- | --- | --- |"]
        for f in result.findings[:MAX_ROWS]:
            first = f.usages[0]
            more = f" and {len(f.usages) - 1} more" if len(f.usages) > 1 else ""
            place = _cell(f"{_relative(first.path, root)}:{first.line}") + more
            cells = (_cell(f.package), _cell(f.declared), _plain(_explain(f)), place)
            lines.append(f"| {' | '.join(cells)} |")
        if len(result.findings) > MAX_ROWS:
            lines += ["", f"And {len(result.findings) - MAX_ROWS} more."]
        lines.append("")
    floors = suggested_floors(result)
    if floors:
        raised = ", ".join(_code(f"{n}>={v}") for n, v in sorted(floors.items()))
        lines += [f"To fix it, run `depfloor --fix`, which allows {raised}.", ""]
    warned = _warned(result)
    lines += [f"- Warning: {_plain(text)}" for text, _ in warned[:MAX_ROWS]]
    lines += [""] * bool(warned)
    unread = [(_relative(path, root), reason) for path, reason in result.unparsed]
    for name, reason in (*result.failed, *unread, *result.skipped):
        lines.append(f"- Not checked: {_plain(name)}: {_plain(reason)}")
    if result.unsure:
        lines.append(f"- Not sure about {len(result.unsure)} of {result.names} names")
    count = len(result.findings)
    said = f"{count} problem{'s' * (count != 1)} found" if count else "No problems found"
    if result.failed or unread or (result.skipped and not result.checked):
        said += ", but **not everything could be checked**"
    known = f", {result.known} known" if result.known else ""
    checked = len(result.checked)
    lines += ["", f"{said}{known}; {checked} dependenc{'y' if checked == 1 else 'ies'} checked."]
    return "\n".join([*lines, ""])


def github(result: Result, root: Path) -> str:
    lines = [
        f"::error file={_escape(_relative(u.path, root), True)},line={u.line},col={u.column},"
        f"title=depfloor::{_escape(_explain(f))}"
        for f in result.findings
        for u in f.usages
    ]
    lines += [
        f"::warning file={_escape(_relative(u.path, root), True)},line={u.line},col={u.column},"
        f"title=depfloor::{_escape(text)}"
        for text, usages in _warned(result)
        for u in usages
    ]
    token = secrets.token_hex(16)  # Nothing in the text can be taken for a command.
    return "\n".join([*lines, f"::stop-commands::{token}", text(result, root), f"::{token}::"])


# -- comparing two versions ------------------------------------------------

MAX_LISTED = 40
OPEN = "The package makes some of its names while it runs, and those are not compared."
PASSED_ON = "The crate passes on all names of another one, and those are not compared."
PARTS = (
    ("removed", "Removed"),
    ("changed", "Changed, so that calls that worked fail"),
    ("defaults", "Other default values"),
    ("added", "Added"),
    ("extended", "Can be called in more ways"),
)
NOT_COMPARED = {
    "javascript": "Parameters are not compared in JavaScript, and neither are types.",
    "rust": "Parameters, fields and what traits require are not compared in Rust.",
}


def _advice(found: Diff) -> str:
    if found.is_empty and not found.breaks:
        if found.is_own and found.language == "javascript":
            return "Too little could be compared. Build the package first, so that its files exist."
        return "Too little could be compared to tell."
    what = {
        "major": "This breaks code that uses it",
        "minor": "This only adds things",
        "patch": "Nothing that others use was found to be different",
    }[found.level]
    if not found.next:
        return f"{what}."
    if not found.is_own:
        if found.breaks and not found.is_announced:
            return f"{what}, although by semantic versioning only {found.next} should."
        return f"{what}."
    if found.is_announced:
        return f"{what}. The version {found.version} says so already."
    has = f"; the project says {found.version}" if found.version else ""
    if not found.version:
        has = "; depfloor could not find out which one the project has"
    return f"{what}. By semantic versioning, the next version is {found.next}{has}."


def _title(found: Diff) -> str:
    registry = REGISTRIES.get(found.language, found.language)
    return f"{found.package}: {found.old} compared with {found.new} [{registry}]"


def diff(found: Diff, verbose: bool = False) -> str:
    lines = [_title(found)]
    for key, title in PARTS:
        changes = getattr(found, key)
        if not changes:
            continue
        lines += ["", f"{title} ({len(changes)}):"]
        shown = changes if verbose else changes[:MAX_LISTED]
        lines += [f"  {c.name}{f': {c.detail}' if c.detail else ''}" for c in shown]
        if len(changes) > len(shown):
            lines.append(f"  and {len(changes) - len(shown)} more; -v shows them")
    lines += ["", _advice(found)]
    if found.language in NOT_COMPARED:
        lines.append(NOT_COMPARED[found.language])
    if found.is_open:
        lines.append(PASSED_ON if found.language == "rust" else OPEN)
    if found.unsure:
        lines.append(f"{len(found.unsure)} of {found.names} names could not be judged for sure.")
        if verbose:
            lines += [f"  {name}" for name in found.unsure]
    return "\n".join(map(printable, lines))


def _code(text: str) -> str:
    """As code in Markdown, whatever it has in it."""
    return "`" + printable(text).replace("`", "'") + "`"


def diff_as_markdown(found: Diff) -> str:
    lines = [f"### {_plain(_title(found))}", "", _advice(found)]
    for key, title in PARTS:
        changes = getattr(found, key)
        if not changes:
            continue
        lines += ["", f"<details open><summary>{title} ({len(changes)})</summary>", ""]
        for change in changes[:500]:
            detail = f": {_plain(change.detail)}" if change.detail else ""
            lines.append(f"- {_code(change.name)}{detail}")
        if len(changes) > 500:
            lines.append(f"- and {len(changes) - 500} more")
        lines += ["", "</details>"]
    if found.language in NOT_COMPARED:
        lines += ["", NOT_COMPARED[found.language]]
    if found.is_open:
        lines += ["", PASSED_ON if found.language == "rust" else OPEN]
    if found.unsure:
        lines += ["", f"{len(found.unsure)} of {found.names} names could not be judged for sure."]
    return "\n".join(lines)


def diff_as_json(found: Diff) -> str:
    too_little = found.is_empty and not found.breaks
    content = {
        "package": found.package,
        "language": found.language,
        "old": found.old,
        "new": found.version if found.is_own else found.new,
        "breaks": found.breaks,
        # Never let a comparison of nothing look like a pass.
        "level": None if too_little else found.level,
        "next_version": None if too_little else found.next or None,
        "names": found.names,
        "complete": not found.is_open and not too_little,
        **{key: [asdict(c) for c in getattr(found, key)] for key, _ in PARTS},
        "unsure": found.unsure,
    }
    return json.dumps(content, indent=2)


def runs(found: list[Run]) -> str:
    lines = [
        f"{run.outcome}: {run.title}{f' ({run.detail})' if run.detail else ''}" for run in found
    ]
    failed = {run.title.rpartition(", ")[2]: run for run in found if run.outcome == "failed"}
    if "oldest versions" in failed:
        used = ", ".join(failed["oldest versions"].versions[:30])
        lines += [
            f"The oldest versions were: {used}",
            "`depfloor` without `test` may tell which of them lack something that the code uses.",
        ]
    return "\n".join(map(printable, lines))
