"""Command line entry point."""

from __future__ import annotations

import argparse
import io
import json
import sys
import warnings
from collections.abc import Iterator
from pathlib import Path

from . import __version__, intercal, lolcode, piet, report, whitespace
from .baseline import hide_known
from .baseline import load as load_baseline
from .baseline import save as save_baseline
from .check import Result, check
from .csharp import check as csharp_check
from .csharp import project as csharp_project
from .csharp.registry import DEFAULT_REGISTRY as DEFAULT_NUGET
from .csharp.registry import NugetRegistry
from .dart import check as dart_check
from .dart import project as dart_project
from .dart.registry import DEFAULT_REGISTRY as DEFAULT_PUB
from .dart.registry import PubRegistry
from .fix import fix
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
from .javascript.registry import DEFAULT_REGISTRY, Registry
from .metadata import ProjectError, read_pyproject, table
from .php import check as php_check
from .php import project as php_project
from .php.registry import DEFAULT_REGISTRY as DEFAULT_PACKAGIST
from .php.registry import PhpRegistry
from .project import load_project
from .ruby import check as ruby_check
from .ruby import project as ruby_project
from .ruby.registry import DEFAULT_REGISTRY as DEFAULT_RUBYGEMS
from .ruby.registry import GemRegistry
from .rust import check as rust_check
from .rust import project as rust_project
from .rust.registry import DEFAULT_REGISTRY as DEFAULT_CRATES
from .rust.registry import CrateRegistry
from .upgrade import Upgrade, read_lock

EPILOG = """\
examples:
  depfloor                       check the project in this directory
  depfloor web                   check the one in the directory web
  depfloor --fix                 raise the lower bounds that are too low
  depfloor --language javascript check package.json, not pyproject.toml
  depfloor --all                 check every project below this directory

other commands (each has its own --help):
  depfloor upgrade pydantic      what breaks if you upgrade a dependency
  depfloor when react useState   in which release something was added
  depfloor mcp                   serve these to AI assistants (MCP)

exit codes:
  0  no problems
  1  problems found
  2  the check could not be completed
"""


class NoSourcesError(ProjectError):
    pass


PACKAGED = ("python", "javascript", "rust", "php", "go", "java", "csharp", "ruby", "dart")
JAVA = ("pom.xml", "build.gradle", "build.gradle.kts")


def main(argv: list[str] | None = None) -> int:
    # What is read from an archive has a limit, so Python need not warn about each file.
    warnings.filterwarnings("ignore", "Overlapped entries", UserWarning)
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
        choices=["auto", *PACKAGED, "lolcode", "whitespace", "intercal", "piet"],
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
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
    parser.add_argument("--version", action="version", version=f"depfloor {__version__}")
    parser.set_defaults(command="check", packages=[])
    words = sys.argv[1:] if argv is None else argv
    if words and words[0] in COMMANDS:
        args = COMMANDS[words[0]]().parse_args(words[1:], parser.parse_args([]))
        args.command = words[0]
    else:
        args = parser.parse_args(words)
    if args.fix and args.no_locate:
        parser.error("--fix needs to know the releases that --no-locate does not search for")

    # Never fail to print a file name that the console's encoding lacks.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    try:
        if args.command == "mcp":
            from .mcp import serve

            return serve(sys.stdin.buffer, sys.stdout.buffer)
        return _when(args) if args.command == "when" else _run(args)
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
    _add_common(parser, PACKAGED)
    parser.add_argument("--no-locate", action="store_true", help="fewer downloads")
    parser.add_argument("-v", "--verbose", action="store_true", help="list everything checked")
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


def _add_common(parser: argparse.ArgumentParser, languages: tuple[str, ...]) -> None:
    keep = argparse.SUPPRESS
    parser.add_argument("--format", choices=["text", "json", "github"], default=keep)
    parser.add_argument("--language", choices=languages, default=keep)
    parser.add_argument("--index-url", default=keep, help="another index or registry")


def _mcp_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="depfloor mcp",
        description="Serve depfloor to AI assistants with the Model Context Protocol, over "
        "standard input and output. It can read projects, but not change them.",
    )


COMMANDS = {"upgrade": _upgrade_parser, "when": _when_parser, "mcp": _mcp_parser}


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
    *("go.mod", *JAVA, "Gemfile", "pubspec.yaml"),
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
    return found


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
    return "intercal" if any(map(intercal.looks_right, root.glob("*.*i"))) else None


def _has_project(root: Path) -> bool:
    if any((root / name).is_file() for name in MANIFESTS):
        return True
    return any(any(root.glob(p)) for p in ("*.csproj", "*.sln", "*.slnx", "*.gemspec")) or bool(
        _esoteric(root)
    )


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
        hint = f"looked for {', '.join(MANIFESTS)}, *.gemspec and *.csproj"
    raise ProjectError(f"no project found in {root}; {hint}")


def _check(root: Path, language: str, args: argparse.Namespace) -> Result:
    locate = not args.no_locate
    upgrade = None
    if args.command == "upgrade":
        if language in ("lolcode", "whitespace", "intercal", "piet"):
            raise ProjectError(f"{language} programs have no dependencies to upgrade")
        upgrade = Upgrade.parse(args.packages)
        upgrade.lock, upgrade.locked = read_lock(root, language)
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
        _refuse_ranges(args)
        if not module.sources:
            raise NoSourcesError("no source files found")
        return go_check.check(module, GoRegistry(args.index_url or DEFAULT_PROXY), locate, upgrade)
    if language == "java":
        _refuse_ranges(args)
        maven = MavenRegistry(args.index_url or DEFAULT_MAVEN)
        maven.any_major = upgrade is not None
        java = java_project.load_project(root, maven)
        if not java.sources:
            raise NoSourcesError("no .java or .kt files found; set the property depfloor.source")
        return java_check.check(java, maven, locate, upgrade)
    if language == "csharp":
        _refuse_ranges(args)
        csharp = csharp_project.load_project(root)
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


def _refuse_ranges(args: argparse.Namespace) -> None:
    if args.between or args.fix:
        raise ProjectError("--between and --fix are only for languages with ranges of versions")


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
    result = _check_and_fix(root, language, args, base)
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
        print(report.text(result, base, args.verbose))
    return _exit_code(result)


def _check_and_fix(root: Path, language: str, args: argparse.Namespace, base: Path) -> Result:
    result = _check(root, language, args)
    if args.fix and any(f.kind == "too-new" for f in result.findings):
        changes, left = fix(root, language, result)
        # Keep the output of the other formats readable for programs.
        output = sys.stdout if args.format == "text" else sys.stderr
        print(report.fixed(changes, left, base), file=output)
        if changes:
            result = _check(root, language, args)
    return result


def _exit_code(result: Result) -> int:
    if result.findings:
        return 1
    # Never let a run that checked nothing look like a pass.
    return 2 if _is_incomplete(result) else 0


def _is_incomplete(result: Result) -> bool:
    if result.failed or result.unparsed or result.is_unmet:
        return True
    return bool(result.skipped) and not result.checked


def _save_baseline(file: Path, results: list[Result]) -> int:
    count = save_baseline(file, results)
    print(f"saved {count} known problem{'s' * (count != 1)} in {file}")
    broken = any(map(_is_incomplete, results))
    if broken:
        print("depfloor: some could not be checked, so it may lack problems", file=sys.stderr)
    return 2 if broken else 0


def _run_all(root: Path, args: argparse.Namespace) -> int:
    """Check every project in the directory and below it."""
    known = load_baseline(args.baseline) if args.baseline else set()
    here = Path.cwd().resolve()
    base = here if args.format == "github" and root.is_relative_to(here) else root
    codes, results, entries = [], [], []
    without_sources = 0
    for folder, language in find_projects(root):
        if args.language not in ("auto", language):
            continue
        name = folder.relative_to(root).as_posix()
        title = f"{'this directory' if name == '.' else name} ({language})"
        try:
            result = _check_and_fix(folder, language, args, root)
        except NoSourcesError:
            without_sources += 1
            continue
        except ProjectError as exc:
            codes.append(2)
            entries.append({"path": name, "language": language, "error": str(exc)})
            if args.format != "json":
                print(report.printable(f"== {title}\nfailed: {exc}".replace("\n", " | ")) + "\n")
            continue
        results.append(result)
        if args.baseline:
            hide_known(result, known, args.baseline.parent)
        codes.append(_exit_code(result))
        entries.append({"path": name, "language": language, **report.as_dict(result, root)})
        if args.format == "github":
            print(report.github(result, base))
        elif args.format == "text" and not args.save_baseline:
            print(
                report.printable(f"== {title}") + f"\n{report.text(result, root, args.verbose)}\n"
            )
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
