"""The languages that are read as text."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import struct
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from depfloor import cli, workflows
from depfloor.api import ArchiveError, State
from depfloor.index import PackageIndexError
from depfloor.java import registry as maven
from depfloor.javascript.semver import SemVer
from depfloor.metadata import ProjectError
from depfloor.pinned import Name
from depfloor.text import beam, clojure, cpp, engine, github, julia, lua, r, scala, swift
from depfloor.text.engine import Files, Item

EXISTS, MISSING, UNKNOWN = State.EXISTS, State.MISSING, State.UNKNOWN


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(text.encode())
    return root


def tar(files: dict[str, str | bytes], mode: str = "w:gz") -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode=mode) as archive:
        for name, text in files.items():
            content = text.encode() if isinstance(text, str) else text
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return data.getvalue()


def packed(files: dict[str, str | bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return data.getvalue()


class Site(dict[str, bytes]):
    """Package sites that only exist here."""

    def get(self, url: str, limit: int = 0, headers: object = None) -> tuple[bytes, dict, str]:
        if url not in self:
            raise PackageIndexError(f"HTTP 404 for {url}")
        return self[url], {}, url


@pytest.fixture
def site(monkeypatch, tmp_path):
    made = Site()
    for module in (beam, engine, github, julia, lua, r, maven):
        monkeypatch.setattr(module, "get", made.get)
    monkeypatch.setenv("DEPFLOOR_CACHE_DIR", str(tmp_path / "cache"))
    return made


def run(root: Path, *more: str) -> tuple[int, dict]:
    out = io.StringIO()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stdout", out)
        code = cli.main([str(root), "--format", "json", *more])
    return code, json.loads(out.getvalue() or "{}")


def found(answer: dict) -> list[tuple[str, str]]:
    return [(f["symbol"], f["boundary_version"]) for f in answer["findings"]]


# -- whole projects --------------------------------------------------------


def cran(site: Site) -> dict[str, str]:
    base = "https://cran.r-project.org/"
    site[f"{base}web/packages/shapes/DESCRIPTION"] = b"Package: shapes\nVersion: 1.1-0\n"
    site[f"{base}src/contrib/Archive/shapes/"] = b'<a href="shapes_1.0-2.tar.gz">'
    old = {"shapes/NAMESPACE": "export(area)", "shapes/R/a.R": "area <- function(x) x"}
    new = {
        "shapes/NAMESPACE": "export(area, volume)",
        "shapes/R/a.R": "area <- function(x) x\nvolume <- function(x) x",
    }
    site[f"{base}src/contrib/Archive/shapes/shapes_1.0-2.tar.gz"] = tar(old)
    site[f"{base}src/contrib/shapes_1.1-0.tar.gz"] = tar(new)
    return {
        "DESCRIPTION": "Package: mine\nImports:\n    shapes (>= 1.0-2),\n    stats\n",
        "R/a.R": "f <- function(x) shapes::area(x) + shapes::volume(x) # shapes::nothing\n",
    }


def general(site: Site) -> dict[str, str]:
    base, uuid = julia.DEFAULT_REGISTRY + "S/Shapes/", "0" * 8 + "-0000-0000-0000-" + "0" * 12
    versions = ""
    for version, code in (
        ("1.0.0", "module Shapes\nexport area\narea(x) = x\nend\n"),
        ("1.2.0", "module Shapes\nexport area, volume\narea(x) = x\nvolume(x) = x\nend\n"),
    ):
        tree = julia._hash({"src": {"Shapes.jl": ("100644", julia._git("blob", code.encode()))}})
        site[f"{julia.PACKAGES}{uuid}/{tree}"] = tar({"src/Shapes.jl": code})
        versions += f'["{version}"]\ngit-tree-sha1 = "{tree}"\n'
    site[f"{base}Package.toml"] = f'name = "Shapes"\nuuid = "{uuid}"\n'.encode()
    site[f"{base}Versions.toml"] = versions.encode()
    return {
        "Project.toml": f'name = "Mine"\n[deps]\nShapes = "{uuid}"\n[compat]\nShapes = "1"\n',
        "src/Mine.jl": "module Mine\nusing Shapes: area, volume\nf(x) = Shapes.area(x)\nend\n",
    }


def message(key: int, value: bytes | str) -> bytes:
    data = value.encode() if isinstance(value, str) else value
    size, length = b"", len(data)
    while length > 127:
        size, length = size + bytes([length & 127 | 128]), length >> 7
    return bytes([key << 3 | 2]) + size + bytes([length]) + data


def hexpm(site: Site, releases: dict[str, dict[str, str | bytes]]) -> None:
    listed = b""
    for version, files in releases.items():
        data = tar({"VERSION": "3", "contents.tar.gz": tar(files)}, "w:")
        site[f"{beam.DEFAULT_REGISTRY}tarballs/shapes-{version}.tar"] = data
        listed += message(1, message(1, version) + message(5, hashlib.sha256(data).digest()))
    site[f"{beam.DEFAULT_REGISTRY}packages/shapes"] = gzip.compress(message(1, listed))


def elixir(site: Site) -> dict[str, str]:
    code = "defmodule Shapes do\n  def area(x), do: x\n{}end\n"
    hexpm(
        site,
        {
            "1.0.0": {"lib/shapes.ex": code.format("")},
            "1.2.0": {"lib/shapes.ex": code.format("  def volume(x), do: x\n")},
        },
    )
    return {
        "mix.exs": 'defmodule M do\n  defp deps do\n    [{:shapes, "~> 1.0"}]\n  end\nend\n',
        "lib/a.ex": "defmodule Mine do\n  def f(x), do: Shapes.area(x) + Shapes.volume(x)\nend\n",
    }


def erlang(site: Site) -> dict[str, str]:
    code = "-module(shapes).\n-export([area/1{}]).\narea(X) -> X.\n{}"
    hexpm(
        site,
        {
            "1.0.0": {"src/shapes.erl": code.format("", "")},
            "1.2.0": {"src/shapes.erl": code.format(", volume/1", "volume(X) -> X.\n")},
        },
    )
    return {
        "rebar.config": '{deps, [{shapes, "~> 1.0"}]}.\n',
        "src/a.erl": "-module(a).\n-export([f/1]).\nf(X) -> shapes:area(X) + shapes:volume(X).\n",
    }


def luarocks(site: Site) -> dict[str, str]:
    base = lua.DEFAULT_REGISTRY
    spec = 'package = "shapes"\nbuild = {type = "builtin", modules = {shapes = "shapes.lua"}}'
    code = "local M = {}\nfunction M.area(x) return x end\n%sreturn M\n"
    files = [{"arch": "src"}, {"arch": "rockspec"}]
    versions = {"1.0-1": files, "1.2-1": files, "scm-1": files}
    site[f"{base}manifest.json"] = json.dumps({"repository": {"Shapes": versions}}).encode()
    for version, more in (("1.0-1", ""), ("1.2-1", "function M.volume(x) return x end\n")):
        site[f"{base}shapes-{version}.src.rock"] = packed(
            {
                f"shapes-{version}.rockspec": spec,
                "shapes.tar.gz": tar({"shapes/shapes.lua": code % more}),
            }
        )
    return {
        "mine-1.0-1.rockspec": 'dependencies = {"lua >= 5.1", "shapes >= 1.0"}',
        "src/a.lua": 'local shapes = require "shapes"\nreturn shapes.area(1) + shapes.volume(1)\n',
    }


def tags(site: Site, name: str, releases: dict[str, dict[str, str]]) -> None:
    lines = "001e# service=git-upload-pack\n0000"
    for number, (tag, files) in enumerate(releases.items(), 1):
        commit = f"{number:040x}"
        # A tag with a message has its own number; the commit that it is for follows.
        lines += f"003f{'f' * 40} refs/tags/{tag}\n003f{commit} refs/tags/{tag}^{{}}\n"
        archive = tar({f"top/{path}": text for path, text in files.items()})
        site[f"{github.ARCHIVES}{name}/tar.gz/{commit}"] = archive
    site[f"https://github.com/{name}.git/info/refs?service=git-upload-pack"] = lines.encode()


def swiftpm(site: Site) -> dict[str, str]:
    manifest = 'let package = Package(targets: [.target(name: "Shapes")])'
    old = {"Package.swift": manifest, "Sources/Shapes/a.swift": "public struct Area {}"}
    new = {**old, "Sources/Shapes/b.swift": "public final class Volume {}"}
    tags(site, "someone/shapes", {"1.0.0": old, "v1.2.0": new, "main-2": new})
    return {
        "Package.swift": "let package = Package(dependencies: [\n"
        '  .package(url: "https://github.com/someone/shapes.git", from: "1.0.0")\n])\n',
        "Sources/Mine/a.swift": "import Foundation\nimport Shapes\nlet a = Area()\n"
        'let b = Volume() // Nothing()\nlet c: String = "Nothing()"\n',
    }


def conan(site: Site) -> dict[str, str]:
    old = {"include/fmt/core.h": "namespace fmt { void print(); }"}
    new = {"include/fmt/core.h": "namespace fmt { void print(); void println(); }"}
    tags(site, "fmtlib/fmt", {"9.0.0": old, "10.0.0": new, "11.0.0-beta": new})
    return {
        "conanfile.txt": "[requires]\nfmt/[>=9 <11]\nboost/1.80.0\n",
        "src/a.cpp": '#include <vector>\n#include <fmt/core.h>\nint main() { fmt::print("a"); '
        'fmt::println("fmt::nothing"); }\n',
    }


def maven_site(site: Site, group: str, artifact: str, jars: dict[str, bytes]) -> None:
    base = f"https://repo.maven.apache.org/maven2/{group.replace('.', '/')}/{artifact}/"
    base = next((b for b in (maven.DEFAULT_REGISTRY,)), "") + base.partition("maven2/")[2]
    versions = "".join(f"<version>{v}</version>" for v in jars)
    site[f"{base}maven-metadata.xml"] = (
        f"<metadata><versioning><versions>{versions}</versions></versioning></metadata>"
    ).encode()
    for version, jar in jars.items():
        site[f"{base}{version}/{artifact}-{version}.jar"] = jar
        site[f"{base}{version}/{artifact}-{version}.jar.sha1"] = (
            hashlib.sha1(jar).hexdigest().encode()
        )
        site[f"{base}{version}/{artifact}-{version}.pom"] = (
            f"<project><groupId>{group}</groupId><artifactId>{artifact}</artifactId>"
            f"<version>{version}</version></project>"
        ).encode()
        site[f"{base}{version}/{artifact}-{version}.pom.sha1"] = (
            hashlib.sha1(site[f"{base}{version}/{artifact}-{version}.pom"]).hexdigest().encode()
        )


def clojars(site: Site) -> dict[str, str]:
    old = "(ns shapes.core)\n(defn area [x] x)\n(defn- volume [x] x)\n"
    maven_site(
        site, "shapes", "shapes",
        {
            "1.0.0": packed({"shapes/core.clj": old}),
            "1.2.0": packed({"shapes/core.clj": "(ns shapes.core)\n(defn area [x] x)\n"}),
        },
    )  # fmt: skip
    return {
        "deps.edn": '{:deps {shapes/shapes {:mvn/version "1.0.0"}}}',
        "src/a.clj": "(ns a (:require [shapes.core :as s]))\n(+ (s/area 1) (s/volume 2)) ; s/x\n",
    }


def class_file(*texts: bytes) -> bytes:
    """One without a superclass or members."""
    pool = b"".join(b"\1" + struct.pack(">H", len(t)) + t for t in texts)
    head = struct.pack(">IHHH", 0xCAFEBABE, 0, 52, len(texts) + 2)
    return head + pool + b"\7\0\1" + struct.pack(">7H", 0x21, len(texts) + 1, 0, 0, 0, 0, 0)


def sbt(site: Site) -> dict[str, str]:
    one = {"shapes/Area.class": class_file(b"shapes/Area")}
    maven_site(
        site, "org.shapes", "shapes_2.13",
        {
            "1.0.0": packed({**one, "shapes/Volume.class": class_file(b"shapes/Volume")}),
            "1.2.0": packed(one),
        },
    )  # fmt: skip
    return {
        "build.sbt": 'scalaVersion := "2.13.10"\nval v = "1.0.0"\n'
        'libraryDependencies += "org.shapes" %% "shapes" % v\n',
        "src/main/scala/a.scala": "import shapes.{Area, Volume => V}\nclass Mine\n",
    }


PROJECTS = {
    "r": (cran, [("shapes::volume", "1.1-0")]),
    "julia": (general, [("Shapes.volume", "1.2.0")]),
    "elixir": (elixir, [("Shapes.volume", "1.2.0")]),
    "erlang": (erlang, [("shapes:volume", "1.2.0")]),
    "lua": (luarocks, [("shapes.volume", "1.2")]),
    "swift": (swiftpm, [("Volume", "1.2.0")]),
    "cpp": (conan, [("fmt::println", "10.0.0")]),
    "clojure": (clojars, [("shapes.core/volume", "1.2.0")]),
    "scala": (sbt, [("shapes.Volume", "1.2.0")]),
}


@pytest.mark.parametrize("language", PROJECTS)
def test_a_project(tmp_path, site, language):
    make, expected = PROJECTS[language]
    root = write(tmp_path / "mine", make(site))
    assert cli._language(root) == language
    assert list(cli.find_projects(root)) == [(root, language)]
    code, answer = run(root)
    assert found(answer) == expected, answer
    assert code == 1
    assert len(answer["checked"]) == 1


@pytest.mark.parametrize("language", PROJECTS)
def test_what_is_ignored(tmp_path, site, language):
    make, expected = PROJECTS[language]
    root = write(tmp_path / "mine", {**make(site), "depfloor.toml": 'ignore = ["shapes", "fmt"]'})
    names = [n for n, _ in expected]
    write(root, {"depfloor.toml": f"ignore = {json.dumps(names)}\n"})
    code, answer = run(root)
    assert (code, found(answer)) == (0, [])


@pytest.mark.parametrize("language", PROJECTS)
def test_without_an_answer_it_is_no_pass(tmp_path, site, language):
    make, _ = PROJECTS[language]
    root = write(tmp_path / "mine", make(site))
    site.clear()
    code, answer = run(root)
    assert code == 2
    assert not answer["checked"]


@pytest.mark.parametrize("language", PROJECTS)
def test_a_project_without_source_code(tmp_path, site, capsys, language):
    make, _ = PROJECTS[language]
    files = make(site)
    first = next(iter(files))
    root = write(tmp_path / "mine", {first: files[first]})
    assert cli.main([str(root)]) == 2
    assert "depfloor.toml" in capsys.readouterr().err


@pytest.mark.parametrize("language", PROJECTS)
def test_the_new_examples_are_recognized(language):
    example = Path(__file__).parent.parent / "examples" / language
    assert cli._language(example) == language


def test_no_fixing_yet(tmp_path, site, capsys):
    root = write(tmp_path / "mine", cran(site))
    assert cli.main([str(root), "--fix"]) == 2
    assert "--fix cannot" in capsys.readouterr().err
    root = write(tmp_path / "other", sbt(site))
    assert cli.main([str(root), "--between"]) == 2
    assert "only for languages with ranges" in capsys.readouterr().err


def test_archives_are_compared_with_their_checksums(tmp_path, site):
    root = write(tmp_path / "mine", elixir(site))
    for url in [u for u in site if u.endswith("1.0.0.tar")]:
        site[url] += b"\0" * 512
    code, answer = run(root)
    assert code == 2
    assert "checksum" in str(answer["failed"])
    root = write(tmp_path / "other", general(site))
    for url in [u for u in site if u.startswith(julia.PACKAGES)]:
        site[url] = tar({"src/Shapes.jl": "module Shapes end"})
    code, answer = run(root)
    assert code == 2
    assert "checksum" in str(answer["failed"])


def test_settings(tmp_path, site):
    files = cran(site)
    text = files.pop("R/a.R")
    root = write(tmp_path / "mine", {**files, "code/a.R": text, "code/b.R": text})
    write(root, {"depfloor.toml": 'source = ["code"]\nexclude = ["code/b.R"]\n'})
    code, answer = run(root)
    assert code == 1
    assert [u["path"] for u in answer["findings"][0]["usages"]] == ["code/a.R"]
    for wrong in ('source = "code"', "source = [1]", "source = ['../other']", "a = ", "x = 1"):
        write(root, {"depfloor.toml": wrong})
        assert cli.main([str(root)]) == 2, wrong


def test_updates_for_what_dependabot_knows(tmp_path):
    (tmp_path / ".git").mkdir()
    projects = [(".", "elixir"), ("a", "lua"), ("b", "swift")]
    assert all(new for _, new in workflows.write(tmp_path, projects, False, False, True))
    text = (tmp_path / ".github" / "dependabot.yml").read_text()
    assert "ecosystem: mix" in text
    assert "ecosystem: swift" in text
    assert "/a" not in text


# -- which versions --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "allowed", "refused"),
    [
        ('from: "1.2.0"', ["1.2.0", "1.9.0"], ["1.1.9", "2.0.0", "2.0.0-beta.1"]),
        ('.upToNextMajor(from: "0.3.0")', ["0.3.0", "0.9.0"], ["1.0.0"]),
        ('.upToNextMinor(from: "1.2.0")', ["1.2.9"], ["1.3.0"]),
        ('"1.0.0" ..< "3.0.0"', ["1.0.0", "2.9.9"], ["3.0.0"]),
        ('"1.0.0"..."1.4.0"', ["1.4.0"], ["1.4.1"]),
        ('exact: "1.2.3"', ["1.2.3"], []),
        ('.exact("1.2.3")', ["1.2.3"], []),
    ],
)
def test_swift_ranges(text, allowed, refused):
    constraint = swift._constraint(f", {text}")
    assert [v for v in allowed if not constraint.filter([SemVer.parse(v)])] == []
    assert [v for v in refused if constraint.filter([SemVer.parse(v)])] == []


@pytest.mark.parametrize("text", ['branch: "main"', '.revision("abc")', ""])
def test_swift_without_a_range(text):
    with pytest.raises(ValueError):
        swift._constraint(text)


@pytest.mark.parametrize(
    ("text", "allowed", "refused"),
    [
        (">=9 <11", ["9.0.0", "10.9"], ["8.9", "11.0.0"]),
        (">=1.2, include_prerelease", ["1.2"], ["1.1"]),
        ("~1.2", ["1.2", "1.2.9"], ["1.3", "2.0"]),
        ("^1.2", ["1.2", "1.9"], ["1.1", "2.0"]),
        ("^0.2.1", ["0.2.5"], ["0.3.0"]),
        ("~1", ["1.9"], ["2.0"]),
        ("1.2 || >=2 <3", ["1.2", "2.5"], ["1.3", "3.0"]),
        (">= 1.1.1a <1.1.1w", [], []),
    ],
)
def test_conan_ranges(text, allowed, refused):
    if not allowed:
        with pytest.raises(ValueError):
            cpp._range(text)
        return
    constraint = cpp._range(text)
    assert [v for v in allowed if not constraint.filter([cpp.number(v)])] == []
    assert [v for v in refused if constraint.filter([cpp.number(v)])] == []


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("v1.2.3", "1.2.3"), ("3.11.0", "3.11.0"), ("v3.11.0", "3.11.0"), ("curl-8_24_0", "8.24.0"),
        ("VER-2-13-3", "2.13.3"), ("OpenSSL_1_1_1w", "1.1.1w"), ("R_2_5_0", "2.5.0"),
        ("release-2.1.12-stable", "2.1.12"), ("yaml-cpp-0.6.0", "0.6.0"), ("SDL2-2.0.1", "2.0.1"),
        ("openssl-4.1.0-beta1", None), ("OpenSSL-fips-2_0_1", None), ("r131", None),
        ("v2.0.0-rc1", None), ("latest", None),
    ],
)  # fmt: skip
def test_versions_in_tags(tag, version):
    read = cpp.version_of(tag)
    assert (read and read.text) == version


def test_letters_after_a_version_count():
    texts = ["1.1.1", "1.1.1a", "1.1.1w", "1.1.2", "1.2"]
    assert sorted(texts, key=cpp.number) == texts


def test_how_libraries_are_declared(tmp_path):
    write(
        tmp_path,
        {
            "conanfile.py": 'class A(ConanFile):\n    requires = "zlib/1.2.13", "fmt/[>=9]"\n'
            '    def requirements(self):\n        self.requires("openssl/1.1.1w@me/stable")\n'
            '        self.tool_requires("sdl/2.0.1")\n',
            "vcpkg.json": '{"dependencies": ["curl", {"name": "spdlog", "version>=": "1.8.0#2"},'
            '{"name": "unknown-one"}, {"name": "gtest", "host": true}]}',
            "CMakeLists.txt": "find_package(SDL2 2.0.9 REQUIRED)\n# find_package(re2 1.0)\n"
            "find_package(Catch2 3.1...4.0)\nfind_package(cereal 1.3.0 EXACT)\n"
            "FetchContent_Declare(json GIT_REPOSITORY https://github.com/a/b.git GIT_TAG v1.2.3)\n",
        },
    )
    project = cpp.load_project(tmp_path)
    read = {d.name: d.constraint.text for d in project.dependencies}
    assert read == {
        "zlib": "1.2.13", "fmt": ">=9", "openssl": "1.1.1w", "curl": "any version",
        "spdlog": ">=1.8.0", "SDL2": ">=2.0.9", "Catch2": "3.1...4.0", "cereal": "1.3.0",
        "a/b": "1.2.3",
    }  # fmt: skip
    assert "unknown-one" in dict(project.skipped)


def test_a_cmake_project_needs_versions(tmp_path):
    write(tmp_path, {"CMakeLists.txt": "project(a)\nadd_executable(a a.c)\n"})
    assert not cpp.is_project(tmp_path)


@pytest.mark.parametrize(
    ("text", "allowed", "refused"),
    [
        ("~> 1.2", ["1.2", "1.2.9"], ["1.3", "2.0"]),
        (">= 1.0, < 2", ["1.9"], ["2.0"]),
        ("== 1.2-1", ["1.2"], ["1.3"]),
        ("1.2", ["1.2"], ["1.3"]),
        ("", ["9.0"], []),
    ],
)
def test_lua_requirements(text, allowed, refused):
    wanted = lua.requirement(text)
    assert [v for v in allowed if not wanted.allows(cpp.number(v))] == []
    assert [v for v in refused if wanted.allows(cpp.number(v))] == []


def test_scala_dependencies(tmp_path):
    write(
        tmp_path,
        {
            "build.sbt": "ThisBuild / scalaVersion := V.scala\nlazy val a = project.settings(\n"
            '  libraryDependencies ++= Seq(\n    "a" %% "one" % V.one,\n'
            '    "b" % "two" % "2.0" % Test,\n    "c" % "three" % other, // "d" % "x" % "1"\n'
            '    "e" %%% "four" % "1.0", "f" % "five" % "1.0" % "provided",\n    "g" % "six" % "6"'
            "\n))\n",
            "project/V.scala": 'object V { val scala = "3.3.1"\n  val one: String = "1.5.0" }\n',
        },
    )
    project = scala.load_project(tmp_path)
    assert {d.name: d.version for d in project.dependencies} == {"a:one_3": "1.5.0", "g:six": "6"}
    assert [n for n, _ in project.skipped] == ["c:three"]


def test_clojure_dependencies(tmp_path):
    write(
        tmp_path,
        {
            "deps.edn": '{:aliases {:dev {:deps {x/x {:mvn/version "9"}}}}\n :deps {a/b {:mvn/version'  # noqa: E501
            ' "1.0" :exclusions [q/q]} ; c/c {:mvn/version "2"}\n  d {:mvn/version "3.0"}\n'
            '  e/f {:git/url "https://example.org" :sha "a"}}}',
        },
    )
    project = clojure.load_project(tmp_path)
    assert {d.name: d.version for d in project.dependencies} == {"a:b": "1.0", "d:d": "3.0"}
    assert [n for n, _ in project.skipped] == ["e/f"]
    other = write(
        tmp_path / "other",
        {
            "project.clj": '(defproject a "1.0"\n  :profiles {:dev {:dependencies [[x "9"]]}}\n'
            '  :dependencies [[org.clojure/clojure "1.11.1"]\n   [b "2.0" :exclusions [c]]'
            " [d ~version]])",
        },
    )
    project = clojure.load_project(other)
    assert {d.name: d.version for d in project.dependencies} == {
        "org.clojure:clojure": "1.11.1",
        "b:b": "2.0",
    }


# -- what packages have ----------------------------------------------------


def test_clojure_names():
    code = """(ns ^:no-doc shapes.core "About (defn nothing [])")
(defn ^{:doc "a"} area "text" [x] x)
(def ^:private secret 1) (defonce state (atom {}))
(defprotocol Shape "About" (size [this]) (^String label [this] [this n]))
(defrecord Square [a]) (defmacro with-shape [& body]) (s/defn typed :- s/Int [x] x)
(defmulti draw :kind) (declare later) (import-vars [other helper])
; (defn commented [])
"""
    package = clojure.ClojurePackage({"shapes/core.cljc": code, "b.clj": "(ns shapes.open)(intern"})
    for name in ("area", "secret", "state", "Shape", "size", "label", "Square", "->Square",
                 "map->Square", "with-shape", "typed", "draw"):  # fmt: skip
        assert package.state(Name("shapes.core", name)) is EXISTS, name
    assert package.state(Name("shapes.core", "helper")) is UNKNOWN
    assert package.state(Name("shapes.core", "commented")) is MISSING
    assert package.state(Name("shapes.open", "x")) is UNKNOWN or MISSING
    assert package.state(Name("shapes.other", None)) is UNKNOWN


def test_swift_names():
    package = swift.SwiftPackage(
        Files(
            {
                "Package.swift": '.library(name: "Shapes", targets: ["Shapes"]), .target(name: "Core")',  # noqa: E501
                "Sources/Shapes/a.swift": "@frozen public struct Area<T> { public var size: Int }\n"
                "public enum Kind { case round, flat(Int) }\n/* struct Hidden */ struct Inner {}\n"
                'extension Area { static func of(_ x: Int) {} }\nlet a = "Quoted"',
                "Tests/a.swift": "public struct OnlyInTests {}",
            }
        )
    )
    state = {
        ("Area",): EXISTS, ("Kind", "round"): EXISTS, ("Kind", "flat"): EXISTS,
        ("Area", "of"): EXISTS, ("Area", "size"): EXISTS, ("Inner",): UNKNOWN,
        ("Hidden",): MISSING, ("Quoted",): MISSING, ("OnlyInTests",): MISSING,
        ("import", "Core"): EXISTS, ("import", "Nothing"): MISSING, ("Area", "nothing"): MISSING,
    }  # fmt: skip
    for parts, expected in state.items():
        assert package.state(Item("a", parts)) is expected, parts
    binary = Files({"Package.swift": '.binaryTarget(name: "A")', "Sources/A/a.swift": ""})
    assert swift.SwiftPackage(binary).state(Item("a", ("B",))) is UNKNOWN


def test_swift_types_that_may_be_from_elsewhere_are_not_asked_for(tmp_path, site):
    files = swiftpm(site)
    files["Sources/Mine/a.swift"] = (
        "import Shapes\nstruct Volume<Area> {}\nfunc f<Kind: Equatable>(_ k: Kind) {}\n"
    )
    code, answer = run(write(tmp_path / "mine", files))
    assert (code, found(answer)) == (0, [])
    files["Sources/Mine/a.swift"] = "import Shapes\nimport Other\nlet a = Volume()\n"
    code, answer = run(write(tmp_path / "mine", files))
    assert found(answer) == []
    files["Sources/Mine/a.swift"] = (
        "#if canImport(Shapes)\nimport Shapes\nlet a = Volume()\n#endif\n"
    )
    code, answer = run(write(tmp_path / "mine", files))
    assert found(answer) == []


def test_c_names():
    package = cpp.CppPackage(
        Files(
            {
                "include/a/config.h.in": "#define A_CONFIG 1",
                "include/a/a.h": "#define DECLARE(x) int a_##x(void);\nDECLARE(made)\nint a_real();\n"  # noqa: E501
                "namespace a { namespace inner { class Thing; } } // a_said\n",
                "CMakeLists.txt": "configure_file(b.h) # a_built",
            }
        )
    )
    expected = {
        ("a_real",): EXISTS, ("a_made",): UNKNOWN, ("b_nothing",): MISSING, ("a_built",): UNKNOWN,
        ("#include", "a/config.h"): EXISTS, ("#include", "a.h"): EXISTS,
        ("#include", "b.h"): UNKNOWN, ("#include", "other.h"): MISSING, ("a", "Thing"): EXISTS,
    }  # fmt: skip
    for parts, state in expected.items():
        assert package.state(Item("a", parts)) is state, parts
    assert package.namespaces == {"a", "inner"}


@pytest.mark.parametrize(
    "guard",
    [
        "#if FMT_VERSION >= 100000\n{}\n#endif",
        "{}  // depfloor: ignore",
        "#define USE 1\nnamespace fmt = other;\n{}",
        "// {}",
        'const char *a = R"x({})x";',
    ],
)
def test_c_names_that_are_guarded_or_not_code(tmp_path, site, guard):
    files = conan(site)
    files["src/a.cpp"] = "#include <fmt/core.h>\n" + guard.replace("{}", "fmt::println();")
    code, answer = run(write(tmp_path / "mine", files))
    assert (code, found(answer)) == (0, [])


def test_lua_tables_that_others_fill():
    spec = 'build = {type = "builtin", modules = {a = "a.lua", b = "b.lua", c = "c.lua"}}'
    package = lua.LuaPackage(
        Files(
            {
                "a.rockspec": spec,
                "a.lua": "local M = {x = 1}\nfunction M.f() for k in pairs(t) do r[k] = 1 end end\n"
                "M['g'] = 1\n-- M.said = 1\nreturn M\n",
                "b.lua": "local M = {}\nfor k, v in pairs(other) do M[k] = v end\nreturn M\n",
                "c.lua": "local M = {}\nreturn setmetatable(M, {__index = function() end})\n",
            }
        )
    )
    expected = {
        ("a",): EXISTS, ("a", "x"): EXISTS, ("a", "f"): EXISTS, ("a", "g"): EXISTS,
        ("a", "said"): MISSING, ("b", "x1"): UNKNOWN, ("c", "x1"): UNKNOWN, ("d",): MISSING,
    }  # fmt: skip
    for parts, state in expected.items():
        assert package.state(Item("a", parts)) is state, parts


def test_erlang_names():
    package = beam.BeamPackage(
        Files(
            {
                "src/a.erl": "-module(a).\n-export([f/1]).\n-export_type([t/0]).\nf(X) -> X.\n"
                "g(X) -> X.\n",
                "src/b.erl": "-module(b).\n-export([f/1]).\n-ifdef(TEST).\n-export([g/1]).\n-endif.\n",  # noqa: E501
                "src/c.erl": "-module(c).\n-compile({parse_transform, x}).\n",
            }
        )
    )
    expected = {
        (":a", "f"): EXISTS, (":a", "t"): EXISTS, (":a", "g"): MISSING, (":b", "h"): MISSING,
        (":c", "x1"): UNKNOWN, (":d",): MISSING,
    }  # fmt: skip
    for parts, state in expected.items():
        assert package.state(Item("a", parts)) is state, parts
    assert package.state(Item("a", (":b", "g"))) is not MISSING


def test_elixir_names():
    package = beam.BeamPackage(
        Files(
            {
                "lib/a.ex": 'defmodule A do\n  @type t :: any\n  @moduledoc """\n  def said\n  """\n'  # noqa: E501
                "  defmacro m(x), do: x\n  defdelegate d(x), to: B\n  def ok?(x), do: x\n"
                "  defmodule Inner do\n    def i, do: 1\n  end\n  defstruct [:x]\nend\n"
                "defmodule Uses do\n  use Something\nend\n",
            }
        )
    )
    expected = {
        ("A", "t"): EXISTS, ("A", "m"): EXISTS, ("A", "d"): EXISTS, ("A", "ok?"): EXISTS,
        ("A.Inner", "i"): EXISTS, ("A", "i"): UNKNOWN, ("A", "nothing"): MISSING,
        ("Uses", "x"): UNKNOWN, ("B",): MISSING,
    }  # fmt: skip
    for parts, state in expected.items():
        assert package.state(Item("a", parts)) is state, parts


def test_the_signature_of_scala():
    """Scala 2 packs bytes into seven bits, and says there what a package object has."""
    data = b"\5\2 someAlias \xff\0"
    bits = size = 0
    packed_ = bytearray()
    for byte in data:
        bits |= byte << size
        size += 8
        while size >= 7:
            packed_.append((bits & 127) + 1 & 127)
            bits >>= 7
            size -= 7
    packed_.append((bits & 127) + 1 & 127)
    text = bytes(packed_).replace(b"\0", b"\xc0\x80")
    assert b"someAlias" in scala.decoded(text)
    assert list(scala.constants(class_file(b"a", text)))[1] == text
    with pytest.raises(ValueError):
        list(scala.constants(b"\0" * 20))


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import a.b.C", ["a.b.C"]),
        ("import a.b.{C, D => E, F as G, _}", ["a.b.C", "a.b.D", "a.b.F"]),
        ("import a.B.c, d.E", ["a.B", "d.E"]),
        ("import a.b._\nimport a.b.*", []),
        ("import `a`.`type`.C", ["a.type.C"]),
        ("import a.b.lower", []),
        ("import C.d", []),
        ('// import a.B\nval x = "import a.B"', []),
        ("import a.{B,\n  C}\nimport a.given", ["a.B", "a.C"]),
    ],
)
def test_scala_imports(tmp_path, code, expected):
    (tmp_path / "a.scala").write_text(code)
    text = engine.Text(tmp_path / "a.scala")
    assert [str(u.symbol) for u in scala.find_usages(text)] == expected


# -- code that looks like something else -----------------------------------


def lua_package(code: str, build: str = 'modules = {a = "a.lua"}') -> lua.LuaPackage:
    spec = f'build = {{type = "builtin", {build}}}'
    return lua.LuaPackage(Files({"a.rockspec": spec, "a.lua": code}))


@pytest.mark.parametrize(
    "code",
    [
        'local class = require "class"\nlocal M = class("M")\nreturn M\n',
        'local M = require("base")\nfunction M.f() end\nreturn M\n',
        "local M = {}\nM = other\nreturn M\n",
        "return make {}\n",
        "return {x = 1}, other\nend\n",
        "module(...)\n",
    ],
)
def test_lua_tables_from_elsewhere(code):
    assert lua_package(code).state(Item("a", ("a", "nothing"))) is UNKNOWN


def test_lua_modules_that_are_listed_elsewhere():
    package = lua_package("return {x = 1}", 'install = {lua = {["a.b"] = "a.lua"}}')
    assert package.state(Item("a", ("a.b", "x"))) is EXISTS
    assert package.state(Item("a", ("a.b", "y"))) is MISSING
    package = lua_package("", 'platforms = {unix = {modules = {["a.c"] = "c.lua"}}}')
    assert package.state(Item("a", ("a.c",))) is EXISTS
    package = lua.LuaPackage(
        Files({"a.rockspec": 'build = {type = "make"}', "a.c": "int luaopen_a_core(lua_State *L);"})
    )
    assert package.state(Item("a", ("a.core",))) is UNKNOWN


@pytest.mark.parametrize("place", ["/etc/a.lua", "//host/share/a.lua", "c:/a.lua", "../a.lua"])
def test_lua_modules_outside_of_the_project(tmp_path, place):
    spec = f'dependencies = {{"shapes >= 1"}}\nbuild = {{modules = {{a = "{place}"}}}}'
    write(tmp_path, {"mine-1.0-1.rockspec": spec, "b.lua": ""})
    assert all(p.is_relative_to(tmp_path) for p in lua.load_project(tmp_path).sources)


def test_a_rockspec_that_is_too_deep():
    with pytest.raises(ArchiveError):
        lua.LuaPackage(Files({"a.rockspec": "a = " + "{" * 100 + "}" * 100}))


def test_swift_types_inside_of_others(tmp_path, site):
    old = {
        "Package.swift": 'let package = Package(targets: [.target(name: "Kit")])',
        "Sources/Kit/a.swift": "public struct Theme { public struct Badge {} }\n"
        "public struct Color {}\n",
    }
    tags(site, "someone/kit", {"1.0.0": {**old, "Sources/Kit/a.swift": ""}, "1.1.0": old})
    manifest = '.package(url: "https://github.com/someone/kit", from: "1.0.0")'
    code = "import SwiftUI\nimport Kit\nlet a = Badge()\nlet b = Color(1)\n"
    write(tmp_path, {"Package.swift": manifest, "Sources/a.swift": code})
    assert found(run(tmp_path)[1]) == []


def test_swift_members_from_elsewhere():
    code = (
        "public typealias Timeout = Duration\npublic class Client: Base {}\n"
        "public struct Own: Sendable { public var a = 1 }\npublic struct Theme { struct In {} }\n"
    )
    package = swift.SwiftPackage(Files({"Package.swift": "", "Sources/A/a.swift": code}))
    expected = {
        ("Timeout", "x1"): UNKNOWN, ("Client", "x1"): UNKNOWN, ("Own", "x1"): MISSING,
        ("Own", "a"): EXISTS, ("Nothing",): MISSING,
    }  # fmt: skip
    for parts, state in expected.items():
        assert package.state(Item("a", parts)) is state, parts


@pytest.mark.parametrize(
    ("path", "state"), [("core", UNKNOWN), ("test/googletest", MISSING), ("", UNKNOWN)]
)
def test_code_that_is_in_another_repository(path, state):
    modules = '[submodule "a"]\n' + (f"\tpath = {path}\n" if path else "")
    files = Files({"include/a.h": "int f(void);", ".gitmodules": modules})
    assert cpp.CppPackage(files).state(Item("a", ("g",))) is state


def test_cmake_ranges(tmp_path):
    write(tmp_path, {"CMakeLists.txt": "find_package(fmt 8.0...<9 REQUIRED)", "a.cpp": ""})
    (dependency,) = cpp.load_project(tmp_path).dependencies
    versions = [cpp.number(v) for v in ("7.0", "8.0", "8.1", "9.0")]
    assert [str(v) for v in dependency.constraint.filter(versions)] == ["8.0", "8.1"]


def test_julia_files_outside_of_src():
    use = 'module A\ninclude("../deps/deps.jl")\nend'
    assert julia.JuliaPackage(Files({"src/A.jl": use})).state(Item("A", ("f",))) is UNKNOWN
    both = {"src/A.jl": use, "deps/deps.jl": "f(x) = 1"}
    package = julia.JuliaPackage(Files(both))
    assert package.state(Item("A", ("f",))) is EXISTS
    assert package.state(Item("A", ("g",))) is MISSING
    package = julia.JuliaPackage(Files({"src/A.jl": "module A\nexport\n  f,\n  g\nend"}))
    assert package.exported == {"f", "g"}


def test_elixir_texts_inside_of_others():
    code = (
        'defmodule A do\n  def a(x), do: "#{Enum.join(x, " end ")} end"\n  def b, do: 1\nend\n'
        "defmodule :a_nif do\n  def c, do: 1\nend\n"
        'defmodule B do\n  defmacro m, do: quote(do: "defmodule Made")\nend\n'
    )
    package = beam.BeamPackage(Files({"lib/a.ex": code}))
    expected = {("A", "b"): EXISTS, (":a_nif", "c"): EXISTS, ("Made",): UNKNOWN, ("C",): MISSING}
    for parts, state in expected.items():
        assert package.state(Item("a", parts)) is state, parts


def test_clojure_names_that_are_made():
    made = "(ns a)\n(defmacro m [n] `(defn ~(symbol (str n 1)) []))"
    assert clojure.ClojurePackage({"a.clj": made}).state(Name("a", "x1")) is UNKNOWN
    both = {"a.clj": "(ns a)\n(defn f [])", "a.cljs": "(ns a)\n(defn g [])"}
    package = clojure.ClojurePackage(both)
    states = [package.state(Name("a", n)) for n in ("f", "g", "h")]
    assert states == [EXISTS, UNKNOWN, MISSING]


def test_clojure_forms_that_are_left_out(tmp_path):
    code = "(ns b (:require [a.core :as a]))\n#_(a/no 1)\n[#_a/no a/yes]"
    (tmp_path / "a.clj").write_text(code)
    used = [str(u.symbol) for u in clojure.find_usages(engine.Text(tmp_path / "a.clj"))]
    assert not any("no" in u for u in used)
    assert any("yes" in u for u in used)


def test_names_that_only_scala_3_knows():
    classes = scala.ScalaPackage(maven_package({"a/Own.class": class_file(b"a/Own")}))
    assert classes.state(Name("a.Task")) is MISSING
    package = scala.ScalaPackage(
        maven_package({"a/Own.class": class_file(b"a/Own")}), {"a/package.tasty": b"\1Task\2"}
    )
    assert package.state(Name("a.Task")) is UNKNOWN
    assert package.state(Name("a.Nothing")) is MISSING


def maven_package(files: dict[str, bytes]) -> scala.JavaPackage:
    return scala.JavaPackage(dict(files))


@pytest.mark.parametrize("brackets", ["()", "[]", "{}"])
def test_raw_strings_of_r(tmp_path, brackets):
    code = f'a <- r"-{brackets[0]}" shapes::no {brackets[1]}-"\nshapes::yes\n'
    (tmp_path / "a.R").write_text(code)
    used = r.find_usages([engine.Text(tmp_path / "a.R")], {"shapes": "shapes"})
    assert [str(u.symbol) for u in used] == ["shapes::yes"]


@pytest.mark.parametrize(
    ("more", "state"),
    [
        ({}, MISSING),
        ({"R/b.R": b'for (n in l) assign(paste0("is_", n), f)'}, UNKNOWN),
        ({"R/sysdata.rda": b"RDX3"}, UNKNOWN),
    ],
)
def test_names_that_r_makes(more, state):
    files = {"NAMESPACE": b'exportPattern("^[a-z]+")', "R/a.R": b"f <- 1", **more}
    assert r.RPackage("a", files).state(Item("a", ("is_red",))) is state


def test_an_r_package_that_is_imported_as_a_whole(tmp_path, site):
    write(tmp_path, cran(site) | {"NAMESPACE": "import(shapes)\n", "R/a.R": "volume(1)\n"})
    code, answer = run(tmp_path)
    assert (code, found(answer)) == (2, [])
    assert "as a whole" in json.dumps(answer)


def test_parts_in_c_are_not_another_project(tmp_path):
    write(tmp_path, {"CMakeLists.txt": "find_package(fmt 8.0)", "a.cpp": ""})
    assert cli._languages(tmp_path) == ["cpp"]
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\n')
    assert cli._languages(tmp_path) == ["python"]


# -- hostile input ---------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["../x", "a/b/c", "a/..", "-a/b", "a b/c", "", "a/b?x", "a/b#x", "https://x/y"]
)
def test_only_repositories(name):
    with pytest.raises(PackageIndexError):
        github.GitHub().tags(name)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("https://github.com/a/b.git", "a/b"), ("git@github.com:a/b", "a/b"),
        ("https://github.com/a/b/", "a/b"), ("https://github.com.evil.example/a/b", None),
        ("https://evil.example/github.com/a/b", None), ("https://github.com/a/b/c", None),
    ],
)  # fmt: skip
def test_addresses(address, expected):
    assert github.repository(address) == expected


PIECES = [
    '"', "'", '"""', "#\"", "(", "{", "[", "<", "/*", "//", "\\", " ", "\n", "a", "a.", "a::", "A<",
    "import ", "#include <", "namespace a", "-- [[", "[==[", "R\"(", "`", "@a ", "public ", ":as ",
    "(def ", "(ns ", "\\begin{", "<<", "$(", "${a", "%{", "#=", "begin ", "~S\"", "a, ", "case a, ",
    "^{", "^a ", "typedef a ", "##", "::a", "func a<", "1.", "_a-",
    "{:a,", "foo::a ", "if(x) {", "fn ", "def ", "defmodule A do ", "alias A.{", "for a ", "a,",
    "import A, only: [", "local a = ", "local a=require\"x\" ", "require ", "import a.{B, ", "[a ",
    "(defprotocol A ", ".package(", "extension A {", "#\"", "#", "find_package(", "a()", "#_(",
    "return M\n", "export ", "Symbol(", "\"#{", "struct A {", "\n-export([", "[submodule ",
]  # fmt: skip


@pytest.mark.parametrize("piece", PIECES)
def test_nothing_takes_long(tmp_path, piece):
    size = 60_000
    text = piece * (size // len(piece))
    path = tmp_path / "a.txt"
    path.write_bytes(text.encode())
    source = engine.Text(path)
    files = Files({"Package.swift": text, "a.swift": text, "a.h": text, "CMakeLists.txt": text})
    start = time.perf_counter()
    swift.SwiftPackage(files)
    cpp.CppPackage(files)
    clojure.ClojurePackage({"a.clj": text}).state(Name("a", "b"))
    beam.BeamPackage(Files({"lib/a.ex": text, "src/a.erl": f"-module(a).\n{text}"}))
    lua.LuaPackage(Files({"a.lua": text, "a.rockspec": "a = 1"})).state(Item("a", ("a", "b")))
    julia.JuliaPackage(Files({"src/a.jl": text}))
    list(scala.find_usages(source))
    list(clojure.find_usages(source))
    list(lua.find_uses(source))
    list(r.find_usages([source], {"foo": "foo"}))
    list(julia.find_usages([source], {"foo"}))
    with contextlib.suppress(ProjectError):
        lua.read_rockspec("a = " + text)
    for load, name in (
        (swift.load_project, "Package.swift"), (scala.load_project, "build.sbt"),
        (clojure.load_project, "deps.edn"), (clojure.load_project, "project.clj"),
        (cpp.load_project, "conanfile.txt"), (cpp.load_project, "CMakeLists.txt"),
        (r.load_project, "DESCRIPTION"),
        (lambda p: beam.load_project(p, "elixir"), "mix.exs"),
        (lambda p: beam.load_project(p, "erlang"), "rebar.config"),
    ):  # fmt: skip
        root = tmp_path / name.replace(".", "_")
        root.mkdir(exist_ok=True)
        (root / name).write_bytes(text.encode())
        try:
            load(root)
        except ProjectError:
            pass
        finally:
            (root / name).unlink()
    assert time.perf_counter() - start < 8


def test_broken_archives():
    for read in (r.read_package,):
        with pytest.raises(ArchiveError):
            read("a", b"nothing")
    for read_ in (beam.read_archive, lua.read_rock, lambda d: engine.unpack(d, (".a",))):
        with pytest.raises(ArchiveError):
            read_(b"nothing")
    with pytest.raises(ValueError):
        list(beam.messages(b"\x0a\xff\xff\xff"))
