from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tarfile
import time
from pathlib import Path

import pytest

from depfloor import index
from depfloor.api import State
from depfloor.check import Result
from depfloor.dart import registry as registry_module
from depfloor.dart.check import check
from depfloor.dart.package import DartPackage, DartSymbol, resolve_uri
from depfloor.dart.project import load_project
from depfloor.dart.pubspec import (
    Hosted,
    PubspecError,
    dependency,
    locked_versions,
    read_pubspec,
)
from depfloor.dart.registry import PubRegistry
from depfloor.dart.source import read_unit
from depfloor.dart.tokens import tokenize
from depfloor.dart.usage import read_file
from depfloor.dart.version import Constraint, DartVersion, runs_on
from depfloor.index import PackageIndexError
from depfloor.metadata import ProjectError
from depfloor.upgrade import Upgrade


def make_package(source: str | dict[str, str], pubspec: str = "", **others: DartPackage):
    files = source if isinstance(source, dict) else {"lib.dart": source}
    contents = {f"lib/{path}": text.encode() for path, text in files.items()}
    manifest = b"name: lib\n" + pubspec.encode()
    return DartPackage(
        "lib",
        {"pubspec.yaml": manifest, **contents},
        lambda name, _: [others[name]] if name in others else [],
    )


def state(package: DartPackage, name: str, member: str = "", keyword: str = "") -> State:
    return package.state(DartSymbol("lib", "lib.dart", name, member, keyword))


@pytest.mark.parametrize(
    ("text", "allowed", "refused"),
    [
        ("^1.2.3", ["1.2.3", "1.9.0", "1.2.3+1"], ["1.2.2", "2.0.0", "2.0.0-dev"]),
        ("^0.1.2", ["0.1.2", "0.1.9"], ["0.1.1", "0.2.0", "0.2.0-dev"]),
        ("^0.0.1", ["0.0.1", "0.0.9"], ["0.1.0"]),
        ("^2.0.0-dev.1", ["2.0.0-dev.1", "2.0.0", "2.5.0"], ["2.0.0-dev.0", "3.0.0-a"]),
        (">=1.0.0 <2.0.0", ["1.0.0", "1.9.9"], ["0.9.0", "2.0.0", "2.0.0-dev"]),
        ("<2.0.0 >=1.0.0", ["1.0.0"], ["2.0.0"]),
        (">=1.0.0<2.0.0", ["1.0.0"], ["2.0.0"]),
        (">=2.0.0-a <2.0.0", ["2.0.0-a", "2.0.0-b"], ["2.0.0", "1.0.0"]),
        (">1.0.0", ["1.0.0+1", "1.0.1"], ["1.0.0"]),
        ("<=1.0.0", ["1.0.0", "0.1.0"], ["1.0.0+1"]),
        ("1.2.3", ["1.2.3"], ["1.2.3+1", "1.2.4"]),
        ("1.2.3+4", ["1.2.3+4"], ["1.2.3"]),
        ("any", ["0.0.1", "9.0.0-a"], []),
        (">=2.0.0 <1.0.0", [], ["1.5.0"]),
        (">1.0.0 >=1.0.0", ["1.0.1"], ["1.0.0"]),
    ],
)
def test_constraints(text: str, allowed: list[str], refused: list[str]) -> None:
    constraint = Constraint.parse(text)
    assert [v for v in allowed if not constraint.allows(DartVersion.parse(v))] == []
    assert [v for v in refused if constraint.allows(DartVersion.parse(v))] == []


@pytest.mark.parametrize(
    "text", ["", "latest", "1.2", "1.x", "^1.0.0 <2.0.0", "~1.0.0", "1.0.0 || 2.0.0", "=1.0.0", "<"]
)
def test_what_is_no_constraint(text: str) -> None:
    with pytest.raises(ValueError):
        Constraint.parse(text)


def test_order_of_versions() -> None:
    ordered = ["1.0.0-1", "1.0.0-2", "1.0.0-10", "1.0.0-a", "1.0.0-a.1", "1.0.0", "1.0.0+1",
               "1.0.0+2", "1.0.0+10", "1.0.0+b", "1.0.1-a", "1.0.1"]  # fmt: skip
    versions = [DartVersion.parse(v) for v in ordered]
    assert [str(v) for v in sorted(reversed(versions))] == ordered


def test_prereleases_are_only_used_if_there_is_nothing_else() -> None:
    versions = [DartVersion.parse(v) for v in ("1.0.0", "1.1.0-dev", "2.0.0-dev")]
    assert [str(v) for v in Constraint.parse(">=1.0.0").filter(versions)] == ["1.0.0"]
    assert [str(v) for v in Constraint.parse(">=1.1.0-dev").filter(versions[1:])] == [
        "1.1.0-dev",
        "2.0.0-dev",
    ]


@pytest.mark.parametrize(
    ("declared", "project", "expected"),
    [
        (">=2.12.0 <3.0.0", "^3.0.0", True),  # Dart 3 accepts it.
        (">=2.12.0-0 <3.0.0", "^3.0.0", True),
        (">=2.0.0 <3.0.0", "^3.0.0", False),
        (">=2.0.0 <3.0.0", ">=2.17.0 <4.0.0", True),
        (">=2.0.0 <3.0.0", ">=2.0.0 <3.0.0", True),
        (None, "^3.0.0", False),
        (None, ">=2.0.0 <3.0.0", True),
        ("^3.5.0", "^3.0.0", True),
        ("whatever", "^3.0.0", True),
    ],
)
def test_versions_of_dart(declared: str | None, project: str, expected: bool) -> None:
    assert runs_on(declared, Constraint.parse(project)) is expected
    assert runs_on(declared, None)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("  a: ^1.0.0", Hosted("^1.0.0")),
        ("  a: ^1.0.0  # why", Hosted("^1.0.0")),
        ("  a: '>=1.0.0 <2.0.0' # why", Hosted(">=1.0.0 <2.0.0")),
        ('  a: ">=1.0.0 <2.0.0"', Hosted(">=1.0.0 <2.0.0")),
        ("  a:", Hosted("any")),
        ("  a: any", Hosted("any")),
        ("  a:\n    version: ^1.0.0", Hosted("^1.0.0")),
        ("  a:\n    hosted: https://pub.dev\n    version: ^1.0.0", Hosted("^1.0.0")),
        ("  a:\n    hosted:\n      name: a\n      url: https://pub.dartlang.org\n"
         "    version: ^1.0.0", Hosted("^1.0.0")),
        ("  a:\n    hosted: https://else.where\n    version: ^1.0.0", "pub.dev"),
        ("  a:\n    hosted:\n      name: b\n    version: ^1.0.0", "not understand"),
        ("  a:\n    path: ../a", "local"),
        ("  a:\n    git:\n      url: https://github.com/a/a\n      ref: b", "Git"),
        ("  a:\n    git: https://github.com/a/a", "Git"),
        ("  a:\n    sdk: flutter", "SDK"),
        ("  a: >=1.0.0", "not understand"),  # a block scalar in YAML
        ("  a: {path: ../a}", "not understand"),
        ("  a: *anchor", "not understand"),
        ("  a: ^1.0.0\n    more", "not understand"),
    ],
)  # fmt: skip
def test_dependencies(line: str, expected: Hosted | str) -> None:
    pubspec = read_pubspec(f"name: x\ndependencies:\n{line}\n  b: 1.0.0\n")
    found = pubspec["dependencies"].mapping
    assert found is not None
    assert set(found) == {"a", "b"}
    answer = dependency("a", found["a"])
    assert answer == expected if isinstance(expected, Hosted) else expected in answer


def test_rest_of_a_pubspec() -> None:
    pubspec = read_pubspec(
        "---\n# a comment\nname: 'x'\ndescription: >-\n  dependencies:\n    a: 1.0.0\n\n"
        'more: "several\n  lines: with\n  text"\ntopics:\n- a\n- b\nlist: [\n  a,\n]\n'
        "dependencies: {}\nflutter:\n\n  assets:\n    - a\n"
    )
    assert pubspec["name"].scalar == "x"
    assert pubspec["dependencies"].mapping == {}
    assert pubspec["topics"].items == ["a", "b"]
    assert set(pubspec) == {
        *("name", "description", "more", "topics", "list", "dependencies", "flutter")
    }


@pytest.mark.parametrize(
    "text",
    [
        "name: a\nname: b\n",
        "name: a\nwhat is this\n",
        "a:\n\tb: 1\n",
        "a: 'never closed\nb: 1\n",
        "dependencies:\n    a: 1.0.0\n  b: 1.0.0\n",
        "  a: 1\nb: 1\n",
    ],
)
def test_unclear_yaml_is_an_error(text: str, tmp_path: Path) -> None:
    (tmp_path / "pubspec.yaml").write_text(text)
    with pytest.raises(ProjectError):
        load_project(tmp_path)
    if "dependencies" not in text:
        with pytest.raises(PubspecError):
            read_pubspec(text)


@pytest.mark.parametrize(
    ("source", "name", "expected"),
    [
        ("void f() {}", "f", State.EXISTS),
        ("void f() {}", "g", State.MISSING),
        ("f(a, {b}) => 1; int g() => 2;", "g", State.EXISTS),
        ("List<int> f<T extends A<T>>(T a) async* { b() {} }", "f", State.EXISTS),
        ("List<int> f<T extends A<T>>(T a) async* { b() {} }", "b", State.MISSING),
        ("int Function(int) f() => g;", "f", State.EXISTS),
        ("(int, {String a}) f() => g;", "f", State.EXISTS),
        ("int a = 1, b = c<d, e>(1), f;", "b", State.EXISTS),
        ("int a = 1, b = c<d, e, g>(1), f;", "e", State.MISSING),
        ("int a = 1, b = c<d, e, g>(1), f;", "f", State.EXISTS),
        ("final a = {'b': 1, 'c': [2]}; const d = 1;", "d", State.EXISTS),
        ("final a = switch (b) { 1 => 2, _ => 3 }; const d = 1;", "d", State.EXISTS),
        ("late final Map<String, List<int>>? a;", "a", State.EXISTS),
        ("p.A? a; p.B<int> b = c;", "b", State.EXISTS),
        ("int get a => 1; set a(int b) {} external int get c;", "c", State.EXISTS),
        ("get a { return 1; } var b;", "a", State.EXISTS),
        ("int get = 1;", "get", State.EXISTS),
        ("@a @b.c(1, {2}) @D<int>() class A {}", "A", State.EXISTS),
        ("@a (int, int) b = c;", "b", State.EXISTS),
        ("abstract interface class A<T> extends B<T> with C implements D {}", "A", State.EXISTS),
        ("abstract interface class A<T> extends B<T> with C implements D {}", "D", State.MISSING),
        ("base mixin class A {} mixin B on A {}", "B", State.EXISTS),
        ("sealed class A {} final class B = A with C;", "B", State.EXISTS),
        ("extension A on B {} extension on C {} extension<T> on D<T> {}", "A", State.EXISTS),
        ("extension A on B {} extension on C {} extension<T> on D<T> {}", "on", State.MISSING),
        ("extension type const A._(int a) implements int {}", "A", State.EXISTS),
        ("typedef A<T> = void Function(T); typedef int B(int c);", "B", State.EXISTS),
        ("typedef A<T> = void Function(T); typedef int B(int c);", "T", State.MISSING),
        ("enum A { a, b(1), c.d(2); const A(); } enum B { a }", "B", State.EXISTS),
        ("class const A(final int a); class B(int c) extends D {}", "A", State.EXISTS),
        ("int _a = 1;", "b", State.MISSING),
        ("/* /* */ int a; */ // int b;\nint c = 1;", "a", State.MISSING),
        ("var a = '${b('}')} $c ${'${d}'}'; var e;", "e", State.EXISTS),
        ("var a = '${b};${c}'; var e;", "e", State.EXISTS),
        ("var a = r'\\'; var b = '''\n'x' \\''''; var c = \"\"\"\"\"\"; var e;", "e", State.EXISTS),
        ("var a = b < c, d = e > f; var g;", "g", State.EXISTS),
        ("class A { A() : a = {}, b = c ?? const {} { d(); } } var e;", "e", State.EXISTS),
        ("export 'src/a.dart'", "b", State.UNKNOWN),
        ("export 'missing.dart';", "b", State.UNKNOWN),
        ("part 'missing.dart';", "b", State.UNKNOWN),
        ("export 'package:other/other.dart';", "b", State.UNKNOWN),
        ("export 'package:other/other.dart' show b;", "b", State.EXISTS),
        ("export 'package:other/other.dart' show b;", "c", State.MISSING),
        ("export 'package:other/other.dart' hide b;", "b", State.MISSING),
        ("export 'dart:async';", "Timer", State.EXISTS),
        ("export 'dart:async';", "b", State.MISSING),
        ("export 'dart:ui';", "b", State.UNKNOWN),
        ("import augment 'a.dart'; int a;", "b", State.UNKNOWN),
        ("augment class A {}", "b", State.UNKNOWN),
        ("var a = 'never closed;", "b", State.UNKNOWN),
        ("var a = {;", "b", State.UNKNOWN),
        ("%&;", "b", State.UNKNOWN),
    ],
)
def test_names(source: str, name: str, expected: State) -> None:
    assert state(make_package(source), name) is expected


def test_exports_and_parts() -> None:
    package = make_package(
        {
            "lib.dart": "library lib;\nexport 'src/a.dart' show A, c;\nexport 'package:lib/b.dart'"
            " hide D;\nexport 'src/io.dart' if (dart.library.js_interop) 'src/web.dart';\n"
            "part 'src/part.dart';",
            "src/a.dart": "export '../lib.dart'; class A {} class B {}",
            "b.dart": "export 'src/a.dart' hide B; class C {} class D {}",
            "src/io.dart": "class Both {} class Io {}",
            "src/web.dart": "class Both {} class Web {}",
            "src/part.dart": "part of '../lib.dart'; class P {}",
        }
    )
    expected = {
        **dict.fromkeys(("A", "C", "Both", "P"), State.EXISTS),
        **dict.fromkeys(("B", "D", "E"), State.MISSING),
        **dict.fromkeys(("Io", "Web"), State.UNKNOWN),
    }
    assert {name: state(package, name) for name in expected} == expected
    assert package.state(DartSymbol("lib", "b.dart")) is State.EXISTS
    assert package.state(DartSymbol("lib", "c.dart")) is State.MISSING


def test_exports_of_other_packages() -> None:
    files = {"lib/other.dart": b"class A { A({int? b}); }"}
    other = DartPackage("other", files)
    source = "export 'package:other/other.dart';"
    package = make_package(source, "dependencies:\n  other: ^1.0.0\n", other=other)
    assert state(package, "A") is State.EXISTS
    assert state(package, "A", keyword="b") is State.EXISTS
    assert state(package, "A", keyword="c") is State.MISSING
    assert state(package, "B") is State.MISSING
    assert state(make_package(source, other=other), "B") is State.UNKNOWN  # not a dependency


TYPES = """
class A { A(this.a, {required this.b, int c = 1, super.d, void e(int f)?, this._g});
  factory A.named([int? h]) = B; const A._(); static int i = 1, j = 2; static k<T>({T? l}) => 1;
  final int m; int get n => 1; operator ==(Object o) => true; static const p = {1, 2}; }
class B extends A with C { }
class D { new({int? a}); new named({int? b}); factory other() => D(); int named() => 1; }
class E = A with C;
enum F { a, b(1), @x c; static const d = a; }
extension type G._(int a) { G.of(this.a); static int b = 1; }
extension H on A { static int a() => 1; }
class I({int? a}) { this : b = {} { c(); } }
typedef J = A;
void f(int a, {@x() required int b, int Function(int c)? d, Map<String, int> e = const {}}) {}
var g = f;
int h([int a = 1]) => 1;
"""


@pytest.mark.parametrize(
    ("name", "member", "keyword", "expected"),
    [
        ("A", "named", "", State.EXISTS),
        ("A", "other", "", State.MISSING),
        ("A", "j", "", State.EXISTS),
        ("A", "k", "", State.EXISTS),
        ("A", "k", "l", State.EXISTS),
        ("A", "k", "m", State.MISSING),
        ("A", "m", "", State.UNKNOWN),
        ("A", "p", "", State.EXISTS),
        *(("A", "", k, State.EXISTS) for k in "bcdeg"),
        *(("A", "", k, State.MISSING) for k in "af"),
        ("A", "named", "h", State.MISSING),
        ("B", "named", "", State.MISSING),  # Constructors and statics are not inherited.
        ("B", "j", "", State.MISSING),
        ("D", "", "a", State.EXISTS),
        ("D", "named", "b", State.EXISTS),
        ("D", "other", "", State.EXISTS),
        ("E", "named", "", State.UNKNOWN),
        ("F", "c", "", State.EXISTS),
        ("F", "values", "", State.EXISTS),
        ("F", "d", "", State.EXISTS),
        ("F", "e", "", State.MISSING),
        ("G", "of", "", State.EXISTS),
        ("G", "c", "", State.MISSING),
        ("H", "a", "", State.EXISTS),
        ("I", "", "a", State.EXISTS),
        ("I", "x", "", State.UNKNOWN),
        ("J", "named", "", State.UNKNOWN),
        ("f", "", "b", State.EXISTS),
        ("f", "", "d", State.EXISTS),
        ("f", "", "e", State.EXISTS),
        ("f", "", "c", State.MISSING),
        ("g", "", "b", State.UNKNOWN),
        ("h", "", "a", State.MISSING),
    ],
)
def test_members_and_parameters(name: str, member: str, keyword: str, expected: State) -> None:
    assert state(make_package(TYPES), name, member, keyword) is expected


def test_addresses() -> None:
    assert resolve_uri("../a.dart", "lib/src/b.dart", "x") == ("x", "lib/a.dart")
    assert resolve_uri("package:y/a.dart", "lib/b.dart", "x") == ("y", "lib/a.dart")
    assert resolve_uri("dart:io", "lib/b.dart", "x") == ("dart:", "io")
    for uri in ("../../a.dart", "/a.dart", "file:///a.dart", "package:y/../../a.dart", "", None):
        assert resolve_uri(uri, "lib/b.dart", "x") is None


# A fake registry.


class FakeRegistry(PubRegistry):
    def __init__(self, packages: dict[str, dict[str, str | dict[str, str]]], cache: Path) -> None:
        super().__init__("https://fake.example/", cache)
        self.answers: dict[str, bytes] = {}
        for name, versions in packages.items():
            listed = []
            for version, source in versions.items():
                files = source if isinstance(source, dict) else {f"{name}.dart": source}
                data = make_archive({f"lib/{p}": t for p, t in files.items()} | {
                    "pubspec.yaml": f"name: {name}\n"
                })  # fmt: skip
                url = f"https://fake.example/{name}-{version}.tar.gz"
                self.answers[url] = data
                listed.append(
                    {
                        "version": version,
                        "archive_url": url,
                        "archive_sha256": hashlib.sha256(data).hexdigest(),
                        "pubspec": {"environment": {"sdk": ">=2.12.0 <4.0.0"}},
                        "retracted": version.endswith("99"),
                    }
                )
            body = json.dumps({"versions": listed}).encode()
            self.answers[f"https://fake.example/api/packages/{name}"] = body


def make_archive(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path, text in files.items():
            info = tarfile.TarInfo(path)
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def runner(
        source: str | dict[str, str],
        packages: dict[str, dict[str, str | dict[str, str]]],
        extra: str = "",
        between: bool = False,
        upgrade: Upgrade | None = None,
    ) -> Result:
        root = tmp_path / "project"
        files = source if isinstance(source, dict) else {"lib/app.dart": source}
        declared = "".join(f"  {name}: ^1.0.0\n" for name in packages)
        files["pubspec.yaml"] = (
            f"name: app\nenvironment:\n  sdk: ^3.0.0\ndependencies:\n{declared}{extra}"
        )
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
        registry = FakeRegistry(packages, tmp_path / "cache")

        def get(url: str, limit: int, headers: object = None) -> tuple[bytes, None, str]:
            if url not in registry.answers:
                raise PackageIndexError(f"HTTP 404 for {url}")
            return registry.answers[url], None, url

        monkeypatch.setattr(registry_module, "get", get)
        return check(load_project(root), registry, between=between, upgrade=upgrade)

    return runner


def names(result: Result) -> list[str]:
    assert not result.failed
    assert not result.unparsed
    return [str(f.symbol).replace(" of package:lib/lib.dart", "") for f in result.findings]


OLD = "class A { A(); } class Gone {} void f() {}"
NEW = (
    "class A { A({int? b}); A.c(); static int d = 1; } class New { New.x(); } "
    "void f({int? g}) {} void h() {} enum E { a } typedef T = int; int join = 1;"
)
LIB = {"lib": {"1.0.0": OLD, "1.1.0": NEW, "1.2.0": NEW}}
IMPORT = "import 'package:lib/lib.dart';\n"
PREFIXED = "import 'package:lib/lib.dart' as l;\n"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (IMPORT + "var a = New.x();", ["New"]),
        (IMPORT + "Gone? a;", ["Gone"]),
        (IMPORT + "var a = A.c();", ["A.c"]),
        (IMPORT + "var a = A.d + 1;", ["A.d"]),
        (IMPORT + "var a = A(b: 1);", ["A(b:)"]),
        (IMPORT + "var a = f(g: h);", ["f(g:)", "h"]),
        (IMPORT + "class B extends New {} void a(New b, {List<E>? c}) {}", ["E", "New"]),
        (IMPORT + "@New.x() void a() {}", ["New"]),
        (IMPORT + "void a() { h(); }", ["h"]),
        (IMPORT + "var a = '${h()}';", ["h"]),
        (PREFIXED + "l.New? a; var b = l.f(g: 1);", ["New", "f(g:)"]),
        ("import 'package:lib/lib.dart' show A, New;", ["New"]),
        ("import 'package:lib/lib.dart' hide New;\nNew? a;", []),
        ("import 'package:lib/lib.dart' deferred as l;\nvar a = l.h();", ["h"]),
        ("export 'package:lib/lib.dart' show New;", ["New"]),
        ("import 'a.dart';\nimport 'package:lib/lib.dart' show New; // depfloor: ignore", []),
        # What only looks like one of the names.
        (IMPORT + "class New {} New? a;", []),
        (IMPORT + "void a(int h) { h; } void b({int h = 1}) => h;", []),
        (IMPORT + "void a() { var h = 1; print(h); }", []),
        (IMPORT + "void a() { b.map((h) => h + 1); }", []),
        (IMPORT + "void a() { final (h, c) = b; print(h); }", []),
        (IMPORT + "void a() { try {} catch (h) { print(h); } }", []),
        (IMPORT + "void a() { for (final h in b) { h; } }", []),
        (IMPORT + "void a() { h() { } h(); }", []),
        (IMPORT + "T a<T>(T b) => b; class B<E> { E? c; }", []),
        (IMPORT + "class B { int h = 1; int a() => h; }", []),
        (IMPORT + "class B extends C { int a() => h(); }", []),  # may be inherited
        (IMPORT + "class B { void a() { this.h(); c.h(); c..h(); d(h: 1); } }", []),
        (IMPORT + "enum B { h, E }", []),
        (IMPORT + "var a = switch (b) { A(b: 1) => 1, _ => 2 };", []),
        (IMPORT + "void a() { if (b case A(b: 1)) {} final A(b: c) = d; }", []),
        (IMPORT + "// New\n/* New */ var a = 'New'; var b = #New;", []),
        (PREFIXED + "void a(B l) { l.h(); }", []),
        (PREFIXED + "New? a; void b() { c.l.h(); }", []),
        (IMPORT + "import 'dart:io';\nvar a = Platform.isLinux;", []),
    ],
)
def test_usages(run, source: str, expected: list[str]) -> None:
    assert names(run(source, LIB)) == expected


def test_where_and_since_when(run) -> None:
    result = run(PREFIXED + "\nvar a = l.New.x();\n", LIB)
    (finding,) = result.findings
    assert (finding.kind, str(finding.boundary), finding.declared) == ("too-new", "1.1.0", "^1.0.0")
    assert [(u.line, u.column) for u in finding.usages] == [(3, 11)]
    assert str(finding.symbol) == "New of package:lib/lib.dart"


def test_libraries(run) -> None:
    lib = {"lib": {"1.0.0": {"a.dart": ""}, "1.1.0": {"a.dart": "", "b.dart": "class B {}"}}}
    assert names(run("import 'package:lib/a.dart';\nimport 'package:lib/b.dart';\nB? b;", lib)) == [
        "package:lib/b.dart"
    ]


def test_which_package_it_comes_from(run) -> None:
    both = {**LIB, "more": {"1.0.0": "class New {}", "1.1.0": ""}}
    source = IMPORT + "import 'package:more/more.dart';\n"
    assert names(run(source + "New? a;", both)) == []  # Either may have it.
    assert names(run(source + "E? a;", both)) == ["E"]
    stable = {**LIB, "more": {"1.0.0": "class New {}", "1.1.0": "class New {}"}}
    assert names(run(source + "New? a;", stable)) == []


def test_names_that_the_sdk_has_too(run) -> None:
    lib = {"lib": {"1.0.0": "", "1.1.0": "class Timer {} class List {} class Other {}"}}
    source = IMPORT + "import 'dart:async';\nTimer? a; List? b; Other? c;"
    assert names(run(source, lib)) == ["Other"]
    # What cannot be read does not matter if the package surely has the name.
    source = IMPORT + "import 'package:flutter/material.dart';\nOther? c; Text? d;"
    result = run(source, lib, "  flutter:\n    sdk: flutter\n")
    assert names(result) == ["Other"]
    assert result.unsure == []
    assert result.skipped == [("flutter", "is a part of an SDK")]
    source = IMPORT + "import 'package:flutter/material.dart' show Other;\nOther? c;"
    assert names(run(source, lib)) == []


def test_what_flutter_may_have_taken_over(run) -> None:
    lib = {"lib": {"1.0.0": "class Old {}", "1.1.0": ""}}
    flutter = "  flutter:\n    sdk: flutter\n"
    source = IMPORT + "import 'package:flutter/material.dart';\nOld? a;"
    assert names(run(source, lib, flutter)) == []
    assert names(run(source, lib, flutter, upgrade=Upgrade({}, {"lib": ["1.0.0"]}))) == ["Old"]
    assert names(run(IMPORT + "Old? a;", lib)) == ["Old"]


def test_files_of_the_project(run) -> None:
    files = {
        "lib/app.dart": "import 'a.dart';\npart 'part.dart';\nclass Mine {}",
        "lib/a.dart": "export 'src/b.dart' hide E;",
        "lib/src/b.dart": "export 'package:lib/lib.dart';",
        "lib/part.dart": "part of 'app.dart';\nvar a = New.x(); E? b; Mine? c;",
        "lib/src/x.g.dart": IMPORT + "class T {} var a = h();",
        "bin/main.dart": "import 'package:app/src/b.dart';\nT? a; void main() => h();",
        "test/a_test.dart": IMPORT + "E? a;",
        "lib/nested/pubspec.yaml": "name: nested",
        "lib/nested/lib/a.dart": IMPORT + "E? a;",
    }
    assert names(run(files, LIB)) == ["New", "h"]


def test_retracted_releases(run) -> None:
    lib = {"lib": {"1.0.0": "", "1.0.99": "class A {}"}}
    assert names(run(IMPORT + "A? a;", lib)) == []


def test_between(run) -> None:
    lib = {"lib": {"1.0.0": "class A {}", "1.1.0": "", "1.2.0": "class A {}"}}
    result = run(IMPORT + "A? a;", lib, between=True)
    assert [(f.kind, str(f.broken)) for f in result.findings] == [("gap", "1.1.0")]


def test_upgrades(run) -> None:
    lib = {"lib": {"1.0.0": "class A {}", "1.1.0": "class A {}", "2.0.0": "class B {}"}}
    other = {"other": {"1.0.0": "class C {}", "2.0.0": ""}}
    source = IMPORT + "import 'package:other/other.dart';\nA? a; B? b; C? c;"
    result = run(source, lib | other, upgrade=Upgrade.parse(["lib"]))
    assert [(f.kind, str(f.works), str(f.broken)) for f in result.findings] == [
        ("removed", "1.1.0", "2.0.0")
    ]
    assert result.checked and {name for name, *_ in result.checked} == {"lib"}
    assert names(run(source, lib | other, upgrade=Upgrade())) == [
        "A",
        "C of package:other/other.dart",
    ]


def test_lock_file() -> None:
    text = (
        '# Generated by pub\npackages:\n  a:\n    dependency: "direct main"\n    description:\n'
        '      name: a\n      sha256: "00"\n      url: "https://pub.dev"\n    source: hosted\n'
        '    version: "1.0.0+1"\n  b:\n    dependency: transitive\n    description: flutter\n'
        '    source: sdk\n    version: "0.0.0"\nsdks:\n  dart: ">=3.0.0 <4.0.0"\n'
    )
    assert locked_versions(text) == {"a": "1.0.0+1"}


def test_configuration(run) -> None:
    source = IMPORT + "New? a; Gone? b;"
    assert names(run(source, LIB, "depfloor:\n  ignore: [lib.New]\n")) == ["Gone"]
    assert names(run(source, LIB, "depfloor:\n  ignore:\n    - lib\n")) == []
    files = {"lib/app.dart": source, "lib/old/a.dart": IMPORT + "E? a;"}
    assert names(run(files, LIB, "depfloor:\n  exclude: [lib/app.dart]\n")) == ["E"]
    for wrong in ("  ignore: x\n", "  other: [a]\n", "  source: [../..]\n", "  source: [no]\n"):
        with pytest.raises(ProjectError):
            run(source, LIB, "depfloor:\n" + wrong)


def test_dependencies_that_cannot_be_checked(run) -> None:
    result = run(
        "import 'package:a/a.dart';\nimport 'package:b/b.dart';\nimport 'package:c/c.dart';", LIB,
        "  a: any\n  b: ^1.0.0\n  c: nonsense\n",
    )  # fmt: skip
    assert result.skipped == [
        ("a", "no lower bound declared"),
        ("c", "is declared with something that is not a range of versions"),
    ]
    assert [name for name, _ in result.failed] == ["b"]
    assert result.unused == ["lib"]


def test_files_that_cannot_be_read(run) -> None:
    result = run({"lib/a.dart": "var a = '", "lib/b.dart": IMPORT + "New? a;"}, LIB)
    assert [p.name for p, _ in result.unparsed] == ["a.dart"]
    assert len(result.findings) == 1


def test_wrong_checksum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = PubRegistry("https://fake.example", tmp_path)
    release = registry_module.Release("https://fake.example/a", "0" * 64, None)
    monkeypatch.setattr(registry_module, "get", lambda *_: (b"x", None, ""))
    with pytest.raises(PackageIndexError, match="checksum"):
        registry.fetch(release)
    with pytest.raises(PackageIndexError, match="invalid"):
        registry.releases("../a")
    with pytest.raises(PackageIndexError, match="invalid"):
        registry.releases("a")


@pytest.mark.parametrize(
    "source",
    [
        "a<" * 100_000,
        "(" * 100_000,
        "[" * 100_000 + "a" + "]" * 100_000 + ";",
        "{" * 50_000 + "a b" + "}" * 50_000,
        "case " * 100_000,
        "enum " * 100_000,
        "class on " * 50_000,
        "(a)" * 100_000,
        "(a) => " * 50_000 + "1;",
        "f(a: " * 50_000 + "1" + ")" * 50_000 + ";",
        "@a." * 100_000,
        "/*" * 100_000,
        "'" + "${'" * 50_000,
        "'" * 100_001,
        "switch (a) { b => " * 20_000 + "1" + "}" * 20_000,
        "a b, " * 50_000 + ";",
        "class A { A() : a = " + "b < c, " * 50_000 + " d = 1; }",
        "import 'package:lib/lib.dart' show a hide b;" * 20_000,
    ],
)
def test_hostile_sources_do_not_take_forever(source: str, tmp_path: Path) -> None:
    started = time.monotonic()
    read_unit(source)
    path = tmp_path / "a.dart"
    path.write_text(source)
    with contextlib.suppress(OSError):
        read_file(path)
    assert time.monotonic() - started < 15


def test_tokens() -> None:
    tokens = tokenize("#!/usr/bin/env dart\nvar a = 'x ${b['c']} y' 'z'; // d")
    assert tokens.reliable
    assert [t.text for t in tokens] == [
        *("var", "a", "=", "'x ", "{", "b", "[", "'c'", "]", "}", " y'", "'z'", ";")
    ]


def test_index_limits_are_shared() -> None:
    assert registry_module.MAX_ARCHIVE == index.MAX_ARCHIVE
