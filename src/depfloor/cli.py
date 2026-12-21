"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from . import __version__, report
from .check import check
from .index import DEFAULT_INDEX, Index
from .metadata import ProjectError
from .project import load_project


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="depfloor",
        description="Check that your code works at both ends of its declared dependency ranges, "
        "without installing or running anything.",
        epilog="Exit codes: 0 no problems, 1 problems found, 2 the check could not be completed.",
    )
    parser.add_argument("path", nargs="?", default=".", type=Path, help="project directory")
    parser.add_argument("--format", choices=["text", "json", "github"], default="text")
    parser.add_argument("--index-url", default=DEFAULT_INDEX, help="simple index with JSON support")
    parser.add_argument(
        "--no-locate",
        action="store_true",
        help="do not search for the release that added or removed each symbol (fewer downloads)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
    parser.add_argument("--version", action="version", version=f"depfloor {__version__}")
    args = parser.parse_args(argv)

    # Never fail to print a file name that the console's encoding lacks.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    try:
        return _run(args)
    except ProjectError as exc:
        print(report.printable(f"depfloor: {exc}"), file=sys.stderr)
    except Exception as exc:
        # An exit code of 1 would claim that there are findings.
        print(report.printable(f"depfloor: internal error: {exc!r}"), file=sys.stderr)
        print("Please report this.", file=sys.stderr)
    return 2


def _run(args: argparse.Namespace) -> int:
    root = args.path.resolve()
    project = load_project(root)
    if not project.sources:
        raise ProjectError("no source files found; set tool.depfloor.source")

    result = check(project, Index(args.index_url), locate=not args.no_locate)
    if args.format == "json":
        print(report.as_json(result, root))
    elif args.format == "github":
        print(report.github(result, root))
    else:
        print(report.text(result, root, args.verbose))
    if result.findings:
        return 1
    # Never let a run that checked nothing look like a pass.
    incomplete = result.failed or result.unparsed or (result.skipped and not result.checked)
    return 2 if incomplete else 0
