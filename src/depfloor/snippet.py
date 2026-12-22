"""Check code that is in no project yet, such as what an AI wrote, for made-up names.

For each import, this looks for the package in the registry, and then for each name in the
version that would be installed. Nothing is installed or run.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from .api import ArchiveError, State, Symbol
from .check import FILLED, PythonReleases, is_call
from .history import _Search
from .index import DEFAULT_INDEX, Index, PackageIndexError
from .javascript.check import NpmReleases
from .javascript.package import JsPackage, JsSymbol, package_name
from .javascript.project import JsDependency
from .javascript.registry import DEFAULT_REGISTRY, Registry
from .javascript.semver import Range
from .javascript.usage import _Finder as JsFinder
from .metadata import ProjectError
from .project import PYTHON_MINORS, Dependency
from .suggest import _inside
from .surface import _function, _names
from .unlisted import OF_NODE, OF_PYTHON
from .upgrade import _normal, _plain, canonical, is_stable
from .usage import find_in

LANGUAGES = ("python", "javascript")
MAX_CODE = 1024 * 1024
MAX_PACKAGES = 50
MAX_SEARCHES = 5
NEW_DAYS = 90
MANY = 20  # releases, which packages have that are more than somebody's first try
SECONDS = 20.0  # for all searches in older releases
# Modules whose package has another name.
PACKAGES = {
    "dns": "dnspython", "django_filters": "django-filter", "allauth": "django-allauth",
    "storages": "django-storages", "nmap": "python-nmap", "gitlab": "python-gitlab",
    "vlc": "python-vlc", "cairo": "pycairo", "OpenGL": "pyopengl", "Cryptodome": "pycryptodomex",
    "RPi": "rpi-gpio", "aws_cdk": "aws-cdk-lib", "skopt": "scikit-optimize",
    "consul": "python-consul", "exiftool": "pyexiftool", "pywintypes": "pywin32",
    "win32service": "pywin32", "win32serviceutil": "pywin32", "win32event": "pywin32",
    "win32file": "pywin32", "win32process": "pywin32", "win32clipboard": "pywin32",
    "_pytest": "pytest", "tortoise": "tortoise-orm", "whisper": "openai-whisper",
    "jenkins": "python-jenkins", "memcache": "python-memcached", "daemon": "python-daemon",
    "bson": "pymongo", "gridfs": "pymongo", "ffmpeg": "ffmpeg-python", "z3": "z3-solver",
    "weaviate": "weaviate-client", "crontab": "python-crontab", "binance": "python-binance",
    "clip": "openai-clip", "qdrant_client": "qdrant-client", "pinecone": "pinecone",
    "sentence_transformers": "sentence-transformers", "flask_cors": "flask-cors",
    "debug_toolbar": "django-debug-toolbar", "crispy_forms": "django-crispy-forms",
    "rest_framework_simplejwt": "djangorestframework-simplejwt", "guardian": "django-guardian",
    "import_export": "django-import-export", "mptt": "django-mptt", "taggit": "django-taggit",
    "simple_history": "django-simple-history", "waffle": "django-waffle", "ninja":
    "django-ninja", "channels": "channels", "smbus": "smbus", "can": "python-can", "ldap3":
    "ldap3", "pcapy": "pcapy", "scapy": "scapy", "shapefile": "pyshp", "osgeo": "gdal",
    "mpi4py": "mpi4py", "pyaudio": "pyaudio", "pwn": "pwntools", "markdown": "markdown",
    "igraph": "igraph", "nio": "matrix-nio", "vobject": "vobject", "editor": "python-editor",
    "Bio": "biopython", "rdflib": "rdflib", "xdist": "pytest-xdist", "pyscf": "pyscf",
    "unidecode": "unidecode", "stdnum": "python-stdnum", "Foundation": "pyobjc-framework-cocoa",
    "AppKit": "pyobjc-framework-cocoa", "objc": "pyobjc-core", "pkg_about": "pkg-about",
    "prompt_toolkit": "prompt-toolkit", "winreg": "winreg", "hydra_plugins": "hydra-core",
    "sqlalchemy_utils": "sqlalchemy-utils", "flask_sqlalchemy": "flask-sqlalchemy",
    "PyQt5": "pyqt5", "PyQt6": "pyqt6", "PySide6": "pyside6", "sip": "sip", "skvideo":
    "scikit-video", "pyasn1": "pyasn1", "mongoengine": "mongoengine", "dbus": "dbus-python",
    "apt": "python-apt", "rtmidi": "python-rtmidi", "xmlsec": "xmlsec", "saml2": "pysaml2",
    "onelogin": "python3-saml", "Pyro4": "pyro4", "evdev": "evdev", "hid": "hidapi",
    "bluetooth": "pybluez", "smartcard": "pyscard", "pyperclip": "pyperclip",
    "google.protobuf": "protobuf", "google.genai": "google-genai",
    "google.generativeai": "google-generativeai",
    "cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn",
    "skimage": "scikit-image", "bs4": "beautifulsoup4", "dateutil": "python-dateutil",
    "dotenv": "python-dotenv", "jwt": "pyjwt", "OpenSSL": "pyopenssl", "Crypto": "pycryptodome",
    "serial": "pyserial", "usb": "pyusb", "docx": "python-docx", "pptx": "python-pptx",
    "MySQLdb": "mysqlclient", "psycopg2": "psycopg2-binary", "git": "gitpython", "magic":
    "python-magic", "attr": "attrs", "pkg_resources": "setuptools", "fitz": "pymupdf",
    "telegram": "python-telegram-bot", "discord": "discord-py", "slack_sdk": "slack-sdk",
    "jose": "python-jose", "multipart": "python-multipart", "socketio": "python-socketio",
    "engineio": "python-engineio", "websocket": "websocket-client", "wx": "wxpython",
    "gi": "pygobject", "win32api": "pywin32", "win32com": "pywin32", "win32con": "pywin32",
    "win32gui": "pywin32", "pythoncom": "pywin32", "ldap": "python-ldap", "zmq": "pyzmq",
    "faiss": "faiss-cpu", "grpc": "grpcio", "kafka": "kafka-python", "nacl": "pynacl",
    "Levenshtein": "levenshtein", "tables": "tables", "ruamel": "ruamel-yaml",
    "mpl_toolkits": "matplotlib", "pylab": "matplotlib", "rest_framework":
    "djangorestframework", "corsheaders": "django-cors-headers", "environ": "django-environ",
    "googleapiclient": "google-api-python-client", "github": "pygithub", "pymysql": "pymysql",
    "ntlm_auth": "ntlm-auth", "barcode": "python-barcode", "decouple": "python-decouple",
    "slugify": "python-slugify", "snappy": "python-snappy", "lzo": "python-lzo", "Xlib":
    "python-xlib", "pynput": "pynput", "pyximport": "cython", "Cython": "cython",
    "umap": "umap-learn", "hydra": "hydra-core", "community": "python-louvain",
    "pytorch_lightning": "pytorch-lightning", "speech_recognition": "speechrecognition",
}  # fmt: skip
# Directories that projects give a short name, although packages on npm have these names, too.
FOLDERS = {
    "app", "assets", "components", "config", "constants", "containers", "context", "core",
    "features", "hooks", "layouts", "lib", "modules", "pages", "services", "shared", "src",
    "store", "styles", "types", "ui", "utils", "views",
}  # fmt: skip
# Many packages share these.
SHARED = {
    "google", "azure", "zope", "jaraco", "sphinxcontrib", "backports", "ruamel", "opentelemetry",
    "llama_index", "mpl_toolkits", "paste", "repoze", "plone", "collective", "keystoneauth1",
}  # fmt: skip


@dataclass
class Found:
    """A package that the code imports."""

    imported: str
    package: str
    version: str = ""
    first: date | None = None  # when its first release came out, if that is known

    def is_new(self, today: date) -> bool:
        return self.first is not None and (today - self.first).days < NEW_DAYS


@dataclass
class Problem:
    kind: str  # "package" or "name"
    text: str
    line: int
    column: int
    symbol: str
    similar: str = ""


@dataclass
class Report:
    language: str
    packages: list[Found] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unsure: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    names: int = 0
    unknown: list[Problem] = field(default_factory=list)  # modules of which package?

    @property
    def is_empty(self) -> bool:
        found = self.packages or self.problems or self.unsure or self.failed or self.unknown
        return not found

    @property
    def is_complete(self) -> bool:
        """A run that looked at nothing must not look like a pass."""
        return not self.failed and not self.unknown and not self.is_empty


Pick = Callable[[Sequence[Any]], list[Any]]
# Canonical names of packages, and the version to look at, or what picks those that are allowed.
Versions = dict[str, str | list[str] | Pick]


def check(
    code: str,
    language: str,
    versions: Versions | None = None,
    url: str | None = None,
    today: date | None = None,
) -> Report:
    """Raises ``ProjectError`` if the code cannot be read."""
    if len(code) > MAX_CODE:
        raise ProjectError(f"the code is larger than {MAX_CODE // 1024} kB")
    today = today or datetime.now(UTC).date()
    if language == "python":
        report = _python(code, versions or {}, Index(url or DEFAULT_INDEX))
    elif language == "javascript":
        report = _javascript(code, versions or {}, Registry(url or DEFAULT_REGISTRY))
    else:
        raise ProjectError(f"this works for {' and '.join(LANGUAGES)}, not for {language}")
    for found in report.packages:
        if found.is_new(today):
            report.warnings.append(
                f"{found.package} is new: its first release came out on {found.first}. Names that "
                "AIs make up get registered by attackers, so look at it before you install it"
            )
    report.problems.sort(key=lambda p: (p.line, p.column, p.symbol))
    return report


def _pick(name: str, releases: Any, known: Iterable[Any], versions: Versions) -> None:
    """Leave out what comes after the version to look at."""
    wanted = versions.get(canonical(name))
    if wanted is None:
        return
    every = sorted(known)
    if callable(wanted):
        same = wanted(every)
        wanted = "that the project allows"
    else:
        texts = {_normal(w) for w in ([wanted] if isinstance(wanted, str) else wanted)}
        same = [v for v in every if _normal(_plain(v)) in texts]
    if not same:
        raise PackageIndexError(f"there is no release {wanted}")
    releases.versions = [v for v in every if v <= same[-1] and (is_stable(v) or v == same[-1])]


# -- Python ----------------------------------------------------------------


def _candidates(modules: Iterable[tuple[str, ...]]) -> list[str]:
    """Names that the package of a module may have, the best first."""
    names: list[str] = []
    for module in sorted(modules, key=len, reverse=True):
        if module[0] in SHARED:
            names += [PACKAGES[key]] if (key := ".".join(module[:2])) in PACKAGES else []
            names += ["-".join(module[:i]) for i in range(min(len(module), 4), 1, -1)]
    top = next(iter(modules))[0]
    return list(dict.fromkeys(canonicalize_name(n) for n in (*names, PACKAGES.get(top, top))))


def _variants(top: str) -> list[str]:
    """What else the package may be called, if none is known for sure."""
    if top in PACKAGES or top in SHARED:
        return []
    forms = ("python-{}", "py{}", "{}-python", "django-{}", "python3-{}", "{}-py", "{}-client")
    return [canonicalize_name(form.format(top)) for form in forms]


def _is_known(top: str, releases: Any, versions: Versions) -> bool:
    """Whether this is surely the package that code means by the name of the module."""
    known = canonicalize_name(PACKAGES.get(top, "-")) == releases.name
    in_project = canonical(releases.name) in versions
    return known or in_project or len(releases.archives) >= MANY


def _python(code: str, versions: Versions, index: Index) -> Report:
    report = Report("python")
    try:
        usages = find_in(code.encode("utf-8", "replace"), Path("snippet.py"))
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        reason = f"line {exc.lineno}: {exc.msg}" if isinstance(exc, SyntaxError) else str(exc)
        raise ProjectError(f"the code is not valid Python: {reason}") from exc
    by_top: dict[str, dict[Symbol, Any]] = defaultdict(dict)
    for usage in usages:
        if usage.symbol.module[0] not in OF_PYTHON:
            by_top[usage.symbol.module[0]].setdefault(usage.symbol, usage)
    if len(by_top) > MAX_PACKAGES:
        raise ProjectError(f"the code imports more than {MAX_PACKAGES} packages")
    pythons = [f"3.{minor}.99" for minor in PYTHON_MINORS]

    def load(top: str) -> list[PythonReleases] | Exception | None:
        """The packages that have the modules; None if there is none of the name."""
        modules = {s.path for s in by_top[top]}
        found: list[PythonReleases] = []
        exists = False
        usual = _candidates(modules)
        for name in (*usual, *_variants(top)):
            if found and name not in usual:
                break
            try:
                releases = PythonReleases(Dependency(name, [SpecifierSet()], pythons), index)
                _pick(name, releases, releases.archives, versions)
                if not releases.versions:
                    continue
                exists |= name in usual
                package = releases.package(releases.versions[-1])
            except (PackageIndexError, ArchiveError) as exc:
                if str(exc).startswith("HTTP 404"):
                    continue
                if name not in usual:
                    continue
                return exc
            if top in package.top_level:
                found.append(releases)
        return found if found or exists else None

    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(zip(by_top, pool.map(load, by_top), strict=True))
    searches = 0
    until = time.monotonic() + SECONDS
    for top, outcome in loaded:
        symbols = by_top[top]
        first = min(symbols.values(), key=lambda u: (u.line, u.column))
        if outcome is None:
            text = f"PyPI has no package {top}. It is made up, or its package has another name"
            if top in SHARED or all(u.guarded for u in symbols.values()):
                report.unsure.append(top)
            else:
                report.unknown.append(Problem("package", text, first.line, first.column, top))
            continue
        if isinstance(outcome, Exception):
            report.failed.append((top, str(outcome)))
            continue
        if not outcome:
            text = (
                f"PyPI has {_candidates({(top,)})[0]}, but without a module {top}. It is made up, "
            )
            text += "or its package has another name"
            report.unknown.append(Problem("package", text, first.line, first.column, top))
            continue
        for releases in outcome:
            days = [a.uploaded[:10] for a in releases.archives.values() if a.uploaded]
            began = date.fromisoformat(min(days)) if days else None
            newest = str(releases.versions[-1])
            report.packages.append(Found(top, releases.name, newest, began))
        packages = [(r, r.package(r.versions[-1])) for r in outcome]
        gone: list[tuple[Symbol, Any]] = []
        fits = any(_is_known(top, r, versions) for r in outcome)
        for symbol, usage in symbols.items():
            if usage.guarded:
                continue
            states = {p.state(symbol) for _, p in packages}
            if not is_call(symbol):
                report.names += 1
            if State.EXISTS in states:
                fits |= len(symbol.path) > 1
                continue
            if symbol.path[:2] in FILLED:
                states = {State.UNKNOWN}
            # Other packages may have the rest of a shared module.
            is_elsewhere = top in SHARED and not any(
                p.has_module(symbol.path[:3]) for _, p in packages
            )
            if State.UNKNOWN in states or is_elsewhere:
                if not is_call(symbol):
                    report.unsure.append(str(symbol))
            else:
                gone.append((symbol, usage))
        if gone and not fits:
            text = f"PyPI's {outcome[0].name} has nothing that the code uses from {top}, so it may "
            text += "be another package"
            report.unknown.append(Problem("package", text, first.line, first.column, top))
            continue
        for symbol, usage in _roots(gone):
            releases, package = packages[0]
            newest = f"{releases.name} {releases.versions[-1]}"
            if is_call(symbol):
                text = f"{symbol} cannot be called like this in {newest}: {package.problem(symbol)}"
            else:
                text = f"{symbol} does not exist in {newest}"
                if searches < MAX_SEARCHES:
                    searches += 1
                    text += _past(releases, symbol, until)
            similar = _similar(package, symbol)
            report.problems.append(
                Problem("name", text, usage.line, usage.column, str(symbol), similar)
            )
    return report


def _roots(gone: list[tuple[Symbol, Any]]) -> list[tuple[Symbol, Any]]:
    """If ``lib.a`` does not exist, ``lib.a.b`` is not another problem."""
    paths = {s.path for s, _ in gone if not s.keyword}
    kept: dict[str, tuple[Symbol, Any]] = {}
    for symbol, usage in gone:
        shortest = len(symbol.path) if symbol.keyword else len(symbol.path) - 1
        named = any(
            s.path == symbol.path and isinstance(s.keyword, str) for s, _ in gone if s != symbol
        )
        if is_call(symbol) and named:
            continue
        if not any(symbol.path[:i] in paths for i in range(1, shortest + 1)):
            kept.setdefault(str(symbol), (symbol, usage))
    return list(kept.values())


class _QuickSearch(_Search):
    """Gives up after a while, as this only makes the message better."""

    until = 0.0

    def state(self, position: int) -> State:
        if position not in self.states and time.monotonic() > self.until:
            return State.UNKNOWN
        return super().state(position)


def _past(releases: Any, symbol: Any, until: float) -> str:
    """Whether an earlier release had it."""
    versions = releases.versions
    releases.versions = [v for v in versions if is_stable(v)] or versions
    try:
        search = _QuickSearch(releases, symbol)
        search.until = until
        answer = search.run()
    finally:
        releases.versions = versions
    if answer.kind == "never":
        return ", nor in any other release that was looked at, so it may be made up"
    if answer.kind in ("removed", "brief"):
        return f"; it was removed in {answer.removed}"
    return ""


def _similar(package: Any, symbol: Symbol) -> str:
    if is_call(symbol):
        return ""
    if isinstance(symbol.keyword, str):
        function = _function(package, replace(symbol, keyword=None))
        args = function.args if function else None
        names = {a.arg for a in (*args.args, *args.kwonlyargs)} if args else set()
        close = get_close_matches(symbol.keyword, sorted(names - {"self", "cls"}), 1, 0.6)
        return f"{close[0]}=" if close else ""
    if not symbol.attrs:
        modules = {m[-1]: m for m in package._sources if m[:-1] == symbol.module[:-1]}
        close = get_close_matches(symbol.module[-1], modules, 1, 0.6)
        return ".".join(modules[close[0]]) if close else ""
    if len(symbol.attrs) == 1:
        if not package.has_module(symbol.module):
            return ""
        names = _names(package, symbol.module, set())
    else:
        names = _inside(package, Symbol(symbol.module, symbol.attrs[:-1]))
    for close_ in get_close_matches(symbol.attrs[-1], sorted(names), 3, 0.6):
        found = replace(symbol, attrs=(*symbol.attrs[:-1], close_))
        if package.state(found) is State.EXISTS:
            return str(found)
    return ""


# -- JavaScript ------------------------------------------------------------


def _javascript(code: str, versions: Versions, registry: Registry) -> Report:
    report = Report("javascript")
    try:
        usages = JsFinder(Path("snippet.tsx"), code).usages
    except (ValueError, RecursionError, MemoryError) as exc:
        raise ProjectError(f"the code cannot be read: {exc}") from exc
    by_package: dict[str, dict[JsSymbol, Any]] = defaultdict(dict)
    for usage in usages:
        specifier = usage.symbol.specifier
        name = package_name(specifier)
        if (
            specifier[:1] in "./#~$"
            or specifier.startswith("@/")
            or ":" in specifier
            or name in OF_NODE
            or name == "@"
        ):
            continue
        by_package[name].setdefault(usage.symbol, usage)
    if len(by_package) > MAX_PACKAGES:
        raise ProjectError(f"the code imports more than {MAX_PACKAGES} packages")

    others: dict[str, JsPackage | None] = {}

    def load(name: str) -> NpmReleases | Exception | None:
        try:
            releases = NpmReleases(JsDependency(name, [Range.parse("*")]), registry)
            _pick(name, releases, releases.tarballs, versions)
            if not releases.versions:
                return None
            releases.package(releases.versions[-1])
            return releases
        except (PackageIndexError, ArchiveError) as exc:
            return None if str(exc).startswith("HTTP 404") else exc

    def types(name: str) -> JsPackage | None:
        """The declarations for TypeScript that others wrote for a package."""
        if name not in others:
            others[name] = None
            package = load("@types/" + name.removeprefix("@").replace("/", "__"))
            if isinstance(package, NpmReleases):
                others[name] = package.package(package.versions[-1])
        return others[name]

    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(zip(by_package, pool.map(load, by_package), strict=True))
    searches = 0
    until = time.monotonic() + SECONDS
    for name, outcome in loaded:
        symbols = by_package[name]
        first = min(symbols.values(), key=lambda u: (u.line, u.column))
        if outcome is None:
            text = f"npm has no package {name}, so it may be made up"
            if types(name):
                report.packages.append(Found(name, f"@types/{name}"))
            elif name.removeprefix("@").partition("/")[0] in FOLDERS:
                report.unsure.append(name)  # Usually an alias for files of the project.
            else:
                report.problems.append(Problem("package", text, first.line, first.column, name))
            continue
        if isinstance(outcome, Exception):
            report.failed.append((name, str(outcome)))
            continue
        newest = outcome.versions[-1]
        package = outcome.package(newest)
        if name in FOLDERS and any(package.state(s) is State.MISSING for s in symbols):
            report.unsure.append(name)
            continue
        report.packages.append(Found(name, name, str(newest), _npm_start(registry, name)))
        for symbol, usage in symbols.items():
            if usage.guarded:
                continue
            report.names += 1
            state = package.state(symbol)
            if state is State.UNKNOWN:
                report.unsure.append(str(symbol))
            elif state is State.MISSING:
                # TypeScript also lets code import types without saying that they are types.
                if symbol.name and not symbol.member and not symbol.keyword:
                    found = {package.declares(symbol.name)}
                    if State.EXISTS not in found and (extra := types(name)):
                        found.add(extra.declares(symbol.name))
                    if State.EXISTS in found:
                        continue
                    if State.UNKNOWN in found:
                        report.unsure.append(str(symbol))
                        continue
                text = f"{symbol} does not exist in {name} {newest}"
                if searches < MAX_SEARCHES:
                    searches += 1
                    text += _past(outcome, symbol, until)
                names = {
                    s.name
                    for s in package.public(name)
                    if s.specifier == symbol.specifier and s.name
                }
                close = get_close_matches(symbol.name or "", sorted(names), 1, 0.6)
                plain = not symbol.member and not symbol.keyword
                similar = str(replace(symbol, name=close[0])) if close and plain else ""
                report.problems.append(
                    Problem("name", text, usage.line, usage.column, str(symbol), similar)
                )
    return report


def _npm_start(registry: Registry, name: str) -> date | None:
    from .age import _npm_dates

    try:
        dates = _npm_dates(registry, name)
    except PackageIndexError:
        return None
    return min(dates.values()) if dates else None
