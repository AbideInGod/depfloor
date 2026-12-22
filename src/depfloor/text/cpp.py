"""C and C++: libraries on GitHub, as Conan, vcpkg and CMake declare them.

It checks the headers that are included, and names that surely belong to a library: those that
begin with its name, such as ``curl_easy_init``, and those in its namespace.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..api import State
from ..check import Result
from ..metadata import ProjectError
from ..ruby.version import GemVersion, Requirement
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import AnyOf, Dependency, Item, TextProject, TextReleases, hide
from .github import GitHub, has_submodules, repository
from .headers import STANDARD

MANIFESTS = ("conanfile.txt", "conanfile.py", "vcpkg.json", "CMakeLists.txt")
HEADERS = (".h", ".hpp", ".hh", ".hxx", ".h++", ".ipp", ".inl", ".inc", ".tcc", ".tpp", ".def")
INPUTS = tuple(e + s for e in HEADERS for s in (".in", ".cmake", ".cmakein", ".cmake.in"))
BUILD = (
    "CMakeLists.txt",
    ".cmake",
    "configure.ac",
    "Makefile.am",
    "meson.build",
    "Configure",
    ".gitmodules",
)
SOURCES = (".c", ".cc", ".cpp", ".cxx", ".c++", ".m", ".mm", ".cu", *HEADERS[:5])
HIDDEN = re.compile(
    r'(?<!\w)(?:u8|[uUL])?R"(?P<mark>[^()\\\s]{0,16})\((?:(?!\)(?P=mark)").)*+(?:\)(?P=mark)")?'
    r'|"(?:[^"\\\n]|\\.)*+"?|(?<!\w)\'(?:[^\'\\\n]|\\.)*+\'?|//[^\n]*|/\*(?:(?!\*/).)*+(?:\*/)?',
    re.DOTALL,
)
COMMENT = re.compile(
    r'(?P<keep>"(?:[^"\\\n]|\\.)*+"?)|//[^\n]*|/\*(?:(?!\*/).)*+(?:\*/)?', re.DOTALL
)
INCLUDE = re.compile(r"^[ \t]*#[ \t]*(?:include|import)[ \t]*[<\"]([^>\"\n]+)[>\"]", re.MULTILINE)
WORD = re.compile(r"(?<![\w])[A-Za-z_]\w*")
QUALIFIED = re.compile(r"(?<![\w:.>])(?:::)?([A-Za-z_]\w*)((?:::[A-Za-z_]\w*)+)")
# v1.2.3, 1.2, release-1.2.3, curl-8_24_0, VER-2-13-3, OpenSSL_1_1_1w, release-2.1.12-stable
VERSION = re.compile(
    r"(?:[A-Za-z]+[-_.]?|[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z]+)*[-_][vV]?)?"
    r"(\d{1,9}(?:(?:\.\d{1,9}){1,3}|(?:_\d{1,9}){1,3}|(?:-\d{1,9}){1,3}))([a-z])?(?:-stable)?"
)
OTHER = re.compile(r"(?i)alpha|beta|rc\d*|pre|dev|test|snapshot|fips|engine")


@dataclass(frozen=True)
class Library:
    repository: str
    prefixes: tuple[str, ...] = ()  # of its names, if they do not begin with its own


# As Conan, vcpkg or CMake call them, in small letters.
KNOWN = {
    "abseil": Library("abseil/abseil-cpp"),
    "absl": Library("abseil/abseil-cpp"),
    "argparse": Library("p-ranav/argparse"),
    "asio": Library("chriskohlhoff/asio"),
    "assimp": Library("assimp/assimp", ("ai[A-Z]", "AI_")),
    "benchmark": Library("google/benchmark"),
    "box2d": Library("erincatto/box2d", ("b2[A-Z]",)),
    "brotli": Library("google/brotli", ("Brotli", "BROTLI_")),
    "bullet3": Library("bulletphysics/bullet3", ("bt[A-Z]",)),
    "c-ares": Library("c-ares/c-ares", ("ares_", "ARES_")),
    "catch2": Library("catchorg/Catch2", ("CATCH_",)),
    "cereal": Library("USCiLab/cereal", ("CEREAL_",)),
    "cjson": Library("DaveGamble/cJSON", ("cJSON_",)),
    "cli11": Library("CLIUtils/CLI11", ("CLI11_",)),
    "cpp-httplib": Library("yhirose/cpp-httplib", ("CPPHTTPLIB_",)),
    "cpr": Library("libcpr/cpr"),
    "curl": Library("curl/curl", ("curl_", "CURL")),
    "cxxopts": Library("jarro2783/cxxopts"),
    "doctest": Library("doctest/doctest"),
    "double-conversion": Library("google/double-conversion"),
    "drogon": Library("drogonframework/drogon"),
    "entt": Library("skypjack/entt"),
    "expat": Library("libexpat/libexpat", ("XML_",)),
    "flatbuffers": Library("google/flatbuffers"),
    "fmt": Library("fmtlib/fmt", ("FMT_",)),
    "freetype": Library("freetype/freetype", ("FT_",)),
    "gflags": Library("gflags/gflags"),
    "glew": Library("nigels-com/glew", ("glew[A-Z]", "GLEW_")),
    "glfw": Library("glfw/glfw", ("glfw[A-Z]", "GLFW_")),
    "glfw3": Library("glfw/glfw", ("glfw[A-Z]", "GLFW_")),
    "glm": Library("g-truc/glm", ("GLM_",)),
    "glog": Library("google/glog"),
    "gtest": Library("google/googletest", ("GTEST_", "GMOCK_")),
    "googletest": Library("google/googletest", ("GTEST_", "GMOCK_")),
    "harfbuzz": Library("harfbuzz/harfbuzz", ("hb_", "HB_")),
    "hiredis": Library("redis/hiredis", ("redis[A-Z]", "REDIS_")),
    "imgui": Library("ocornut/imgui", ("ImGui", "IMGUI_")),
    "jansson": Library("akheron/jansson", ("json_", "JSON_", "JANSSON_")),
    "jsoncpp": Library("open-source-parsers/jsoncpp", ("JSONCPP_",)),
    "leveldb": Library("google/leveldb", ("leveldb_",)),
    "libarchive": Library("libarchive/libarchive", ("archive_", "ARCHIVE_")),
    "libcurl": Library("curl/curl", ("curl_", "CURL")),
    "libevent": Library("libevent/libevent", ("event_", "evbuffer_", "evhttp_", "bufferevent_")),
    "libgit2": Library("libgit2/libgit2", ("git_", "GIT_")),
    "libpng": Library("pnggroup/libpng", ("png_", "PNG_")),
    "libsodium": Library("jedisct1/libsodium", ("crypto_", "sodium_")),
    "libssh2": Library("libssh2/libssh2", ("libssh2_", "LIBSSH2_")),
    "libuv": Library("libuv/libuv", ("uv_", "UV_")),
    "libwebsockets": Library("warmcat/libwebsockets", ("lws_", "LWS_")),
    "libxml2": Library("GNOME/libxml2", ("xml[A-Z]", "XML_")),
    "libzip": Library("nih-at/libzip", ("zip_", "ZIP_")),
    "llhttp": Library("nodejs/llhttp", ("llhttp_", "HPE_")),
    "lz4": Library("lz4/lz4", ("LZ4",)),
    "magic_enum": Library("Neargye/magic_enum", ("MAGIC_ENUM_",)),
    "mbedtls": Library("Mbed-TLS/mbedtls", ("mbedtls_", "MBEDTLS_", "psa_", "PSA_")),
    "mimalloc": Library("microsoft/mimalloc", ("mi_", "MI_")),
    "nghttp2": Library("nghttp2/nghttp2", ("nghttp2_", "NGHTTP2_")),
    "nlohmann_json": Library("nlohmann/json", ("NLOHMANN_", "JSON_")),
    "nlohmann-json": Library("nlohmann/json", ("NLOHMANN_", "JSON_")),
    "openssl": Library(
        "openssl/openssl",
        ("SSL_", "EVP_", "X509_", "BIO_", "ERR_", "RSA_", "EC_", "OPENSSL_", "CRYPTO_", "TLS_",
         "PEM_", "BN_", "ASN1_", "OSSL_", "DTLS_", "TLS1_", "SSL2_", "SSL3_", "RAND_", "HMAC_"),
    ),
    "opencv": Library("opencv/opencv", ("CV_",)),
    "pcre2": Library("PCRE2Project/pcre2", ("pcre2_", "PCRE2_")),
    "pugixml": Library("zeux/pugixml", ("PUGIXML_",)),
    "pybind11": Library("pybind/pybind11", ("PYBIND11_",)),
    "raylib": Library("raysan5/raylib"),
    "range-v3": Library("ericniebler/range-v3", ("RANGES_",)),
    "rapidjson": Library("Tencent/rapidjson", ("RAPIDJSON_",)),
    "re2": Library("google/re2"),
    "sdl": Library("libsdl-org/SDL", ("SDL_",)),
    "sdl2": Library("libsdl-org/SDL", ("SDL_",)),
    "sdl3": Library("libsdl-org/SDL", ("SDL_",)),
    "sfml": Library("SFML/SFML", ("SFML_",)),
    "simdjson": Library("simdjson/simdjson", ("SIMDJSON_",)),
    "snappy": Library("google/snappy"),
    "spdlog": Library("gabime/spdlog", ("SPDLOG_",)),
    "tinyxml2": Library("leethomason/tinyxml2"),
    "tomlplusplus": Library("marzer/tomlplusplus", ("TOML_",)),
    "unity": Library("ThrowTheSwitch/Unity", ("TEST_ASSERT", "UNITY_")),
    "websocketpp": Library("zaphoyd/websocketpp"),
    "yaml-cpp": Library("jbeder/yaml-cpp", ("YAML_CPP_",)),
    "zeromq": Library("zeromq/libzmq", ("zmq_", "ZMQ_")),
    "zlib": Library("madler/zlib", ("gz[a-z]", "inflate", "deflate", "Z_", "crc32", "ZLIB_")),
    "zstd": Library("facebook/zstd", ("ZSTD_", "ZDICT_")),
}  # fmt: skip


def library(name: str) -> Library | None:
    if "/" in name:
        known = [k for k in KNOWN.values() if k.repository.lower() == name.lower()]
        return known[0] if known else Library(name)
    return KNOWN.get(name.lower())


# -- projects --------------------------------------------------------------


def is_project(root: Path) -> bool:
    if any((root / name).is_file() for name in ("conanfile.txt", "vcpkg.json", "conanfile.py")):
        return True
    try:
        text = engine.read_manifest(root, "CMakeLists.txt")
    except ProjectError:
        return False
    return bool(re.search(r"(?i)\bfind_package\s*\(\s*\w[\w-]*\s+\d|\bGIT_TAG\s", text))


def load_project(root: Path) -> TextProject:
    config = engine.read_config(root)
    found: dict[str, engine.Constraint | None] = {}
    skipped: dict[str, str] = {}
    readers = {
        "conanfile.txt": _conan, "conanfile.py": _conan, "vcpkg.json": _vcpkg,
        "CMakeLists.txt": _cmake,
    }  # fmt: skip
    is_any = False
    for name in MANIFESTS:
        if (root / name).is_file():
            is_any = True
            text = engine.read_manifest(root, name)
            if name == "CMakeLists.txt":
                for path in sorted(root.glob("*/CMakeLists.txt"))[:50]:
                    with contextlib.suppress(ProjectError):
                        text += "\n" + engine.read_manifest(root, path.relative_to(root).as_posix())
            # The first that says a version counts.
            for package, declared in readers[name](text):
                known = library(package)
                if known is None:
                    skipped[package] = "depfloor does not know where its source is"
                elif isinstance(declared, str):
                    skipped.setdefault(package, declared)
                elif found.get(package) is None:
                    found[package] = declared
    if not is_any:
        raise ProjectError(f"none of these found: {', '.join(MANIFESTS)}")
    dependencies = []
    seen: set[str] = set()
    for package, constraint in found.items():
        known = library(package)
        if known is None or known.repository in seen:
            continue
        seen.add(known.repository)
        skipped.pop(package, None)
        dependencies.append(Dependency(package, constraint or AnyOf("any version", ())))
    folders = ["src", "source", "include", "lib", "app"]
    sources, links = engine.find_sources(root, config, folders, SOURCES)
    return TextProject(root, dependencies, sources, config.ignore, [*skipped.items(), *links])


Declared = tuple[str, engine.Constraint | str | None]


def number(text: str) -> GemVersion:
    """Raises ``ValueError``. A letter, as in OpenSSL's 1.1.1w, counts as one more number."""
    match = re.fullmatch(r"(\d{1,9}(?:\.\d{1,9}){0,3})([a-z])?", text)
    if not match:
        raise ValueError(f"invalid version {text!r}")
    parts = [int(n) for n in match[1].split(".")]
    if match[2]:
        parts += [0] * (3 - len(parts)) + [ord(match[2]) - 96]
    return GemVersion(tuple(parts), text)


def _range(text: str) -> engine.Constraint:
    """What is in the brackets of Conan: ``>=1.2 <2``, ``~1.2``, ``^1``, with ``||``."""
    parts = []
    for part in text.partition(", include_prerelease")[0].split("||"):
        conditions = []
        for token in re.sub(r"([<>=~^]+)\s+", r"\1", part).replace(",", " ").split():
            match = re.fullmatch(r"(>=|<=|<|>|=|~|\^)?(\d{1,9}(?:\.\d{1,9}){0,5})-?", token)
            if not match:
                raise ValueError(f"invalid range {text!r}")
            sign, version = match[1] or "=", match[2]
            numbers = [int(n) for n in version.split(".")]
            if sign in ("~", "^"):
                keep = 1 if sign == "^" or len(numbers) == 1 else 2
                if sign == "^":
                    zeros = next((i for i, n in enumerate(numbers) if n), len(numbers) - 1)
                    keep = zeros + 1
                after = [*numbers[: keep - 1], numbers[keep - 1] + 1]
                conditions += [f">= {version}", f"< {'.'.join(map(str, after))}"]
            else:
                conditions.append(f"{sign} {version}")
        parts.append(Requirement.parse(conditions))
    return AnyOf(text.strip(), tuple(parts))


def _from(version: str) -> engine.Constraint:
    """At least this one, but of the same major version, as most packages only accept that."""
    first = number(version)
    wanted = Requirement.parse([f">= {version}", f"< {first.release[0] + 1}"])
    return AnyOf(f">={version}", (wanted,))


def _conan(text: str) -> Iterator[Declared]:
    for match in re.finditer(
        r"(?:^|[\"'(,\s])([a-z0-9_][a-z0-9_+.-]{1,100})/(\[[^\]\n]+\]|\d[\w.]*)(?=[\"'@#\s]|$)",
        text,
        re.MULTILINE,
    ):
        name, version = match[1], match[2]
        line = text[text.rfind("\n", 0, match.start(1)) + 1 : match.start(1)]
        if "#" in line or re.search(r"tool_requires|build_requires|test_requires", line):
            continue
        try:
            if version[0] == "[":
                yield name, _range(version[1:-1])
            else:
                yield name, engine.Exactly(number(version))
        except ValueError:
            yield name, "is declared with something that is not a range of versions"


def _vcpkg(text: str) -> Iterator[Declared]:
    try:
        content = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ProjectError(f"cannot read vcpkg.json: {exc}") from exc
    if not isinstance(content, dict):
        raise ProjectError("cannot read vcpkg.json: it is not an object")
    for key in ("overrides", "dependencies"):
        items = content.get(key)
        for item in items if isinstance(items, list) else []:
            if isinstance(item, str):
                yield item, None
                continue
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or item.get("host"):
                continue
            wanted = next((item[k] for k in item if k.startswith("version")), None)
            if wanted is None:
                yield name, None
                continue
            version = str(wanted).partition("#")[0]
            try:
                if key == "overrides":
                    yield name, engine.Exactly(number(version))
                else:
                    yield name, _from(version)
            except ValueError:
                yield name, "is declared with something that is not a version"


def _cmake(text: str) -> Iterator[Declared]:
    text = re.sub(r"#[^\n]*", "", text)
    for match in re.finditer(r"(?i)\bfind_package\s*\(\s*([\w+-]+)\s*+([^()]*)\)", text):
        words = match[2].split()
        name = match[1]
        first, dots, last = words[0].partition("...") if words else ("", "", "")
        if not re.fullmatch(r"\d+(?:\.\d+)*", first):
            if library(name):
                yield name, None
            continue
        try:
            if "EXACT" in words:
                yield name, engine.Exactly(number(first))
            elif dots:
                end = last.lstrip("<")
                number(first), number(end)
                limit = f"{'<' if last[:1] == '<' else '<='} {end}"
                wanted = Requirement.parse([f">= {first}", limit])
                yield name, AnyOf(words[0], (wanted,))
            else:
                yield name, _from(first)
        except ValueError:
            yield name, "is declared with something that is not a version"
    for match in re.finditer(r"(?i)\bFetchContent_Declare\s*\(([^()]*)\)", text):
        address = re.search(r"\bGIT_REPOSITORY\s+\"?([^\s\"]+)", match[1])
        tag = re.search(r"\bGIT_TAG\s+\"?([^\s\"]+)", match[1])
        name_ = repository(address[1]) if address else None
        if name_:
            version = version_of(tag[1]) if tag else None
            yield name_, engine.Exactly(version) if version else "is not declared with a version"


# -- releases --------------------------------------------------------------


def version_of(tag: str) -> GemVersion | None:
    match = VERSION.fullmatch(tag)
    if not match or OTHER.search(tag):
        return None
    return number(re.sub("[_-]", ".", match[1]) + (match[2] or ""))


class CppRegistry(GitHub):
    def releases(self, name: str) -> dict[GemVersion, str]:
        known = library(name)
        if known is None:
            raise ValueError("depfloor does not know where its source is")
        found: dict[GemVersion, str] = {}
        for tag, commit in self.tags(known.repository).items():
            if version := version_of(tag):
                found.setdefault(version, commit)
        return dict(sorted(found.items()))

    def package(self, name: str, version: Any, release: str) -> CppPackage:
        known = library(name)
        repository_ = known.repository if known else name
        return CppPackage(self.files(repository_, release, (*HEADERS, *INPUTS, *BUILD)))


class CppPackage:
    def __init__(self, files: engine.Files) -> None:
        self.size = files.size
        self.is_clear = files.is_complete and bool(files)
        self._headers: set[str] = set()
        self._words: set[str] = set()
        self._build = ""
        self.namespaces: set[str] = set()
        self._starts: set[str] = set()  # of names that macros put together
        self._ends: set[str] = set()
        for path, text in files.items():
            if path == ".gitmodules":
                self.is_clear &= not has_submodules(text)
                continue
            if path.endswith(BUILD):
                self._build += text + "\n"
                continue
            self._headers.add("/" + re.sub(r"\.(?:in|cmake|cmakein|cmake\.in)$", "", path))
            code = hide(HIDDEN, text)
            self._words.update(WORD.findall(code))
            for match in re.finditer(r"\bnamespace\s+([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)", code):
                self.namespaces.update(match[1].split("::"))
            self._starts.update(re.findall(r"\b([A-Za-z_]\w*?)[ \t]*##", code))
            self._ends.update(re.findall(r"##[ \t]*(\w+)", code))
        self._ends_of_paths = {h.rpartition("/")[2] for h in self._headers}

    def has_header(self, name: str) -> State:
        if any(h.endswith("/" + name) for h in self._headers):
            return State.EXISTS
        last = name.rpartition("/")[2]
        if last in self._ends_of_paths or last in self._build or not self.is_clear:
            return State.UNKNOWN
        return State.UNKNOWN if last.partition(".")[0] in self._build else State.MISSING

    def state(self, symbol: Item) -> State:
        if not symbol.parts:
            return State.EXISTS
        last = symbol.parts[-1]
        if symbol.parts[0] == "#include":
            return self.has_header(last)
        if last in self._words:
            return State.EXISTS
        if not self.is_clear or last in self._build:
            return State.UNKNOWN
        pasted = any(len(s) > 1 and last.startswith(s) for s in self._starts) or any(
            len(e) > 2 and last.endswith(e) for e in self._ends
        )
        return State.UNKNOWN if pasted else State.MISSING


# -- usages ----------------------------------------------------------------


def _pattern(name: str) -> re.Pattern[str]:
    """What the names of a library begin with."""
    known = library(name)
    prefixes = list(known.prefixes) if known else []
    if not prefixes:
        short = re.sub(r"^lib|[\d.-]+$", "", name.rpartition("/")[2].lower())
        short = re.sub(r"\W", "_", short)
        prefixes = [f"{short}_", f"{short.upper()}_"] if len(short) > 2 else [r"(?!)"]
    return re.compile(rf"(?<![\w.>:])(?:{'|'.join(prefixes)})\w*")


def _usages(project: TextProject, ready: list[TextReleases], result: Result) -> Iterator[Usage]:
    texts = engine.read_all(project, result)
    codes = [(t, hide(HIDDEN, t.raw), hide(COMMENT, t.raw)) for t in texts]
    own_headers = {"/" + t.path.relative_to(project.root).as_posix() for t in texts}
    declared: set[str] = set()
    aliases: set[str] = set()
    for _, code, _ in codes:
        declared |= {
            a or b
            for a, b in re.findall(
                r"#[ \t]*define[ \t]+(\w+)"
                r"|\b(?:struct|class|union|enum|using|typedef)\s+(\w+)\s*[{=:]",
                code,
            )
        }
        aliases |= set(re.findall(r"\bnamespace\s+(\w+)\s*=", code))
    patterns = {r.name: _pattern(r.name) for r in ready}
    packages = {r.name: [p for p in r.ends_of() if isinstance(p, CppPackage)] for r in ready}
    spaces = {
        name: set.intersection(*(p.namespaces for p in both)) - {"detail", "std", "internal"}
        for name, both in packages.items()
        if both
    }
    owners: dict[str, list[TextReleases]] = {}
    for text, code, commented in codes:
        included: list[TextReleases] = []
        for match in INCLUDE.finditer(commented):
            header = match[1].strip()
            if header in STANDARD or any(h.endswith("/" + header) for h in own_headers):
                continue
            if header not in owners:
                owners[header] = [
                    r for r in ready
                    if any(p.has_header(header) is State.EXISTS for p in packages[r.name])
                ]  # fmt: skip
            if len(owners[header]) != 1:
                continue
            releases = owners[header][0]
            if releases not in included:
                included.append(releases)
            item = Item(releases.name, ("#include", header), f"<{header}>")
            asked = f"__has_include({header}" in re.sub(r"[<\"\s]", "", commented)
            yield text.usage(item, match.start(1), asked or _asks(releases.name, code))
        code = INCLUDE.sub(lambda m: " " * len(m[0]), code)
        tested = set(re.findall(r"#[ \t]*(?:ifdef|ifndef)[ \t]+(\w+)", code))
        tested |= set(re.findall(r"\bdefined\s*\(?\s*(\w+)", code))
        for releases in included:
            is_asked = _asks(releases.name, code)
            for match in patterns[releases.name].finditer(code):
                name = match[0]
                if name not in declared:
                    item = Item(releases.name, (name,))
                    yield text.usage(item, match.start(), is_asked or name in tested)
            for match in QUALIFIED.finditer(code):
                first, names = match[1], match[2].split("::", 7)[1:7]
                if first not in spaces.get(releases.name, set()) or first in aliases:
                    continue
                for count in range(1, len(names) + 1):
                    if names[count - 1] in declared:
                        break
                    parts = (first, *names[:count])
                    item = Item(releases.name, parts, "::".join(parts))
                    yield text.usage(item, match.start(1), is_asked)
                    if names[count - 1] not in spaces[releases.name]:
                        break


def _asks(name: str, code: str) -> bool:
    """Whether a file does different things for versions of the library."""
    short = re.sub(r"^lib|[\d.-]+$|\W", "", name.rpartition("/")[2].lower())
    return any(
        short in line.lower().replace("_", "")
        for line in re.findall(r"^[ \t]*#[ \t]*(?:el)?if[^\n]*VERS[^\n]*", code, re.MULTILINE)
    )


def check(
    project: TextProject,
    registry: CppRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    def read(ready: list[TextReleases], result: Result) -> Iterable[Usage]:
        return _usages(project, ready, result)

    return engine.check(project, registry, read, locate=locate, between=between, upgrade=upgrade)
