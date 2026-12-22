import hashlib
import io
import os
import shutil
import struct
import sys
import tracemalloc
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from depfloor import report
from depfloor.api import ArchiveError, State
from depfloor.index import PackageIndexError
from depfloor.java import pom as pom_module
from depfloor.java import registry as registry_module
from depfloor.java.check import check
from depfloor.java.classfile import read_class
from depfloor.java.gradle import Gradle
from depfloor.java.gradle import _plain as PLAIN
from depfloor.java.package import JavaPackage
from depfloor.java.pom import Coordinates, PomReader, UnreachableError, parse_xml
from depfloor.java.project import load_project
from depfloor.java.registry import MavenRegistry
from depfloor.java.usage import find, read_file, tokenize
from depfloor.java.version import MavenVersion, upgrades
from depfloor.metadata import ProjectError
from depfloor.pinned import Name

PUBLIC, PRIVATE, PROTECTED, STATIC, SYNTHETIC = 1, 2, 4, 8, 0x1000


def compiled(name, parent="java/lang/Object", interfaces=(), flags=PUBLIC, inner=(), **members):
    """A class file. The value of a member is its access."""
    pool: list[bytes] = []

    def utf8(text: str) -> int:
        pool.append(b"\x01" + struct.pack(">H", len(text)) + text.encode())
        return len(pool)

    def klass(text: str) -> int:
        index = utf8(text)
        pool.append(b"\x07" + struct.pack(">H", index))
        return len(pool)

    pool.append(b"\x03\0\0\0\1")
    pool.append(b"\x05" + bytes(8))  # A long takes two places.
    pool.append(b"")
    this, above = klass(name), klass(parent) if parent else 0
    faces = [klass(i) for i in interfaces]
    body = struct.pack(">HHHH", flags, this, above, len(faces)) + b"".join(
        struct.pack(">H", i) for i in faces
    )
    body += struct.pack(">H", 0)
    code, entries = utf8("Code"), b""
    for member, access in members.items():
        entries += struct.pack(">HHHH", access, utf8(member), utf8("()V"), 1)
        entries += struct.pack(">HI", code, 3) + b"abc"
    body += struct.pack(">H", len(members)) + entries
    if inner:
        rows = b"".join(
            struct.pack(">HHHH", klass(n), 0, utf8(n.rpartition("$")[2]), a) for n, a in inner
        )
        body += struct.pack(">HHIH", 1, utf8("InnerClasses"), 2 + len(rows), len(inner)) + rows
    else:
        body += struct.pack(">H", 0)
    return struct.pack(">IHHH", 0xCAFEBABE, 0, 52, len(pool) + 1) + b"".join(pool) + body


def jar(*classes: bytes) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as handle:
        for content in classes:
            handle.writestr(read_class(content).name + ".class", content)
    return data.getvalue()


# -- versions ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("1.0", ["1.0", "1.2", "1.10", "1.10.SP1"]),
        ("1.2", ["1.2", "1.10", "1.10.SP1"]),
        ("1.0-jre", ["1.0-jre", "1.3-jre"]),
        ("2.0", ["2.0"]),
        ("1.10.0.Final", ["1.10.0.Final", "1.10.SP1"]),
        ("1.10-beta2", ["1.10-beta2", "1.10", "1.10.SP1"]),
        ("3.1.v20200101", ["3.1.v20200101", "3.1.v20210101"]),
    ],
)
def test_upgrades(current, expected):
    listed = [
        "1.0", "1.0.0", "1.2", "1.10", "1.10.SP1", "1.11-rc1", "1.11-M2", "1.11.CR1", "1.12-alpha",
        "1.0-jre", "1.3-jre", "1.3-android", "2.0", "3.1.v20200101", "3.1.v20210101", "r09", "odd",
        "1.20-SNAPSHOT", "1.20b1", "1.20-preview.2",
    ]  # fmt: skip
    found = upgrades(MavenVersion.parse(current), listed)
    assert [str(v) for v in found] == expected


# -- POM files ---------------------------------------------------------------


def test_xml():
    node = parse_xml(b'<a xmlns:x="u" xmlns="u"><x:b> 1<!-- 2 -->3 </x:b><b>4</b><c/></a>')
    assert node.value("b") == "13" and [c.tag for c in node.children] == ["b", "b", "c"]
    assert node.value("c", "nothing") == ""


@pytest.mark.parametrize(
    "text",
    [
        '<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>',
        '<?xml version="1.0"?><!DOCTYPE a SYSTEM "file:///etc/passwd"><a/>',
        "<a>" * 1000 + "</a>" * 1000,
        "<a><b></a>",
        "",
        "<a>&nothing;</a>",
    ],
)
def test_xml_that_is_refused(text):
    for encoding in ("utf-8", "utf-16"):
        with pytest.raises(ValueError):
            parse_xml(text.encode(encoding))


def pom(name, body="", version="1", parent=""):
    above = ""
    if parent:
        above = f"<parent><groupId>g</groupId><artifactId>{parent}</artifactId>"
        above += "<version>1</version></parent>"
    return (
        f"<project>{above}<groupId>g</groupId><artifactId>{name}</artifactId>"
        f"<version>{version}</version>{body}</project>"
    ).encode()


def needs(name, version="", extra="", group="g"):
    version = f"<version>{version}</version>" if version else ""
    return (
        f"<dependency><groupId>{group}</groupId><artifactId>{name}</artifactId>"
        f"{version}{extra}</dependency>"
    )


def test_inheritance():
    poms = {
        "top": pom(
            "top",
            "<properties><a>1</a><b>${a}.${c}</b><c>0</c></properties><dependencyManagement>"
            f"<dependencies>{needs('one', '${b}')}{needs('two', '9')}"
            f"{needs('bom', '1', '<type>pom</type><scope>import</scope>')}"
            f"</dependencies></dependencyManagement><dependencies>{needs('two')}</dependencies>",
        ),
        "bom": pom(
            "bom",
            "<dependencyManagement><dependencies>"
            + needs("two", "8")
            + needs("three", "${project.version}", "<scope>test</scope>")
            + "</dependencies></dependencyManagement>",
        ),
        "app": pom(
            "app",
            "<properties><a>5</a></properties><dependencies>"
            + needs("one") + needs("three") + needs("four", "${nothing}")
            + "</dependencies>",
            parent="top",
        ),
    }  # fmt: skip
    found = PomReader(lambda c: poms[c.artifact]).remote(Coordinates("g", "app", "1"))
    assert [(d.artifact, d.version, d.scope) for d in found.dependencies] == [
        ("one", "5.0", "compile"),
        ("three", "1", "test"),
        ("four", "${nothing}", "compile"),
        ("two", "9", "compile"),
    ]


def test_endless_inheritance():
    loop = pom("a", parent="a")
    with pytest.raises(ValueError):
        PomReader(lambda c: loop).remote(Coordinates("g", "a", "1"))
    body = needs("a", "1", "<type>pom</type><scope>import</scope>")
    managed = f"<dependencyManagement><dependencies>{body}</dependencies></dependencyManagement>"
    PomReader(lambda c: pom("a", managed)).remote(Coordinates("g", "a", "1"))
    grows = pom("a", "<properties><x>${x}${x}${x}</x></properties>" + "<name>${x}</name>")
    PomReader(lambda c: grows).remote(Coordinates("g", "a", "1"))


BOM = "<type>pom</type><scope>import</scope>"


def manage(*items):
    found = f"<dependencies>{''.join(items)}</dependencies>"
    return f"<dependencyManagement>{found}</dependencyManagement>"


def test_a_local_bom_that_imports_itself(tmp_path, monkeypatch):
    # Without a cache, each one of the two was read again in each one of them.
    (tmp_path / "pom.xml").write_bytes(pom("a", manage(needs("b", "1", BOM), needs("c", "1", BOM))))
    for name, other in (("b", "c"), ("c", "b")):
        (tmp_path / name).mkdir()
        imports = [needs(o, "1", BOM + f"<x>{i}</x>") for i, o in enumerate(("a", name, other) * 5)]
        body = manage(*imports, needs("of-" + name, "3"))
        (tmp_path / name / "pom.xml").write_bytes(pom(name, body))
    count = []
    real = PomReader._effective
    monkeypatch.setattr(
        PomReader, "_effective", lambda self, *a: (count.append(1), real(self, *a))[1]
    )

    def fetch(wanted):
        raise ValueError("not there")

    found = PomReader(fetch).local(tmp_path / "pom.xml")
    assert len(count) <= 4
    assert {key[1]: value[0] for key, value in found.managed.items()} == {"of-b": "3", "of-c": "3"}


def test_a_cycle_of_boms():
    count = []

    def fetch(wanted):
        count.append(wanted)
        return pom(wanted.artifact, manage(*(needs(n, "1", BOM) for n in "abc")))

    PomReader(fetch).remote(Coordinates("g", "a", "1"))
    assert len(count) == 3


def test_properties_that_explode():
    long = "<properties><a>" + "x" * 100_000 + "</a><b>" + "${a}" * 8000 + "</b></properties>"
    body = long + f"<dependencies>{needs('lib', '${b}')}</dependencies>"
    reader = PomReader(lambda c: pom("a", body))
    tracemalloc.start()
    try:
        found = reader.remote(Coordinates("g", "a", "1"))
        assert found.fill("${b}") == "?"
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert found.dependencies[0].version == "?"
    assert peak < 20 * 2**20


def test_the_parent_must_be_the_right_one(tmp_path):
    def outer(group, version, x):
        coordinates = f"<groupId>{group}</groupId><artifactId>top</artifactId>"
        return (
            f"<project>{coordinates}<version>{version}</version>"
            f"<properties><x>{x}</x><rev>1</rev></properties></project>"
        ).encode()

    (tmp_path / "app").mkdir()
    body = f"<dependencies>{needs('lib', '${x}')}</dependencies>"
    (tmp_path / "app" / "pom.xml").write_bytes(pom("app", body, parent="top"))
    reader = PomReader(lambda c: outer("g", "1", "far"))
    for group, version, expected in (
        ("g", "1", "near"),
        ("g", "${rev}", "near"),
        ("other", "1", "far"),
        ("g", "2", "far"),
    ):
        (tmp_path / "pom.xml").write_bytes(outer(group, version, "near"))
        found = reader.local(tmp_path / "app" / "pom.xml")
        assert [d.version for d in found.dependencies] == [expected]


def test_a_dependency_twice():
    twice = needs("a", "1") + needs("a", "2")
    data = pom("x", f"{manage(needs('b', '3'), needs('b', '4'))}<dependencies>{twice}{needs('b')}")
    data = data.replace(b"</project>", b"</dependencies></project>")
    found = PomReader(lambda c: data).remote(Coordinates("g", "x", "1"))
    assert [(d.artifact, d.version) for d in found.dependencies] == [("a", "2"), ("b", "3")]


def test_profiles():
    def profile(activation, value):
        return (
            f"<profile><activation>{activation}</activation><properties><v>{value}</v></properties>"
            f"<dependencies>{needs(value, '1')}</dependencies></profile>"
        )

    def read(*profiles):
        body = f"<properties><v>1</v></properties><profiles>{''.join(profiles)}</profiles>"
        body += f"<dependencies>{needs('lib', '${v}')}</dependencies>"
        found = PomReader(lambda c: pom("x", body)).remote(Coordinates("g", "x", "1"))
        return {d.artifact: d.version for d in found.dependencies}

    default, on_windows = "<activeByDefault>true</activeByDefault>", "<os><family>w</family></os>"
    assert read(profile(default, "2")) == {"lib": "2", "2": "1"}
    assert read(profile("<activeByDefault>false</activeByDefault>", "2")) == {"lib": "1"}
    assert read(profile(on_windows, "2")) == {"lib": "?"}
    assert read(profile(on_windows, "1")) == {"lib": "1"}


# -- class files and packages ------------------------------------------------


def package(*classes, elsewhere=lambda name: False) -> JavaPackage:
    return JavaPackage({f"{read_class(c).name}.class": c for c in classes}, elsewhere)


def test_members():
    found = package(
        compiled("a/Base", "other/Unknown", make=PUBLIC | STATIC, hidden=PRIVATE, half=0),
        compiled("a/Child", "a/Base", ("a/Face",), own=PROTECTED, bridge=PUBLIC | SYNTHETIC),
        compiled("a/Face", interfaces=("java/lang/Comparable",), CONSTANT=PUBLIC),
        compiled("a/Plain", "a/Middle"),
        compiled("a/Middle", only=PRIVATE, some=0),
        compiled("a/Kind", "java/lang/Enum", ONE=PUBLIC),
    )

    def state(owner, member):
        return found.state(Name(f"a.{owner}", member)).value

    assert state("Child", "own") == state("Child", "make") == state("Child", "CONSTANT") == "exists"
    assert state("Child", "hidden") == "unknown"  # other/Unknown may have it
    assert state("Child", "compareTo") == "exists"
    assert state("Plain", "nothing") == state("Plain", "only") == "missing"
    assert state("Plain", "some") == "unknown" and state("Plain", "hashCode") == "exists"
    assert state("Kind", "valueOf") == "exists" and state("Kind", "TWO") == "missing"
    assert state("Child", "bridge") == "unknown"


def test_nested_and_hidden_classes():
    inner = [("a/Out$In", PUBLIC), ("a/Out$Secret", PRIVATE), ("a/Low$In", PUBLIC)]
    found = package(
        compiled("a/Out", inner=inner[:2]),
        compiled("a/Out$In", inner=inner[:1], x=PUBLIC),
        compiled("a/Out$Secret", inner=inner[1:2]),
        compiled("a/Low", flags=0),
        compiled("a/Low$In", inner=inner[2:]),
    )
    assert found.state(Name("a.Out.In")) is State.EXISTS
    assert found.state(Name("a.Out", "In")) is State.EXISTS
    assert found.state(Name("a.Out.In", "x")) is State.EXISTS
    assert found.state(Name("a.Out", "Gone")) is State.MISSING
    for name in ("a.Out.Secret", "a.Low", "a.Low.In"):
        assert found.state(Name(name)) is State.UNKNOWN


def test_an_inherited_nested_class():
    inner = [("a/Base$In", PUBLIC)]
    found = package(
        compiled("a/Out", "a/Base", inner=inner),
        compiled("a/Base", inner=inner),
        compiled("a/Base$In", inner=inner, make=PUBLIC | STATIC),
        compiled("a/Alone"),
    )
    assert found.state(Name("a.Out.In")) is State.UNKNOWN
    assert found.state(Name("a.Out.In", "make")) is State.UNKNOWN
    assert found.state(Name("a.Out.In.Deep", "make")) is State.UNKNOWN
    assert found.state(Name("a.Out.No", "make")) is State.MISSING
    assert found.state(Name("a.Alone.In")) is State.MISSING


def test_what_cannot_be_read():
    whole = compiled("a/A", x=PUBLIC)
    for cut in range(0, len(whole), 7):
        with pytest.raises(ValueError):
            read_class(whole[:cut])
    found = JavaPackage({"a/A.class": whole[:40], "a/B.class": None})
    assert found.state(Name("a.A")) is found.state(Name("a.B", "x")) is State.UNKNOWN


def test_classes_for_newer_versions_of_java():
    files = {
        "a/A.class": compiled("a/A", x=PUBLIC),
        "META-INF/versions/11/a/A.class": compiled("a/A", y=PUBLIC),
        "META-INF/versions/9/a/B.class": compiled("a/B"),
    }
    found = JavaPackage(files)
    assert found.state(Name("a.A", "x")) is found.state(Name("a.A", "y")) is State.EXISTS
    assert found.state(Name("a.B")) is State.EXISTS


def test_a_class_that_may_be_elsewhere():
    found = package(compiled("a/A"), elsewhere=lambda name: name == "a.B")
    assert found.state(Name("a.B")) is State.UNKNOWN
    assert found.state(Name("a.C")) is State.MISSING
    assert found.state(Name("javax.inject.Inject")) is State.UNKNOWN


# -- source code -------------------------------------------------------------

HEAD = "package me; import a.A; import a.Out.In; import static a.S.go; import static a.T.*;\n"
IMPORTS = {"a.A", "a.Out.In", "a.S", "a.S.go", "a.T"}


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("A.make(1);", {"a.A.make"}),
        ("x = A.MAX;", {"a.A.MAX"}),
        ("A.In.B b;", {"a.A.In", "a.A.In.B"}),
        ("m(A::size); m(A::new);", {"a.A.size"}),
        ("A.class; A.this.x(); A.super.y(); new A(); A.<T>m();", set()),
        ("b.A.x; b.A(); this.A.x();", set()),
        ('// A.no\n /* A.no */ "A.no"; \'"\'; A.yes', {"a.A.yes"}),
        ('"""\n A.no " A.no \\""" A.no\n"""; A.yes', {"a.A.yes"}),
        ("Foo A = null; A.field();", set()),
        ("void f(List<X> A, int b) { A.size(); }", set()),
        ("class A {} A.x();", set()),
        ("return A; case A: A.x();", {"a.A.x"}),
        ("In.y();", {"a.Out.In.y"}),
        ("void f(T... A) { A.x(); }", set()),
        ("int A[]; void f() { A.x(); }", set()),
        ("void f(int A[][]) { A.x(); }", set()),
        ("public A[] f() { return A.x(); }", {"a.A.x"}),
        ("public A f(A<B> b, A... c) { return A.x(); }", {"a.A.x"}),
        ("boolean f() { return o instanceof T A && A.x(); }", set()),
        ("int b, A = 1; void f() { A.x(); }", set()),
        ("void f() { g(A -> A.x()); }", set()),
        ("void f() { g((B, A) -> A.x()); }", set()),
        ("void f() { g((A, B) -> A.x()); }", set()),
        ("enum K { A, B; void f() { A.x(); } }", set()),
        ("enum K { @X(1) A(1) { }; void f() { A.x(); } }", set()),
        ("enum K { B(A.x()), C; A a; }", {"a.A.x"}),
    ],
)
def test_usages(code, expected):
    names = {str(name) for name, _ in find(tokenize(f"{HEAD}class X {{ {code} }}"))}
    assert names == expected | IMPORTS


@pytest.mark.parametrize(
    "text", ["import", "import a", "import a.b", "import static ;", "A.", "", "/*"]
)
def test_strange_code(text):
    list(find(tokenize(text)))


@pytest.mark.parametrize(
    "piece",
    ["/*", '"', '"""', "'", "a", "import a.B;", "A.", "\\", " ", "A[", "A[]", "enum a{", "(A,"],
)
def test_strange_code_does_not_take_forever(piece):
    list(find(tokenize("import a.A; class X {" + piece * 50_000)))


# -- whole projects ----------------------------------------------------------

OLD = jar(
    compiled("lib/Client", make=PUBLIC, old=PUBLIC), compiled("lib/Gone"), compiled("lib/Moved")
)
NEW = jar(compiled("lib/Client", make=PUBLIC))


@pytest.fixture
def maven(tmp_path, monkeypatch):
    """A registry with two packages. Returns what was asked for."""
    asked = []
    base = "https://repo.example/"
    listing = "".join(f"<version>{v}</version>" for v in ("1.0", "1.1", "1.2", "1.3-rc1", "2.0"))
    listing = f"<metadata><versioning><versions>{listing}</versions></versioning></metadata>"
    files = {
        "g/lib/maven-metadata.xml": listing.encode(),
        "g/lib/1.0/lib-1.0.jar": OLD,
        "g/lib/1.1/lib-1.1.jar": OLD,
        "g/lib/1.2/lib-1.2.jar": NEW,
        "g/lib/1.2/lib-1.2.pom": pom("lib", f"<dependencies>{needs('more', '1')}</dependencies>"),
        "g/more/1/more-1.jar": jar(compiled("lib/Moved")),
        "g/more/1/more-1.pom": pom("more"),
        "g/bom/1/bom-1.pom": pom("bom", "<packaging>pom</packaging>"),
    }

    def get(url, limit, headers=None):
        asked.append(url.removeprefix(base))
        if asked[-1] not in files:
            raise PackageIndexError(f"HTTP 404 for {url}")
        return files[asked[-1]], {}, url

    monkeypatch.setattr(registry_module, "get", get)
    monkeypatch.setenv("DEPFLOOR_CACHE_DIR", str(tmp_path / "cache"))
    return MavenRegistry(base), files, asked


def write(root, code, name="A.java"):
    path = root / "src" / "main" / "java" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")


CODE = """import lib.Client;
import lib.Gone;
import lib.Moved;
import other.Thing;
class A { Object x = Client.make(), y = Client.old(); }
"""


def test_maven_project(tmp_path, maven):
    registry, _, _ = maven
    body = f"<dependencies>{needs('lib', '1.0')}{needs('t', '1', '<scope>test</scope>')}"
    (tmp_path / "pom.xml").write_bytes(pom("me", body + "</dependencies>", version="7"))
    write(tmp_path, CODE)
    result = check(load_project(tmp_path, registry), registry)
    assert [(str(f.symbol), str(f.boundary)) for f in result.findings] == [
        ("lib.Client.old", "1.2"),
        ("lib.Gone", "1.2"),
    ]
    assert result.unsure == [("g:lib", "lib.Moved")]
    text = report.text(result, tmp_path)
    assert "lib.Gone no longer exists in g:lib 1.2; you use 1.0; removed in 1.2" in text
    assert "src/main/java/A.java:2:8" in text


def test_a_package_with_a_new_name(tmp_path, maven):
    registry, files, _ = maven
    del files["g/lib/1.2/lib-1.2.jar"]
    moved = "<relocation><artifactId>new</artifactId></relocation>"
    moved = f"<distributionManagement>{moved}</distributionManagement>"
    files["g/lib/1.2/lib-1.2.pom"] = pom("lib", moved, version="1.2")
    body = f"<dependencies>{needs('lib', '1.0')}</dependencies>"
    (tmp_path / "pom.xml").write_bytes(pom("me", body))
    write(tmp_path, CODE)
    result = check(load_project(tmp_path, registry), registry)
    assert result.skipped == [("g:lib", "newer releases are called new")]


def test_ignoring(tmp_path, maven):
    registry, _, _ = maven
    settings = "<properties><depfloor.ignore>lib.Gone, x</depfloor.ignore></properties>"
    body = f"{settings}<dependencies>{needs('lib', '1.0')}</dependencies>"
    (tmp_path / "pom.xml").write_bytes(pom("me", body))
    write(tmp_path, CODE.replace("y = Client", "// depfloor: ignore\n y = Client"))
    write(tmp_path, "import lib.Client;\nclass B { int y = Client.old(); // depfloor: ignore\n}")
    assert check(load_project(tmp_path, registry), registry).findings == []
    bad = "<properties><depfloor.nothing>1</depfloor.nothing></properties>"
    (tmp_path / "pom.xml").write_bytes(pom("me", bad))
    with pytest.raises(ProjectError):
        load_project(tmp_path, registry)


def test_what_is_skipped(tmp_path, maven):
    registry, _, _ = maven
    declared = [
        needs("lib", "[1.0,2.0)"),
        needs("unknown", "1.0"),
        needs("own", "${project.version}"),
        needs("without"),
        needs("special", "1", "<classifier>x</classifier>"),
    ]
    body = f"<dependencies>{''.join(declared)}</dependencies>"
    (tmp_path / "pom.xml").write_bytes(pom("me", body, version="7"))
    write(tmp_path, CODE)
    result = check(load_project(tmp_path, registry), registry)
    assert dict(result.skipped) == {
        "g:lib": "[1.0,2.0) is not one version",
        "g:unknown": "not in the registry",
        "g:own": "belongs to this project",
        "g:without": "its version cannot be told without running the build",
        "g:special": "is not an ordinary jar file",
    }
    assert not result.failed


@pytest.mark.parametrize(
    "declared",
    [
        "implementation 'g:lib:1.0'",
        'implementation("g:lib:1.0")',
        'api("g:lib:1.0") { transitive = false }',
        "def v = '1.0'\ndependencies { compileOnly \"g:lib:$v\" }",
        "ext.libs_version = '1.0'\nimplementation \"g:lib:${libs_version}\"",
        "implementation group: 'g', name: 'lib', version: '1.0'",
        'implementation "g:lib:${fromFile}"',
        "implementation(libs.some.lib)",
        "api libs.bundles.all",
        "sources { include 'src/**/*.x' }\nimplementation 'g:lib:1.0'",
        "implementation platform('g:managing:1')\nimplementation 'g:lib'",
        "implementation(libs.some.lib.asProvider())",
        "def n = 'lib'\nimplementation \"g:$n:1.0\"",
        "def n = 'lib'\nimplementation group: 'g', name: \"$n\", version: '1.0'",
        "def lib = 'g:lib:1.0'\nimplementation lib",
        "constraints { x { } implementation('g:lib:1.1') }\nimplementation 'g:lib:1.0'",
        "api('g:lib:1.0') { because(\"implementation 'g:no:1'\") }",
        'x = """\nimplementation \'g:no:1\'\n"""\nimplementation \'g:lib:1.0\'',
    ],
)
def test_gradle_project(tmp_path, maven, declared):
    registry, files, _ = maven
    managed = f"<dependencies>{needs('lib', '1.0')}</dependencies>"
    files["g/managing/1/managing-1.pom"] = pom(
        "managing", f"<dependencyManagement>{managed}</dependencyManagement>"
    )
    root = tmp_path / "app"
    (tmp_path / "gradle").mkdir()
    (tmp_path / "gradle" / "libs.versions.toml").write_text(
        '[versions]\nthe-lib = "1.0"\n[libraries]\n'
        'some-lib = { module = "g:lib", version.ref = "the-lib" }\n'
        '[bundles]\nall = ["some-lib"]\n'
    )
    (tmp_path / "settings.gradle").write_text("")
    (tmp_path / "gradle.properties").write_text("fromFile=1.0\n")
    write(root, CODE)
    (root / "build.gradle").write_text(declared + "\n// implementation 'g:no:1.0'\n")
    project = load_project(root, registry)
    assert [(d.name, d.version) for d in project.dependencies] == [("g:lib", "1.0")]
    assert project.skipped == []


@pytest.mark.parametrize(
    "declared",
    [
        "testImplementation 'g:lib:1.0'",
        "/* implementation 'g:lib:1.0' */",
        "implementation project(':lib')",
        "annotationProcessor 'g:lib:1.0'",
        "integrationTestImplementation 'g:lib:1.0'",
    ],
)
def test_what_gradle_does_not_need(tmp_path, maven, declared):
    (tmp_path / "build.gradle").write_text(declared)
    project = load_project(tmp_path, maven[0])
    assert project.dependencies == []
    assert [name for name, _ in project.skipped] == ["the build file"]


def test_what_only_the_build_knows(tmp_path, maven):
    lines = [
        "api deps.guava",
        "implementation(\"${lib['x']}\")",
        'api "$whole"',
        "api project(':a')",
        "api sourceSets.main.output",
    ]
    (tmp_path / "build.gradle").write_text("apiVersion = 1\n" + "\n".join(lines))
    project = load_project(tmp_path, maven[0])
    assert [name for name, _ in project.skipped] == ["deps.guava", "lib['x']", "whole"]


@pytest.mark.parametrize(
    ("declared", "name"),
    [
        ('api "g:lib_$scala:1.0"', "g:lib_$scala"),
        ("api group: 'g', name: \"lib_$s\", version: '1.0'", "g:lib_$s"),
        ("def v = '1.0'\nif (x) { v = find('v') }\napi \"g:lib:$v\"", "g:lib"),
        ("ext.v = '1.0'\nproject.ext.v = other\napi \"g:lib:$v\"", "g:lib"),
        ("def v = '1.0' + x\napi \"g:lib:$v\"", "g:lib"),
        ("ext { v = '1.0' }\next.set('v', other)\napi \"g:lib:$v\"", "g:lib"),
        ("api 'g:lib:1.' + minor", "g:lib"),
        ("api libs.unknown", "libs.unknown"),
    ],
)
def test_what_is_not_clear_in_gradle(tmp_path, maven, declared, name):
    (tmp_path / "build.gradle").write_text(declared)
    project = load_project(tmp_path, maven[0])
    assert project.dependencies == []
    assert project.skipped == [(name, "its version cannot be told without running the build")]


def test_several_dependencies_at_once(tmp_path, maven):
    lines = [
        "implementation 'g:a:1', 'g:b:2',\n  \"g:c:3\"",
        "api([group: 'g', name: 'd', version: '4'], [group: 'g', name: 'e', version: '5'])",
    ]
    (tmp_path / "build.gradle").write_text("\n".join(lines))
    project = load_project(tmp_path, maven[0])
    assert [f"{d.name}:{d.version}" for d in project.dependencies] == [
        "g:a:1", "g:b:2", "g:c:3", "g:d:4", "g:e:5",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "piece",
    [
        "a",
        "a.",
        " ",
        "/*",
        '"',
        "api ",
        "api(",
        "implementation 'g",
        "x = ",
        "testImplementation",
        "$",
        "{",
        "constraints{",
        "constraints{}",
        "x[",
        '"""',
        "libs.a()",
        "api 'a:b:1', ",
    ],
)
def test_strange_builds_do_not_take_forever(tmp_path, maven, piece):
    (tmp_path / "build.gradle").write_text(piece * 50_000 + "\nimplementation 'g:lib:$a'")
    (tmp_path / "gradle.properties").write_text("a=1.0")
    load_project(tmp_path, maven[0])


@pytest.mark.parametrize("name", ["g:../x", "g:a/b", "g:", ":a", "../..:a", "g:a?b"])
def test_strange_names_are_refused(maven, name):
    registry, _, asked = maven
    with pytest.raises((PackageIndexError, ValueError)):
        registry.package(name, MavenVersion.parse("1.0"))
    assert asked == []


def test_projects_that_cannot_be_checked(tmp_path, maven):
    with pytest.raises(ProjectError, match=r"no pom\.xml"):
        load_project(tmp_path, maven[0])
    (tmp_path / "pom.xml").write_bytes(pom("me", "<modules><module>a</module></modules>"))
    with pytest.raises(ProjectError, match="each module"):
        load_project(tmp_path, maven[0])


# -- what is not known must not count as gone ----------------------------------


def run(root, registry, body, code=CODE):
    (root / "pom.xml").write_bytes(pom("me", body, version="7"))
    write(root, code)
    return check(load_project(root, registry), registry)


def test_a_bom_that_is_missing(tmp_path, maven, monkeypatch):
    registry, files, _ = maven
    files["g/later/1/later-1.pom"] = pom("later", manage(needs("lib", "1.0")))
    use = f"<dependencies>{needs('lib')}</dependencies>"
    first, later = needs("first", "1", BOM), needs("later", "1", BOM)
    assert run(tmp_path, registry, manage(later) + use).findings
    # What came before counts, and what comes after could have been in the missing one.
    assert run(tmp_path, registry, manage(later, first) + use).findings
    result = run(tmp_path, registry, manage(first, later) + use)
    unclear = "its version cannot be told without running the build"
    assert (result.findings, result.failed, result.skipped) == ([], [], [("g:lib", unclear)])
    gradle = "api platform('g:first:1')\napi platform('g:later:1')\napi 'g:lib'"
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "build.gradle").write_text(gradle)
    assert load_project(tmp_path / "x", registry).skipped == [("g:lib", unclear)]

    real = registry_module.get

    def get(url, limit, headers=None):
        if "/first/" in url:
            raise PackageIndexError("cannot fetch: timed out")
        return real(url, limit, headers)

    monkeypatch.setattr(registry_module, "get", get)
    fresh = MavenRegistry(registry.url)
    result = run(tmp_path, fresh, manage(first, later) + use)
    assert (result.findings, result.skipped) == ([], [])
    assert [(name, str(reason)) for name, reason in result.failed] == [
        ("g:lib", "cannot fetch: timed out")
    ]
    fresh = MavenRegistry(registry.url)
    project = load_project(tmp_path / "x", fresh)
    assert [name for name, _ in check(project, fresh).failed] == ["g:lib"]


def test_a_class_that_moved_to_a_special_jar(tmp_path, maven):
    registry, files, _ = maven
    needed = needs("more", "1", "<classifier>c</classifier>")
    files["g/lib/1.2/lib-1.2.pom"] = pom("lib", f"<dependencies>{needed}</dependencies>")
    files["g/more/1/more-1-c.jar"] = jar(compiled("lib/Gone"))
    files["g/more/1/more-1.jar"] = jar(compiled("lib/More"))
    use = needs("lib", "1.0")
    result = run(tmp_path, registry, f"<dependencies>{use}</dependencies>")
    assert "lib.Gone" not in [str(f.symbol) for f in result.findings]
    assert ("g:lib", "lib.Gone") in result.unsure
    # The same if the project needs something that is not checked.
    files["g/lib/1.2/lib-1.2.pom"] = pom("lib")
    use += needed
    result = run(tmp_path, MavenRegistry(registry.url), f"<dependencies>{use}</dependencies>")
    assert [str(f.symbol) for f in result.findings] == ["lib.Client.old"]


def android(method=zipfile.ZIP_DEFLATED, **jars):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", method) as archive:
        for name, content in jars.items():
            archive.writestr(name.replace("__", "/") + ".jar", content)
    return data.getvalue()


def test_packages_for_android(maven):
    registry, files, _ = maven
    files["g/app/1/app-1.pom"] = pom("app", "<packaging>aar</packaging>")
    classes, other = jar(compiled("a/A")), jar(compiled("a/B"))
    files["g/app/1/app-1.aar"] = android(classes=classes, libs__x=other, lint=b"no")
    found = registry.package("g:app", MavenVersion.parse("1"))
    assert found.state(Name("a.A")) is found.state(Name("a.B")) is State.EXISTS


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_an_android_package_that_explodes(maven, method):
    registry, files, _ = maven
    files["g/app/1/app-1.pom"] = pom("app", "<packaging>aar</packaging>")
    data = bytearray(android(method, classes=bytes(50 * 2**20)))
    struct.pack_into("<I", data, data.rfind(b"PK\1\2") + 24, 1000)  # its size, it says
    files["g/app/1/app-1.aar"] = bytes(data)
    tracemalloc.start()
    try:
        with pytest.raises(ArchiveError):
            registry.package("g:app", MavenVersion.parse("1"))
        assert tracemalloc.get_traced_memory()[1] < 10 * 2**20
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("path", ["//evil.example/share", "\\\\evil.example\\share"])
@pytest.mark.parametrize(
    "body",
    [
        "<parent><groupId>g</groupId><artifactId>p</artifactId><version>1</version>"
        "<relativePath>PATH</relativePath></parent>",
        "<build><sourceDirectory>PATH</sourceDirectory></build>",
        "<build><sourceDirectory>${basedir}/PATH</sourceDirectory></build>",
        "<properties><x>PATH</x></properties><build><sourceDirectory>${x}</sourceDirectory></build>",
        "<properties><depfloor.source>PATH</depfloor.source></properties>",
        "<properties><x>PATH</x><depfloor.source>src, ${x}</depfloor.source></properties>",
    ],
)
def test_paths_on_other_computers(tmp_path, maven, monkeypatch, body, path):
    asked = []
    for name in ("is_dir", "is_file", "exists", "resolve", "read_bytes"):
        real = getattr(Path, name)

        def watched(self, *args, real=real, **options):
            asked.append(str(self))
            return real(self, *args, **options)

        monkeypatch.setattr(Path, name, watched)
    (tmp_path / "src").mkdir()
    (tmp_path / "pom.xml").write_bytes(pom("me", body.replace("PATH", path)))
    with pytest.raises(ProjectError, match="another computer"):
        load_project(tmp_path, maven[0])
    (tmp_path / "pom.xml").unlink()
    (tmp_path / "build.gradle").write_text("")
    (tmp_path / "gradle.properties").write_text(f"depfloor.source={path}")
    with pytest.raises(ProjectError, match="another computer"):
        load_project(tmp_path, maven[0])
    assert not any("evil" in name for name in asked)


def test_a_source_directory_with_a_variable(tmp_path, maven):
    code = "<properties><x>code</x></properties>"
    code += "<build><sourceDirectory>${project.basedir}/${x}</sourceDirectory></build>"
    (tmp_path / "pom.xml").write_bytes(pom("me", code))
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "A.java").write_text("class A {}")
    assert [p.name for p in load_project(tmp_path, maven[0]).sources] == ["A.java"]


# -- somebody else's files -----------------------------------------------------


@contextmanager
def at_most(megabytes):
    tracemalloc.start()
    try:
        yield
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < megabytes * 2**20


def damaged_class(tail, *texts):
    """A class called ``texts[0]``, then other text, and then whatever is in ``tail``."""
    pool = b"".join(b"\1" + struct.pack(">H", len(t)) + t for t in texts) + b"\7\0\1"
    head = struct.pack(">IHHH", 0xCAFEBABE, 0, 52, len(texts) + 2)
    this = struct.pack(">HHH", PUBLIC, len(texts) + 1, 0)
    return head + pool + this + tail


def nested(length, classes, times=1):
    rows = (struct.pack(">HIH", 2, length, classes) + bytes(length - 2)) * times
    return damaged_class(struct.pack(">HHHH", 0, 0, 0, times) + rows, b"a/A", b"InnerClasses")


def test_nested_classes_that_overlap():
    assert read_class(nested(10, 1)).name == "a/A"
    for data in (nested(2, 1) + bytes(8), nested(10, 0), nested(10, 1, 2)):
        with pytest.raises(ValueError, match="damaged"):
            read_class(data)


def test_a_long_name_that_is_used_often():
    interfaces = struct.pack(">H", 5000) + b"\0\2" * 5000
    data = damaged_class(interfaces + bytes(6), b"x" * 65_000)
    with at_most(2):
        assert len(read_class(data).interfaces) == 1


def test_a_class_with_too_much_above_it():
    faces = [f"a/I{i}" for i in range(300)]
    assert package(compiled("a/A", interfaces=faces)).state(Name("a.A", "x")) is State.UNKNOWN
    names = ["a"]
    for part in "bcdef":
        names = [f"{name}{sign}{part}" for name in names for sign in "$/"]
    files = {f"{name}.class": compiled(name) for name in names}
    assert JavaPackage(files).state(Name("a.b.c.d.e.f")) is State.UNKNOWN
    assert JavaPackage(dict(list(files.items())[:9])).state(Name("a.b.c.d.e.f")) is State.EXISTS


def test_the_size_of_a_package():
    data = compiled("a/A")
    assert len(data) < package(data).size < len(data) + 1000


@pytest.mark.parametrize("limit", ["MAX_MEMORY", "MAX_WORK"])
def test_boms_that_are_too_much_together(monkeypatch, limit):
    # Each one imports all that come after it.
    count = []

    def fetch(wanted):
        count.append(wanted.artifact)
        after = range(int(wanted.artifact) + 1, 12)
        body = manage(*(needs(str(i), "1", BOM) for i in after), needs(f"x{wanted.artifact}", "1"))
        return pom(wanted.artifact, body)

    evaluated = []
    real = PomReader._effective
    monkeypatch.setattr(
        PomReader, "_effective", lambda self, *a: (evaluated.append(1), real(self, *a))[1]
    )
    monkeypatch.setattr(pom_module, limit, 12_000 if limit == "MAX_MEMORY" else 15)
    reader = PomReader(fetch)
    for _ in range(3):
        with pytest.raises(ValueError):
            reader.remote(Coordinates("g", "0", "1"))
        with pytest.raises(ValueError, match="too many"):
            reader.remote(Coordinates("g", "other", "1"))
    assert len(evaluated) <= 12 and len(count) <= 12


def test_xml_with_too_many_elements():
    with at_most(40), pytest.raises(ValueError, match="too long"):
        parse_xml(b"<a>" + b"<b/>" * 400_000 + b"</a>")
    with at_most(5):
        assert parse_xml(b"<a>" + b"&#97;" * 100_000 + b"</a>").text == "a" * 100_000


def test_archives_with_too_many_files(maven, monkeypatch):
    registry, files, _ = maven
    monkeypatch.setattr("depfloor.api.MAX_FILES", 10)
    many = io.BytesIO()
    with zipfile.ZipFile(many, "w") as archive:
        for i in range(50):
            archive.writestr(f"a/A{i}.txt", b"")
    files["g/app/1/app-1.pom"] = pom("app", "<packaging>aar</packaging>")
    opened = []
    real = zipfile.ZipFile
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a: (opened.append(1), real(*a))[1])
    for name, data, count in (("jar", many.getvalue(), 0), ("aar", many.getvalue(), 0)):
        files[f"g/app/1/app-1.{name}"] = data
        registry.cache = registry.cache / name
        with pytest.raises(PackageIndexError, match="too many"):
            registry.package("g:app", MavenVersion.parse("1"))
        assert registry._jar(Coordinates("g", "app", "1")) is None
        assert len(opened) == count
        registry._jars.clear()
        del files[f"g/app/1/app-1.{name}"]


def test_other_packages_are_not_unpacked(maven, monkeypatch):
    registry, _, _ = maven
    monkeypatch.setattr(zipfile.ZipFile, "open", None)
    assert registry._jar(Coordinates("g", "more", "1")) == {"lib.Moved", "lib.*"}
    monkeypatch.setattr(registry_module, "MAX_NAMES", 2)
    assert registry._jar(Coordinates("g", "lib", "1.0")) is None


def test_each_registry_has_its_own_cache(tmp_path, monkeypatch):
    def get(url, *_):
        body = url.encode()
        if url.endswith(".sha256"):
            body = hashlib.sha256(body.removesuffix(b".sha256")).hexdigest().encode()
        return body, {}, url

    monkeypatch.setattr(registry_module, "get", get)
    wanted = Coordinates("g", "a", "1")
    for url in ("https://one.example/", "https://two.example/") * 2:
        data = MavenRegistry(url, tmp_path)._fetch(wanted, "pom", 1000)
        assert data == f"{url}g/a/1/a-1.pom".encode()


@pytest.mark.parametrize("kind", ["sha256", "sha1", "sha512"])
def test_checksums(maven, kind):
    registry, files, asked = maven
    wanted, path = Coordinates("g", "lib", "1.0"), "g/lib/1.0/lib-1.0.jar"
    right = hashlib.new(kind, OLD).hexdigest()
    for text in (hashlib.new(kind, NEW).hexdigest(), "<html>", "", f"{right} {right}", right[1:]):
        files[f"{path}.{kind}"] = text.encode()
        with pytest.raises(PackageIndexError, match="mismatch|cannot verify"):
            registry._fetch(wanted, "jar", 10**6)
        assert registry._jar(wanted) is None
        registry._jars.clear()
    for text in (right, right.upper() + "\n", f"{right}  lib-1.0.jar", f"x(lib-1.0.jar)= {right}"):
        files[f"{path}.{kind}"] = text.encode()
        assert registry._fetch(wanted, "jar", 10**6) == OLD
        shutil.rmtree(registry.cache)
    assert registry._fetch(wanted, "jar", 10**6) == OLD
    asked.clear()
    assert registry._fetch(wanted, "jar", 10**6) == OLD
    assert not asked
    cached = next((registry.cache / "maven-verified").iterdir())
    cached.write_bytes(cached.read_bytes()[:-1] + b"x")
    files[path] = NEW
    with pytest.raises(PackageIndexError, match="mismatch"):
        registry._fetch(wanted, "jar", 10**6)


def test_checksums_that_cannot_be_asked_for(maven, monkeypatch):
    registry, files, _ = maven
    wanted = Coordinates("g", "lib", "1.0")
    registry.url = registry_module.DEFAULT_REGISTRY
    real = registry_module.get
    problem = [""]

    def get(url, limit, headers=None):
        if problem[0] and url.endswith(".sha256"):
            raise PackageIndexError(problem[0])
        return real(url.replace(registry_module.DEFAULT_REGISTRY, "https://repo.example/"), limit)

    monkeypatch.setattr(registry_module, "get", get)
    # The last case is that there is none, but Maven Central has a checksum for each file.
    for problem[0] in ("cannot fetch", "HTTP 500", ""):
        with pytest.raises(PackageIndexError, match="cannot verify"):
            registry._fetch(wanted, "jar", 10**6)
        with pytest.raises(UnreachableError):  # This is not the same as a missing file.
            registry._fetch_pom(Coordinates("g", "more", "1"))


def test_a_catalog_is_prepared_once(tmp_path, monkeypatch):
    (tmp_path / "gradle").mkdir()
    lines = ["[versions]", "v = '1'", "[libraries]"]
    lines += [f"l-{i} = {{ module = 'g:a{i}', version.ref = 'v' }}" for i in range(500)]
    lines += ["[bundles]", f"all = [{', '.join(f'"l-{i}"' for i in range(500))}]"]
    (tmp_path / "gradle" / "libs.versions.toml").write_text("\n".join(lines))
    uses = [f"api libs.l.{i}" for i in range(500)] + ["api libs.bundles.all"] * 500
    (tmp_path / "build.gradle").write_text("\n".join(uses))
    count = []
    real = Gradle._library
    monkeypatch.setattr(Gradle, "_library", lambda self, e: (count.append(1), real(self, e))[1])
    monkeypatch.setattr("depfloor.java.gradle._plain", lambda n: (count.append(1), PLAIN(n))[1])
    assert len(Gradle(tmp_path).dependencies) == 500
    assert len(count) < 5000


@pytest.mark.parametrize(
    ("build", "catalog"),
    [
        ("def v = 'LONG'\n" + 'api "g:a:$v"\n' * 2000, ""),
        ("def v = '[LONG'\n" + "api group: 'g', name: 'a', version: v\n" * 2000, ""),
        (
            "api libs.x\n" * 2000,
            "[versions]\nv = [LIST]\n[libraries]\nx = {module='g:a',version.ref='v'}",
        ),
        ("api libs.x\n" * 2000, "[libraries]\nx = {module='g:a', version='LONG'}"),
    ],
)
def test_long_versions_in_gradle(tmp_path, maven, build, catalog):
    (tmp_path / "gradle").mkdir()
    long = {"LONG": "1" * 50_000, "LIST": "1," * 25_000}
    for key, value in long.items():
        build, catalog = build.replace(key, value), catalog.replace(key, value)
    (tmp_path / "gradle" / "libs.versions.toml").write_text(catalog)
    (tmp_path / "build.gradle").write_text(build)
    with at_most(30):
        project = load_project(tmp_path, maven[0])
    assert [name for name, _ in project.skipped] == ["g:a"]


def test_long_names_and_files(tmp_path, monkeypatch):
    code = f"import a.{'b' * 100_000}.A; import a.B; class X {{ {'A.x.y; ' * 500} B.z; }}"
    with at_most(5):
        assert {str(n) for n, _ in find(tokenize(code))} == {"a.B", "a.B.z"}
    monkeypatch.setattr("depfloor.java.usage.MAX_TOKENS", 1000)
    (tmp_path / "A.java").write_text(";" * 1001)
    with pytest.raises(OSError, match="too large"):
        read_file(tmp_path / "A.java")


def link(path, target):
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        if sys.platform != "win32" or not target.is_dir():
            pytest.skip("this account may not create links")
        import _winapi

        _winapi.CreateJunction(str(target), str(path))


def test_sources_outside_of_the_project(tmp_path, maven):
    root, outside = tmp_path / "app", tmp_path / "outside"
    write(root, "class A {}")
    outside.mkdir()
    (outside / "B.java").write_text("class B {}")
    for path in ("..", "../outside", str(outside), "src/../.."):
        body = f"<properties><depfloor.source>{path}</depfloor.source></properties>"
        (root / "pom.xml").write_bytes(pom("me", body))
        with pytest.raises(ProjectError, match="outside of the project"):
            load_project(root, maven[0])
        body = f"<build><sourceDirectory>{path}</sourceDirectory></build>"
        (root / "pom.xml").write_bytes(pom("me", body))
        assert [p.name for p in load_project(root, maven[0]).sources] == ["A.java"]


def test_linked_directories(tmp_path, maven):
    root, outside = tmp_path / "app", tmp_path / "outside"
    write(root, "class A {}")
    outside.mkdir()
    (outside / "B.java").write_text("class B {}")
    link(root / "src" / "main" / "java" / "deep", outside)
    (root / "src" / "other").mkdir()
    link(root / "src" / "other" / "java", outside)
    (root / "pom.xml").write_bytes(pom("me"))
    assert [p.name for p in load_project(root, maven[0]).sources] == ["A.java"]
    body = "<properties><depfloor.source>src/other/java</depfloor.source></properties>"
    (root / "pom.xml").write_bytes(pom("me", body))
    with pytest.raises(ProjectError, match="outside of the project"):
        load_project(root, maven[0])


def test_linked_files(tmp_path, maven):
    root, outside = tmp_path / "app", tmp_path / "secret"
    write(root, "class A {}")
    outside.write_bytes(pom("me"))
    link(root / "src" / "main" / "java" / "B.java", outside)
    (root / "build.gradle").write_text("")
    assert [p.name for p in load_project(root, maven[0]).sources] == ["A.java"]
    for name in ("build.gradle", "pom.xml"):
        (root / name).unlink(missing_ok=True)
        link(root / name, outside)
        with pytest.raises(ProjectError, match="outside of the project"):
            load_project(root, maven[0])


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a file that never ends")
def test_files_that_never_end(tmp_path, maven):
    write(tmp_path, "class A {}")
    os.mkfifo(tmp_path / "src" / "main" / "java" / "B.java")
    with pytest.raises(OSError, match="regular"):
        read_file(tmp_path / "src" / "main" / "java" / "B.java")
    (tmp_path / "app").mkdir()
    os.mkfifo(tmp_path / "x.xml")
    parent = "<parent><groupId>g</groupId><artifactId>p</artifactId><version>1</version>"
    parent += "<relativePath>../x.xml</relativePath></parent>"
    (tmp_path / "app" / "pom.xml").write_bytes(pom("me", parent))
    with pytest.raises(ProjectError):
        load_project(tmp_path / "app", maven[0])
