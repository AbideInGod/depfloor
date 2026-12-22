"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import json
import sys
import warnings
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import (
    __version__,
    age,
    environments,
    intercal,
    lolcode,
    migrate,
    notes,
    piet,
    report,
    review,
    safest,
    screen,
    security,
    shell,
    snippet,
    suggest,
    watch,
    web,
    whitespace,
)
from . import diff as compare_versions
from .baseline import hide_known
from .baseline import load as load_baseline
from .baseline import save as save_baseline
from .check import UNPARSABLE, Result, check
from .csharp import check as csharp_check
from .csharp import project as csharp_project
from .csharp.registry import DEFAULT_REGISTRY as DEFAULT_NUGET
from .csharp.registry import NugetRegistry
from .dart import check as dart_check
from .dart import project as dart_project
from .dart.registry import DEFAULT_REGISTRY as DEFAULT_PUB
from .dart.registry import PubRegistry
from .files import read_source
from .fix import fix, write_files
from .golang import check as go_check
from .golang import project as go_project
from .golang.registry import DEFAULT_REGISTRY as DEFAULT_PROXY
from .golang.registry import GoRegistry
from .history import LANGUAGES, History, when
from .index import DEFAULT_INDEX, Index
from .java import check as java_check
from .java import project as java_project
from .java.registry import DEFAULT_REGISTRY as DEFAULT_MAVEN
from .java.registry import MavenRegistry
from .javascript import check as javascript_check
from .javascript import project as javascript_project
from .javascript.project import WorkspaceError, is_inside
from .javascript.registry import DEFAULT_REGISTRY, Registry
from .metadata import ProjectError, read_pyproject, table
from .php import check as php_check
from .php import project as php_project
from .php.registry import DEFAULT_REGISTRY as DEFAULT_PACKAGIST
from .php.registry import PhpRegistry
from .project import SUFFIXES, load_project
from .ruby import check as ruby_check
from .ruby import project as ruby_project
from .ruby.registry import DEFAULT_REGISTRY as DEFAULT_RUBYGEMS
from .ruby.registry import GemRegistry
from .rust import check as rust_check
from .rust import project as rust_project
from .rust.registry import DEFAULT_REGISTRY as DEFAULT_CRATES
from .rust.registry import CrateRegistry
from .text import languages as text_languages
from .text.engine import CONFIG
from .upgrade import Upgrade, read_lock
from .usage import find_flags

EPILOG = """\
examples:
  depfloor                       check the project in this directory
  depfloor web                   check the one in the directory web
  depfloor --fix                 raise the lower bounds that are too low
  depfloor --language javascript check package.json, not pyproject.toml
  depfloor --all                 check every project below this directory

other commands (each has its own --help):
  depfloor upgrade pydantic      what breaks if you upgrade a dependency
  depfloor safe                  the newest version of each that breaks nothing
  depfloor security              known security holes, and safe updates for them
  depfloor migrate               change your code to what replaces removed names
  depfloor age                   dependencies whose oldest allowed version is very old
  depfloor snippet code.py       look for made-up names in code that an AI wrote
  depfloor review --base main    what the new versions in a pull request break
  depfloor watch                 check again whenever a file changes
  depfloor view                  go through the results on the whole screen
  depfloor when react useState   in which release something was added
  depfloor diff httpx 0.27 0.28  everything that changed between two versions
  depfloor diff                  what changed in your package since its last release
  depfloor test                  run your tests with the oldest and newest versions
  depfloor init                  set up the checks on GitHub
  depfloor mcp                   serve these to AI assistants (MCP)

exit codes:
  0  no problems
  1  problems found
  2  the check could not be completed
"""


class NoSourcesError(ProjectError):
    pass


class NothingChangedError(ProjectError):
    """Which is no problem."""

    def __init__(self, text: str, notes: list[str]) -> None:
        super().__init__(text)
        self.notes = notes


TEXT = text_languages.LANGUAGES
PACKAGED = (
    *("python", "javascript", "rust", "php", "go", "java", "csharp", "ruby", "dart"),
    *TEXT,
)
PROGRAMS_ONLY = ("shell", "lolcode", "whitespace", "intercal", "piet")
JAVA = ("pom.xml", "build.gradle", "build.gradle.kts")


def _parse(words: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="depfloor",
        description="Check that your code works at both ends of its declared dependency ranges, "
        "without installing or running anything.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("path", nargs="?", default=".", type=Path, help="project directory")
    parser.add_argument("--format", choices=["text", "json", "github"], default="text")
    parser.add_argument(
        "--language",
        choices=["auto", *PACKAGED, *PROGRAMS_ONLY],
        default="auto",
        help="what to check if the directory has several kinds of projects (default: the first)",
    )
    parser.add_argument(
        "--index-url",
        help="another index or registry "
        f"(default: {DEFAULT_INDEX}, or the usual one of the language)",
    )
    parser.add_argument(
        "--no-locate",
        action="store_true",
        help="do not search for the release that added or removed each symbol (fewer downloads)",
    )
    parser.add_argument(
        "--between",
        action="store_true",
        help="also check releases between the ends of each range, one per minor version "
        "(more downloads)",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="raise the lower bounds that are too low, in the files that declare them",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="check every project with packages in the directory and below it",
    )
    parser.add_argument(
        "--baseline", type=Path, metavar="FILE", help="only report what is not in this file"
    )
    parser.add_argument(
        "--save-baseline", type=Path, metavar="FILE", help="write what is known now to a file"
    )
    parser.add_argument(
        "--guards",
        action="store_true",
        help="show code to paste that works with the older versions, too",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="warnings, such as about deprecated names, are problems, too",
    )
    parser.add_argument(
        "--summary", type=Path, metavar="FILE", help="also add a table in Markdown to this file"
    )
    _add_files(parser)
    _add_notes(parser)
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
    parser.add_argument("--version", action="version", version=f"depfloor {__version__}")
    parser.set_defaults(command="check", packages=[], base=None, comment=None)
    if words and words[0] in COMMANDS:
        args = COMMANDS[words[0]]().parse_args(words[1:], parser.parse_args([]))
        args.command = words[0]
    else:
        args = parser.parse_args(words)
    if args.all and args.packages:
        parser.error("--all is for every dependency; name no packages")
    if args.fix and args.no_locate:
        parser.error("--fix needs to know the releases that --no-locate does not search for")
    return args


def main(argv: list[str] | None = None) -> int:
    # What is read from an archive has a limit, so Python need not warn about each file.
    warnings.filterwarnings("ignore", "Overlapped entries", UserWarning)
    args = _parse(sys.argv[1:] if argv is None else argv)
    # Never fail to print a file name that the console's encoding lacks.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    try:
        if args.command == "mcp":
            from .mcp import serve

            return serve(sys.stdin.buffer, sys.stdout.buffer)
        return RUN.get(args.command, _run)(args)
    except ProjectError as exc:
        print(report.printable(f"depfloor: {exc}"), file=sys.stderr)
    except Exception as exc:
        # An exit code of 1 would claim that there are findings.
        print(report.printable(f"depfloor: internal error: {exc!r}"), file=sys.stderr)
        print("Please report this.", file=sys.stderr)
    return 2


def _upgrade_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor upgrade",
        description="Check whether what your code uses is still there in newer versions of its "
        "dependencies. Compares the versions in your lock file, or else the newest that your "
        "ranges allow, with the newest release or the one that you name.",
    )
    parser.add_argument(
        *("packages",),
        nargs="*",
        metavar="NAME[@VERSION]",
        help="what to upgrade, such as pydantic or react@19 (default: every dependency)",
    )
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument(
        "--all", action="store_true", help="every project in the directory and below it"
    )
    _add_common(parser, PACKAGED)
    parser.add_argument("--no-locate", action="store_true", help="fewer downloads")
    _add_files(parser)
    _add_notes(parser)
    parser.add_argument("--strict", action="store_true", help="warnings are problems, too")
    parser.add_argument("--summary", type=Path, metavar="FILE", help="also add a table to a file")
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
    return parser


def _add_packages(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        *("packages",), nargs="*", metavar="NAME", help="which ones (default: every dependency)"
    )
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")


def _safe_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor safe",
        description="Find the newest version of each dependency that still has everything your "
        "code uses.",
    )
    _add_packages(parser)
    _add_common(parser, PACKAGED, ("text", "json"))
    return parser


def _security_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor security",
        description="List known security holes in the versions of your dependencies, and for each "
        "the lowest version without them that still has everything your code uses. Asks osv.dev, "
        f"which gets the names of the packages. For {', '.join(security.ECOSYSTEMS)}.",
    )
    _add_packages(parser)
    _add_common(parser, tuple(security.ECOSYSTEMS), ("text", "json"))
    return parser


def _migrate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor migrate",
        description="Change your Python code so that it works with a newer version of a "
        "dependency: names and keywords that were renamed or moved, and arguments that have to be "
        "given by name now. Changes only what has one sure replacement, and lists the rest. Shows "
        "the changes, and only writes them with --write.",
    )
    parser.add_argument(
        *("packages",), nargs="*", metavar="NAME[@VERSION]",
        help="what you upgrade, such as httpx or numpy@2 (default: every dependency)",
    )  # fmt: skip
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument("--write", action="store_true", help="change the files")
    _add_common(parser, ("python",), ("text", "json"))
    return parser


def _age_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor age",
        description="Check that the oldest versions you allow follow a rule: the version that you "
        "require has been out for some months, so that others need not have the newest. "
        f"For {' and '.join(age.LANGUAGES)}.",
    )
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument(
        "--months", type=int, metavar="N",
        help="how old it must be (default: min-age-months in [tool.depfloor], or "
        f"{age.DEFAULT_MONTHS})",
    )  # fmt: skip
    _add_common(parser, age.LANGUAGES, ("text", "json"))
    return parser


def _review_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor review",
        description="Compare the versions of your dependencies with those of another branch or "
        "commit, and find out what the change breaks in your code. Made for pull requests.",
    )
    parser.add_argument(
        "--base", required=True, metavar="REVISION", help="such as origin/main or HEAD~1"
    )
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument(
        "--all", action="store_true", help="every project in the directory and below it"
    )
    parser.add_argument(
        "--comment", type=Path, metavar="FILE",
        help="write the text for a comment to this file; it is empty if no version changed",
    )  # fmt: skip
    _add_common(parser, PACKAGED)
    parser.add_argument("--no-locate", action="store_true", help="fewer downloads")
    parser.add_argument("--strict", action="store_true", help="warnings are problems, too")
    parser.add_argument("--summary", type=Path, metavar="FILE", help="also add a table to a file")
    _add_files(parser)
    _add_notes(parser)
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
    return parser


def _add_files(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--html", type=Path, metavar="FILE", help="also write the results as a web page"
    )
    parser.add_argument(
        "--sarif", type=Path, metavar="FILE",
        help="also write them for GitHub's Security tab and other tools that read SARIF",
    )  # fmt: skip


def _snippet_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor snippet",
        description="Check code that is in no project yet, such as what an AI wrote: does each "
        "package exist, and does it have the functions and parameters that the code uses? "
        f"For {' and '.join(snippet.LANGUAGES)}. Never runs the code.",
    )
    parser.add_argument("file", help="a file with the code, or - for what is piped in")
    parser.add_argument(
        "--with", action="append", default=[], dest="versions", metavar="NAME@VERSION",
        help="look at this version, not the newest; can be repeated",
    )  # fmt: skip
    parser.add_argument(
        "--path", type=Path, help="a project; look at the versions in its lock file"
    )
    _add_common(parser, snippet.LANGUAGES, ("text", "json"))
    return parser


def _watch_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor watch",
        description="Check again whenever a file of the project changes, and once in a while "
        "because new releases may be out. Stop with Ctrl+C.",
        epilog="examples: depfloor watch; depfloor watch upgrade --path web",
    )
    parser.add_argument(
        "--every", type=float, default=60, metavar="MINUTES",
        help="how often to look for new releases (default: 60)",
    )  # fmt: skip
    parser.add_argument(
        "words", nargs=argparse.REMAINDER, metavar="...",
        help="what to run, as without watch (default: the usual check)",
    )  # fmt: skip
    return parser


def _view_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor view",
        description="Go through the results on the whole screen, with the code of each place.",
        epilog="examples: depfloor view; depfloor view upgrade pydantic",
    )
    parser.add_argument(
        "words", nargs=argparse.REMAINDER, metavar="...",
        help="a check or an upgrade, as without view (default: the usual check)",
    )  # fmt: skip
    return parser


def _when_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor when",
        description="Find out in which release of a package something was added or removed, "
        f"by reading its releases. For {', '.join(LANGUAGES)}.",
    )
    parser.add_argument("package", help="such as httpx, react or monolog/monolog")
    parser.add_argument("name", help="such as httpx.get(proxy), useState or 'Monolog\\Logger'")
    _add_common(parser, LANGUAGES)
    return parser


def _add_common(
    parser: argparse.ArgumentParser,
    languages: tuple[str, ...],
    formats: tuple[str, ...] = ("text", "json", "github"),
) -> None:
    keep = argparse.SUPPRESS
    parser.add_argument("--format", choices=formats, default=keep)
    parser.add_argument("--language", choices=languages, default=keep)
    parser.add_argument("--index-url", default=keep, help="another index or registry")


def _add_notes(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--notes",
        action="store_true",
        help="show what the release notes on GitHub say about what was removed",
    )


def _mcp_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="depfloor mcp",
        description="Serve depfloor to AI assistants with the Model Context Protocol, over "
        "standard input and output. It can read projects, but not change them.",
    )


def _diff_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor diff",
        description="List what a package removed, changed and added between two versions, by "
        "reading both. Without a package, compare the project in this directory with its last "
        "release, and say which version number its next one needs. "
        f"For {', '.join(compare_versions.LANGUAGES)}.",
    )
    parser.add_argument("package", nargs="?", help="such as httpx or react (default: this project)")
    parser.add_argument("old", nargs="?", help="the older version, such as 0.27.0")
    parser.add_argument("new", nargs="?", help="the newer version (default: the newest)")
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument("--against", metavar="VERSION", help="another release of the project")
    parser.add_argument(
        "--against-git", metavar="TAG", help="a tag, branch or commit of git, not a release"
    )
    keep = argparse.SUPPRESS
    parser.add_argument("--format", choices=["text", "json", "markdown"], default=keep)
    parser.add_argument("--language", choices=compare_versions.LANGUAGES, default=keep)
    parser.add_argument("--index-url", default=keep, help="another index or registry")
    parser.add_argument("-v", "--verbose", action="store_true", help="show long lists in full")
    return parser


def _test_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor test",
        description="Install a Python project in new environments, with the oldest versions of "
        "its dependencies that it allows and with the newest, and run its tests in each. "
        "Needs uv. Unlike the other commands, this runs code: that of the project, of its tests "
        "and of its dependencies.",
        epilog="example: depfloor test --python 3.10 --python 3.14 -- pytest -x",
    )
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument(
        "--python", action="append", default=[], metavar="VERSION", help="can be repeated"
    )
    parser.add_argument(
        "--at", action="append", default=[], metavar="NAME==VERSION",
        help="also try the newest versions with this one; can be repeated",
    )  # fmt: skip
    parser.add_argument(
        "--with", action="append", default=[], dest="extra_packages", metavar="NAME",
        help="what the tests need besides; can be repeated",
    )  # fmt: skip
    parser.add_argument(
        "--group", action="append", default=[], metavar="NAME",
        help="a dependency group or extra that the tests need (default: test, tests or dev)",
    )  # fmt: skip
    parser.add_argument("--only", choices=["oldest", "newest"], help="leave out the other")
    parser.add_argument("test_command", nargs="*", metavar="COMMAND", help="default: pytest")
    return parser


def _init_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depfloor init",
        description="Write a workflow for GitHub Actions that checks each pull request, and once "
        "a week whether new releases break anything. Never overwrites a file.",
    )
    parser.add_argument("--path", type=Path, help="the project's directory (default: this one)")
    parser.add_argument(
        "--tests",
        action="store_true",
        help="also run the tests, with the oldest and the newest",
    )
    parser.add_argument(
        "--diff", action="store_true", help="also compare a library with its last release"
    )
    parser.add_argument(
        "--updates", action="store_true",
        help="also let GitHub's Dependabot open pull requests with new versions",
    )  # fmt: skip
    parser.add_argument(
        "--comment", action="store_true",
        help="also write comments on pull requests that say what new versions break",
    )  # fmt: skip
    parser.add_argument(
        "--security-tab", action="store_true",
        help="also show the results in the repository's Security tab",
    )  # fmt: skip
    return parser


COMMANDS = {
    "upgrade": _upgrade_parser,
    "safe": _safe_parser,
    "migrate": _migrate_parser,
    "review": _review_parser,
    "security": _security_parser,
    "age": _age_parser,
    "snippet": _snippet_parser,
    "watch": _watch_parser,
    "view": _view_parser,
    "when": _when_parser,
    "diff": _diff_parser,
    "test": _test_parser,
    "init": _init_parser,
    "mcp": _mcp_parser,
}


def _of_project(args: argparse.Namespace) -> tuple[Path, str]:
    root = (args.path or Path()).resolve()
    if args.language == "auto":
        _require_project(root)
        return root, _language(root)
    return root, args.language


def _safe(args: argparse.Namespace) -> int:
    root, language = _of_project(args)
    result = _look(root, language, args)
    answers = safest.find(result)
    show = report.safe_as_json if args.format == "json" else report.safe_versions
    print(show(result, answers, root))
    if any(a.version != a.newest for a in answers):
        return 1
    if not result.checked and not result.unused:
        return 2
    return 2 if result.is_incomplete else 0


def _security(args: argparse.Namespace) -> int:
    root, language = _of_project(args)
    if language not in security.ECOSYSTEMS:
        names = ", ".join(security.ECOSYSTEMS)
        raise ProjectError(f"this works for {names}, not for {language}")
    args.no_locate = True
    result = _check(root, language, args)
    found = security.check(result, result.upgrade or Upgrade(), language)
    show = report.holes_as_json if args.format == "json" else report.holes
    print(show(result, found, root))
    if found.unsafe:
        return 1
    # Never let a run that looked at nothing seem like a pass.
    return 2 if found.unknown or result.unparsed or not found.fine else 0


def _migrate(args: argparse.Namespace) -> int:
    root, language = _of_project(args)
    if language != "python":
        raise ProjectError(f"this only changes Python code, not {language}")
    result = _look(root, language, args)
    flags: set[str] = set()
    for path in load_project(root).sources:
        try:
            flags |= find_flags(path)
        except UNPARSABLE:
            continue  # The check says so.
    found = migrate.plan(result, flags)
    found.unsure = [name for _, name in result.unsure]
    if outside := [path for path in found.files if not is_inside(path, root)]:
        raise ProjectError(f"{outside[0].name} is outside of the project, so nothing is changed")
    if args.write:
        write_files(found.files)
    show = report.migration_as_json if args.format == "json" else report.migration
    print(show(found, root, args.write and bool(found.files)))
    for name, reason in (*result.failed, *((p.name, r) for p, r in result.unparsed)):
        print(report.printable(f"failed {name}: {reason}"), file=sys.stderr)
    if found.left or (found.files and not args.write):
        return 1
    if not result.checked and not result.unused:
        return 2
    return 2 if result.is_incomplete else 0


def _age(args: argparse.Namespace) -> int:
    root, language = _of_project(args)
    if language not in age.LANGUAGES:
        raise ProjectError(f"this works for {' and '.join(age.LANGUAGES)}, not for {language}")
    months = args.months if args.months is not None else age.configured(root)
    if not 0 <= months <= age.MAX_MONTHS:
        raise ProjectError(f"--months must be from 0 to {age.MAX_MONTHS}")
    found = age.check(root, language, months, args.index_url)
    print(report.ages_as_json(found) if args.format == "json" else report.ages(found))
    if any(entry.is_too_new for entry in found.entries):
        return 1
    return 2 if found.failed or not found.entries else 0


def _snippet(args: argparse.Namespace) -> int:
    file = Path(args.file)
    try:
        data = (
            sys.stdin.buffer.read(snippet.MAX_CODE + 1) if args.file == "-" else read_source(file)
        )
        code = data.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProjectError(f"cannot read the code: {exc}") from exc
    language = args.language
    if language == "auto":
        scripts = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
        language = "javascript" if file.suffix in scripts else "python"
    found = check_code(code, language, args.versions, args.path, args.index_url)
    print(report.snippets_as_json(found) if args.format == "json" else report.snippets(found))
    if found.problems:
        return 1
    return 0 if found.is_complete else 2


def check_code(
    code: str,
    language: str,
    versions: list[str] | None = None,
    path: Path | None = None,
    url: str | None = None,
) -> snippet.Report:
    """``versions`` are such as httpx@0.27.0, and win against those in the project's lock file."""
    known: snippet.Versions = {}
    if path:
        root = path.resolve()
        with suppress(ProjectError):  # The code can still be checked.
            known.update(review.declared(root, language))
        locked = read_lock(root, language)[1]
        known.update({name: found[-1] for name, found in locked.items()})
    for name, version in Upgrade.parse(versions or []).targets.items():
        if version is None:
            raise ProjectError(f"which version of {name}? write {name}@VERSION")
        known[name] = version
    return snippet.check(code, language, known, url)


def _watch(args: argparse.Namespace, rounds: int = 0) -> int:
    inner = _parse(args.words)
    if inner.command not in ("check", "upgrade", "safe", "security", "age"):
        raise ProjectError(f"cannot watch {inner.command}")
    if not args.every > 0:
        raise ProjectError("--every must be more than 0")
    root = (inner.path or Path()).resolve()
    written = [inner.summary, inner.html, inner.sarif, inner.save_baseline]
    ignored = {path.resolve() for path in written if path}
    output = sys.stdout if inner.format == "text" else sys.stderr
    folder = root.parent if root.is_file() else root
    return watch.loop(
        folder,
        lambda: main(args.words),
        lambda text: print(report.printable(text.strip()), file=output, flush=True),
        args.every,
        ignored,
        rounds,
    )


def _view(args: argparse.Namespace) -> int:
    inner = _parse(args.words)
    if inner.command not in ("check", "upgrade") or inner.all or inner.fix:
        raise ProjectError("this shows a check or an upgrade of one project")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ProjectError("this needs a terminal; leave out `view` for plain text")
    root = inner.path.resolve() if inner.path else Path.cwd()
    if inner.language == "auto":
        _require_project(root)
    language = _language(root) if inner.language == "auto" else inner.language
    base = root.parent if root.is_file() else root
    results: list[Result] = []

    def load() -> screen.View:
        results.append(_look(root, language, inner))
        return report.view(results[-1], base, root.name)

    screen.show(load)
    return _exit_code(results[-1], inner.strict)


def _diff(args: argparse.Namespace) -> int:
    root = (args.path or Path()).resolve()
    url, against, tag = args.index_url, args.against, args.against_git
    if args.package is None:
        if against and tag:
            raise ProjectError("use --against or --against-git, not both")
        if args.language == "auto":
            _require_project(root)
        language = _language(root) if args.language == "auto" else args.language
        result = compare_versions.own(root, language, against, tag, url)
    else:
        if args.old is None:
            raise ProjectError(f"which version? for example: depfloor diff {args.package} 1.0.0")
        if against or tag:
            raise ProjectError("--against and --against-git are for a project, not a package")
        result = _diff_of(args)
    show = {"json": report.diff_as_json, "markdown": report.diff_as_markdown}.get(args.format)
    print(show(result) if show else report.diff(result, args.verbose))
    if result.breaks:
        return 0 if result.is_own and result.is_announced else 1
    # Never let a comparison of nothing look like a pass.
    return 2 if result.is_empty or result.is_open else 0


def _diff_of(args: argparse.Namespace) -> compare_versions.Diff:
    languages = [args.language]
    if args.language == "auto":
        here = Path.cwd()
        found = _language(here) if _has_project(here) else "python"
        languages = list(dict.fromkeys((found, "python", "javascript")))
        if args.package.startswith("@"):
            languages = ["javascript"]
        elif ":" in args.package:
            languages = ["java"]
    problem = None
    for language in languages:
        if language not in compare_versions.LANGUAGES:
            continue
        try:
            return compare_versions.between(
                args.package, args.old, args.new, language, args.index_url
            )
        except ProjectError as exc:
            # Another registry may have a package of this name, too.
            problem = problem or exc
            if not str(exc).startswith("HTTP 404") and "there is no release" not in str(exc):
                raise
    raise problem or ProjectError("no registry to ask")


def _test(args: argparse.Namespace) -> int:
    from . import suite

    root = (args.path or Path()).resolve()
    _require_project(root)
    language = _language(root)
    if language != "python":
        hint = "; try: cargo +nightly test -Z direct-minimal-versions" if language == "rust" else ""
        raise ProjectError(f"this only runs the tests of Python projects, not of {language}{hint}")
    runs = suite.run(
        root,
        args.test_command or ["pytest"],
        args.python,
        args.at,
        args.extra_packages,
        args.group,
        args.only,
    )
    print(report.runs(runs))
    if any(run.outcome == "failed" for run in runs):
        return 1
    return 2 if any(run.outcome != "passed" for run in runs) else 0


def _init(args: argparse.Namespace) -> int:
    from . import workflows

    root = (args.path or Path()).resolve()
    projects = [(folder.relative_to(root).as_posix(), name) for folder, name in find_projects(root)]
    if not projects:
        raise ProjectError(f"found no project in {root} or below")
    options = (args.tests, args.diff, args.updates, args.comment, args.security_tab)
    written = list(workflows.write(root, projects, *options))
    for file, is_new in written:
        shown = file.relative_to(root).as_posix()
        print(report.printable(f"wrote {shown}" if is_new else f"{shown} is there already: kept"))
    if any(is_new for _, is_new in written):
        print("Commit and push it. GitHub then checks each pull request, and once a week.")
    return 0


def _when(args: argparse.Namespace) -> int:
    languages = [args.language]
    if args.language == "auto":
        languages = _likely(args.package, args.name)
    answers: list[tuple[History, str]] = []
    problem = None
    for language in languages:
        try:
            answers.append((when(args.package, args.name, language, args.index_url), language))
        except ProjectError as exc:
            problem = problem or exc
            continue
        if answers[-1][0].kind not in ("unsure", "never"):
            break
    if not answers:
        raise problem or ProjectError("no registry to ask")
    # Another registry may have an unrelated package of the same name.
    decided = answers[-1][0].kind not in ("unsure", "never")
    answer, language = answers[-1 if decided else 0]
    show = report.history_as_json if args.format == "json" else report.history
    print(show(answer, language))
    return {"unsure": 2, "never": 1}.get(answer.kind, 0)


def _likely(package: str, name: str) -> list[str]:
    """Languages to try, as few names tell where they are from."""
    if package.startswith("@"):
        return ["javascript"]
    if "/" in package or "\\" in name:
        return ["php"]
    if "::" in name:
        return ["rust"]
    here = Path.cwd()
    found = _language(here) if _has_project(here) else "python"
    return list(dict.fromkeys(n for n in (found, "python", "javascript") if n in LANGUAGES))


def _language(root: Path) -> str:
    if root.is_file() and root.suffix.lower() in PROGRAMS:
        return PROGRAMS[root.suffix.lower()]
    if root.suffix == ".csproj" or any(root.glob("*.csproj")):
        return "csharp"
    if any((root / name).is_file() for name in ("setup.py", "setup.cfg")):
        return "python"
    if (root / "pyproject.toml").is_file():
        # Without dependencies of its own, it may only configure tools.
        content = read_pyproject(root)
        has_project = "project" in content or "poetry" in table(content, "tool")
        manifests = ("package.json", "Cargo.toml", "composer.json", "go.mod", "pubspec.yaml", *JAVA)
        others = any((root / name).is_file() for name in manifests)
        if has_project or not (others or ruby_project.is_project(root)):
            return "python"
    if (root / "composer.json").is_file():
        return "php"  # Its package.json is usually for the frontend.
    if (root / "go.mod").is_file():
        return "go"
    if any((root / name).is_file() for name in JAVA):
        return "java"
    # Many apps for phones have a Gemfile only for their tools, and a package.json.
    if any(root.glob("*.gemspec")) or (root / "config/application.rb").is_file():
        return "ruby"
    if any(root.glob("*.py")) and _is_simple(root):
        return "python"  # Its package.json is for the frontend.
    if (root / "package.json").is_file():
        return "javascript"
    if (root / "Cargo.toml").is_file():
        return "rust"
    if (root / "pubspec.yaml").is_file():
        return "dart"
    if ruby_project.is_project(root):
        return "ruby"
    if any(root.glob("*.sln")) or any(root.glob("*.slnx")):
        return "csharp"
    if found := text_languages.languages_of(root):
        return found[0]
    return "python" if _is_simple(root) else _esoteric(root) or "python"


def _is_simple(root: Path) -> bool:
    """Whether it is Python code with a list of what it needs, but no package."""
    if environments.manifest(root) is None and not (root / "pyproject.toml").is_file():
        return False
    try:
        if environments.manifest(root) is None and not table(read_pyproject(root), "tool", "pixi"):
            return False
    except ProjectError:
        return False
    try:
        folders = [root, *(f for f in root.iterdir() if f.is_dir() and f.name[0] not in "._")]
    except OSError:
        return False
    return any(any(f.glob(f"*{s}")) for f in folders[:200] for s in SUFFIXES)


# Languages whose programs are checked one by one.
PROGRAMS = {
    **dict.fromkeys(shell.SUFFIXES, "shell"),
    **dict.fromkeys((".lol", ".lols"), "lolcode"),
    ".ws": "whitespace",
    **dict.fromkeys(intercal.SUFFIXES, "intercal"),
    **dict.fromkeys(piet.SUFFIXES, "piet"),
}
MANIFESTS = (
    *("pyproject.toml", "setup.py", "setup.cfg", "package.json", "composer.json", "Cargo.toml"),
    *("go.mod", *JAVA, "Gemfile", "pubspec.yaml", "Package.swift", "mix.exs", "rebar.config"),
    *("build.sbt", "deps.edn", "project.clj", "Project.toml"),
)


def _languages(root: Path) -> list[str]:
    """Every language that a directory has a project in."""
    found = []
    if any((root / name).is_file() for name in ("pyproject.toml", "setup.py", "setup.cfg")):
        try:
            content = read_pyproject(root)
        except ProjectError:
            content = {"project": {}}  # The check will say what is wrong.
        is_project = "project" in content or "poetry" in table(content, "tool")
        if is_project or any((root / name).is_file() for name in ("setup.py", "setup.cfg")):
            found.append("python")
    for name, language in (
        ("package.json", "javascript"), ("composer.json", "php"), ("Cargo.toml", "rust"),
        ("go.mod", "go"), ("pubspec.yaml", "dart"),
    ):  # fmt: skip
        if (root / name).is_file():
            found.append(language)
    if any((root / name).is_file() for name in JAVA):
        found.append("java")
    if any(root.glob("*.csproj")):
        found.append("csharp")
    if ruby_project.is_project(root):
        found.append("ruby")
    if "python" not in found and _is_simple(root):
        found.append("python")
    others = text_languages.languages_of(root)
    return found + [o for o in others if o != "cpp" or not found]


# Projects in these are copies, or made to be broken.
NOT_CHECKED = {
    "node_modules", "vendor", "venv", "env", "target", "dist", "build", "out", "bin", "obj",
    "site-packages", "__pycache__", "testdata", "fixtures", "__fixtures__",
}  # fmt: skip
MAX_FOLDERS = 100_000
MAX_DEPTH = 20


def find_projects(root: Path) -> Iterator[tuple[Path, str]]:
    if not root.is_dir():
        raise ProjectError(f"{root} is not a directory")
    seen = 0
    waiting = [(root, 0)]
    while waiting:
        folder, depth = waiting.pop()
        seen += 1
        if seen > MAX_FOLDERS:
            raise ProjectError(f"more than {MAX_FOLDERS} directories; name one of them instead")
        for language in _languages(folder):
            yield folder, language
        try:
            inner = [f for f in folder.iterdir() if f.is_dir()]
        except OSError:
            continue
        for path in sorted(inner, reverse=True):
            hidden = path.name.startswith(".") or path.name.lower() in NOT_CHECKED
            # Links could lead anywhere, or in circles.
            if (
                not hidden
                and depth < MAX_DEPTH
                and not path.is_symlink()
                and not path.is_junction()
            ):
                waiting.append((path, depth + 1))


def _esoteric(root: Path) -> str | None:
    """Pictures are not taken for Piet: most are only pictures."""
    if any(any(root.glob(pattern)) for pattern in ("*.lol", "*.lols")):
        return "lolcode"
    if any(root.glob("*.ws")):
        return "whitespace"
    if any(map(intercal.looks_right, root.glob("*.*i"))):
        return "intercal"
    has_scripts = any(any(root.glob(f"*{s}")) for s in shell.SUFFIXES)
    # Next to other projects, they are only tools.
    return "shell" if has_scripts and not _near(root, _has_packages) else None


def _near(root: Path, is_project: Callable[[Path], bool]) -> list[str]:
    try:
        folders = sorted(f for f in root.iterdir() if f.is_dir() and f.name[0] not in "._")
    except OSError:
        return []
    return [f.name for f in folders[:1000] if f.name != "node_modules" and is_project(f)]


def _has_packages(root: Path) -> bool:
    if any((root / name).is_file() for name in MANIFESTS) or _is_simple(root):
        return True
    return any(any(root.glob(p)) for p in ("*.csproj", "*.sln", "*.slnx", "*.gemspec")) or bool(
        text_languages.languages_of(root)
    )


def _has_project(root: Path) -> bool:
    return _has_packages(root) or bool(_esoteric(root))


def _require_project(root: Path) -> None:
    """Say what is missing, and which directories have it."""
    if not root.is_dir() or _has_project(root):
        return
    near = _near(root, _has_project)
    if near:
        more = " and others" if len(near) > 5 else ""
        hint = f"check one of its directories instead: {', '.join(near[:5])}{more}"
    else:
        hint = (
            f"looked for {', '.join(MANIFESTS)}, *.gemspec, *.csproj, "
            "*.rockspec, DESCRIPTION, conanfile.txt, vcpkg.json and CMakeLists.txt, and for Python "
            f"code also for {', '.join(environments.FILES[:3])}, pixi.toml and environment.yml"
        )
    raise ProjectError(f"no project found in {root}; {hint}")


def _check(root: Path, language: str, args: argparse.Namespace) -> Result:
    locate = not args.no_locate
    upgrade = None
    if args.command in UPGRADES:
        if language in PROGRAMS_ONLY:
            raise ProjectError(f"{language} programs have no dependencies to upgrade")
        if args.command == "review":
            upgrade = _changes(root, language, args.base)
        else:
            upgrade = Upgrade.parse(args.packages)
            upgrade.lock, upgrade.locked = read_lock(root, language)
    if language == "lolcode":
        return lolcode.check(root)
    if language in PROGRAMS_ONLY:
        if args.between or args.fix:
            raise ProjectError(f"--between and --fix do not apply to {language}")
        checks = {"whitespace": whitespace, "intercal": intercal, "piet": piet, "shell": shell}
        return checks[language].check(root)  # type: ignore[no-any-return]
    if language in TEXT:
        kind = TEXT[language]
        if not kind.has_ranges:
            _refuse_ranges(args)
        elif args.fix:
            raise ProjectError(f"--fix cannot change the files of {language} projects yet")
        other = kind.load(root)
        if isinstance(upgrade, review.Review):
            upgrade.adapt(other)
        if not other.sources:
            raise NoSourcesError(f"{kind.missing}; set source in {CONFIG}")
        return text_languages.check(kind, other, args.index_url, locate, args.between, upgrade)
    if language == "javascript":
        js_project = javascript_project.load_project(root)
        if not js_project.sources:
            raise NoSourcesError('no source files found; set "depfloor": {"source": [...]}')
        registry = Registry(args.index_url or DEFAULT_REGISTRY)
        return javascript_check.check(js_project, registry, locate, args.between, upgrade)
    if language == "php":
        php = php_project.load_project(root)
        if not php.sources:
            raise NoSourcesError('no source files found; set "source" in "extra.depfloor"')
        packagist = PhpRegistry(args.index_url or DEFAULT_PACKAGIST)
        return php_check.check(php, packagist, locate, args.between, upgrade)
    if language == "ruby":
        if args.fix:
            raise ProjectError("--fix cannot change a Gemfile or a gemspec yet")
        gems = ruby_project.load_project(root)
        if not gems.sources:
            raise NoSourcesError("no .rb files found in lib, app, config, exe or bin")
        rubygems = GemRegistry(args.index_url or DEFAULT_RUBYGEMS)
        return ruby_check.check(gems, rubygems, locate, args.between, upgrade)
    if language == "dart":
        if args.fix:
            raise ProjectError("--fix cannot change a pubspec.yaml yet")
        dart = dart_project.load_project(root)
        if not dart.sources:
            raise NoSourcesError("no .dart files found in lib or bin")
        pub = PubRegistry(args.index_url or DEFAULT_PUB)
        return dart_check.check(dart, pub, locate, args.between, upgrade)
    if language == "go":
        module = go_project.load_project(root)
        if isinstance(upgrade, review.Review):
            upgrade.adapt(module)
        _refuse_ranges(args)
        if not module.sources:
            raise NoSourcesError("no source files found")
        return go_check.check(module, GoRegistry(args.index_url or DEFAULT_PROXY), locate, upgrade)
    if language == "java":
        _refuse_ranges(args)
        maven = MavenRegistry(args.index_url or DEFAULT_MAVEN)
        maven.any_major = upgrade is not None
        java = java_project.load_project(root, maven)
        if isinstance(upgrade, review.Review):
            upgrade.adapt(java)
        if not java.sources:
            raise NoSourcesError("no .java or .kt files found; set the property depfloor.source")
        return java_check.check(java, maven, locate, upgrade)
    if language == "csharp":
        _refuse_ranges(args)
        csharp = csharp_project.load_project(root)
        if isinstance(upgrade, review.Review):
            upgrade.adapt(csharp)
        if not csharp.sources:
            raise NoSourcesError("no source files found; set the property DepfloorSource")
        nuget = NugetRegistry(args.index_url or DEFAULT_NUGET)
        nuget.any_major = upgrade is not None
        return csharp_check.check(csharp, nuget, locate, upgrade)
    if language == "rust":
        crate = rust_project.load_project(root)
        if not crate.sources:
            raise NoSourcesError("no source files found; set package.metadata.depfloor.source")
        crates = CrateRegistry(args.index_url or DEFAULT_CRATES)
        return rust_check.check(crate, crates, locate, args.between, upgrade)
    project = load_project(root)
    if not project.sources:
        raise NoSourcesError("no source files found; set tool.depfloor.source")
    return check(project, Index(args.index_url or DEFAULT_INDEX), locate, args.between, upgrade)


def _load_pinned(root: Path, language: str) -> Any:
    """A project of a language in which each dependency has one version."""
    if language == "go":
        return go_project.load_project(root)
    if language == "csharp":
        return csharp_project.load_project(root)
    if language == "java":
        return java_project.load_project(root)
    return TEXT[language].load(root)


def _changes(root: Path, language: str, base: str) -> Upgrade:
    found = review.prepare(root, language, base, lambda folder: _load_pinned(folder, language))
    if not found.changed:
        if found.unclear:
            raise ProjectError("; ".join(f"{name}: {why}" for name, why in found.unclear))
        text = f"no dependency has another version than in {base}"
        if found.new and not found.before:
            text = f"every dependency is new since {base}, so there is nothing to compare"
        raise NothingChangedError(text, found.notes)
    return found


def _refuse_ranges(args: argparse.Namespace) -> None:
    if args.between or args.fix:
        raise ProjectError("--between and --fix are only for languages with ranges of versions")


def _look(root: Path, language: str, args: argparse.Namespace) -> Result:
    """Check, and find out what helps with what was found."""
    result = _check(root, language, args)
    if not args.no_locate:
        suggest.advise(result)
    if isinstance(result.upgrade, review.Review):
        result.failed += result.upgrade.unclear
        result.notes += result.upgrade.notes
    if args.notes and args.index_url:  # Others must not get the names of private packages.
        result.notes.append("no release notes, as those are only for the usual registry")
    elif args.notes:
        notes.add(result, language)
    return result


def _run(args: argparse.Namespace) -> int:
    root = args.path.resolve()
    if args.all:
        return _run_all(root, args)
    # A single program can be checked, too; show its path as seen from its directory.
    base = root.parent if root.is_file() else root
    if args.language == "auto":
        _require_project(root)
    language = _language(root) if args.language == "auto" else args.language
    known = load_baseline(args.baseline) if args.baseline else set()
    title = root.name or "project"
    try:
        result = _check_and_fix(root, language, args, base)
    except NothingChangedError as exc:
        return _nothing_changed(args, str(exc), exc.notes)
    except ProjectError as exc:
        if args.command == "review":  # What an earlier run wrote would be wrong now.
            _write_files(args, [web.Part(title, None, str(exc))], base)
        raise
    if args.save_baseline:
        return _save_baseline(args.save_baseline, [result])
    if args.baseline:
        hide_known(result, known, args.baseline.parent)
    if args.format == "json":
        print(report.as_json(result, base))
    elif args.format == "github":
        # GitHub wants paths as seen from the root of the repository.
        here = Path.cwd().resolve()
        print(report.github(result, here if base.is_relative_to(here) else base))
    else:
        print(report.text(result, base, args.verbose, args.guards))
    if args.summary:
        _add_summary(args.summary, report.summary(result, base))
    _write_files(args, [web.Part(title, result)], base)
    return _exit_code(result, args.strict)


def _nothing_changed(args: argparse.Namespace, text: str, notes: list[str]) -> int:
    """A pull request that changes no version."""
    if args.format == "json":
        print(json.dumps({"findings": [], "checked": [], "notes": [text, *notes]}))
    else:
        print("\n".join(map(report.printable, (text, *notes))))
    if args.summary:
        _add_summary(args.summary, report.markdown_text(f"depfloor: {text}"))
    _write_files(args, [], Path.cwd())
    return 0


def _write_files(args: argparse.Namespace, parts: list[web.Part], base: Path) -> None:
    """Those that were asked for, besides what is printed."""
    here = Path.cwd().resolve()
    # GitHub wants paths as seen from the root of the repository.
    top = here if args.format == "github" and base.is_relative_to(here) else base
    if args.html:
        _write_file(args.html, report.web_page(parts, base))
    if args.sarif:
        # GitHub replaces what it got before under the same name.
        place = base.relative_to(here).as_posix() if base.is_relative_to(here) else base.name
        name = f"depfloor/{args.command}/{args.language}/{place}/"
        _write_file(args.sarif, report.sarif_of(parts, top, name))
    if args.comment:
        _write_file(args.comment, report.comment(parts, top, args.base))


def _write_file(file: Path, text: str) -> None:
    try:
        file.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ProjectError(f"cannot write {file.name}: {exc.strerror or exc}") from exc


def _add_summary(file: Path, text: str) -> None:
    try:
        with file.open("a", encoding="utf-8", newline="\n") as target:
            target.write(text + "\n")
    except OSError as exc:
        raise ProjectError(f"cannot write {file.name}: {exc.strerror or exc}") from exc


def _check_and_fix(root: Path, language: str, args: argparse.Namespace, base: Path) -> Result:
    result = _look(root, language, args)
    if args.fix and any(f.kind == "too-new" for f in result.findings):
        changes, left = fix(root, language, result)
        # Keep the output of the other formats readable for programs.
        output = sys.stdout if args.format == "text" else sys.stderr
        print(report.fixed(changes, left, base), file=output)
        if changes:
            result = _look(root, language, args)
    return result


def _exit_code(result: Result, strict: bool = False) -> int:
    if result.findings or (strict and (result.deprecated or result.unlisted or result.absent)):
        return 1
    # Never let a run that checked nothing look like a pass.
    return 2 if result.is_incomplete else 0


def _save_baseline(file: Path, results: list[Result]) -> int:
    count = save_baseline(file, results)
    print(f"saved {count} known problem{'s' * (count != 1)} in {file}")
    broken = any(result.is_incomplete for result in results)
    if broken:
        print("depfloor: some could not be checked, so it may lack problems", file=sys.stderr)
    return 2 if broken else 0


def _run_all(root: Path, args: argparse.Namespace) -> int:
    """Check every project in the directory and below it."""
    known = load_baseline(args.baseline) if args.baseline else set()
    here = Path.cwd().resolve()
    base = here if args.format == "github" and root.is_relative_to(here) else root
    codes, results, entries = [], [], []
    without_sources = unchanged = 0
    parts: list[web.Part] = []
    unchanged_notes: list[str] = []
    for folder, language in find_projects(root):
        if args.language not in ("auto", language):
            continue
        name = folder.relative_to(root).as_posix()
        title = f"{'this directory' if name == '.' else name} ({language})"
        try:
            result = _check_and_fix(folder, language, args, root)
        except (NoSourcesError, WorkspaceError):
            without_sources += 1
            continue
        except NothingChangedError as exc:
            unchanged += 1
            unchanged_notes += [f"{title}: {note}" for note in exc.notes]
            continue
        except ProjectError as exc:
            codes.append(2)
            parts.append(web.Part(title, None, str(exc)))
            entries.append({"path": name, "language": language, "error": str(exc)})
            if args.format != "json":
                print(report.printable(f"== {title}\nfailed: {exc}".replace("\n", " | ")) + "\n")
            continue
        results.append(result)
        parts.append(web.Part(title, result))
        if args.baseline:
            hide_known(result, known, args.baseline.parent)
        codes.append(_exit_code(result, args.strict))
        if args.summary:
            _add_summary(args.summary, report.summary(result, root, title))
        entries.append({"path": name, "language": language, **report.as_dict(result, root)})
        if args.format == "github":
            print(report.github(result, base))
        elif args.format == "text" and not args.save_baseline:
            print(
                report.printable(f"== {title}")
                + f"\n{report.text(result, root, args.verbose, args.guards)}\n"
            )
    if not codes and unchanged:
        text = f"no dependency has another version than in {args.base}"
        return _nothing_changed(args, text, unchanged_notes)
    _write_files(args, parts, base)
    if not codes:
        raise ProjectError(f"found nothing to check in {root} and below")
    if args.save_baseline:
        return max(
            _save_baseline(args.save_baseline, results),
            2 * (2 in codes and len(codes) > len(results)),
        )
    if args.format == "json":
        print(json.dumps({"projects": entries}, indent=2))
    else:
        found = sum(len(r.findings) for r in results)
        failed = codes.count(2)
        more = f"; {failed} could not be checked completely" if failed else ""
        more += f"; {without_sources} without source code" if without_sources else ""
        count = f"{len(codes)} project{'s' * (len(codes) != 1)}"
        print(f"{count} checked, {found} problem{'s' * (found != 1)} found{more}")
    return 1 if 1 in codes else max(codes)


# Those that compare the versions in use with newer ones.
UPGRADES = ("upgrade", "safe", "migrate", "security", "review")
RUN: dict[str, Callable[[argparse.Namespace], int]] = {
    "when": _when,
    "diff": _diff,
    "test": _test,
    "init": _init,
    "safe": _safe,
    "migrate": _migrate,
    "security": _security,
    "age": _age,
    "snippet": _snippet,
    "watch": _watch,
    "view": _view,
}
