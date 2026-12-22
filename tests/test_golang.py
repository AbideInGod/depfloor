import base64
import hashlib
import io
import json
import time
import zipfile

import pytest

from depfloor import cli
from depfloor.api import ArchiveError, State
from depfloor.golang import registry as registry_module
from depfloor.golang.module import GoModule
from depfloor.golang.project import directives
from depfloor.golang.registry import GoRegistry, module_hash
from depfloor.golang.tokens import tokenize
from depfloor.golang.version import GoVersion
from depfloor.index import PackageIndexError
from depfloor.pinned import Name, PinnedDependency

SOURCE = """// Package lib does things. import "nothing"
//go:build linux
package lib

import "fmt"

/* func Hidden() {} */
const Single = 1
const (
	First, Second = iota, 2 // Comment
	Third
	long = "a" +
		"b"
	Fourth int = 'x'
)
var A, B int
var F = func() { type Inside struct{} }

type (
	Point struct {
		X, Y  int `json:"x"`
		*Embedded
		other.Thing
		fmt.Stringer
		Matrix [3]int
		Nested struct { Deep int }
	}
	Embedded struct{ E int }
)
type Alias = other.Point
type Generic[T any] struct { Value T }
type Grid [3]int
type Reader interface { Read() }
func Do[T any](a T) (r struct{ Q int }) { return }
func (p *Point) Method() { const Local = 1 }
func lower() {}
"""


def module(**files: str) -> GoModule:
    return GoModule(
        "ex.am/lib", {n.replace("__", "/") + ".go": t.encode() for n, t in files.items()}
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        *((n, "e") for n in ["Single", "First", "Second", "Third", "Fourth", "A", "B", "F"]),
        *((n, "e") for n in ["Point", "Embedded"]),
        *((n, "e") for n in ["Alias", "Do"]),
        *((n, "e") for n in ["Generic", "Grid", "Reader", "Point.X", "Point.Y", "Point.Embedded"]),
        *((n, "e") for n in ["Point.Thing", "Point.Stringer", "Point.Matrix", "Point.Nested"]),
        *((n, "e") for n in ("Generic.Value", "Embedded.E")),
        *((n, "m") for n in ["Hidden", "Inside", "Local", "Method", "Q", "Nope", "X"]),
        *((n, "m") for n in ["Embedded.X", "Generic.X"]),
        *((n, "u") for n in ("Alias.X", "Grid.X", "Point.E", "Point.Nope")),
    ],
)  # fmt: skip
def test_what_a_package_has(name, expected):
    assert module(a=SOURCE).state(Name("ex.am/lib", *name.split("."))).value[0] == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Base", "u"),
        ("*Base", "u"),
        ("a.Base", "u"),
        ("Base[int]", "u"),
        ('Base `json:"x"`', "u"),
        ("A int; Base", "u"),
        ("A, B int", "m"),
        ("A [3]int", "m"),
        ("A []Base", "m"),
        ("A struct { Base }", "m"),
        ("", "m"),
    ],
)
def test_embedded_structs(body, expected):
    found = module(a=f"package lib\ntype T struct {{ {body} }}")
    assert found.state(Name("ex.am/lib", "T", "Timeout")).value[0] == expected


def test_packages():
    found = module(
        sub__a="package other",
        sub__a_test="package other\nfunc Test() {}",
        sub__gen="//go:build ignore\n\npackage main\nfunc Gen() {}",
        cmd__m="package main",
    )
    assert found.called("ex.am/lib/sub") == "other"
    assert found.state(Name("ex.am/lib/sub")) is State.EXISTS
    assert found.state(Name("ex.am/lib/sub", "Test")) is State.MISSING
    assert found.state(Name("ex.am/lib/gone")) is State.MISSING
    assert found.state(Name("ex.am/library")) is State.MISSING


def test_a_package_may_have_become_a_module():
    asked = []

    def is_module(path):
        asked.append(path)
        return path == "ex.am/lib/new"

    found = GoModule("ex.am/lib", {"a.go": b"package lib"}, is_module)
    assert found.state(Name("ex.am/lib/new/deep")) is State.UNKNOWN
    assert asked == ["ex.am/lib/new/deep", "ex.am/lib/new"]


@pytest.mark.parametrize("text", ['var A = "x', "/* x", "func f( {", "var A = `x"])
def test_unreadable_files_leave_doubt(text):
    found = module(a="package lib\n" + text, b="package lib\nfunc Known() {}")
    assert found.state(Name("ex.am/lib", "Known")) is State.EXISTS
    assert found.state(Name("ex.am/lib", "Other")) is State.UNKNOWN
    assert GoModule("m", {"a.go": None}).state(Name("m", "A")) is State.UNKNOWN


@pytest.mark.parametrize(
    "piece", ["'", '"a', "/*", "*", "`", "{", "a.", "1e+", "\\", "type A struct{"]
)
def test_strange_files_do_not_take_forever(piece):
    tokenize(piece * 100_000)
    module(a="package lib\n" + piece * 20_000).state(Name("ex.am/lib", "A"))


# -- whole projects ----------------------------------------------------------

OLD = """package lib
func Gone() {}
func Stays() {}
type Options struct { Old, New int }
type Kept struct { A int }
"""
NEW = """package lib
func Stays() {}
func Added() {}
type Options struct { New int }
type Kept struct { A int }
"""


class FakeRegistry:
    versions = ("v1.0.0", "v1.1.0", "v1.2.0")

    def upgrades(self, dependency):
        if dependency.name != "ex.am/go-lib":
            raise ValueError("the module proxy does not have it")
        found = [GoVersion.parse(v) for v in self.versions]
        return [v for v in found if v >= GoVersion.parse(dependency.version)]

    def package(self, name, version):
        text = OLD if version < GoVersion.parse("v1.1.0") else NEW
        return GoModule(name, {"lib.go": text.encode(), "sub/s.go": b"package sub\nvar V int"})


@pytest.fixture
def project(tmp_path, monkeypatch):
    def write(code: str, declared: str = "v1.0.0", more: str = ""):
        (tmp_path / "go.mod").write_text(
            f"module ex.am/me\n\ngo 1.24\n\nrequire (\n\tex.am/go-lib {declared}\n)\n{more}"
        )
        (tmp_path / "cmd").mkdir(exist_ok=True)
        (tmp_path / "cmd" / "main.go").write_text("package main\n\n" + code)
        monkeypatch.setattr(cli, "GoRegistry", lambda url: FakeRegistry())
        return tmp_path

    return write


def found(root, capsys) -> list[str]:
    cli.main([str(root), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["failed"] == []
    return [f"{f['symbol']} {f['boundary_version']}" for f in data["findings"]]


LIB = 'import "ex.am/go-lib"\n'


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (LIB + "func main() { lib.Gone() }", "Gone"),
        ('import l "ex.am/go-lib"\nvar x = l.Gone', "Gone"),
        ('import (\n"fmt"\n\n\tl "ex.am/go-lib" // x\n)\nvar x = l.Gone', "Gone"),
        (LIB + "var x = lib.Options{New: 1, Old: 2}", "Options.Old"),
        (LIB + "var x = &lib.Options{\n\tOld: f(lib.Kept{A: 1}),\n}", "Options.Old"),
        (LIB + "type T struct { lib int }\nfunc main() { lib.Gone() }", "Gone"),
    ],
)
def test_removed_names(project, capsys, code, expected):
    assert found(project(code), capsys) == [f"ex.am/go-lib.{expected} v1.1.0"]


@pytest.mark.parametrize(
    "code",
    [
        LIB + "func main() { lib.Stays() }",
        LIB + "func main() { lib.Added() }",  # It does not compile now, so we misread something.
        LIB + "func main() { x.lib.Gone() }",
        LIB + "func main() { lib := f(); lib.Gone() }",
        LIB + "func f(lib *T) { lib.Gone() }",
        LIB + "// lib.Gone()\nvar x = `lib.Gone`",
        LIB + "func main() { lib.Gone() // depfloor: ignore\n}",
        LIB + "var x = []lib.Options{Old: 1}",
        LIB + "func f() lib.Options {\nOld:\n\tfor {\n\t}\n}",
        LIB + "func f() { if x == lib.Options {\nOld:\n\tfor {\n\t}\n} }",
        LIB + "func f() { if x == lib.Options { Old: for { } } }",
        LIB + "var x = map[string]func() lib.Options{Old: nil}",
        LIB + "var x = lib.Options{New: map[int]int{Old: 1}}",
        'import . "ex.am/go-lib"\nvar x = Gone',
        'import _ "ex.am/go-lib"',
        'import "ex.am/go-lib/sub"\nvar x = sub.V',
        'import "ex.am/me/lib"\nfunc main() { lib.Gone() }',
    ],
)
def test_no_false_alarms(project, capsys, code):
    assert found(project(code), capsys) == []


def test_a_byte_order_mark(project, capsys):
    root = project("")
    code = "\ufeffpackage main\n" + LIB + "var x = lib.Gone"
    (root / "a.go").write_text(code, encoding="utf-8")
    assert found(root, capsys) == ["ex.am/go-lib.Gone v1.1.0"]


def test_text(project, capsys):
    root = project(LIB + "func main() { lib.Gone() }")
    assert cli.main([str(root)]) == 1
    assert capsys.readouterr().out.splitlines()[:2] == [
        "ex.am/go-lib.Gone no longer exists in ex.am/go-lib v1.2.0; you use v1.0.0; "
        "removed in v1.1.0",
        "    cmd/main.go:4:15",
    ]
    assert cli.main([str(root), "--fix"]) == 2
    assert cli.main([str(root), "--between"]) == 2


def test_what_is_left_out(project, capsys):
    code = LIB + "func main() { lib.Gone() }"
    assert found(project(code, "v1.2.0"), capsys) == []
    assert found(project(code, "v1.0.0 // depfloor: ignore"), capsys) == []
    assert found(project(code, more="replace ex.am/go-lib v1.0.0 => ../lib\n"), capsys) == []
    root = project('import "ex.am/private/x"', more="require ex.am/private v0.1.0")
    cli.main([str(root), "--format", "json"])
    skipped = json.loads(capsys.readouterr().out)["skipped"]
    assert skipped == [{"name": "ex.am/private", "reason": "the module proxy does not have it"}]


def test_excluded_versions_are_told_to_the_registry(project, monkeypatch):
    root = project(LIB, more="exclude ex.am/go-lib v1.1.0\nexclude (\n\tex.am/a v1.0.0\n)\n")
    fake = FakeRegistry()
    monkeypatch.setattr(cli, "GoRegistry", lambda url: fake)
    cli.main([str(root)])
    assert fake.excluded == {("ex.am/go-lib", "v1.1.0"), ("ex.am/a", "v1.0.0")}


def test_long_lines_do_not_take_forever(project, capsys):
    root = project(LIB + "func main() { " + "lib.Stays();" * 20_000 + "}")
    started = time.perf_counter()
    assert found(root, capsys) == []
    for quote in ('"' + '\\"' * 100_000, "`" * 100_001):
        list(directives(quote))
    assert time.perf_counter() - started < 10


def test_generated_and_other_folders(project, capsys):
    root = project("")
    code = "package a\n" + LIB + "var x = lib.Gone\n"
    for name in ("vendor/a.go", "testdata/a.go", "a_test.go", "_x/a.go", "tool/a.go"):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(code)
    (root / "tool" / "go.mod").write_text("module tool\n")
    assert found(root, capsys) == []


# -- the module proxy --------------------------------------------------------


@pytest.fixture
def proxy(monkeypatch, tmp_path):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as handle:
        handle.writestr("ex.am/Lib@v1.3.0/a.go", "package lib\nvar A int")
    answers = {
        "ex.am/!lib/@v/list": b"v1.3.0\nv1.2.0\nv1.4.0-rc.1\nv0.9.0\nv1.5.0\nv1.4.0\nnonsense\n",
        "ex.am/!lib/@v/v1.5.0.mod": b"module ex.am/Lib\nretract (\n\tv1.5.0 // Oops\n"
        b"\t[v1.3.5, v1.4.9]\n)\n",
        "ex.am/!lib/@v/v1.3.0.zip": data.getvalue(),
        "ex.am/old/@v/list": b"v1.0.0\nv2.0.0+incompatible\nv2.1.0+incompatible\n"
        b"v3.0.0+incompatible",
        "ex.am/old/@v/v2.1.0+incompatible.mod": b"module ex.am/old",
        "ex.am/restarted/@v/list": b"v0.2.0\nv0.3.0\nv1.0.1\nv1.0.2",
        "ex.am/restarted/@v/v0.3.0.mod": b"module ex.am/restarted",
        "ex.am/restarted/@v/v0.2.0.info": b'{"Time": "2026-01-01T00:00:00Z"}',
        "ex.am/restarted/@v/v0.3.0.info": b'{"Time": "2026-02-01T00:00:00Z"}',
        "ex.am/restarted/@v/v1.0.1.info": b'{"Time": "2018-01-01T00:00:00Z"}',
        "ex.am/restarted/@v/v1.0.2.info": b'{"Time": "2018-02-01T00:00:00Z"}',
        "ex.am/untagged/@v/list": b"",
        "ex.am/untagged/@latest": b'{"Version": "v0.0.0-20260101000000-abcdefabcdef"}',
        "ex.am/untagged/@v/v0.0.0-20260101000000-abcdefabcdef.mod": b"module ex.am/untagged",
        "ex.am/renamed/@v/list": b"v1.0.0\nv1.1.0\nv1.2.0\nv1.3.0\nv1.4.0",
        "ex.am/renamed/@v/v1.1.0.mod": b"module ex.am/renamed",
        "ex.am/renamed/@v/v1.2.0.mod": b'module "ex.am/renamed"',
        "ex.am/renamed/@v/v1.3.0.mod": b"module ex.am/new",
        "ex.am/renamed/@v/v1.4.0.mod": b"module ex.am/new",
        "ex.am/patched/@v/list": b"v1.8.0\nv1.8.5\nv1.9.0\nv1.10.0",
        "ex.am/patched/@v/v1.9.0.mod": b"module ex.am/patched",
        "ex.am/patched/@v/v1.8.5.info": b'{"Time": "2026-09-01T00:00:00Z"}',
        "ex.am/patched/@v/v1.9.0.info": b'{"Time": "2026-06-01T00:00:00Z"}',
    }

    def get(url, limit, headers=None):
        key = url.removeprefix("https://proxy.example/")
        if key not in answers:
            raise PackageIndexError("HTTP 404: Not Found")
        return answers[key], {}, url

    monkeypatch.setattr(registry_module, "get", get)
    return GoRegistry("https://proxy.example", tmp_path)


@pytest.mark.parametrize(
    ("name", "declared", "expected"),
    [
        ("ex.am/Lib", "v1.2.0", "v1.2.0 v1.3.0"),
        ("ex.am/Lib", "v0.8.0", "v0.8.0 v0.9.0 v1.2.0 v1.3.0"),
        ("ex.am/Lib", "v1.5.0", "v1.5.0"),
        ("ex.am/old", "v2.0.0+incompatible", "v2.0.0+incompatible v2.1.0+incompatible"),
        ("ex.am/restarted", "v0.2.0", "v0.2.0 v0.3.0"),
        ("ex.am/renamed", "v1.0.0", "v1.0.0 v1.1.0 v1.2.0"),
        ("ex.am/renamed", "v1.2.0", "v1.2.0"),
        ("ex.am/patched", "v1.8.5", "v1.8.5 v1.9.0"),  # The test excludes v1.10.0.
        ("ex.am/untagged", "v0.0.0-20250101000000-abcdefabcdef",
         "v0.0.0-20250101000000-abcdefabcdef v0.0.0-20260101000000-abcdefabcdef"),
    ],
)  # fmt: skip
def test_upgrades(proxy, name, declared, expected):
    proxy.excluded = frozenset({("ex.am/patched", "v1.10.0")})
    assert " ".join(map(str, proxy.upgrades(PinnedDependency(name, declared)))) == expected


def test_each_module_is_asked_for_once(proxy, monkeypatch):
    asked = []
    real = registry_module.get
    monkeypatch.setattr(registry_module, "get", lambda *a: asked.append(a[0]) or real(*a))
    for _ in range(5):
        assert not proxy.is_module("ex.am/Lib/sub")
    assert len(asked) == 1


def test_an_archive_of_something_else_is_refused(proxy, monkeypatch):
    data = proxy.fetch("ex.am/Lib", GoVersion.parse("v1.3.0"))
    monkeypatch.setattr(proxy, "fetch", lambda name, version: data)
    with pytest.raises(ArchiveError):
        proxy.package("ex.am/other", GoVersion.parse("v1.3.0"))


def test_downloads(proxy):
    package = proxy.package("ex.am/Lib", GoVersion.parse("v1.3.0"))
    assert package.state(Name("ex.am/Lib", "A")) is State.EXISTS
    assert proxy.is_module("ex.am/Lib") and not proxy.is_module("ex.am/Lib/sub")
    for name in ("../x", "a//b", "a?b", "", "ex.am/.."):
        with pytest.raises(PackageIndexError):
            proxy.upgrades(PinnedDependency(name, "v1.0.0"))
    for name, version in (("ex.am/gone", "v1.0.0"), ("ex.am/Lib", "latest")):
        with pytest.raises(ValueError):
            proxy.upgrades(PinnedDependency(name, version))


# -- hashes ------------------------------------------------------------------


def archive(text: str = "package lib", *more: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as handle:
        for name in ("lib.go", "go.mod", *more):
            handle.writestr(f"ex.am/Lib@v1.0.0/{name}", text)
    return data.getvalue()


def h1(text: str = "package lib") -> str:
    one = hashlib.sha256(text.encode()).hexdigest()
    lines = "".join(f"{one}  ex.am/Lib@v1.0.0/{n}\n" for n in ("go.mod", "lib.go"))
    return "h1:" + base64.b64encode(hashlib.sha256(lines.encode()).digest()).decode()


V1 = GoVersion.parse("v1.0.0")
KEY = ("ex.am/Lib", "v1.0.0")


@pytest.fixture
def public(monkeypatch, tmp_path):
    """Go's own proxy and checksum database, with one module."""
    zip_ = "https://proxy.golang.org/ex.am/!lib/@v/v1.0.0.zip"
    sums = "https://sum.golang.org/lookup/ex.am/!lib@v1.0.0"
    answers = {
        zip_: archive(),
        sums: f"7\nex.am/Lib v1.0.0 {h1()}\nex.am/Lib v1.0.0/go.mod h1:x\n\ntree".encode(),
    }
    asked = []

    def get(url, limit, headers=None):
        asked.append(url)
        found = answers.get(url, "HTTP 404")
        if isinstance(found, str):
            raise PackageIndexError(found)
        return found, {}, url

    monkeypatch.setattr(registry_module, "get", get)

    def fetch(sums=None, url=registry_module.DEFAULT_REGISTRY):
        registry = GoRegistry(url, tmp_path)
        registry.sums = {KEY: frozenset(sums)} if sums else {}
        return registry.fetch("ex.am/Lib", V1)

    return fetch, answers, asked, zip_, sums


def test_the_hash_of_a_module():
    assert module_hash(archive()) == h1()
    assert module_hash(archive("other")) == h1("other") != h1()
    with pytest.warns(UserWarning, match="Duplicate"):
        twice = archive("package lib", "lib.go")
    for data in (twice, b"PK", archive()[:-30], archive().replace(b"package", b"Package")):
        with pytest.raises(ArchiveError):
            module_hash(data)


def test_the_hash_of_a_large_module(monkeypatch):
    monkeypatch.setattr(registry_module, "MAX_MODULE", 20)
    with pytest.raises(PackageIndexError, match="larger"):
        module_hash(archive())


def test_a_verified_module_is_kept(public, tmp_path):
    fetch, answers, asked, zip_, sums = public
    assert fetch() == fetch([h1()]) == archive()
    assert asked == [zip_, sums]
    with pytest.raises(PackageIndexError, match=r"go\.sum"):
        fetch(["h1:other"])
    cached = next((tmp_path / "go-verified").rglob("*.zip"))
    cached.write_bytes(cached.read_bytes().replace(b"package", b"Package"))
    assert fetch() == archive() and len(asked) == 4


def test_modules_with_another_hash_are_refused(public, tmp_path):
    fetch, answers, asked, zip_, sums = public
    answers[zip_] = archive("package bad")
    for known in (None, [h1()], [h1("package bad")], [h1(), h1("package bad")]):
        with pytest.raises(PackageIndexError, match="hash mismatch"):
            fetch(known)
    assert not list(tmp_path.rglob("*.zip"))


@pytest.mark.parametrize("answer", ["HTTP 404", "HTTP 410", "cannot fetch", b"", b"7\nex.am/Lib"])
def test_without_the_database(public, tmp_path, answer):
    fetch, answers, _, zip_, sums = public
    answers[sums] = answer
    with pytest.raises(PackageIndexError, match="cannot verify"):
        fetch()
    assert fetch([h1()]) == archive()
    assert not list(tmp_path.rglob("*.zip"))  # Another project may not have this go.sum.
    with pytest.raises(PackageIndexError, match="hash mismatch"):
        fetch([h1("other")])


def test_private_names_stay_private(public):
    fetch, answers, asked, zip_, _ = public
    own = zip_.replace("proxy.golang.org", "own.example")
    answers[own] = archive()
    url = "https://own.example/"
    with pytest.raises(PackageIndexError, match="hash mismatch"):
        fetch(["h1:other"], url)
    assert fetch(None, url) == archive()
    with pytest.raises(PackageIndexError, match="hash mismatch"):
        fetch(["h1:other"], url)  # It is not taken from the cache unseen.
    assert fetch([h1()], url) == archive()
    assert set(asked) == {own}


def test_go_sum(project, monkeypatch):
    root = project(LIB)
    text = "ex.am/go-lib v1.0.0 h1:a=\nex.am/go-lib v1.0.0/go.mod h1:b=\nx v1 h2:c\njunk\n"
    (root / "go.sum").write_text(text)
    fake = FakeRegistry()
    monkeypatch.setattr(cli, "GoRegistry", lambda url: fake)
    assert cli.main([str(root)]) == 0
    assert fake.sums["ex.am/go-lib", "v1.0.0"] == {"h1:a="}
    assert ("x", "v1") not in fake.sums
    (root / "go.sum").unlink()
    (root / "go.sum").mkdir()
    assert cli.main([str(root)]) == 2  # Not the same as if there is none.
