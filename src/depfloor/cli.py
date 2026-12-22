"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from . import __version__, lolcode, report
from .check import Result, check
from .fix import fix
from .index import DEFAULT_INDEX, Index
from .javascript import check as javascript_check
from .javascript import project as javascript_project
from .javascript.registry import DEFAULT_REGISTRY, Registry
from .metadata import ProjectError, read_pyproject, table
from .php import check as php_check
from .php import project as php_project
from .php.registry import DEFAULT_REGISTRY as DEFAULT_PACKAGIST
from .php.registry import PhpRegistry
from .project import load_project
from .rust import check as rust_check
from .rust import project as rust_project
from .rust.registry import DEFAULT_REGISTRY as DEFAULT_CRATES
from .rust.registry import CrateRegistry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="depfloor",
        description="Check that your code works at both ends of its declared dependency ranges, "
        "without installing or running anything.",
        epilog="Exit codes: 0 no problems, 1 problems found, 2 the check could not be completed.",
    )
    parser.add_argument("path", nargs="?", default=".", type=Path, help="project directory")
    parser.add_argument("--format", choices=["text", "json", "github"], default="text")
    parser.add_argument(
        "--language",
        choices=["auto", "python", "javascript", "rust", "php", "lolcode"],
        default="auto",
        help="what to check if the directory has several kinds of projects (default: the first)",
    )
    parser.add_argument(
        "--index-url",
        help="another index or registry "
        f"(default: {DEFAULT_INDEX}, npm's, crates.io's or Packagist's)",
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
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
    parser.add_argument("--version", action="version", version=f"depfloor {__version__}")
    args = parser.parse_args(argv)
    if args.fix and args.no_locate:
        parser.error("--fix needs to know the releases that --no-locate does not search for")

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


def _language(root: Path) -> str:
    if root.is_file() and root.suffix in (".lol", ".lols"):
        return "lolcode"
    if any((root / name).is_file() for name in ("setup.py", "setup.cfg")):
        return "python"
    if (root / "pyproject.toml").is_file():
        # Without dependencies of its own, it may only configure tools.
        content = read_pyproject(root)
        has_project = "project" in content or "poetry" in table(content, "tool")
        manifests = ("package.json", "Cargo.toml", "composer.json")
        others = any((root / name).is_file() for name in manifests)
        if has_project or not others:
            return "python"
    if (root / "composer.json").is_file():
        return "php"  # Its package.json is usually for the frontend.
    if (root / "package.json").is_file():
        return "javascript"
    if (root / "Cargo.toml").is_file():
        return "rust"
    return "lolcode" if any(root.glob("*.lol")) else "python"


def _check(root: Path, language: str, args: argparse.Namespace) -> Result:
    locate = not args.no_locate
    if language == "lolcode":
        return lolcode.check(root)
    if language == "javascript":
        js_project = javascript_project.load_project(root)
        if not js_project.sources:
            raise ProjectError('no source files found; set "depfloor": {"source": [...]}')
        registry = Registry(args.index_url or DEFAULT_REGISTRY)
        return javascript_check.check(js_project, registry, locate, args.between)
    if language == "php":
        php = php_project.load_project(root)
        if not php.sources:
            raise ProjectError('no source files found; set "source" in "extra.depfloor"')
        packagist = PhpRegistry(args.index_url or DEFAULT_PACKAGIST)
        return php_check.check(php, packagist, locate, args.between)
    if language == "rust":
        crate = rust_project.load_project(root)
        if not crate.sources:
            raise ProjectError("no source files found; set package.metadata.depfloor.source")
        crates = CrateRegistry(args.index_url or DEFAULT_CRATES)
        return rust_check.check(crate, crates, locate, args.between)
    project = load_project(root)
    if not project.sources:
        raise ProjectError("no source files found; set tool.depfloor.source")
    return check(project, Index(args.index_url or DEFAULT_INDEX), locate, args.between)


def _run(args: argparse.Namespace) -> int:
    root = args.path.resolve()
    # A single program can be checked, too; show its path as seen from its directory.
    base = root.parent if root.is_file() else root
    language = _language(root) if args.language == "auto" else args.language
    result = _check(root, language, args)
    if args.fix and any(f.kind == "too-new" for f in result.findings):
        changes, left = fix(root, language, result)
        # Keep the output of the other formats readable for programs.
        output = sys.stdout if args.format == "text" else sys.stderr
        print(report.fixed(changes, left, base), file=output)
        if changes:
            result = _check(root, language, args)
    if args.format == "json":
        print(report.as_json(result, base))
    elif args.format == "github":
        print(report.github(result, base))
    else:
        print(report.text(result, base, args.verbose))
    if result.findings:
        return 1
    # Never let a run that checked nothing look like a pass.
    incomplete = result.failed or result.unparsed or (result.skipped and not result.checked)
    return 2 if incomplete else 0
