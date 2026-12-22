import shutil

import pytest
from test_java import PRIVATE, PUBLIC, compiled, jar, needs, pom

from depfloor.api import State
from depfloor.java import package as package_module
from depfloor.java import registry as registry_module
from depfloor.java.check import check
from depfloor.java.classfile import read_class
from depfloor.java.kotlin import KotlinName, find, read_file, tokenize
from depfloor.java.package import JavaPackage, in_sources
from depfloor.java.project import load_project
from depfloor.java.registry import MavenRegistry
from depfloor.pinned import Name

HEAD = "import a.A\nimport a.b.C as D\n"


def texts(code: str) -> list[str]:
    return [token.text for token in tokenize(code)]


def names(code: str) -> list[str]:
    return [str(name) for name, _ in find(tokenize(code))]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("a // b\nc", ["a", "\n", "c"]),
        ("a /* b /* c */ d */ e", ["a", "e"]),
        ("a /* b /* c */ d", ["a"]),
        ('a "b" c', ["a", "", "c"]),
        ('"" a', ["", "a"]),
        ('"\\"b" a', ["", "a"]),
        ('"b\na', ["", "\n", "a"]),
        ('"$b ${c} d" e', ["(", "c", ")", "", "e"]),
        ('"${ {"}"} } b" c', ["(", "{", "", "}", ")", "", "c"]),
        ('"${"${a}"}" b', ["(", "(", "a", ")", "", ")", "", "b"]),
        ('""" " "" \n ${a} \\""" b', ["(", "a", ")", "", "b"]),
        ('"""a"""" b', ["", "b"]),
        ('"""""" b', ["", "b"]),
        ("'\"' a '\\'' b", ["", "a", "", "b"]),
        ("`in b`.c", ["in b", ".", "c"]),
        ("#!/usr/bin/x\na", ["\n", "a"]),
        ("a::b->c?.d", ["a", "::", "b", "->", "c", "?", ".", "d"]),
        ("} a {", ["}", "a", "{"]),
        ('"$', [""]),
    ],
)
def test_tokens(code, expected):
    found = [t.text if t.kind != "text" else "" for t in tokenize(code)]
    assert found == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import a.A", "a.A"),
        ("import a.A; import a.B", "a.A a.B"),
        ('@file:X("X")\npackage p.import.q\n\nimport a.A // x\nimport /* */ a.B', "a.A a.B"),
        ("import a.f\nimport a.*\nimport A\nimport a..A\nimport a.A.\nimport", ""),
        ("import a.f as F\nval x = F.b", ""),
        ("import a.A.B", "a.A a.A.B"),
        ("import a.A.*", "a.A"),
        ("import a.A.f", "a.A a.A.f"),
        ("import a.`in`.A", "a.in.A"),
        ("import a.A as B\nval x = B.c + A.d", "a.A a.A.c"),
        ("class X\nimport a.A", ""),
        (HEAD + "val x = A.b(D.c)", "a.A a.b.C a.A.b a.b.C.c"),
        (HEAD + "val x: A.B.C = y", "a.A a.b.C a.A.B a.A.B.C"),
        (HEAD + "val x = A\n    .b", "a.A a.b.C a.A.b"),
        (HEAD + 'val x = "A.b $A.b ${A.c}"', "a.A a.b.C a.A.c"),
        (HEAD + "val x = when (y) { is A -> A.b }", "a.A a.b.C"),
        (HEAD + "val x = y.A.b + A::b + A::class + ::A.b + this@A.b + A?.b", "a.A a.b.C"),
        (HEAD + "/* A.b /* */ A.c */ // A.d", "a.A a.b.C"),
        *(
            (HEAD + f"{code}\nval x = A.b", "a.A a.b.C")
            for code in [
                "class A", "object A", "typealias A = Int", "val A = 1", "var A: Int = 1",
                "fun f(A: Int) {}", "val f = { A -> 1 }", "val f = { a, A -> 1 }",
                "val f = { A, a -> 1 }", "val (A, b) = c", "val (b, A) = c", "for (A in b) {}",
                "enum class E { A }", "enum class E { B(1), A(2) }",
                "enum class E { B, A; val c = 1 }",
                "fun <A> f() {}", "fun <T : List<T>, A> f() {}", "class X<A>",
                "interface X<T, out A>",
            ]
        ),
        (HEAD + "val y = List<A>()\nfun f(a: Int, b: A) = 1 < 2\nval x = A.b", "a.A a.b.C a.A.b"),
    ],
)  # fmt: skip
def test_usages(code, expected):
    assert names(code) == expected.split()


@pytest.mark.parametrize(
    "piece",
    ["/*", "*/", '"', '"""', '"${', "${", "{", "}", "'", "`", "\\", "import a.A\n", "import ", "a.",
     "A.", "A<", "fun <", '"""${', "$", " ", "\n", "A,", '"\\'],
)  # fmt: skip
def test_strange_code_does_not_take_forever(piece):
    list(find(tokenize(piece * 50_000)))
    list(find(tokenize("import a.A\nclass X {" + piece * 50_000)))


def test_too_much_code(monkeypatch):
    monkeypatch.setattr("depfloor.java.kotlin.MAX_TOKENS", 100)
    for piece in ("a ", "{", '"${'):
        with pytest.raises(OSError, match="too large"):
            tokenize(piece * 101)


def test_where_and_what_is_ignored(tmp_path):
    path = tmp_path / "A.kt"
    code = "\ufeffimport a.A\nimport a.B // depfloor: ignore\nval x = 'é' + A.b\n"
    path.write_text(code, encoding="utf-8", newline="")
    assert [(str(u.symbol), u.line, u.column, u.guarded) for u in read_file(path)] == [
        ("a.A", 1, 8, False), ("a.B", 2, 8, True), ("a.A.b", 3, 15, False),
    ]  # fmt: skip


# -- what a release has ------------------------------------------------------


def kotlin(name, *words, **members):
    """A class that Kotlin compiled, with some texts."""
    data = compiled(name, **members)
    # What the texts belong to does not matter here, only that they are there.
    extra = b"".join(b"\1" + len(w).to_bytes(2) + w.encode() for w in ("Lkotlin/Metadata;", *words))
    count = int.from_bytes(data[8:10]) + 1 + len(words)
    # They come last, so the numbers of the others stay the same.
    end = 10 + _pool(data)
    return data[:8] + count.to_bytes(2) + data[10:end] + extra + data[end:]


def _pool(data: bytes) -> int:
    """The size of the texts, classes and numbers that ``compiled`` writes."""
    position, left = 10, int.from_bytes(data[8:10]) - 1
    while left > 0:
        kind = data[position]
        size = {1: 3 + int.from_bytes(data[position + 1 : position + 3]), 3: 5, 5: 9, 7: 3}[kind]
        position += size
        left -= 2 if kind == 5 else 1
    return position - 10


def package(*classes: bytes, elsewhere=lambda name: False) -> JavaPackage:
    return JavaPackage({read_class(c).name + ".class": c for c in classes}, elsewhere)


def test_members_only_of_java():
    found = package(
        compiled("a/J", there=PUBLIC, hidden=PRIVATE), compiled("a/J$In"),
        kotlin("a/K", there=PUBLIC), kotlin("a/K$In"),
    )  # fmt: skip
    for name, member, expected in [
        ("a.J", None, "e"), ("a.J", "there", "e"), ("a.J", "gone", "m"), ("a.J", "hidden", "m"),
        ("a.J", "In", "e"), ("a.K", None, "e"), ("a.K", "In", "e"), ("a.K", "there", "u"),
        ("a.K", "gone", "u"), ("a.Gone", None, "m"), ("a.Gone", "x", "m"), ("a.J.Gone", None, "m"),
    ]:  # fmt: skip
        assert found.state(KotlinName(name, member)).value[0] == expected, (name, member)
    assert found.state(Name("a.K", "gone")) is State.MISSING  # In Java, this is certain.
    assert KotlinName("a.K") != Name("a.K")
    assert len({KotlinName("a.K"), Name("a.K"), KotlinName("a.K")}) == 2


def test_a_class_that_became_something_else():
    found = package(kotlin("a/UtilKt", "Alias", "getProperty"), compiled("b/X", Function=PUBLIC))
    for name, expected in [
        ("a.Alias", "u"), ("a.Property", "u"), ("a.Function", "m"), ("a.X.Alias", "u"),
        ("b.Function", "u"), ("b.Alias", "m"), ("c.Alias", "m"), ("kotlin.Alias", "u"),
    ]:  # fmt: skip
        assert found.state(KotlinName(name)).value[0] == expected, name
        if name != "kotlin.Alias":
            assert found.state(Name(name)) is State.MISSING


def test_the_same_package_elsewhere():
    others = in_sources(["a/Other.class", "META-INF/versions/9/b/c/D$E.class"])
    assert others == {"a.Other", "a.*", "b.c.D.E", "b.c.*"}
    found = package(compiled("x/X"), elsewhere=others.__contains__)
    for name, expected in [("a.Gone", "u"), ("a.X.Gone", "u"), ("b.Gone", "m"), ("b.c.Gone", "u")]:
        assert found.state(KotlinName(name)).value[0] == expected, name


def test_a_limited_search(monkeypatch):
    monkeypatch.setattr(package_module, "MAX_SEARCHED", 1000)
    found = package(compiled("a/X"))
    states = [found.state(KotlinName(f"a.Gone{i}")) for i in range(50)]
    assert states[0] is State.MISSING and states[-1] is State.UNKNOWN


# -- whole projects ----------------------------------------------------------


@pytest.fixture
def registry(tmp_path, monkeypatch):
    base = "https://repo.example/"
    listing = "<metadata><versioning><versions><version>1.0</version><version>1.1</version>"
    old = [compiled("lib/Client", make=PUBLIC, old=PUBLIC), compiled("lib/Gone")]
    old += [compiled("lib/Alias"), kotlin("lib/Kot", old=PUBLIC)]
    new = [compiled("lib/Client", make=PUBLIC), kotlin("lib/Kot"), kotlin("lib/UtilKt", "Alias")]
    files = {
        "g/lib/maven-metadata.xml": f"{listing}</versions></versioning></metadata>".encode(),
        "g/lib/1.0/lib-1.0.jar": jar(*old),
        "g/lib/1.1/lib-1.1.jar": jar(*new),
        "g/lib/1.1/lib-1.1.pom": pom("lib"),
    }

    def get(url, *_):
        if url.removeprefix(base) not in files:
            raise registry_module.PackageIndexError(f"HTTP 404 for {url}")
        return files[url.removeprefix(base)], {}, url

    monkeypatch.setattr(registry_module, "get", get)
    (tmp_path / "project").mkdir()
    return MavenRegistry(base, tmp_path / "cache")


CODE = """package me

import lib.Alias
import lib.Client
import lib.Client.old
import lib.Gone as Lost
import lib.Kot

val x = Client.make() + "${Client.old()}" + Kot.old() + Lost.any
"""


@pytest.mark.parametrize("build", ["maven", "gradle"])
def test_a_project(tmp_path, registry, build):
    root = tmp_path / "project"
    if build == "maven":
        body = f"<dependencies>{needs('lib', '1.0')}</dependencies>"
        (root / "pom.xml").write_bytes(pom("me", body))
    else:
        (root / "build.gradle.kts").write_text('dependencies { implementation("g:lib:1.0") }')
    source = root / "src" / "main" / "kotlin" / "A.kt"
    source.parent.mkdir(parents=True)
    source.write_text(CODE)
    for other in ("test", "jsMain", "commonTest"):
        shutil.copytree(source.parent, root / "src" / other / "kotlin")
    java = root / "src" / "main" / "java" / "B.java"
    java.parent.mkdir(parents=True)
    java.write_text("import lib.Alias; class B {}")
    project = load_project(root, registry)
    assert project.sources == [java, source]
    result = check(project, registry)
    assert not result.failed and not result.unparsed
    found = [(str(f.symbol), u.path.name, u.line) for f in result.findings for u in f.usages]
    assert sorted(found) == [
        ("lib.Alias", "B.java", 1), ("lib.Client.old", "A.kt", 5),
        ("lib.Client.old", "A.kt", 9), ("lib.Gone", "A.kt", 6),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("folder", "expected"),
    [
        ("src/commonMain/kotlin", True), ("src/jvmMain/kotlin", True), ("src/debug/kotlin", True),
        ("src/iosArm64Main/kotlin", False), ("src/wasmJsMain/kotlin", False), ("src/me", True),
        ("src/jvmTest/kotlin", False),
    ],
)  # fmt: skip
def test_where_sources_are(tmp_path, registry, folder, expected):
    root = tmp_path / "project"
    (root / "build.gradle").write_text("dependencies { implementation 'g:lib:1.0' }")
    for name in (folder, "src/androidMain/kotlin" if folder != "src/me" else folder):
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "A.kt").write_text("")
    assert (root / folder / "A.kt" in load_project(root, registry).sources) is expected
