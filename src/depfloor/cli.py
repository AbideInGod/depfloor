"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from . import __version__, intercal, lolcode, piet, report, whitespace
from .check import Result, check
from .csharp import check as csharp_check
from .csharp import project as csharp_project
from .csharp.registry import DEFAULT_REGISTRY as DEFAULT_NUGET
from .csharp.registry import NugetRegistry
from .fix import fix
from .golang import check as go_check
from .golang import project as go_project
from .golang.registry import DEFAULT_REGISTRY as DEFAULT_PROXY
from .golang.registry import GoRegistry
from .index import DEFAULT_INDEX, Index
from .java import check as java_check
from .java import project as java_project
from .java.registry import DEFAULT_REGISTRY as DEFAULT_MAVEN
from .java.registry import MavenRegistry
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

EPILOG = """\
examples:
  depfloor                       check the project in this directory
  depfloor web                   check the one in the directory web
  depfloor --fix                 raise the lower bounds that are too low
  depfloor --language javascript check package.json, not pyproject.toml

exit codes:
  0  no problems
  1  problems found
  2  the check could not be completed
"""
JAVA = ("pom.xml", "build.gradle", "build.gradle.kts")


def main(argv: list[str] | None = None) -> int:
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
        choices=[
            *("auto", "python", "javascript", "rust", "php", "go", "java", "csharp"),
            *("lolcode", "whitespace", "intercal", "piet"),
        ],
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
        manifests = ("package.json", "Cargo.toml", "composer.json", "go.mod", *JAVA)
        others = any((root / name).is_file() for name in manifests)
        if has_project or not others:
            return "python"
    if (root / "composer.json").is_file():
        return "php"  # Its package.json is usually for the frontend.
    if (root / "go.mod").is_file():
        return "go"
    if any((root / name).is_file() for name in JAVA):
        return "java"
    if (root / "package.json").is_file():
        return "javascript"
    if (root / "Cargo.toml").is_file():
        return "rust"
    if any(root.glob("*.sln")) or any(root.glob("*.slnx")):
        return "csharp"
    return _esoteric(root) or "python"


# Languages whose programs are checked one by one.
PROGRAMS = {
    **dict.fromkeys((".lol", ".lols"), "lolcode"),
    ".ws": "whitespace",
    **dict.fromkeys(intercal.SUFFIXES, "intercal"),
    **dict.fromkeys(piet.SUFFIXES, "piet"),
}
MANIFESTS = (
    *("pyproject.toml", "setup.py", "setup.cfg", "package.json", "composer.json", "Cargo.toml"),
    *("go.mod", *JAVA),
)


def _esoteric(root: Path) -> str | None:
    """Pictures are not taken for Piet: most are only pictures."""
    if any(any(root.glob(pattern)) for pattern in ("*.lol", "*.lols")):
        return "lolcode"
    if any(root.glob("*.ws")):
        return "whitespace"
    return "intercal" if any(map(intercal.looks_right, root.glob("*.*i"))) else None


def _has_project(root: Path) -> bool:
    if any((root / name).is_file() for name in MANIFESTS):
        return True
    return any(any(root.glob(p)) for p in ("*.csproj", "*.sln", "*.slnx")) or bool(_esoteric(root))


def _require_project(root: Path) -> None:
    """Say what is missing, and which directories have it."""
    if not root.is_dir() or _has_project(root):
        return
    try:
        folders = sorted(f for f in root.iterdir() if f.is_dir() and f.name[0] not in "._")
        near = [f.name for f in folders[:1000] if f.name != "node_modules" and _has_project(f)]
    except OSError:
        near = []
    if near:
        more = " and others" if len(near) > 5 else ""
        hint = f"check one of its directories instead: {', '.join(near[:5])}{more}"
    else:
        hint = f"looked for {', '.join(MANIFESTS)} and *.csproj"
    raise ProjectError(f"no project found in {root}; {hint}")


def _check(root: Path, language: str, args: argparse.Namespace) -> Result:
    locate = not args.no_locate
    if language == "lolcode":
        return lolcode.check(root)
    if language in ("whitespace", "intercal", "piet"):
        if args.between or args.fix:
            raise ProjectError(f"--between and --fix do not apply to {language}")
        checks = {"whitespace": whitespace, "intercal": intercal, "piet": piet}
        return checks[language].check(root)  # type: ignore[no-any-return]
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
    if language == "go":
        module = go_project.load_project(root)
        _refuse_ranges(args)
        if not module.sources:
            raise ProjectError("no source files found")
        return go_check.check(module, GoRegistry(args.index_url or DEFAULT_PROXY), locate)
    if language == "java":
        _refuse_ranges(args)
        maven = MavenRegistry(args.index_url or DEFAULT_MAVEN)
        java = java_project.load_project(root, maven)
        if not java.sources:
            raise ProjectError(
                "no .java files found (Kotlin is not checked); set the property depfloor.source"
            )
        return java_check.check(java, maven, locate)
    if language == "csharp":
        _refuse_ranges(args)
        csharp = csharp_project.load_project(root)
        if not csharp.sources:
            raise ProjectError("no source files found; set the property DepfloorSource")
        nuget = NugetRegistry(args.index_url or DEFAULT_NUGET)
        return csharp_check.check(csharp, nuget, locate)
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


def _refuse_ranges(args: argparse.Namespace) -> None:
    if args.between or args.fix:
        raise ProjectError("--between and --fix are only for languages with ranges of versions")


def _run(args: argparse.Namespace) -> int:
    root = args.path.resolve()
    # A single program can be checked, too; show its path as seen from its directory.
    base = root.parent if root.is_file() else root
    if args.language == "auto":
        _require_project(root)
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
