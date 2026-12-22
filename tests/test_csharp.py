import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import tracemalloc
import zipfile

import pytest

from depfloor.api import ArchiveError, State
from depfloor.csharp import metadata as metadata_module
from depfloor.csharp import package as package_module
from depfloor.csharp import project as project_module
from depfloor.csharp import registry as registry_module
from depfloor.csharp.check import check
from depfloor.csharp.markup import read_xml
from depfloor.csharp.metadata import display, read_assembly
from depfloor.csharp.package import NugetPackage
from depfloor.csharp.project import load_project
from depfloor.csharp.registry import NugetRegistry, read_nupkg
from depfloor.csharp.tokens import tokenize
from depfloor.csharp.usage import declared_types, read_file
from depfloor.csharp.version import NugetVersion, lowest
from depfloor.index import PackageIndexError
from depfloor.metadata import ProjectError
from depfloor.pinned import Name, PinnedDependency

# -- a small assembly ----------------------------------------------------------

PUBLIC, NESTED, INTERNAL, INTERFACE = 1, 2, 0, 0x21
METHOD, STATIC, PRIVATE = 6, 0x16, 1


def assembly(types, forwards=()) -> bytes:
    """``types``: (namespace, name, flags, base, [(member, flags)], name of the outer type)."""
    strings = bytearray(b"\0")
    offsets: dict[str, int] = {}

    def text(value: str) -> int:
        if value not in offsets:
            offsets[value] = len(strings)
            strings.extend(value.encode() + b"\0")
        return offsets[value]

    names = [t[1] for t in types]
    refs, rows, methods, nested = [], [], [], []
    for index, (namespace, name, flags, base, members, outer) in enumerate(types):
        parent = 0
        if base in names:
            parent = (names.index(base) + 1) << 2
        elif base:
            space, _, simple = base.rpartition(".")
            refs.append(struct.pack("<HHH", 0, text(simple), text(space)))
            parent = len(refs) << 2 | 1
        rows.append(struct.pack("<IHHHHH", flags, text(name), text(namespace), parent, 1,
                                len(methods) + 1))  # fmt: skip
        for member, access in members:
            special = 0x800 if member.startswith(("get_", "set_")) else 0
            methods.append(struct.pack("<IHHHHH", 0, 0, access | special, text(member), 0, 1))
        if outer:
            nested.append(struct.pack("<HH", index + 1, names.index(outer) + 1))
    exported = [
        struct.pack("<IIHHH", 0x200000, 0, text(name), text(space), 0)
        for space, name in (f.rsplit(".", 1) for f in forwards)
    ]
    tables = {1: refs, 2: rows, 6: methods, 39: exported, 41: nested}
    tables = {k: v for k, v in tables.items() if v}
    body = struct.pack("<IBBBBQQ", 0, 2, 0, 0, 1, sum(1 << k for k in tables), 0)
    body += b"".join(struct.pack("<I", len(v)) for v in tables.values())
    body += b"".join(b"".join(v) for v in tables.values())
    body += b"\0" * (-len(body) % 4)
    root = b"BSJB" + struct.pack("<HHII", 1, 1, 0, 4) + b"v4\0\0" + struct.pack("<HH", 0, 2)
    start = len(root) + 12 + 20
    root += struct.pack("<II", start, len(body)) + b"#~\0\0"
    root += struct.pack("<II", start + len(body), len(strings)) + b"#Strings\0\0\0\0"
    metadata = root + body + bytes(strings)
    runtime = struct.pack("<IHHII", 72, 2, 5, 0x2048, len(metadata)) + b"\0" * 56
    section = runtime + metadata
    pe = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x40) + b"PE\0\0"
    pe += struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 96 + 128, 0x2000)
    directories = [0] * 32
    directories[28], directories[29] = 0x2000, 72
    pe += struct.pack("<H", 0x10B).ljust(92, b"\0") + struct.pack("<I32I", 16, *directories)
    pe += b".text\0\0\0" + struct.pack("<IIII", len(section), 0x2000, len(section), 0x200)
    return pe.ljust(0x200, b"\0") + section


OLD = [
    ("Lib", "Thing", PUBLIC, "System.Object",
     [("Make", STATIC), ("get_Size", METHOD), ("Hide", PRIVATE)], None),
    ("Lib", "Child", PUBLIC, "Thing", [], None),
    ("Lib", "Foreign", PUBLIC, "Other.Base", [], None),
    ("Lib", "Box`1", PUBLIC, "System.Object", [("Of", STATIC)], None),
    ("Lib", "Gone", PUBLIC, "System.Object", [("Run", STATIC)], None),
    ("Lib", "GoneAttribute", PUBLIC, "System.Attribute", [], None),
    ("Lib", "Secret", INTERNAL, "System.Object", [("Run", STATIC)], None),
    ("Lib", "IThing", INTERFACE, None, [("Do", METHOD)], None),
    ("", "Part", NESTED, "System.Object", [("Run", STATIC)], "Thing"),
    ("", "Hidden", 3, "System.Object", [], "Thing"),
]  # fmt: skip
NEW = [
    ("Lib", "Thing", PUBLIC, "System.Object", [("get_Size", METHOD)], None),
    *OLD[1:4],
    *OLD[6:8],
    ("Lib", "Moved", INTERNAL, "System.Object", [], None),
]


@pytest.mark.parametrize(
    ("owner", "member", "expected"),
    [
        ("Lib.Thing", None, "e"), ("Lib.Thing", "Make", "e"), ("Lib.Thing", "Size", "e"),
        ("Lib.Thing", "get_Size", "e"), ("Lib.Thing", "Hide", "u"), ("Lib.Thing", "Nope", "m"),
        ("Lib.Thing", "Part", "e"), ("Lib.Thing", "Hidden", "u"), ("Lib.Thing", "Equals", "u"),
        ("Lib.Thing.Part", None, "e"), ("Lib.Thing.Part", "Run", "e"),
        ("Lib.Thing.Hidden", None, "u"), ("Lib.Child", "Make", "e"), ("Lib.Child", "Nope", "m"),
        ("Lib.Foreign", "Nope", "u"), ("Lib.Box<>", None, "e"), ("Lib.Box<>", "Of", "e"),
        ("Lib.Box", None, "m"), ("Lib.Box<,>", None, "m"), ("Lib.Secret", None, "u"),
        ("Lib.IThing", "Do", "e"), ("Lib.Nope", None, "m"), ("System.Nope", None, "u"),
        ("Lib.Away", None, "u"),
    ],
)  # fmt: skip
def test_package(owner, member, expected):
    package = NugetPackage([assembly(OLD, ["Lib.Away"])])
    assert package.complete
    assert package.state(Name(owner, member)).value[0] == expected


def test_each_framework_counts():
    first, second = assembly(OLD[:2]), assembly([("Lib", "Only", PUBLIC, None, [], None)])
    package = NugetPackage([first, second])
    assert package.state(Name("Lib.Thing")) is State.EXISTS
    assert package.state(Name("Lib.Only")) is State.EXISTS


def test_what_cannot_be_read_is_not_missing():
    good = assembly(OLD)
    for broken in (None, b"", b"MZ", b"junk" * 100, good[:300], good[:700]):
        package = NugetPackage([good, broken])
        assert package.state(Name("Lib.Nope")) is State.UNKNOWN
        assert package.state(Name("Lib.Thing")) is State.EXISTS
    for position in range(0x3C, len(good)):
        damaged = good[:position] + b"\xff" + good[position + 1 :]
        try:
            read_assembly(damaged)
        except ValueError:
            continue


def test_display():
    assert [display(n) for n in ("A", "A`1", "A`3", "A`x", "A`0")] == [
        "A", "A<>", "A<,,>", "A`x", "A`0",
    ]  # fmt: skip


# -- versions ------------------------------------------------------------------


def test_versions():
    order = [
        "1.0.0-alpha",
        "1.0.0-alpha.2",
        "1.0.0-alpha.10",
        "1.0.0-beta",
        "1.0.0",
        "1.0.0.1",
        "1.2",
    ]
    assert sorted(map(NugetVersion.parse, reversed(order))) == list(map(NugetVersion.parse, order))
    assert NugetVersion.parse("1.0") == NugetVersion.parse("1.0.0.0+abc")
    assert str(NugetVersion.parse("1.0.0+abc")) == "1.0.0"
    assert str(lowest("[1.2, 2.0)")) == str(lowest("[1.2]")) == str(lowest(" 1.2 ")) == "1.2"
    for text in ("1.*", "*", "(1.0,)", "(,1.0]", "", "x"):
        with pytest.raises(ValueError):
            lowest(text)


# -- reading code ----------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "// don't {",
        "/* class X { ' */",
        'var a = "}\\"{";',
        'var a = @"}""\\";',
        'var a = $"{b["}"]} {{ {(c ? "{" : "}")}";',
        'var a = $@"{b} ""} {{";',
        'var a = $"{$"{x}"}";',
        'var a = """\n  "} {\n  """;',
        'var a = $$"""\n {{b}} } "\n""";',
        'var a = @"""{"" }";',
        'var a = $@"""{b}"" }}";',
        'var a = $"{@"""{"}";',
        "var a = '{'; var b = '\\''; var c = '\\u0041';",
        "#if A\nvoid F() {\n#else\nvoid G() {\n#endif\n}",
        "#region don't {\n#endregion",
        '#pragma warning disable "\n',
    ],
)
def test_types_after_difficult_code(tmp_path, code):
    path = tmp_path / "a.cs"
    path.write_text(f"{code}\nclass Real {{ }}\n", encoding="utf-8")
    assert "Real" in read_file(path).types


@pytest.mark.parametrize(
    "piece",
    [
        "class a<",
        "namespace a.",
        "a.",
        "a::",
        "delegate a",
        "a is (",
        "(a",
        "a<",
        '$"{',
        "[",
        "/*",
        "#if A\n",
        "a.",
        "new T {",
        '"""',
        '@"',
        "''",
    ],
)
def test_strange_files_do_not_take_forever(piece, tmp_path):
    path = tmp_path / "a.cs"
    path.write_text(piece * 20_000, encoding="utf-8")
    with contextlib.suppress(OSError):
        read_file(path)
    assert tokenize("class A {").reliable is False


# -- whole projects ----------------------------------------------------------------

PROJECT = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><ImplicitUsings>enable</ImplicitUsings>{properties}</PropertyGroup>
  <ItemGroup><PackageReference Include="Lib" Version="{version}" />{items}</ItemGroup>
</Project>"""


class FakeRegistry(NugetRegistry):
    def __init__(self):
        super().__init__("https://nuget.example/index.json")
        self.known = {
            "lib": {"1.0.0": OLD, "1.1.0": OLD, "1.2.0": NEW, "2.0.0": [], "1.3.0-beta": []}
        }

    def versions(self, name):
        if name.lower() not in self.known:
            raise PackageIndexError("HTTP 404")
        return sorted(map(NugetVersion.parse, self.known[name.lower()]))

    def _is_listed(self, name, version):
        return True

    def package(self, name, version):
        return NugetPackage([assembly(self.known[name.lower()][str(version)])])


@pytest.fixture
def project(tmp_path):
    def write(code, version="1.0.0", properties="", items="", using="using Lib;", **files):
        text = PROJECT.format(version=version, properties=properties, items=items)
        (tmp_path / "App.csproj").write_text(text, encoding="utf-8")
        (tmp_path / "a.cs").write_text(f"{using}\nnamespace App;\n{code}", encoding="utf-8")
        for name, content in files.items():
            (tmp_path / f"{name}.cs").write_text(content, encoding="utf-8")
        return tmp_path

    return write


def found(root):
    result = check(load_project(root), FakeRegistry())
    assert not result.failed and not result.unparsed
    assert all(f.kind == "removed" and str(f.boundary) == "1.2.0" for f in result.findings)
    return [str(f.symbol) for f in result.findings]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("class A { object F() => new Gone(); }", "Lib.Gone"),
        ("class A { object F() => new Lib.Gone(); }", "Lib.Gone"),
        ("class A { object F() => new global::Lib.Gone(); }", "Lib.Gone"),
        ("class A { void F() { Gone.Run(); } }", "Lib.Gone"),
        ("class A { void F() { Lib.Gone.Run(); } }", "Lib.Gone"),
        ("class A { void F() { Thing.Make(); } }", "Lib.Thing.Make"),
        ("class A { void F() { Child.Make(); } }", "Lib.Child.Make"),
        ("class A : Gone { }", "Lib.Gone"),
        ("class A<T>(int x) : Child(x), Box<Gone> where T : class { }", "Lib.Gone"),
        ("class A { private readonly Gone g; }", "Lib.Gone"),
        ("class A { public Gone? G { get; } }", "Lib.Gone"),
        ("class A { void F(int a, Gone[] g) { } }", "Lib.Gone"),
        ("class A { List<Dictionary<int, Gone>> g; }", "Lib.Gone"),
        ("class A { void F() { Call<Gone>(); } }", "Lib.Gone"),
        ("class A { Type T = typeof(Gone); }", "Lib.Gone"),
        ("class A { void F() { try { } catch (Gone) { } } }", "Lib.Gone"),
        ("class A { void F(object o) { var g = o as Gone; } }", "Lib.Gone"),
        ("[Gone] class A { }", "Lib.GoneAttribute"),
        ("class A { [Other, Gone(1)] void F() { } }", "Lib.GoneAttribute"),
        ("class A { object F() => new Thing.Part(); }", "Lib.Thing.Part"),
        ("class A { bool F(object o) => o is Gone; }", "Lib.Gone"),
        ("class A { bool F(object o) => o is not Gone; }", "Lib.Gone"),
        ("class A { bool F(object o) => o is Gone g && g != null; }", "Lib.Gone"),
        ("class A { object F(object o) => (Gone)o; }", "Lib.Gone"),
        ("class A { object F(object o) => ((Gone[])o).Length; }", "Lib.Gone"),
        ("class A { delegate Gone F(int x); }", "Lib.Gone"),
        ("class A { G F<G>(G x) => Call<Gone>(x); }", "Lib.Gone"),
    ],
)
def test_what_an_upgrade_removes(project, code, expected):
    assert found(project(code)) == [expected]


@pytest.mark.parametrize(
    "code",
    [
        "class A { object F() => new Thing(); }",
        "class A { void F(object x) { x.Gone(); x.Gone.Run(); } }",
        "class A { int Gone; void F() { Gone.Run(); } }",
        "class A { string Gone { get; } void F() { Gone.Run(); } }",
        "class A { void F() { var Gone = 1; Gone.Run(); } }",
        "class A { void F() { foreach (var Gone in x) Gone.Run(); } }",
        "class Gone { } class A : Gone { }",
        "class A<Gone> { Gone g; }",
        '// new Gone()\nclass A { string s = "new Gone()"; string t = $"{1} Gone.Run()"; }',
        "class A { void F() { new Gone(); // depfloor: ignore\n } }",
        "class A {\n#if OLD\nobject F() => new Gone();\n#endif\n}",
        "class A { bool F(int Gone, int b) => a < Gone && b > (1); }",
        "class A { int[] F() => new[] { Gone }; }",
        "delegate void Gone(int x); class A { Gone g; }",
        "delegate List<int> Gone<T>(T x); class A { Gone g; }",
        "delegate (int, int) Gone(); class A { Gone g; }",
        "class A { void F<Gone>(Gone x) { } }",
        "class A { List<Gone> F<Gone>(Gone x) { } }",
        "class A { (int, Gone) F<Gone>(Gone x) { } }",
        "class A { int[] F<Gone>(Gone x) where Gone : new() { } }",
        "class GoneAttribute { } [Gone] class A { }",
        "class A { void F() { if (Gone) x(); while (Gone) return; } }",
        "class A { const int Gone = 1; bool F(object o) => o is not Gone; }",
        "class A { void F() { Call((Gone, b) => Gone.Run()); } }",
        "class A { void F() { var (a, Gone) = x; Gone.Run(); } }",
        "class A { void F() { if (x is Other Gone) Gone.Run(); } }",
        "class A { void F() { switch (x) { case Other Gone: Gone.Run(); break; } } }",
        "class A { object F() => from Gone in x select Gone.Run(); }",
        "record A(Other Gone) { object F() => Gone.Run(); }",
        "class A { object F(int[] a) { a[Gone] = 1; return a[0][Gone]; } }",
    ],
)
def test_no_false_alarms(project, code):
    assert found(project(code)) == []


def test_other_ways_to_import(project):
    code = "class A { object F() => new Gone(); }"
    assert found(project(code, using="")) == []
    assert found(project(code, using="", B="global using Lib;")) == ["Lib.Gone"]
    assert found(project(code, using="", items='<Using Include="Lib" />')) == ["Lib.Gone"]
    assert found(project("class A { G g; }", using="using G = Lib.Gone;")) == ["Lib.Gone"]
    assert found(project("class A { }", using="using static Lib.Gone;")) == ["Lib.Gone"]


def test_a_type_that_moved_to_another_imported_namespace(project):
    fake = FakeRegistry()
    fake.known["lib"]["1.2.0"] = [("Lib.New", "Gone", PUBLIC, None, [], None)]
    code = "class A { Gone g; }"
    for using, count in (("using Lib;", 1), ("using Lib; using Lib.New;", 0)):
        assert len(check(load_project(project(code, using=using)), fake).findings) == count


def test_a_type_that_moved_to_a_dependency(project, monkeypatch):
    fake = FakeRegistry()
    newest = NugetPackage([assembly(NEW)], lambda name: name == "Lib.Abstractions.Gone")
    package = fake.package
    monkeypatch.setattr(
        fake, "package", lambda n, v: newest if str(v) == "1.2.0" else package(n, v)
    )
    code = "class A { Gone g; }"
    for using, count in (("using Lib;", 1), ("using Lib; using Lib.Abstractions;", 0)):
        assert len(check(load_project(project(code, using=using)), fake).findings) == count


def test_a_type_that_moved_to_another_package_of_the_project(project):
    fake = FakeRegistry()
    fake.known["more"] = {"1.0.0": [], "1.1.0": [("Lib", "Gone", PUBLIC, None, [], None)]}
    more = '<PackageReference Include="More" Version="1.0.0" />'
    result = check(load_project(project("class A { Gone g; }", items=more)), fake)
    assert not result.findings


@pytest.mark.parametrize("target", ["System.Collections.Generic.List<int>", "(int, int)", "int[]"])
def test_an_alias_of_something_else(project, target):
    assert found(project("class A { Gone g; }", using=f"using Lib; using Gone = {target};")) == []


@pytest.mark.parametrize("folder", ["Test", "Packages", "sub"])
def test_types_declared_in_files_that_are_not_checked(project, folder):
    root = project("class A { Gone g; }", properties="<DepfloorExclude>sub</DepfloorExclude>")
    (root / folder).mkdir()
    for text in ("class Gone { }", 'class Gone { string s = "unreadable; }'):
        (root / folder / "b.cs").write_text(text, encoding="utf-8")
        assert found(root) == []


def test_types_declared_in_linked_files(project, tmp_path):
    shared = tmp_path / "shared" / "deep"
    shared.mkdir(parents=True)
    (shared / "b.cs").write_text("namespace X { public class Gone { } }", encoding="utf-8")
    root = project("class A { Gone g; }")
    (root / "app").mkdir()
    for name in ("App.csproj", "a.cs"):
        (root / name).rename(root / "app" / name)
    root /= "app"
    assert found(root) == ["Lib.Gone"]
    file = root / "App.csproj"
    link = '<ItemGroup><Compile Include="..\\shared\\**\\*.cs" /></ItemGroup></Project>'
    file.write_text(file.read_text().replace("</Project>", link))
    assert found(root) == []


def test_values_of_other_files(project):
    code = "class A { void F() { Gone.Run(); } }"
    assert found(project(code, B="class B { private int Gone; }")) == ["Lib.Gone"]
    assert found(project(code, B="class B { protected int Gone; }")) == []
    assert found(project(code, B="partial class A { int Gone; }")) == []


def test_usings_under_if(project):
    code = "class A { Gone g; }"
    assert found(project(code, using="#if X\nusing Lib;\n#endif")) == []
    assert found(project(code, using="#if X\nusing Lib;\n#endif\nusing Lib;")) == ["Lib.Gone"]
    using = "using Lib;\n#if X\nusing Other;\n#endif"
    assert found(project(code, using=using)) == ["Lib.Gone"]
    assert found(project(code, using="", B="#if X\nglobal using Lib;\n#endif")) == []
    assert found(project("class A { G g; }", using="#if X\nusing G = Lib.Gone;\n#endif")) == []


def test_usings_in_a_namespace_come_first(project):
    root = project("", using="")
    for inner, expected in (("Lib", ["Lib.Gone"]), ("Unknown", [])):
        text = f"using Lib; namespace X {{ using {inner}; class A {{ Gone g; }} }}"
        (root / "a.cs").write_text(text, encoding="utf-8")
        assert found(root) == expected


def test_ranges(project):
    def offered(version):
        dependency = PinnedDependency("Lib", version)
        return [str(v) for v in FakeRegistry().upgrades(dependency)]

    assert offered("[1.0.0]") == ["1.0.0"]
    assert offered("[1.0.0,1.2.0)") == ["1.0.0", "1.1.0"]
    assert offered("[1.0.0, 1.2.0]") == offered("1.0.0") == ["1.0.0", "1.1.0", "1.2.0"]
    assert offered("[1.0.0, )") == offered("1.0.0")
    with pytest.raises(ValueError, match="picks"):
        offered("1.0.*")
    with pytest.raises(ValueError):
        offered("[1.0.0, x)")


@pytest.mark.parametrize(
    ("properties", "expected"),
    [
        ('<V>1</V><V Condition="a">2</V><V Condition="b">3</V>', None),
        ('<V Condition="a">1</V><V Condition="b">2</V><V Condition="c">3</V>', None),
        ("<V>1</V><V Condition=\"'$(V)' == ''\">2</V>", "1"),
        ("<V Condition=\"'$(V)' == ''\">2</V>", "2"),
        ("<V></V><V Condition=\"'$(V)' == ''\">2</V>", "2"),
        ("<V>1</V><V>2</V>", "2"),
        ('<V>1</V><V Condition="a">1</V>', "1"),
    ],
)
def test_properties(tmp_path, properties, expected):
    # The items come first here, but are only read after all properties.
    (tmp_path / "a.csproj").write_text(
        '<Project><ItemGroup><PackageReference Include="A" Version="$(V)" /></ItemGroup>'
        f"<PropertyGroup>{properties}</PropertyGroup></Project>"
    )
    versions, skipped = dependencies(tmp_path)
    assert (versions.get("A"), bool(skipped)) == (expected, expected is None)


@pytest.mark.parametrize(
    ("condition", "expected"),
    [("", "2"), ("Exists('b.props')", "2"), ("'$(X)' == 'a'", None), ("'$(V)' == ''", "1")],
)
def test_imports_with_a_condition(tmp_path, condition, expected):
    (tmp_path / "b.props").write_text("<Project><PropertyGroup><V>2</V></PropertyGroup></Project>")
    (tmp_path / "a.csproj").write_text(
        "<Project><PropertyGroup><V>1</V></PropertyGroup>"
        f'<Import Project="b.props" Condition="{condition}" />'
        '<ItemGroup><PackageReference Include="A" Version="$(V)" /></ItemGroup></Project>'
    )
    assert dependencies(tmp_path)[0].get("A") == expected


def test_many_usings_do_not_take_forever(project):
    using = "".join(f"using N{i};" for i in range(900)) + "using Lib;"
    names = "".join(f"Name{i} a{i}; Gone b{i};" for i in range(5000))
    root = project(f"class A {{ {names} }}", using=using)
    start = time.monotonic()
    assert found(root) == ["Lib.Gone"]
    assert time.monotonic() - start < 10


def quick(action, seconds=5.0):
    start = time.monotonic()
    result = action()
    assert time.monotonic() - start < seconds
    return result


def test_too_many_usings_are_left_alone(project):
    using = "".join(f"using N{i};" for i in range(30_000)) + "using Lib;"
    root = project("class A { Gone g; }", using=using)
    assert quick(lambda: found(root)) == []


@pytest.mark.parametrize(
    "text",
    [
        '$"{' + "/* " * 100_000,
        '$"{"' + '\\"' * 100_000,
        '$"{@"' + '""' * 100_000,
        '$"{' + '$"{' * 20 + "/* " * 100_000,
        "record A(" * 50_000 + ")" * 50_000,
        "delegate a " * 60_000,
        "(" * 60_000 + ")=>" * 60_000,
    ],
)
def test_what_never_ends_is_refused_quickly(tmp_path, text):
    path = tmp_path / "a.cs"
    path.write_text(f"class Known {{ }}\n{text}", encoding="utf-8")
    assert "Known" in quick(lambda: declared_types(path))


@pytest.mark.parametrize("text", ["delegate " * 40 + "a" * 300_000, "delegate a" + " " * 300_000])
def test_the_simple_reader_is_quick(tmp_path, text):
    path = tmp_path / "a.cs"
    path.write_text(f"class Known {{ }}\n{{ {text}", encoding="utf-8")
    assert "Known" in quick(lambda: declared_types(path))


def test_properties_that_grow(tmp_path):
    def write(properties):
        text = f"<Project><PropertyGroup>{properties}</PropertyGroup></Project>"
        (tmp_path / "a.csproj").write_text(text)

    many = "".join(f"<B{i}>$(A)</B{i}>" for i in range(1000))
    double = "".join(f"<A{i}>{f'$(A{i - 1})' * 100}</A{i}>" for i in range(1, 30))
    tracemalloc.start()
    try:
        write(f"<A>{'x' * 1_000_000}</A>{many}")
        load_project(tmp_path)
        write(f"<A0>{'x' * 1000}</A0>{double}")
        load_project(tmp_path)
        write(f"<A>{'x' * 40_000}</A>{many}")
        with pytest.raises(ProjectError, match="too long"):
            load_project(tmp_path)
        assert tracemalloc.get_traced_memory()[1] < 100_000_000
    finally:
        tracemalloc.stop()


def test_large_and_deep_project_files(tmp_path, monkeypatch):
    file = tmp_path / "a.csproj"
    file.write_text(f"<Project><!--{'x' * 2_100_000}--></Project>")
    with pytest.raises(ProjectError, match="larger"):
        load_project(tmp_path)

    def nested(inside):
        return "<Project>" + "<ImportGroup>" * 190 + inside + "</ImportGroup>" * 190 + "</Project>"

    for i in range(8):
        (tmp_path / f"{i}.props").write_text(nested(f'<Import Project="{i + 1}.props" />'))
    file.write_text('<Project><Import Project="0.props" /></Project>')
    assert load_project(tmp_path).dependencies == []
    file.write_text(nested('<Import Project="0.props" />'))
    with pytest.raises(ProjectError, match="deeply"):
        load_project(tmp_path)
    monkeypatch.setattr(project_module, "MAX_FILES", 5000)
    parts = "".join(f'<Import Project="b{i}.props" />' for i in range(9))
    for i in range(9):
        (tmp_path / f"b{i}.props").write_text(f"<Project><!--{'x' * 900}--></Project>")
    file.write_text(f"<Project>{parts}</Project>")
    assert load_project(tmp_path).dependencies == []


def test_too_many_patterns(tmp_path):
    items = '<Compile Remove="a*b*c" />' * 3000
    for text in (
        f"<ItemGroup>{items}</ItemGroup>",
        f"<PropertyGroup><DepfloorExclude>{'a*;' * 3000}</DepfloorExclude></PropertyGroup>",
    ):
        (tmp_path / "a.csproj").write_text(f"<Project>{text}</Project>")
        with pytest.raises(ProjectError, match="too many"):
            load_project(tmp_path)


def test_linked_folders_share_a_limit(tmp_path, monkeypatch):
    (tmp_path / "app").mkdir()
    (tmp_path / "shared").mkdir()
    for i in range(20):
        (tmp_path / "shared" / f"{i}.cs").write_text("")
    items = "".join(f'<Compile Include="../shared/**/*{"*" * i}.cs" />' for i in range(1000))
    file = tmp_path / "app" / "a.csproj"
    file.write_text(f"<Project><ItemGroup>{items}</ItemGroup></Project>")
    assert len(load_project(file).related) == 20
    monkeypatch.setattr(project_module, "MAX_LINKED", 110)
    assert load_project(file).related == []


def link(path, target, folder=False):
    try:
        path.symlink_to(target, target_is_directory=folder)
    except OSError:
        pytest.skip("this account may not create links")


def test_links_out_of_the_project(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "b.cs").write_text("using Lib; class B { Gone g; }")
    (outside / "packages.config").write_text('<packages><package id="X" version="1" /></packages>')
    root = tmp_path / "app"
    root.mkdir()
    (root / "App.csproj").write_text(PROJECT.format(version="1.0.0", properties="", items=""))
    link(root / "x.cs", outside / "b.cs")
    link(root / "packages.config", outside / "packages.config")
    link(root / "dir", outside, folder=True)
    loaded = load_project(root)
    assert loaded.sources == []
    assert [d.name for d in loaded.dependencies] == ["Lib"]
    for source in ("dir", "x.cs", "../outside"):
        text = f"<DepfloorSource>{source}</DepfloorSource>"
        (root / "App.csproj").write_text(PROJECT.format(version="1", properties=text, items=""))
        with pytest.raises(ProjectError, match="in the project"):
            load_project(root)
    named = '<Compile Include="../outside/b.cs" />'
    (root / "App.csproj").write_text(PROJECT.format(version="1.0.0", properties="", items=named))
    assert [p.name for p in load_project(root).sources] == ["b.cs"]
    (root / "App.csproj").unlink()
    link(root / "App.csproj", outside / "packages.config")
    with pytest.raises(ProjectError, match="link"):
        load_project(root)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has junctions")
def test_junctions_out_of_the_project(project, tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "b.cs").write_text("using Lib; class B { Gone g; }")
    root = tmp_path / "app"
    root.mkdir()
    command = ["cmd", "/c", "mklink", "/J", str(root / "dir"), str(tmp_path / "outside")]
    subprocess.run(command, check=True, capture_output=True)
    (root / "a.csproj").write_text("<Project />")
    assert load_project(root).sources == []
    setting = "<PropertyGroup><DepfloorSource>dir</DepfloorSource></PropertyGroup>"
    (root / "a.csproj").write_text(f"<Project>{setting}</Project>")
    with pytest.raises(ProjectError, match="in the project"):
        load_project(root)


@pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="there are no such devices")
def test_links_to_devices(project):
    root = project("class A { Gone g; }", items='<Compile Include="z.cs" />')
    link(root / "z.cs", "/dev/zero")
    link(root / "y.cs", "/dev/zero")
    link(root / "Directory.Build.props", "/dev/zero")
    assert found(root) == ["Lib.Gone"]
    with pytest.raises(OSError, match="regular"):
        read_file(root / "z.cs")


def test_links_are_looked_at_before_they_are_followed(tmp_path, monkeypatch):
    targets = {"a": r"\\\\host\\share\\x", "b": "c", "c": "b", "d": "e", "e": "real/f"}
    looked = []

    def is_link(path):
        looked.append(path)
        return path.parent == tmp_path and path.name in targets

    monkeypatch.setattr(os.path, "islink", is_link)
    monkeypatch.setattr(os.path, "isjunction", lambda path: False)
    monkeypatch.setattr(os, "readlink", lambda path: targets[path.name])
    for name in ("a", "a/b", "b"):
        assert project_module._real(tmp_path / name) is None
    assert project_module._real(tmp_path / "d" / "g") == tmp_path / "real" / "f" / "g"
    assert not any("host" in str(path) for path in looked)


UNSAFE = [
    "\\\\host\\share\\x", "//host/share/x", "\\/host/share/x", "/\\host\\x", "$(Two)host/share/x",
    "$(One)$(One)host\\share\\x", "\\\\?\\UNC\\host\\share\\x", "\\\\.\\pipe\\x",
    "\\??\\UNC\\host\\x",
    " \\\\host\\share\\x", "NUL", "sub/con", "a/COM1.b", "file:stream",
]  # fmt: skip


@pytest.mark.parametrize("path", UNSAFE)
def test_paths_that_must_not_be_opened(tmp_path, monkeypatch, path):
    names = [f"{path}{end}" for end in ("", ".props", ".cs", ".csproj", "/**/*.cs", "/*.cs")]
    items = "".join(
        f'<Import Project="{n}" /><ItemGroup><Compile Include="{n}" />'
        f'<ProjectReference Include="{n}" /></ItemGroup>'
        for n in names
    )
    two = "<PropertyGroup><One>\\</One><Two>//</Two>{}</PropertyGroup>"
    file = tmp_path / "a.csproj"
    looked = []
    for name in ("stat", "lstat", "scandir", "listdir", "open"):
        original = getattr(os, name)

        def spy(target=".", *args, _original=original, **more):
            looked.append(str(target))
            return _original(target, *args, **more)

        monkeypatch.setattr(os, name, spy)
    for name in ("exists", "isfile", "isdir"):
        original = getattr(os.path, name)

        def spy_path(target, _original=original):
            looked.append(str(target))
            return _original(target)

        monkeypatch.setattr(os.path, name, spy_path)
    file.write_text(f"<Project>{two.format('')}{items}</Project>")
    load_project(tmp_path)
    file.write_text(f"<Project>{two.format(f'<DepfloorSource>{path}</DepfloorSource>')}</Project>")
    with pytest.raises(ProjectError):
        load_project(tmp_path)
    assert looked
    words = ("host", "pipe", "nul", "con", "com1.b", "stream")
    names = [part.lower() for p in looked for part in p.replace("\\", "/").split("/")]
    assert not [n for n in names if n.startswith(words) and n != "config"]


def test_the_namespace_of_the_project_counts(project):
    root = project("", using="")
    (root / "a.cs").write_text("namespace Lib.More { class A { Gone g; } }", encoding="utf-8")
    assert found(root) == ["Lib.Gone"]


def test_settings_of_an_object(project, monkeypatch):
    without = [("Lib", "Thing", PUBLIC, "System.Object", [], None)]
    code = "class A { object F() => new Thing { Size = 1, Other = { Size = 2 } }; }"
    root = project(code)
    fake = FakeRegistry()
    fake.known["lib"]["1.2.0"] = without
    result = check(load_project(root), fake)
    assert [str(f.symbol) for f in result.findings] == ["Lib.Thing.Size"]


def test_only_the_same_major_version(project):
    result = check(load_project(project("class A { Gone g; }")), FakeRegistry())
    assert [(n, str(a), str(b)) for n, a, b in result.checked] == [("Lib", "1.0.0", "1.2.0")]
    assert found(project("class A { Gone g; }", version="[1.0,2.0)")) == ["Lib.Gone"]
    result = check(load_project(project("", version="1.*")), FakeRegistry())
    assert [name for name, _ in result.skipped] == ["Lib"]


def test_settings(project):
    code = "class A { Gone g; }"
    assert found(project(code, properties="<DepfloorIgnore>lib</DepfloorIgnore>")) == []
    assert found(project(code, properties="<DepfloorIgnore>Lib.Gone</DepfloorIgnore>")) == []
    assert found(project(code, properties="<DepfloorExclude>a.cs;b</DepfloorExclude>")) == []
    assert found(project(code, items='<Compile Remove="**\\a.cs" />')) == []
    with pytest.raises(ProjectError):
        load_project(project(code, properties="<DepfloorSource>nope</DepfloorSource>"))


def dependencies(root):
    loaded = load_project(root)
    return {d.name: d.version for d in loaded.dependencies}, [n for n, _ in loaded.skipped]


def test_where_versions_come_from(tmp_path):
    folder = tmp_path / "src" / "app"
    folder.mkdir(parents=True)
    (tmp_path / "Directory.Packages.props").write_text(
        '<Project><ItemGroup><PackageVersion Include="A" Version="$(AVersion)" />'
        '<PackageVersion Include="B" Version="2.0" /></ItemGroup></Project>'
    )
    (tmp_path / "Directory.Build.props").write_text(
        "<Project><PropertyGroup><AVersion>1.5</AVersion></PropertyGroup>"
        '<ItemGroup><PackageReference Include="E" Version="5.0" /></ItemGroup></Project>'
    )
    (folder / "x.csproj").write_text(
        '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003"><ItemGroup>'
        '<PackageReference Include="A" /><PackageReference Include="B" VersionOverride="2.1" />'
        '<PackageReference Include="C"><Version>3.0</Version></PackageReference>'
        '<PackageReference Include="D" /><PackageReference Include="F" Version="$(No)" />'
        '<PackageReference Include="G" Version="1.0" Condition="a" />'
        '<PackageReference Include="G" Version="2.0" Condition="b" />'
        "</ItemGroup></Project>"
    )
    (folder / "packages.config").write_text('<packages><package id="H" version="8.0" /></packages>')
    versions, skipped = dependencies(folder)
    assert versions == {"A": "1.5", "B": "2.1", "C": "3.0", "E": "5.0", "H": "8.0"}
    assert sorted(skipped) == ["D", "F", "G"]


def test_which_file(tmp_path):
    with pytest.raises(ProjectError, match="each project"):
        load_project(tmp_path)
    for name in "ab":
        (tmp_path / f"{name}.csproj").write_text("<Project />")
    with pytest.raises(ProjectError, match="several"):
        load_project(tmp_path)
    assert load_project(tmp_path / "a.csproj").root == tmp_path


@pytest.mark.parametrize(
    "text",
    [
        "<!DOCTYPE a [<!ENTITY b 'c'>]><a>&b;</a>",
        "<!DOCTYPE a SYSTEM 'file:///x'><a/>",
        "<a>",
        "",
        "<a>" * 500,
    ],
)
def test_strange_xml(text):
    with pytest.raises(ValueError):
        read_xml(text.encode())
    with pytest.raises(ValueError):
        read_xml(text.encode("utf-16"))


# -- downloads -----------------------------------------------------------------------


def nupkg(files) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as handle:
        for name, content in files.items():
            handle.writestr(name, content)
    return data.getvalue()


SPEC = (
    "<package><metadata><dependencies>"
    '<dependency id="{}" version="1.0" />'
    "</dependencies></metadata></package>"
)


def test_registry(monkeypatch, tmp_path):
    base = "https://nuget.example"
    resources = [
        {"@id": f"{base}/flat", "@type": "PackageBaseAddress/3.0.0"},
        {"@id": f"{base}/reg/", "@type": "RegistrationsBaseUrl/3.6.0"},
    ]
    library = nupkg(
        {
            "Lib.nuspec": SPEC.format("Dep"),
            "lib/net8.0/Lib.dll": assembly(NEW),
            "lib/net8.0/de/Lib.resources.dll": b"x",
            "tools/x.dll": b"x",
        }
    )
    moved = assembly([("Lib", "Gone", PUBLIC, None, [], None)])
    answers = {
        f"{base}/index.json": json.dumps({"resources": resources}).encode(),
        f"{base}/flat/lib/index.json": b'{"versions": ["0.9", "1.0.0", "1.1.0", "1.2.0", "junk"]}',
        f"{base}/flat/dep/index.json": b'{"versions": ["1.0.0"]}',
        f"{base}/reg/lib/1.2.0.json": b'{"listed": false}',
        f"{base}/reg/lib/1.1.0.json": b'{"listed": true}',
        f"{base}/flat/lib/1.1.0/lib.1.1.0.nupkg": library,
        f"{base}/flat/dep/1.0.0/dep.1.0.0.nupkg": nupkg({"lib/net8.0/Dep.dll": moved}),
    }

    def get(url, limit, headers=None):
        if url not in answers:
            raise PackageIndexError(f"HTTP 404 for {url}")
        return answers[url], {}, url

    monkeypatch.setattr(registry_module, "get", get)
    registry = NugetRegistry(f"{base}/index.json", tmp_path)
    versions = registry.upgrades(PinnedDependency("Lib", "1.0"))
    assert [str(v) for v in versions] == ["1.0.0", "1.1.0"]
    package = registry.package("Lib", versions[-1])
    assert package.complete
    assert package.state(Name("Lib.Gone")) is State.UNKNOWN  # It is in the dependency now.
    assert package.state(Name("Lib.GoneAttribute")) is State.MISSING
    with pytest.raises(ValueError):
        registry.upgrades(PinnedDependency("Lib", "9.0"))
    for name in ("", "../x", "a/b", "a..b", "a?b"):
        with pytest.raises(PackageIndexError):
            registry.versions(name)


@pytest.mark.parametrize(
    ("types", "forwards", "expected"),
    [
        ([("Lib", "Thing", PUBLIC, "System.Object", [], None)], [], State.MISSING),
        ([("Lib", "Thing", PUBLIC, "Other.Base", [], None)], [], State.UNKNOWN),
        ([("Lib", "Thing", INTERNAL, "System.Object", [], None)], [], State.UNKNOWN),
        ([], ["Lib.Thing"], State.UNKNOWN),
        (
            [
                ("Lib", "Base", PUBLIC, "System.Object", [], None),
                ("Lib", "Thing", PUBLIC, "Base", [], None),
                ("", "Part", NESTED, "System.Object", [], "Base"),
            ],
            [],
            State.EXISTS,
        ),
    ],
)
def test_a_nested_type_that_moved(types, forwards, expected):
    package = NugetPackage([assembly(types, forwards)])
    assert package.state(Name("Lib.Thing.Part")) is expected
    deeper = State.MISSING if expected is State.MISSING else State.UNKNOWN
    assert package.state(Name("Lib.Thing.Part.More")) in (deeper, State.MISSING)


def test_members_in_extension_blocks():
    types = [
        ("Lib", "Thing", PUBLIC, "System.Object", [], None),
        ("Lib", "Extensions", PUBLIC, "System.Object", [], None),
        ("", "<G>$0123", NESTED, "System.Object", [("Make", STATIC), ("get_Size", METHOD)],
         "Extensions"),
    ]  # fmt: skip
    package = NugetPackage([assembly(types)])
    states = [package.state(Name("Lib.Thing", m)) for m in ("Make", "Size", "Nope")]
    assert states == [State.UNKNOWN, State.UNKNOWN, State.MISSING]


def test_damaged_tables_are_refused(monkeypatch):
    data = bytearray(assembly(OLD))
    # The second type: its fields begin at 1, its methods at 4.
    end = struct.pack("<HH", 1, 4)
    at = next(i for i in range(len(data)) if data[i : i + 4] == end and data[i - 10] == PUBLIC) + 2
    struct.pack_into("<H", data, at, 9)
    with pytest.raises(ValueError, match="share"):
        read_assembly(bytes(data))
    monkeypatch.setattr(metadata_module, "MAX_TEXT", 50)
    with pytest.raises(ValueError, match="long"):
        read_assembly(assembly(OLD))
    monkeypatch.setattr(metadata_module, "MAX_TYPES", 3)
    with pytest.raises(ValueError, match="many"):
        read_assembly(assembly(OLD))


def test_a_large_assembly_takes_little_memory(monkeypatch):
    members = [("Make", STATIC)] * 60_000
    data = assembly([("Lib", "Thing", PUBLIC, None, members, None)])
    tracemalloc.start()
    try:
        package = NugetPackage([data])
        assert tracemalloc.get_traced_memory()[1] < 2 * len(data)
    finally:
        tracemalloc.stop()
    assert package.state(Name("Lib.Thing", "Make")) is State.EXISTS
    monkeypatch.setattr(metadata_module, "MAX_ROWS", 1000)
    with pytest.raises(ValueError, match="too many"):
        read_assembly(data)


def test_the_size_of_a_package(monkeypatch):
    many = [("Lib", f"Type{i}", PUBLIC, None, [(f"Member{i}", STATIC)], None) for i in range(3000)]
    data = assembly(many)
    tracemalloc.start()
    try:
        package = NugetPackage([data])
        used = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert used / 3 < package.size < used * 3
    monkeypatch.setattr(package_module, "MAX_SIZE", 1000)
    package = NugetPackage([data])
    assert not package.complete
    assert package.size == 0
    assert package.state(Name("Lib.Type1")) is State.UNKNOWN


def test_what_a_registry_keeps(monkeypatch, tmp_path):
    archives = {n: nupkg({"lib/a.dll": assembly(OLD), "lib/b.txt": n}) for n in "abc"}
    registry = NugetRegistry("https://nuget.example/index.json", tmp_path)
    fetched = []
    monkeypatch.setattr(registry, "fetch", lambda n, v: fetched.append(n) or archives[n])
    version = NugetVersion.parse("1.0")
    size = registry.package("a", version).size
    assert size > 0
    monkeypatch.setattr(registry_module, "MAX_KEPT", 2 * size)
    for name in "abacab":
        assert registry.package(name, version).declares("Lib.Thing")
    assert fetched == ["a", "b", "c", "b"]


def test_the_cache_depends_on_the_registry(monkeypatch, tmp_path):
    stored = []
    monkeypatch.setattr(registry_module, "get", lambda *_: (b"PK", {}, ""))
    monkeypatch.setattr(registry_module, "store", lambda path, data: stored.append(path))
    for url in ("https://a.example", "https://b.example"):
        registry = NugetRegistry(url, tmp_path)
        registry._services = "https://same.example/", ""
        registry.fetch("Lib", NugetVersion.parse("1.0"))
    assert len(set(stored)) == 2


@pytest.mark.parametrize("inline", [False, True])
def test_hashes(monkeypatch, tmp_path, inline):
    base = registry_module.DEFAULT_REGISTRY.removesuffix("/index.json")
    good = nupkg({"lib/a.dll": assembly(OLD)})
    entry = {
        "packageHash": base64.b64encode(hashlib.sha512(good).digest()).decode(),
        "packageHashAlgorithm": "SHA512",
    }
    answers = {
        f"{base}/flat/lib/1.0.0/lib.1.0.0.nupkg": good,
        f"{base}/reg/lib/1.0.0.json": {"catalogEntry": entry if inline else f"{base}/entry"},
        f"{base}/entry": entry,
    }
    asked = []

    def get(url, *_):
        asked.append(url)
        if url not in answers:
            raise PackageIndexError(f"HTTP 404 for {url}")
        body = answers[url]
        return body if isinstance(body, bytes) else json.dumps(body).encode(), {}, url

    monkeypatch.setattr(registry_module, "get", get)
    version = NugetVersion.parse("1.0")

    def fetch(url=registry_module.DEFAULT_REGISTRY, listed=f"{base}/reg/"):
        registry = NugetRegistry(url, tmp_path)
        registry._services = f"{base}/flat/", listed
        return registry.fetch("Lib", version)

    assert fetch() == good
    asked.clear()
    assert fetch() == good and not asked
    cached = next((tmp_path / "nuget-verified").iterdir())
    cached.write_bytes(cached.read_bytes()[:-1] + b"x")
    assert fetch() == good and asked
    cached.unlink()
    answers[f"{base}/flat/lib/1.0.0/lib.1.0.0.nupkg"] = nupkg({"lib/a.dll": assembly(NEW)})
    for url in (registry_module.DEFAULT_REGISTRY, "https://other.example/index.json"):
        with pytest.raises(PackageIndexError, match="hash mismatch"):
            fetch(url)
    # Another feed need not publish hashes, but NuGet does. What is strange is refused.
    for wrong in ({"packageHash": 1}, {"packageHash": "x", "packageHashAlgorithm": "MD5"}):
        answers[f"{base}/entry"] = answers[f"{base}/reg/lib/1.0.0.json"] = {
            "catalogEntry": wrong
        } | wrong
        with pytest.raises(PackageIndexError, match="not published"):
            fetch("https://other.example/index.json")
    for missing in ({}, [], {"catalogEntry": {}}, {"catalogEntry": f"{base}/gone"}, None):
        answers[f"{base}/reg/lib/1.0.0.json"] = missing
        if missing is None:
            del answers[f"{base}/reg/lib/1.0.0.json"]
        with pytest.raises(PackageIndexError, match="cannot verify"):
            fetch()
        assert fetch("https://other.example/index.json")
        shutil.rmtree(tmp_path / "nuget-verified")
    with pytest.raises(PackageIndexError, match="cannot verify"):
        fetch(listed="")


def test_a_large_nuspec_is_refused(monkeypatch):
    data = nupkg({"a.nuspec": SPEC.format("x" * 2_000_000)})
    with pytest.raises(ArchiveError, match="nuspec"):
        read_nupkg(data)
    monkeypatch.setattr("depfloor.api.MAX_FILES", 3)
    with pytest.raises(ArchiveError, match="too many"):
        read_nupkg(nupkg({f"{i}.txt": "" for i in range(9)}))


def test_what_is_in_an_archive():
    spec = (
        '<package><metadata><dependencies><dependency id="System.Data.SqlClient" version="1" />'
        '<dependency id="NETStandard.Library" version="1" /></dependencies>{}</metadata></package>'
    )
    files = {"lib/a.dll": b"1", "lib/net8.0/b.exe": b"2", "lib/uap/c.winmd": b"3", "lib/d.xml": ""}
    found = read_nupkg(nupkg({"a.nuspec": spec.format(""), **files}))
    assert list(found.assemblies) == [b"1", b"2", b"3"]
    assert found.required == [("system.data.sqlclient", "1")]
    assert not found.framework
    shared = (
        '<frameworkReferences><group><frameworkReference name="X" /></group></frameworkReferences>'
    )
    assert read_nupkg(nupkg({"a.nuspec": spec.format(shared)})).framework
    package = NugetPackage([assembly(NEW)], framework=True)
    assert package.state(Name("Microsoft.Extensions.X")) is State.UNKNOWN
    assert package.state(Name("Lib.Gone")) is State.MISSING
    sql = NugetPackage([assembly(NEW)])
    assert sql.state(Name("Microsoft.SqlServer.Server.SqlMetaData")) is State.UNKNOWN


def test_broken_archives():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_LZMA) as handle:
        handle.writestr("lib/a.dll", b"x" * 1000)
    damaged = data.getvalue().replace(b"\x5d\x00\x00", b"\xff\xff\xff")
    for archive in (data.getvalue(), damaged):
        with pytest.raises(ArchiveError):
            read_nupkg(archive)
    for data in (b"", b"PK junk", nupkg({"a.nuspec": "<!DOCTYPE a><a/>"})):
        with pytest.raises(ArchiveError):
            read_nupkg(data)
