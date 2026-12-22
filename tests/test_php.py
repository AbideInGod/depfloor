import hashlib
import io
import json
import time
import tracemalloc
import zipfile
from dataclasses import replace

import pytest

from depfloor import cli
from depfloor.api import ArchiveError, State
from depfloor.index import PackageIndexError
from depfloor.php import registry as registry_module
from depfloor.php.declared import read_declarations
from depfloor.php.package import Autoload, PhpPackage, PhpSymbol
from depfloor.php.registry import PhpRegistry
from depfloor.php.tokens import tokenize
from depfloor.php.usage import read_file
from depfloor.php.version import Constraint, PhpVersion

# -- versions ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "allowed", "refused"),
    [
        ("^1.2.3", "1.2.3 1.9.0", "1.2.2 2.0.0 2.0.0-beta1 1.3.0-RC1"),
        ("^0.3", "0.3.0 0.3.9", "0.4.0 0.2.9 1.0.0"),
        ("^0.0.3", "0.0.3", "0.0.4 0.0.2"),
        ("^0", "0.1.0 0.9.9", "1.0.0"),
        ("~1.2", "1.2.0 1.9.9", "2.0.0 1.1.9"),
        ("~1.2.3", "1.2.3 1.2.9", "1.3.0 1.2.2"),
        ("~1", "1.0.0 1.9.0", "2.0.0 0.9.0"),
        ("1.0.*", "1.0.0 1.0.9", "1.1.0 0.9.9"),
        ("1.*", "1.0.0 1.9.0", "2.0.0"),
        ("*", "0.0.1 99.0.0", "1.0.0-beta1"),
        ("1.0 - 2.0", "1.0.0 2.0.9", "2.1.0 0.9.0"),
        ("1.0.0 - 2.1.0", "1.0.0 2.1.0", "2.1.1"),
        (">=1.0 <2.0", "1.0.0 1.9.0", "2.0.0 0.9.0"),
        (">=1.0,<2.0", "1.0.0 1.9.0", "2.0.0 0.9.0"),
        (">= 1.0, < 2.0", "1.0.0 1.9.0", "2.0.0 0.9.0"),
        ("^1.0 || ^3.0", "1.0.0 3.1.0", "2.0.0 4.0.0"),
        ("^1.0|^3.0", "1.0.0 3.1.0", "2.0.0 4.0.0"),
        (">=1.0 !=1.5.0", "1.0.0 1.5.1", "1.5.0"),
        ("1.2.3", "1.2.3 v1.2.3", "1.2.4 1.2.2"),
        (">1.0", "1.0.1", "1.0.0"),
        ("<=1.3", "1.3.0 1.0.0", "1.3.1"),
        ("^2.0@beta", "2.0.0 2.0.0-beta1 2.1.0-RC1", "2.0.0-alpha1 3.0.0"),
        ("^2.0.0-beta2", "2.0.0 2.0.0-beta2 2.0.0-RC1", "2.0.0-beta1"),
        ("@dev", "0.0.1 1.0.0-alpha1", ""),
    ],
)
def test_constraints(declared, allowed, refused):
    parsed = Constraint.parse(declared)
    for text in allowed.split():
        assert parsed.allows(PhpVersion.parse(text)), text
    for text in refused.split():
        assert not parsed.allows(PhpVersion.parse(text)), text


@pytest.mark.parametrize("declared", ["dev-main", "self.version", "1.0.x-dev", "", "^", "a b"])
def test_what_is_not_a_range(declared):
    with pytest.raises(ValueError):
        Constraint.parse(declared)


def test_version_order():
    order = [
        "1.0.0-alpha1",
        "1.0.0-beta1",
        "1.0.0-beta2",
        "1.0.0-RC1",
        "1.0.0",
        "1.0.0-p1",
        "1.0.1",
    ]
    assert sorted(map(PhpVersion.parse, reversed(order))) == list(map(PhpVersion.parse, order))
    assert str(PhpVersion.parse("v1.2.3")) == "1.2.3"
    assert not Constraint.parse("*").has_floor and Constraint.parse("^1 || ^2").has_floor


# -- reading PHP -------------------------------------------------------------


@pytest.mark.parametrize(
    "difficult",
    [
        "// don't { class X {",
        "# it's {",
        "/* class X { ' */",
        "$a = 'it\\'s {';",
        '$a = "{$b["c"]} } ${d} {";',
        "$a = <<<EOT\n  class X { ' \" {$b['c']}\n  EOT;",
        "$a = <<<'EOT'\n } don't\nEOT;",
        "?> <p>it's { <?php",
        '$a = `ls "{$b}"`;',
        "#[Attr('}')] function f() {}",
        "$x = $a?->class; $y = A::class; $z = new class { public $q; };",
        "function g() { return match(true) { default => 1 }; }",
        "// closed here ?> don't <?php",
    ],
)
def test_classes_after_difficult_code(difficult):
    found = read_declarations(f"<?php\n{difficult}\nclass Real {{ function m() {{}} }}\n")
    assert found.reliable
    assert set(found.classes) == {"real"} and set(found.classes["real"].methods) == {"m"}


@pytest.mark.parametrize(
    "text", ["<?php $a = 'x", '<?php $a = "x', "<?php /* x", "<?php f(", "<?php <<<A\nx"]
)
def test_files_that_end_too_early(text):
    tokens = tokenize(text)
    assert not tokens.reliable


@pytest.mark.parametrize(
    "piece", ["'", '"{$', "<<<A\n", "/*", "#[", "{", "\\A", "use a\\{", "class A {"]
)
def test_strange_files_do_not_take_forever(piece):
    read_declarations("<?php " + piece * 20_000)


CLIENT = r"""<?php
namespace Lib;

use Other\Base;

abstract class Client extends Parented implements \Countable, \JsonSerializable {
    use Helps { help as protected assist; }
    const A = 1, B = [1, 2];
    final public const string TYPED = 'x';
    public static $one, $two = 2;
    private static ?int $three = null;
    public $instance;
    public function __construct(private int $port = 80, string ...$rest) {
        $local = function ($q) {};
    }
    public static function make(int $size, #[\SensitiveParameter] $key = [1, 2]) : static {}
}
class Parented { public function fromParent() {} }
trait Helps { public static function help() {} }
enum Suit: string { case Hearts = 'h'; const Wild = self::Hearts; }
enum Plain { case One; }
class Outside extends Base {}
class Magic { public static function __callStatic($a, $b) {} }
class Named { function __construct(int $port) {} }
"""


def package(files: dict[str, str], **autoload: object) -> PhpPackage:
    declared = autoload or {"classmap": ["src/"]}
    return PhpPackage({p: t.encode() for p, t in files.items()}, Autoload.read(declared), [])


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        (PhpSymbol("Lib\\Client"), "e"),
        (PhpSymbol("lib\\CLIENT"), "e"),
        (PhpSymbol("Lib\\Nope"), "m"),
        (PhpSymbol("Lib\\Client", "make", "method"), "e"),
        (PhpSymbol("Lib\\Client", "MAKE", "method"), "e"),
        (PhpSymbol("Lib\\Client", "fromParent", "method"), "e"),
        (PhpSymbol("Lib\\Client", "help", "method"), "e"),
        (PhpSymbol("Lib\\Client", "assist", "method"), "e"),
        (PhpSymbol("Lib\\Client", "nope", "method"), "m"),
        (PhpSymbol("Lib\\Client", "A", "constant"), "e"),
        (PhpSymbol("Lib\\Client", "B", "constant"), "e"),
        (PhpSymbol("Lib\\Client", "TYPED", "constant"), "e"),
        (PhpSymbol("Lib\\Client", "a", "constant"), "m"),
        (PhpSymbol("Lib\\Client", "one", "property"), "e"),
        (PhpSymbol("Lib\\Client", "two", "property"), "e"),
        (PhpSymbol("Lib\\Client", "three", "property"), "e"),
        (PhpSymbol("Lib\\Client", "instance", "property"), "m"),
        (PhpSymbol("Lib\\Client", "make", "method", "key"), "e"),
        (PhpSymbol("Lib\\Client", "make", "method", "nope"), "m"),
        (PhpSymbol("Lib\\Client", keyword="anything"), "u"),  # ...$rest
        (PhpSymbol("Lib\\Named", keyword="port"), "e"),
        (PhpSymbol("Lib\\Named", keyword="host"), "m"),
        (PhpSymbol("Lib\\Suit", "Hearts", "constant"), "e"),
        (PhpSymbol("Lib\\Suit", "Wild", "constant"), "e"),
        (PhpSymbol("Lib\\Suit", "from", "method"), "e"),
        (PhpSymbol("Lib\\Plain", "cases", "method"), "e"),
        (PhpSymbol("Lib\\Plain", "from", "method"), "u"),
        (PhpSymbol("Lib\\Outside", "x", "method"), "u"),
        (PhpSymbol("Lib\\Magic", "x", "method"), "u"),
    ],
)
def test_members(symbol, expected):
    assert package({"src/all.php": CLIENT}).state(symbol).value[0] == expected


def test_autoloading():
    source = "<?php namespace A\\B; class C {}"
    psr4 = {"psr-4": {"A\\": "lib/"}}
    symbol = PhpSymbol("A\\B\\C")
    assert package({"lib/B/C.php": source}, **psr4).state(symbol) is State.EXISTS
    assert package({"tests/C.php": source}, **psr4).state(symbol) is State.UNKNOWN
    assert package({"lib/B/D.php": "<?php"}, **psr4).state(symbol) is State.MISSING
    old = "<?php class A_B {}"
    assert (
        package({"x/A/B.php": old}, **{"psr-0": {"A_": "x"}}).state(PhpSymbol("A_B"))
        is State.EXISTS
    )


@pytest.mark.parametrize(
    "source",
    [
        "class_alias('A\\\\New', 'A\\\\Old');",
        "class_alias(New::class, 'A\\Old');",
        "$map = ['A\\Old' => 1];",
        "class_alias($a, $b);",
        "class_alias(New::class, Old::class);",
        "class_alias(New::class, namespace\\Old::class);",
        "eval('namespace A; class Old {}');",
        "class_alias('A\\\\New', 'A\\\\' . $b);",
        "function f() { class Old_ {} } $a = 'broken; class Old {",
    ],
)
def test_names_that_may_be_there_after_all(source):
    found = package({"src/a.php": "<?php namespace A; " + source})
    assert found.state(PhpSymbol("A\\Old")) is State.UNKNOWN


def test_a_class_may_have_moved_to_another_package():
    asked = []

    def elsewhere(names, name):
        asked.append((names, name))
        return True

    found = PhpPackage({}, Autoload.read({"psr-4": {"A\\": ""}}), ["b/b"], elsewhere)
    assert found.state(PhpSymbol("A\\Old")) is State.UNKNOWN
    assert asked == [(["b/b"], "A\\Old")]


@pytest.mark.parametrize(
    "source",
    [
        "// uses the function\nclass Foo {}",
        "// The main class\nclass Foo {}",
        "class /* a */ Foo {}",
        "class // a\n Foo {}",
        "// helper for the class\nfunction foo() {}",
    ],
)
def test_declarations_after_comments(source):
    kind = "function" if "foo" in source else "class"
    found = package({"src/a.php": f"<?php namespace A; {source}"})
    assert found.state(PhpSymbol("A\\Foo", kind=kind)) is State.EXISTS


@pytest.mark.parametrize(
    "piece", ["a", "function ", "function  ", "class ", "a\\", "'a", "#", "\n"]
)
def test_long_runs_do_not_take_forever(piece, tmp_path):
    text = "<?php $a = 'x'; // " + piece * 100_000
    package({"src/a.php": text}).state(PhpSymbol("A\\Foo"))
    path = tmp_path / "a.php"
    path.write_text(text, encoding="utf-8")
    read_file(path)


def test_many_questions_do_not_take_forever(tmp_path):
    path = tmp_path / "a.php"
    lines = (
        f"method_exists($a, 'b'); try {{ new A; }} catch (\\Error $e) {{}}"
        f" function f{i}() {{ new B; }}"
        for i in range(5_000)
    )
    path.write_text("<?php " + " ".join(lines), encoding="utf-8")
    assert len(read_file(path).usages) == 10_000


@pytest.mark.parametrize(
    ("source", "keyword", "expected"),
    [
        ("class P { function m($p) {} } trait T { function m($t) {} } class C extends P { use T; }",
         "t", State.EXISTS),
        ("class G { function m($g) {} } class P extends G {} interface I { function m($i); }"
         " class C extends P implements I {}", "g", State.EXISTS),
        ("trait T { function m($t) {} } trait U { function m($u) {} }"
         " class C { use T, U { U::m insteadof T; } }", "u", State.UNKNOWN),
        ("class P { function m($p) {} } class C extends P { use \\Other\\T; }", "x", State.UNKNOWN),
    ],
)  # fmt: skip
def test_which_method_counts(source, keyword, expected):
    found = package({"src/a.php": f"<?php namespace A; {source}"})
    assert found.state(PhpSymbol("A\\C", "m", "method", keyword)) is expected


@pytest.mark.parametrize(
    ("name", "kind"),
    [("random_bytes", "function"), ("ValueError", "class"), ("Random\\Randomizer", "class")],
)
def test_php_may_have_it_itself(name, kind):
    assert package({"src/a.php": "<?php"}).state(PhpSymbol(name, kind=kind)) is State.UNKNOWN


def test_functions():
    found = package(
        {"src/f.php": "<?php namespace A; if (1) { function f($a) {} } class B { function g() {} }"}
    )
    assert found.state(PhpSymbol("A\\f", kind="function")) is State.EXISTS
    assert found.state(PhpSymbol("A\\f", kind="function", keyword="b")) is State.MISSING
    assert found.state(PhpSymbol("A\\g", kind="function")) is State.MISSING


# -- what a project uses -----------------------------------------------------

USES = (
    "<?php namespace App; use Lib\\Client; use Lib\\{Suit, Sub\\Deep as D}; use function Lib\\go;\n"
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("new Client();", {"Lib\\Client"}),
        ("new \\Lib\\Client;", {"Lib\\Client"}),
        (
            "new Client(port: 1, x: [f(y: 2)]);",
            {"Lib\\Client", "Lib\\Client(port:)", "Lib\\Client(x:)"},
        ),
        (
            "Client::make(size: 1);",
            {"Lib\\Client", "Lib\\Client::make()", "Lib\\Client::make(size:)"},
        ),
        ("Client::$one;", {"Lib\\Client", "Lib\\Client::$one"}),
        ("Client::$name();", {"Lib\\Client"}),
        ("Suit::Hearts->value;", {"Lib\\Suit", "Lib\\Suit::Hearts"}),
        ("new D\\Er;", {"Lib\\Sub\\Deep\\Er"}),
        ("go(1);", {"go"}),
        (
            "class X extends Client implements D { use Suit; }",
            {"Lib\\Client", "Lib\\Sub\\Deep", "Lib\\Suit"},
        ),
        ("$x = new class(1) extends Client {};", {"Lib\\Client"}),
        ("Client::class;", set()),
        ("$x instanceof Client;", set()),
        ("try { } catch (Client $e) { }", set()),
        ("function f(Client $x): ?Client {}", set()),
        ("$x->Client(); $x?->go(); $x::make();", set()),
        ("#[Client(1)] class X {}", set()),
        ("new self; new static; parent::f(); self::A;", set()),
        (
            "$a ? Client::A : Suit::B;",
            {"Lib\\Client", "Lib\\Client::A", "Lib\\Suit", "Lib\\Suit::B"},
        ),
    ],
)  # fmt: skip
def test_usages(tmp_path, code, expected):
    path = tmp_path / "a.php"
    path.write_text(USES + code, encoding="utf-8")
    found = {str(u.symbol) for u in read_file(path).usages}
    wanted = {"Lib\\go()" if e == "go" else e for e in expected}
    assert {f for f in found if f.startswith("Lib")} == wanted


# -- whole projects ----------------------------------------------------------


class FakeRegistry:
    def __init__(self, packages):
        self.packages = packages

    def releases(self, name):
        if name not in self.packages:
            raise PackageIndexError("HTTP 404")
        entries = {"psr-4": {"Lib\\": "src/", "Lib2\\": "two/"}, "files": ["src/f.php"]}
        return {
            PhpVersion.parse(v): registry_module.Release(f"{name} {v}", "", Autoload.read(entries))
            for v in self.packages[name]
        }

    def package(self, release):
        name, version = release.url.split()
        files = {p: t.encode() for p, t in self.packages[name][version].items()}
        return PhpPackage(files, release.autoload, [])


def lib(body: str, **files: str) -> dict[str, str]:
    extra = {f"src/{n}.php": f"<?php namespace Lib; {t}" for n, t in files.items()}
    return {"src/Client.php": f"<?php namespace Lib; class Client {{ {body} }}", **extra}


OLD = lib("function __construct($a) {}")
NEW = lib(
    "const NEW = 1; static $n; function __construct($a, $b = 1) {} static function make() {}",
    Fresh="class Fresh {}",
    f="function helper() {}",
)
RELEASES = {"v/lib": {"1.0.0": OLD, "1.1.0": OLD, "v1.2.0": NEW, "2.0.0": NEW, "2.1.0-beta1": OLD}}


@pytest.fixture
def project(tmp_path, monkeypatch):
    def write(code: str, declared: str = "^1.0", extra: dict | None = None, **files: str):
        manifest = {
            "name": "me/app",
            "require": {"php": ">=8.1", "ext-json": "*", "v/lib": declared},
            "autoload": {"psr-4": {"App\\": "app/"}},
            **(extra or {}),
        }
        (tmp_path / "composer.json").write_text(json.dumps(manifest, indent=4), encoding="utf-8")
        (tmp_path / "app" / "Tools").mkdir(parents=True, exist_ok=True)
        for name, text in {"Tools/a": code, **files}.items():
            text = f"<?php\nnamespace App;\nuse Lib\\Client;\nuse Lib\\Fresh;\n{text}"
            (tmp_path / "app" / f"{name}.php").write_text(text, encoding="utf-8")
        monkeypatch.setattr(cli, "PhpRegistry", lambda url: FakeRegistry(RELEASES))
        return tmp_path

    return write


def found(root, capsys) -> list[str]:
    cli.main([str(root), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["failed"] == []
    return [f"{f['symbol']} {f['boundary_version']}" for f in data["findings"]]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("new Fresh();", "Lib\\Fresh"),
        ("Client::make();", "Lib\\Client::make()"),
        ("Client::NEW;", "Lib\\Client::NEW"),
        ("Client::$n;", "Lib\\Client::$n"),
        ("new Client(b: 1);", "Lib\\Client(b:)"),
        ("class X extends Fresh {}", "Lib\\Fresh"),
        ("\\Lib\\helper();", "Lib\\helper()"),
        ("use function Lib\\helper; helper();", "Lib\\helper()"),
    ],
)
def test_new_names_are_found(project, capsys, code, expected):
    assert found(project(code), capsys) == [f"{expected} 1.2.0"]


@pytest.mark.parametrize(
    "code",
    [
        "new Client(1);",
        "function f(Fresh $x) {}",
        "if (class_exists(Fresh::class)) { new Fresh(); }",
        "if (class_exists('Lib\\Fresh')) { new Fresh(); }",
        "if (method_exists(Client::class, 'make')) { Client::make(); }",
        "if (method_exists($c, 'x')) { Client::make(); }",
        "if (class_exists(\\Lib2\\Old::class)) {} else { new Fresh(); }",
        "try { new Fresh(); } catch (\\Throwable $e) {}",
        "new Fresh(); // depfloor: ignore",
        "if (\\Composer\\InstalledVersions::satisfies(1)) { new Fresh(); }",
        "class Fresh {} new \\App\\Fresh();",
    ],
)
def test_no_false_alarms(project, capsys, code):
    assert found(project(code), capsys) == []


def test_a_caught_exception_is_not_a_missing_class(project, capsys):
    code = "try { new Fresh(); } catch (\\Exception $e) {}"
    assert found(project(code), capsys) == ["Lib\\Fresh 1.2.0"]


def test_another_file_may_choose_the_class(project, capsys):
    helper = "class Helper { function f() { new Fresh(); } }"
    chooses = "function g() { return class_exists(Client::class) ? new Helper : null; }"
    assert found(project("", Helper=helper, Other=chooses), capsys) == []
    unrelated = chooses + " function h() { new Second; }"
    second = helper.replace("Helper", "Second")
    root = project("", Helper=helper, Other=unrelated, Second=second)
    assert found(root, capsys) == ["Lib\\Fresh 1.2.0"]


@pytest.mark.parametrize(
    "code",
    [
        "is_callable($f); new Fresh();",
        "function f($o) { return method_exists($o, 'x'); } new Fresh();",
        "class X { const VERSION = 1; function v() { return self::VERSION; } } new Fresh();",
        "/* version_compare(1) */ new Fresh();",
        "function f() { return PHP_VERSION_ID; } new Fresh();",
        "function f() { return version_compare(PHP_VERSION, '8'); } new Fresh();",
    ],
)
def test_questions_about_something_else(project, capsys, code):
    assert found(project(code), capsys) == ["Lib\\Fresh 1.2.0"]


def test_attributes_are_not_checked(project, capsys):
    assert found(project("#[Any(Client::NEW, new Fresh)] class X {}"), capsys) == []
    assert found(project("#[\\Attribute(1)] final class X extends Fresh {}"), capsys) == []
    code = "#[\\Attribute] class X {} class Y extends Fresh {}"
    assert found(project(code), capsys) == ["Lib\\Fresh 1.2.0"]


def test_own_functions_come_first(project, capsys):
    code = "function helper() {} helper();"
    assert found(project(code), capsys) == []


def test_what_cannot_be_installed_is_not_checked(project, capsys, monkeypatch):
    root = project("new Fresh();", extra={"conflict": {"v/lib": "<1.2"}})
    assert found(root, capsys) == []
    releases = FakeRegistry.releases

    def needs_php(self, name):
        return {
            v: replace(r, php="^7.2.5" if v.release < (1, 2, 0, 0) else ">=7.2")
            for v, r in releases(self, name).items()
        }

    monkeypatch.setattr(FakeRegistry, "releases", needs_php)
    assert found(project("new Fresh();"), capsys) == []
    old = {"require": {"php": "^7.2 || ^8", "v/lib": "^1.0"}}
    assert found(project("new Fresh();", extra=old), capsys) == ["Lib\\Fresh 1.2.0"]


@pytest.mark.parametrize(
    ("one", "other", "expected"),
    [
        ("^8.1", "^7.2.5", False),
        ("^7.2.5", "^7.4 || ^8.0", True),
        (">=8.1", "<8.1", False),
        (">8.1", "<8.2", True),
        ("^8.1", "~8.0.0 || ~8.1.0", True),
        (">=5.3", "*", True),
        ("^8.1", ">=7.1 <8.1", False),
        ("8.2.*", "^8.1", True),
    ],
)
def test_overlapping_constraints(one, other, expected):
    first, second = Constraint.parse(one), Constraint.parse(other)
    assert first.overlaps(second) is second.overlaps(first) is expected


def test_a_class_may_be_in_a_dependency_that_is_not_checked(project, capsys):
    require = {"v/lib": "^1.0", "v/other": "*"}
    both = {**RELEASES, "v/other": {"1.0.0": NEW}}
    root = project("new Fresh();", extra={"require": require})
    cli.PhpRegistry = lambda url: FakeRegistry(both)  # undone by the fixture
    cli.main([str(root), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["findings"] == [] and data["unsure"]


def test_prereleases_are_not_installed(project, capsys):
    assert found(project("Client::make();", "^2.0"), capsys) == []


@pytest.mark.parametrize(
    ("declared", "fixed"),
    [
        ("^1.0", "^1.2.0"),
        ("~1.0", "~1.2.0 >=1.2.0"),
        (">=1.0 <2", ">=1.2.0 <2"),
        ("^1.0 || ^2.0", "^1.2.0 || ^2.0"),
        ("^1.0|^2.0", "^1.2.0|^2.0"),
        ("1.*", "1.* >=1.2.0"),
    ],
)
def test_fix(project, capsys, declared, fixed):
    root = project("Client::make();", declared)
    before = (root / "composer.json").read_text(encoding="utf-8")
    assert cli.main([str(root), "--fix"]) == 0, capsys.readouterr()
    after = (root / "composer.json").read_text(encoding="utf-8")
    if declared == "~1.0":
        fixed = json.loads(after)["require"]["v/lib"]  # ~1.2.0 would refuse 1.3, so not that.
        parsed = Constraint.parse(fixed)
        assert parsed.allows(PhpVersion.parse("1.3.0"))
        assert not parsed.allows(PhpVersion.parse("1.1.0"))
    assert after == before.replace(f'"{declared}"', f'"{fixed}"')


def test_what_is_not_checked(project, capsys):
    require = {
        "v/lib": "^1.0",
        "symfony/polyfill-php84": "^1",
        "psr/log-implementation": "1.0",
        "x/branch": "dev-main",
    }
    root = project("Client::make();", extra={"require": require})
    cli.main([str(root), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert [s["name"] for s in data["skipped"]] == ["x/branch"]
    assert {"symfony/polyfill-php84", "psr/log-implementation"} <= set(data["not_imported"])
    assert data["failed"] == []


def test_settings(project, capsys):
    settings = {"extra": {"depfloor": {"exclude": ["app/Tools/*"]}}}
    assert found(project("Client::make();", extra=settings, B="new Client(1);"), capsys) == []
    settings = {"extra": {"depfloor": {"ignore": ["v/lib"]}}}
    assert found(project("Client::make();", extra=settings), capsys) == []
    assert cli.main([str(project("", extra={"extra": {"depfloor": {"nope": []}}}))]) == 2
    assert cli.main([str(project("", extra={"extra": {"depfloor": {"source": ["no"]}}}))]) == 2


# -- downloads ---------------------------------------------------------------


def archive(files: dict[str, str]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as handle:
        for name, text in files.items():
            handle.writestr(name, text)
    return data.getvalue()


def test_registry(monkeypatch, tmp_path):
    good = archive({"v-lib-abc/src/A.php": "<?php namespace Lib; class A {}"})
    url = "https://api.github.com/repos/v/lib/zipball/abc"
    entries = [
        {"version": "v2.0.0", "dist": {"type": "zip", "url": url, "shasum": ""},
         "autoload": {"psr-4": {"Lib\\": "src/"}}, "require": {"php": "*", "a/b": "^1"}},
        {"version": "1.0.0", "autoload": "__unset"},
        {"version": "dev-main"},
    ]  # fmt: skip
    listing = json.dumps({"minified": "composer/2.0", "packages": {"v/lib": entries}}).encode()
    asked = []

    def get(address, limit, headers=None):
        asked.append(address)
        return (listing if address.endswith(".json") else good), {}, address

    monkeypatch.setattr(registry_module, "get", get)
    registry = PhpRegistry("https://repo.example/", tmp_path)
    releases = registry.releases("V/Lib")
    assert [str(v) for v in releases] == ["1.0.0", "2.0.0"]
    newest = releases[PhpVersion.parse("2.0.0")]
    assert newest.requires == ("a/b",)
    assert not releases[PhpVersion.parse("1.0.0")].autoload.psr4
    assert registry.package(newest).state(PhpSymbol("Lib\\A")) is State.EXISTS
    registry.package(newest)
    archives = [a for a in asked if not a.endswith(".json")]
    assert archives == ["https://codeload.github.com/v/lib/legacy.zip/abc"]

    wrong = registry_module.Release("https://x.example/a.zip", "0" * 40, Autoload())
    with pytest.raises(PackageIndexError, match="checksum"):
        registry.fetch(wrong)
    right = hashlib.sha1(good, usedforsecurity=False).hexdigest()
    assert registry.fetch(registry_module.Release("https://x.example/a.zip", right, Autoload()))


@pytest.mark.parametrize("name", ["", "a", "../a/b", "a/b/c", "a/../b", "a/b?x", "A b/c"])
def test_strange_package_names_are_refused(name, tmp_path):
    with pytest.raises(PackageIndexError):
        PhpRegistry("https://repo.example/", tmp_path).releases(name)


def test_who_else_may_have_a_class(monkeypatch, tmp_path):
    registry = PhpRegistry("https://repo.example/", tmp_path)

    def release(prefix, *requires):
        autoload = Autoload.read({"psr-4": {prefix: ""}})
        return {PhpVersion.parse("1.0"): registry_module.Release("", "", autoload, requires)}

    known = {"a/a": release("A\\", "b/b"), "b/b": release("B\\")}

    def releases(name):
        if name not in known:
            raise PackageIndexError("HTTP 404")
        return known[name]

    monkeypatch.setattr(registry, "releases", releases)
    assert registry.elsewhere(["a/a"], "B\\X")
    assert not registry.elsewhere(["a/a"], "C\\X")
    assert registry.elsewhere(["gone/gone"], "C\\X")


def test_broken_archives(tmp_path):
    registry = PhpRegistry("https://repo.example/", tmp_path)
    registry.fetch = lambda release: b"PK broken"  # type: ignore[method-assign]
    with pytest.raises(ArchiveError):
        registry.package(registry_module.Release("", "", Autoload()))


# -- hostile input -----------------------------------------------------------


@pytest.mark.parametrize("name", ["a" * 60 + "/!", "a/" + "a" * 60 + "!", "a" * 60])
def test_long_names_are_refused_quickly(name, tmp_path):
    with pytest.raises(PackageIndexError, match="invalid package name"):
        PhpRegistry("https://repo.example/", tmp_path).releases(name)


@pytest.mark.parametrize(
    "code",
    [
        "class_alias(a," + " " * 200_000 + ";",
        "class_alias(" + "a" * 400_000 + ");",
        "class A { use T {" + " as" * 100_000 + "; } }",
    ],
    ids=["spaces", "word", "as"],
)
def test_hostile_packages_are_read_quickly(code):
    start = time.monotonic()
    package({"src/a.php": f"<?php {code}"}).state(PhpSymbol("A", "b", "method"))
    assert time.monotonic() - start < 15  # It took minutes.


def test_nested_version_checks_are_read_quickly(tmp_path):
    path = tmp_path / "a.php"
    path.write_text("<?php " + "version_compare(" * 40_000 + ")" * 40_000 + ";")
    start = time.monotonic()
    read_file(path)
    assert time.monotonic() - start < 15


@pytest.mark.parametrize(
    "code",
    [
        "use " + "A" * 8_000 + "\\{" + ",".join(f"b{i}" for i in range(8_000)) + "};",
        "namespace " + "A" * 8_000 + ";" + "".join(f"function b{i}() {{}}" for i in range(8_000)),
    ],
    ids=["import", "namespace"],
)
def test_long_names_are_not_multiplied(tmp_path, code):
    path = tmp_path / "a.php"
    path.write_text(f"<?php {code}")
    tracemalloc.start()
    try:
        with pytest.raises(OSError, match="reliably"):
            read_file(path)
        assert tracemalloc.get_traced_memory()[1] < 25_000_000
    finally:
        tracemalloc.stop()


def test_too_many_conditions():
    assert Constraint.parse("||".join(["1.0"] * 60))
    with pytest.raises(ValueError, match="too many"):
        Constraint.parse("||".join(["1.0"] * 300))


def test_short_listings_do_not_grow(monkeypatch, tmp_path):
    first = {
        **{f"k{i}": 0 for i in range(2_000)},
        "version": "1.0.0",
        "dist": {"type": "zip", "url": "https://x.example/a.zip"},
        "autoload": {"psr-4": {f"A{i}\\": "src" for i in range(2_000)}},
        "require": {f"a/b{i}": "*" for i in range(2_000)},
    }
    entries = [first, *({"version": f"1.0.{i}"} for i in range(1, 2_000))]
    listing = json.dumps({"minified": "composer/2.0", "packages": {"v/lib": entries}}).encode()
    monkeypatch.setattr(registry_module, "get", lambda url, *_: (listing, {}, url))
    tracemalloc.start()
    try:
        releases = PhpRegistry("https://repo.example/", tmp_path).releases("v/lib")
        assert tracemalloc.get_traced_memory()[1] < 20_000_000
    finally:
        tracemalloc.stop()
    assert len(releases) == 2_000
    assert len({id(r.autoload) for r in releases.values()}) == 1


@pytest.mark.parametrize("has_checksum", [True, False])
def test_changed_files_in_the_cache_are_not_used(monkeypatch, tmp_path, has_checksum):
    good = archive({"lib/src/A.php": "<?php class A {}"})
    asked = []

    def get(url, limit):
        asked.append(url)
        return good, {}, url

    monkeypatch.setattr(registry_module, "get", get)
    digest = hashlib.sha1(good, usedforsecurity=False).hexdigest() if has_checksum else ""
    release = registry_module.Release("https://x.example/a.zip", digest, Autoload())
    registry = PhpRegistry(folder=tmp_path)
    assert registry.fetch(release) == registry.fetch(release) == good
    assert len(asked) == 1
    path = next(p for p in (tmp_path / "composer").iterdir() if not p.suffix)
    path.write_bytes(b"PK and something else")
    assert registry.fetch(release) == good and len(asked) == 2
    if not has_checksum:
        path.with_suffix(".sha256").unlink()  # as older versions left it
        assert registry.fetch(release) == good and len(asked) == 3


def test_sources_outside_of_the_project_are_refused(project, capsys):
    root = project("", extra={"extra": {"depfloor": {"source": [".."]}}})
    assert cli.main([str(root)]) == 2
    assert "outside of the project" in capsys.readouterr().err
