"""Read a .csproj, what it inherits, and find the source files."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from xml.etree.ElementTree import Element

from ..metadata import ProjectError
from ..pinned import PinnedDependency, PinnedProject
from ..project import excluded
from .markup import read_xml

GENERATED = {"bin", "obj", "node_modules"}
NOT_SOURCE = GENERATED | {"tests", "test", "packages"}
PROPERTY = re.compile(r"\$\(([\w.-]+)\)")
IS_UNSET = re.compile(r"\s*'\$\(([\w.-]+)\)'\s*==\s*''\s*")
EXISTS = re.compile(r"\s*Exists\(\s*'([^']*)'\s*\)\s*", re.IGNORECASE)
# Windows opens these as devices, wherever they are.
DEVICE = re.compile(
    r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b9\u00b2\u00b3])[ .]*(?:\..*)?",
    re.IGNORECASE,
)
MAX_IMPORTS = 60
MAX_LINKED = 50_000  # files and folders to look at for one <Compile Include="..\\**" />
MAX_RELATED = 60
SDK_USINGS = (
    "System", "System.Collections.Generic", "System.IO", "System.Linq", "System.Net.Http",
    "System.Threading", "System.Threading.Tasks",
)  # fmt: skip
WEB_USINGS = (
    "System.Net.Http.Json", "Microsoft.AspNetCore.Builder", "Microsoft.AspNetCore.Hosting",
    "Microsoft.AspNetCore.Http", "Microsoft.AspNetCore.Routing",
    "Microsoft.Extensions.Configuration",
    "Microsoft.Extensions.DependencyInjection", "Microsoft.Extensions.Hosting",
    "Microsoft.Extensions.Logging",
)  # fmt: skip


@dataclass
class CsharpProject(PinnedProject):
    usings: set[str] = field(default_factory=set)  # namespaces that all files import
    aliases: dict[str, str] = field(default_factory=dict)
    # Files that are only read for the names of the types that they declare.
    related: list[Path] = field(default_factory=list)


@dataclass
class _Build:
    """What MSBuild would know after reading the files."""

    properties: dict[str, str | None] = field(default_factory=dict)  # None if it depends
    packages: dict[str, tuple[str, set[str]]] = field(default_factory=dict)  # name and versions
    central: dict[str, set[str]] = field(default_factory=dict)
    usings: set[str] = field(default_factory=set)
    aliases: dict[str, str] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    compiled: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    sdk: str = ""
    seen: set[Path] = field(default_factory=set)
    items: list[tuple[Element, Path]] = field(default_factory=list)

    def expand(self, text: str, here: Path) -> str | None:
        """The text with the values of properties, or None if one of them is unclear."""
        own = {"msbuildthisfiledirectory": f"{here.parent}/", "msbuildprojectdirectory": None}
        for _ in range(10):
            names = PROPERTY.findall(text)
            if not names:
                return text if "$(" not in text and "@(" not in text else None
            for name in names:
                value = own.get(name.lower(), self.properties.get(name.lower()))
                if value is None or len(text) > 10_000:
                    return None
                text = text.replace(f"$({name})", value)
        return None


def _local(folder: Path, text: str) -> Path | None:
    """The path that a project names. None if merely looking at it could do harm.

    For Windows to look at ``\\\\host\\share`` is to log in at that host.
    """
    text = text.strip().replace("\\", "/")
    drive, rest = os.path.splitdrive(text)
    if not text or any(c in rest for c in ':?*<>|"') or any(ord(c) < 32 for c in text):
        return None
    # It is fine if the project itself is there.
    is_same = folder.drive and drive.lower() == folder.drive.replace("\\", "/").lower()
    if (text.startswith("//") or len(drive) > 2) and not is_same:
        return None
    if any(DEVICE.fullmatch(part) for part in rest.split("/")):
        return None
    return Path(os.path.normpath(folder / text))


def _read(path: Path) -> Element:
    try:
        return read_xml(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc


def _above(folder: Path, name: str) -> list[Path]:
    """The nearest file with this name, and those above that it imports; outermost first."""
    found: list[Path] = []
    for place in (folder, *folder.parents):
        path = place / name
        if path.is_file():
            found.insert(0, path)
            text = path.read_text(encoding="utf-8", errors="replace")
            if "GetPathOfFileAbove" not in text and f"..\\{name}" not in text.replace("/", "\\"):
                break
        if (place / ".git").exists():
            break
    return found


def _evaluate(build: _Build, path: Path, depends: bool = False) -> None:
    path = Path(os.path.normpath(path))
    if path in build.seen or len(build.seen) >= MAX_IMPORTS:
        return
    build.seen.add(path)
    root = _read(path)
    build.sdk = root.get("Sdk") or build.sdk
    _group(build, root, path, depends)


def _group(build: _Build, parent: Element, path: Path, depends: bool) -> None:
    """Follow the properties and imports. As in MSBuild, items come after all properties."""
    for child in parent:
        unclear = depends or bool(child.get("Condition", "").strip())
        if child.tag == "PropertyGroup":
            default = IS_UNSET.fullmatch(child.get("Condition", ""))
            for item in child:
                if default:
                    _set(build, item, path, default[1], depends)
                else:
                    _set(build, item, path, "", unclear)
        elif child.tag == "ItemGroup":
            build.items += [(item, path) for item in child]
        elif child.tag in ("Choose", "When", "Otherwise"):
            _group(build, child, path, True)
        elif child.tag == "ImportGroup":
            _group(build, child, path, unclear)
        elif child.tag == "Import":
            _import(build, child, path, depends)
        elif child.tag == "Sdk":
            build.sdk = child.get("Name") or build.sdk


def _set(build: _Build, item: Element, path: Path, default: str, unclear: bool) -> None:
    """``default``: the property that must be unset for this to count, if that is all."""
    name, value = item.tag.lower(), build.expand((item.text or "").strip(), path)
    if own := item.get("Condition", "").strip():
        only = IS_UNSET.fullmatch(own)
        unclear |= bool(default) or not only
        default = only[1] if only else ""
    if default and default.lower() != name:
        unclear = True
    if name in build.properties:
        known = build.properties[name]
        if default.lower() == name and known != "":
            return  # It only applies if there is no value yet.
        if unclear and known != value:
            value = None
    build.properties[name] = value


def _import(build: _Build, item: Element, path: Path, depends: bool) -> None:
    project = item.get("Project", "")
    condition = item.get("Condition", "").strip()
    target = build.expand(project, path)
    if not target or "GetPathOfFileAbove" in project:
        return
    file = _local(path.parent, target)
    if not file or file.suffix not in (".props", ".targets", ".projitems") or not file.is_file():
        return
    if unset := IS_UNSET.fullmatch(condition):
        value = build.properties.get(unset[1].lower(), "")
        if value:
            return
    exists = EXISTS.fullmatch(condition)
    is_sure = not condition or bool(exists and exists[1] == project)
    try:
        _evaluate(build, file, depends or not is_sure)
    except ProjectError:
        return  # Often generated, or for other tools.


def _item(build: _Build, item: Element, path: Path) -> None:
    names = build.expand(item.get("Include") or item.get("Update") or "", path) or ""
    details = {child.tag.lower(): (child.text or "").strip() for child in item}
    details |= {key.lower(): value.strip() for key, value in item.attrib.items()}
    if item.tag in ("PackageReference", "PackageVersion", "GlobalPackageReference"):
        declared = details.get("versionoverride") or details.get("version")
        for name in filter(None, (part.strip() for part in names.split(";"))):
            key = name.lower()
            version = None if declared is None else build.expand(declared, path) or declared
            if item.tag == "PackageVersion":
                build.central.setdefault(key, set()).update({version} if version else ())
                continue
            if "Update" in item.attrib and key not in build.packages:
                continue
            _, versions = build.packages.setdefault(key, (name, set()))
            versions.update({version} if version else ())
        if removed := item.get("Remove"):
            for name in removed.split(";"):
                build.packages.pop(name.strip().lower(), None)
    elif item.tag == "Using":
        if removed := item.get("Remove"):
            build.removed.append(f"using {removed.strip()}")
        elif names and details.get("alias"):
            build.aliases[details["alias"]] = names
        elif names and details.get("static", "").lower() == "true":
            build.aliases[f"static {names}"] = names
        elif names:
            build.usings.add(names)
    elif item.tag == "Compile":
        build.removed += (build.expand(item.get("Remove") or "", path) or "").split(";")
        if item.get("Include"):
            build.compiled += names.split(";")
    elif item.tag == "ProjectReference" and names:
        build.projects.append(names)


def _file(root: Path) -> Path:
    if root.is_file():
        return root
    found = sorted(root.glob("*.csproj"))
    if len(found) == 1:
        return found[0]
    if found:
        raise ProjectError("there are several .csproj files; run depfloor with the path of one")
    raise ProjectError("no .csproj found; run depfloor in the directory of each project")


def _build(file: Path) -> _Build:
    build = _Build()
    build.properties["msbuildprojectname"] = file.stem
    build.properties["msbuildprojectdirectory"] = str(file.parent)
    for name in ("Directory.Build.props", "Directory.Packages.props"):
        for path in _above(file.parent, name):
            _evaluate(build, path)
    _evaluate(build, file)
    for path in _above(file.parent, "Directory.Build.targets"):
        _evaluate(build, path)
    for item, path in build.items:
        _item(build, item, path)
    return build


def _packages_config(file: Path) -> dict[str, tuple[str, set[str]]]:
    path = file.parent / "packages.config"
    if not path.is_file():
        return {}
    return {
        item.get("id", "").lower(): (item.get("id", ""), {item.get("version", "")})
        for item in _read(path).iter("package")
        if item.get("id")
    }


def _dependencies(
    build: _Build, packages: dict[str, tuple[str, set[str]]]
) -> tuple[list[PinnedDependency], list[tuple[str, str]]]:
    found, skipped = [], []
    for key, (name, own) in packages.items():
        versions = own or build.central.get(key, set())
        if not versions:
            skipped.append((name, "no version declared"))
        elif len(versions) > 1:
            skipped.append((name, f"several versions declared: {', '.join(sorted(versions))}"))
        else:
            version = next(iter(versions))
            if "$(" in version:
                skipped.append((name, f"cannot tell what {version} is"))
            else:
                found.append(PinnedDependency(name, version))
    return found, skipped


def load_project(root: Path) -> CsharpProject:
    file = _file(root)
    folder = file.parent
    build = _build(file)

    def setting(name: str) -> list[str]:
        value = build.properties.get(f"depfloor{name}") or ""
        return [part.strip().replace("\\", "/") for part in value.split(";") if part.strip()]

    dependencies, skipped = _dependencies(build, _packages_config(file) | build.packages)
    usings = set(build.usings)
    if (build.properties.get("implicitusings") or "").lower() in ("enable", "true"):
        usings.update(SDK_USINGS)
        if build.sdk.startswith("Microsoft.NET.Sdk.Web"):
            usings.update(WEB_USINGS)
    usings -= {r.removeprefix("using ") for r in build.removed if r.startswith("using ")}
    ignored = setting("ignore")
    sources, others = _sources(folder, build, setting("source"), setting("exclude"))
    names = {i.lower() for i in ignored}
    return CsharpProject(
        root=folder,
        dependencies=dependencies,
        sources=sources,
        ignore={*ignored, *(d.name for d in dependencies if d.name.lower() in names)},
        skipped=skipped,
        usings=usings,
        aliases=build.aliases,
        related=[*others, *_related(file, build)],
    )


def _sources(
    root: Path, build: _Build, configured: list[str], exclude: list[str]
) -> tuple[list[Path], list[Path]]:
    """The files to check, and those that only matter for the types that they declare."""
    bases = []
    for name in configured or ["."]:
        base = _local(root, name)
        if not base or not base.exists():
            raise ProjectError(f"DepfloorSource path does not exist: {name}")
        bases.append(base)
    removed = [_pattern(r) for r in build.removed if r.strip() and not r.startswith("using ")]
    files = {base for base in bases if base.is_file()}
    others = set(_walk(root, GENERATED))
    for base in bases:
        files.update(_walk(base))
    for name in build.compiled:
        if "*" in name:
            others.update(_linked(root, name))
        elif name.strip().endswith(".cs") and (path := _local(root, name)) and path.is_file():
            files.add(path)

    def shown(path: Path) -> str:
        return (path.relative_to(root) if path.is_relative_to(root) else path).as_posix()

    sources = {
        f
        for f in files
        if not excluded(shown(f), exclude)
        and not any(fnmatchcase(shown(f).lower(), pattern) for pattern in removed)
    }
    return sorted(sources), sorted((files | others) - sources)


def _linked(root: Path, name: str) -> Iterator[Path]:
    """The files of ``..\\shared\\**\\*.cs``, or what is found of them within a limit."""
    fixed, _, rest = name.strip().replace("\\", "/").partition("*")
    folder, _, start = fixed.rpartition("/")
    base = _local(root, f"{folder}/" if folder else ".")
    if not base or not base.is_dir():
        return
    pattern = _pattern(f"{start}*{rest}")
    for path in _walk(base, GENERATED, nested=True, limit=MAX_LINKED):
        if fnmatchcase(path.relative_to(base).as_posix().lower(), pattern):
            yield path


def _pattern(text: str) -> str:
    return text.strip().replace("\\", "/").replace("**/", "*").replace("**", "*").lower()


def _walk(
    base: Path, skip: set[str] = NOT_SOURCE, nested: bool = False, limit: int = sys.maxsize
) -> Iterator[Path]:
    """``nested``: also look into the folders of other projects."""
    for folder, folders, names in os.walk(base):
        limit -= len(folders) + len(names)
        if limit < 0:
            return
        here = Path(folder)
        if not nested and here != base and any(name.endswith(".csproj") for name in names):
            folders.clear()  # A project of its own.
            continue
        folders[:] = [f for f in folders if f.lower() not in skip and not f.startswith(".")]
        yield from (here / name for name in names if name.endswith(".cs"))


def _related(file: Path, build: _Build) -> list[Path]:
    """The sources of the projects that this one refers to, for the names of their types."""
    pending = [(file, reference) for reference in build.projects]
    seen: set[Path] = {file}
    found: list[Path] = []
    while pending and len(seen) < MAX_RELATED:
        owner, reference = pending.pop()
        path = _local(owner.parent, reference)
        if not path or path in seen or path.suffix != ".csproj" or not path.is_file():
            continue
        seen.add(path)
        found += _walk(path.parent, GENERATED)
        try:
            for item in _read(path).iter("ProjectReference"):
                pending.append((path, item.get("Include", "")))
        except ProjectError:
            continue
    return found
