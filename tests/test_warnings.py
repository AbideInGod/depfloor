"""Deprecated names, packages that are not listed, guards, and methods of JavaScript objects."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import FakeIndex
from test_java import PUBLIC, compiled
from test_java import package as java_package
from test_javascript import package as js_package

from depfloor import cli, report
from depfloor.check import Finding
from depfloor.guards import guard
from depfloor.javascript.check import check as js_check
from depfloor.javascript.package import JsPackage, JsSymbol
from depfloor.javascript.project import load_project as load_js
from depfloor.javascript.semver import SemVer
from depfloor.javascript.usage import find_usages
from depfloor.pinned import Name
from depfloor.usage import find_usages as find_python


def deprecated(result) -> dict[str, str]:
    return {str(d.symbol): d.note for d in result.deprecated}


# -- deprecated in Python --------------------------------------------------

NEW = """
import warnings
from typing_extensions import deprecated
@deprecated("Use good() instead")
def old(): pass
def warns(a):
    '''Doc.'''
    b = 1
    warnings.warn("warns() goes away in 3.0", DeprecationWarning, stacklevel=2)
def sometimes(a):
    if a: warnings.warn("a is deprecated", DeprecationWarning)
def other(): warnings.warn("careful")
class A:
    def __init__(self): warnings.warn("Use B instead", category=DeprecationWarning)
class C:
    @deprecated("Use n() instead")
    def m(self): pass
def good(): pass
"""


def test_deprecated_names(run):
    code = "import lib\nlib.old()\nlib.warns(1)\nlib.sometimes(1)\nlib.other()\nlib.A()\nlib.good()\nlib.C().m()\n"  # noqa: E501
    result = run(code, {"lib": {"1.0": {"lib.py": NEW}}})
    assert deprecated(result) == {
        "lib.old": "Use good() instead",
        "lib.warns": "warns() goes away in 3.0",
        "lib.A": "Use B instead",
        "lib.C().m": "Use n() instead",
    }
    assert not result.findings


def test_deprecated_only_counts_in_the_newest(run):
    versions = {"1.0": {"lib.py": NEW}, "2.0": {"lib.py": "def old(): pass"}}
    assert not run("import lib\nlib.old()\n", {"lib": versions}).deprecated


def test_ignored_and_guarded(run):
    new = {"lib": {"1.0": {"lib.py": NEW}}}
    assert not run("import lib\nlib.old()  # depfloor: ignore\n", new).deprecated
    ignored = '[tool.depfloor]\nignore = ["lib.old"]\n'
    assert not run("import lib\nlib.old()\n", new, extra=ignored).deprecated


# -- not in the list -------------------------------------------------------


def test_unlisted(run, tmp_path):
    (tmp_path / "helper.py").write_text("")
    code = (
        "import lib, os, yaml, helper, app, distutils\n"
        "try:\n    import fast\nexcept ImportError:\n    fast = None\n"
    )
    result = run(code, {"lib": {"1.0": {"lib.py": ""}}})
    assert [(u.name, u.usages[0].line) for u in result.unlisted] == [("yaml", 1)]
    text = report.text(result, tmp_path)
    assert "warning: yaml is imported, but not in the list of dependencies" in text
    assert "1 warning; 1 dependency checked" in text


def test_nothing_is_unlisted_if_some_dependencies_are_not_known(run):
    result = run("import lib, yaml\n", {"lib": {"1.0": {"lib.py": ""}}}, '"lib>=1", "gone>=1"')
    assert not result.unlisted


def test_strict_and_summary(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib>=1"]\n'
    )
    (tmp_path / "app.py").write_text("import lib, yaml\nlib.new()\n")
    versions = {"1.0": {"lib.py": "def new(): pass"}}
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": versions}))
    file = tmp_path / "summary.md"
    assert cli.main([str(tmp_path), f"--summary={file}"]) == 0
    assert cli.main([str(tmp_path), "--strict", "--format=github"]) == 1
    assert "::warning file=" in capsys.readouterr().out
    assert "- Warning: yaml is imported" in file.read_text()
    versions["2.0"] = {"lib.py": ""}
    assert cli.main([str(tmp_path), f"--summary={file}"]) == 1
    assert "| `lib` | `>=1` | lib.new no longer exists in lib 2.0" in file.read_text()


def test_the_summary_cannot_be_broken(tmp_path):
    from depfloor.check import Result
    from depfloor.usage import Usage

    usage = Usage("x", tmp_path / "a|b.py", 1, 1)
    bad = Finding("a|b", ">=1", "[x](http://y)<b>@z", "removed", "2", "1", None, [usage])
    text = report.summary(Result(findings=[bad]), tmp_path)
    row = next(line for line in text.split("\n") if "http" in line)
    assert "<b>" not in row
    assert "[x](" not in row.replace("\\[", "")
    assert row.replace("\\|", "").count("|") == 5


# -- guards ----------------------------------------------------------------


def test_guards_are_understood(run, tmp_path):
    versions = {
        "1.0": {"lib.py": "def f(a): pass"},
        "1.5": {"lib.py": "def f(a, b=1): pass\ndef g(): pass"},
    }  # noqa: E501
    result = run("from lib import g\nimport lib\nlib.f(1, b=2)\n", {"lib": versions})
    codes = {str(f.symbol): guard(f) for f in result.findings}
    assert codes["lib.g"] == (
        "try:\n    from lib import g\nexcept ImportError:  # lib < 1.5\n    g = None"
    )
    assert 'Version(version("lib")) >= Version("1.5")' in codes["lib.f(b=)"]
    assert "from lib import g" in report.text(result, tmp_path, guards=True)
    assert not run(codes["lib.g"], {"lib": versions}).findings
    fixed = codes["lib.f(b=)"].replace("    ...", "    lib.f(1, b=2)", 1)
    assert not run(f"import lib\n{fixed}\n", {"lib": versions}).findings
    for code in codes.values():
        compile(code, "guard", "exec")
    assert all(entry["guard"] for entry in report.as_dict(result, tmp_path)["findings"])


def test_guards_in_javascript(tmp_path):
    symbol = JsSymbol("@scope/my-lib/x", "make")
    code = guard(Finding("@scope/my-lib", "^1", symbol, "too-new", "1.0.0", "1.5.0", "1.5.0", []))
    assert 'const make = "make" in myLib ? myLib.make : undefined;' in code
    file = tmp_path / "a.js"
    file.write_text(code + "\nif (make) make();")
    assert all(u.guarded or u.symbol.name is None for u in find_usages(file))
    odd = JsSymbol('a"b', "x")
    assert guard(Finding("a", "^1", odd, "too-new", "1", "2", None, [])) == ""


# -- objects in JavaScript -------------------------------------------------


def made(tmp_path: Path, code: str) -> list[tuple[str, bool]]:
    file = tmp_path / "a.ts"
    file.write_text(code)
    return [(str(u.symbol), u.guarded) for u in find_usages(file) if u.symbol.member]


@pytest.mark.parametrize(
    "code",
    [
        'import { A } from "lib"; const a = new A(1, {x: 1}); a.send();',
        'import * as l from "lib"; const a = new l.A(); a.send();',
        'import { A } from "lib"; const a = new A<string>(); a.send();',
        'import { A } from "lib"; const a = new A(); function f() { return !a.send(); }',
    ],
)
def test_methods_of_made_objects(tmp_path, code):
    assert made(tmp_path, code) == [("lib.A().send", False)]


def test_methods_of_a_default_class(tmp_path):
    code = 'import S from "lib"; const s = new S(1); s.go();'
    assert made(tmp_path, code) == [("lib().go", False)]


@pytest.mark.parametrize(
    "code",
    [
        'import { A } from "lib"; let a = new A(); a = other(); a.send();',
        'import { A } from "lib"; const a = new A(); function f(a) { a.send(); }',
        'import { A } from "lib"; const a = new A().b; a.send();',
        'import { A } from "lib"; const a = make(A); a.send();',
    ],
)
def test_objects_that_may_be_something_else(tmp_path, code):
    assert not made(tmp_path, code)


def test_checked_methods(tmp_path):
    code = 'import { A } from "lib"; const a = new A(); if (a.send) a.send(); if ("x" in a) a.x();'
    assert made(tmp_path, code) == [("lib.A().send", True), ("lib.A().x", True)]


TYPES = """
/** Some class. */
export declare class A extends Base<string> {
    private secret;
    constructor(a: string);
    /** @deprecated Use send() instead. */
    post(a: { b: number }): Promise<void>;
    send?(a: string): void;
    static make(): A;
    get size(): number
    last: () => void
}
declare class Base<T> { below(): T; }
/**
 * @deprecated since 2, use A
 */
export declare function old(a: string): void;
export declare function fine(): void;
"""


def typed(
    types: str = TYPES, code: str = "export class A {}\nexport function old() {}"
) -> JsPackage:
    return js_package({"index.js": code, "index.d.ts": types}, type="module", types="index.d.ts")


def test_members_of_declared_classes():
    package = typed()

    def state(member: str) -> str:
        return package.state(JsSymbol("lib", "A", member=member)).value

    assert {m: state(m) for m in ("post", "send", "size", "last", "below")} == dict.fromkeys(
        ("post", "send", "size", "last", "below"), "exists"
    )
    assert state("gone") == "missing"
    assert state("secret") == state("make") == "unknown"
    assert (
        typed(code="export class A { gone() {} }").state(JsSymbol("lib", "A", member="gone")).value
        == "unknown"
    )  # The declarations are behind.


@pytest.mark.parametrize(
    "types",
    [
        "export declare class A extends Emitter { a(): void }",
        "export declare class A { [name: string]: any }",
        "export declare class A extends mixin(B) { a(): void }",
        "export declare const A: any;",
        "import { B } from 'other'; export declare class A extends B {}",
        "",
    ],
)
def test_classes_that_are_not_known_completely(types):
    assert typed(types).state(JsSymbol("lib", "A", member="gone")).value == "unknown"


def test_classes_above_that_are_known():
    package = typed("export declare class A extends EventEmitter { a(): void }")
    assert package.state(JsSymbol("lib", "A", member="gone")).value == "missing"
    assert package.state(JsSymbol("lib", "A", member="once")).value == "unknown"


def test_declarations_in_other_files():
    files = {
        "index.js": "export * from './a.js'; export default class X {}",
        "a.js": "export class A {}",
        "index.d.ts": "export * from './a.js'; export { C as default } from './c'",
        "a.d.ts": "import { type B } from './b.js'; export interface A extends B {} export class A {}",  # noqa: E501
        "b.d.ts": "declare class B { deep(): void } export { B }",
        "c/index.d.ts": "declare class C { c(): void } export { C }",
    }
    package = js_package(files, exports={".": {"types": "./index.d.ts", "import": "./index.js"}})
    assert package.state(JsSymbol("lib", "A", member="deep")).value == "exists"
    assert package.state(JsSymbol("lib", "default", member="c")).value == "exists"


def test_deprecated_in_declarations():
    package = typed()
    assert package.deprecated(JsSymbol("lib", "old")) == "since 2, use A"
    assert package.deprecated(JsSymbol("lib", "A")) is None
    assert package.deprecated(JsSymbol("lib", "A", member="post")) == "Use send() instead."
    assert package.deprecated(JsSymbol("lib", "A", member="send")) is None
    some = "/** @deprecated */ export function f(a: 1): void;\nexport function f(a: 2): void;"
    assert typed(some).deprecated(JsSymbol("lib", "f")) is None


class FakeNpm:
    def __init__(self, packages: dict[str, dict[str, JsPackage]]) -> None:
        self.packages = packages

    def releases(self, name: str):
        found = {SemVer.parse(v): p for v, p in self.packages[name].items()}
        return found, max(found)

    def package(self, tarball: JsPackage) -> JsPackage:
        return tarball


def js_project(root: Path, code: str, **more: object):
    manifest = {"name": "app", "dependencies": {"lib": "^1.0.0"}, **more}
    (root / "package.json").write_text(json.dumps(manifest))
    (root / "a.ts").write_text(code)
    return load_js(root)


def test_a_method_that_is_too_new(tmp_path):
    before = typed(TYPES.replace("send?(a: string): void;", "").replace("send()", "other"))
    npm = FakeNpm({"lib": {"1.0.0": before, "1.2.0": typed()}})
    code = 'import { A, old } from "lib"; const a = new A(); a.send(); a.post(); old();'
    result = js_check(js_project(tmp_path, code), npm)
    assert [str(f.symbol) for f in result.findings] == ["lib.A().send"]
    assert deprecated(result) == {
        "lib.A().post": "Use send() instead.",
        "lib.old": "since 2, use A",
    }


def test_packages_that_only_come_with_others(tmp_path):
    lib = js_package({"index.js": "exports.a = 1"}, dependencies={"inner": "1", "dev": "1"})
    npm = FakeNpm({"lib": {"1.0.0": lib}})
    code = 'import "lib"; import "inner"; import "dev"; import "@/x"; import "alias"; import "fs";'
    result = js_check(js_project(tmp_path, code, devDependencies={"dev": "1"}), npm)
    assert [(u.name, u.via) for u in result.unlisted] == [("inner", "lib")]
    lock = {"packages": {"": {}, "node_modules/z": {"dependencies": {"alias": "1"}}}}
    (tmp_path / "package-lock.json").write_text(json.dumps(lock))
    result = js_check(js_project(tmp_path, code), npm)
    assert [(u.name, u.via) for u in result.unlisted] == [
        ("alias", "z"), ("dev", "lib"), ("inner", "lib"),
    ]  # fmt: skip


# -- Java ------------------------------------------------------------------


def test_deprecated_in_java():
    plain = compiled("p/A", a=PUBLIC)
    assert java_package(plain).deprecated(Name("p.A")) is None
    assert java_package(plain).deprecated(Name("p.A", "a")) is None
    # The attribute is the one that every member has: "Code".
    marked = plain.replace(b"\x00\x04Code", b"\x00\x0aDeprecated")
    assert java_package(marked).deprecated(Name("p.A", "a")) == ""
    assert java_package(marked).deprecated(Name("p.A", "b")) is None


def test_python_usages_of_guards_need_no_file(tmp_path):
    (tmp_path / "a.py").write_text("import lib\n")
    assert find_python(tmp_path / "a.py", set())


# -- what a review found ---------------------------------------------------


@pytest.mark.parametrize(
    "rest",
    [
        "function f(a: Other) { a.send(); }",
        "class X { run(b: B, a: Other) { a.send(); } }",
        "const f = (a: Other): void => a.send();",
        "function f() { const a: Other = g(); a.send(); }",
        "class X { constructor(private a: Other) { a.send(); } }",
    ],
)
def test_typed_names_that_are_something_else(tmp_path, rest):
    assert not made(tmp_path, f'import {{ A }} from "lib"; const a = new A();\n{rest}')


@pytest.mark.parametrize("rest", [" as unknown as B", " ?? b", " satisfies B", " || b", "\n  .b()"])
def test_objects_that_are_turned_into_others(tmp_path, rest):
    assert not made(tmp_path, f'import {{ A }} from "lib"; const a = new A(){rest}; a.send();')


def test_statements_without_semicolons(tmp_path):
    code = 'import { A } from "lib"\nconst a = new A()\na.send()\n'
    assert made(tmp_path, code) == [("lib.A().send", False)]


def test_what_only_mentions_deprecated():
    types = """
export declare class A {
    a(): void; // @deprecated use b
    b(): void; /** @deprecated */
    /** @param o.x - @deprecated use y */
    c(o: any): void;
    /** Like `@deprecated` ones.
     * The option z is @deprecated since 2. */
    d(): void;
    // @deprecated
    e(): void;
    /**
     * Text.
     * @deprecated Use {@link A.a} or
     * something else.
     * @see x
     */
    f(): void;
}
"""
    package = typed(types)
    found = {m: package.deprecated(JsSymbol("lib", "A", member=m)) for m in "abcdef"}
    assert found == {**dict.fromkeys("abcde"), "f": "Use A.a or something else."}


def test_hostile_comments_and_repeated_names_are_quick(tmp_path):
    import time

    start = time.monotonic()
    types = "/** @deprecated " + "{@link " * 100_000 + "*/\nexport declare function old(): void;"
    typed(types).deprecated(JsSymbol("lib", "old"))
    code = 'import { A } from "lib";\n' + "{const c = new A(); c.a();}\n" * 8000
    assert not made(tmp_path, code)
    assert time.monotonic() - start < 10


def test_only_about_an_argument(run):
    new = """
import warnings
from x import deprecated
@deprecated("1.2", argument="b")
def a(b=1): pass
@deprecated(b="use a instead")
def c(b=1): pass
def d(): warnings.warn("The default will change in 3.0", FutureWarning)
"""
    code = "import lib\nlib.a()\nlib.c()\nlib.d()\n"
    assert not run(code, {"lib": {"1.0": {"lib.py": new}}}).deprecated


def test_scripts_with_their_own_list(run):
    code = '# /// script\n# dependencies = ["yaml"]\n# ///\nimport lib, yaml\n'
    assert not run(code, {"lib": {"1.0": {"lib.py": ""}}}).unlisted


def test_aliases_and_types_are_not_unlisted(tmp_path):
    names = ("config", "paths", "express")
    lib = js_package({"index.js": ""}, dependencies=dict.fromkeys(names, "1"))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "config").mkdir()
    (tmp_path / "tsconfig.json").write_text('{"paths": {"paths": ["x.ts"]}}')
    code = 'import "lib"; import "config"; import "paths"; import { type R } from "express";'
    project = js_project(tmp_path, code)
    project.sources = [tmp_path / "a.ts"]
    assert not js_check(project, FakeNpm({"lib": {"1.0.0": lib}})).unlisted


def test_a_summary_of_nothing_is_no_pass(tmp_path):
    from depfloor.check import Result

    text = report.summary(Result(unparsed=[(tmp_path / "a.py", "invalid")]), tmp_path)
    assert "a.py: invalid" in text
    assert "not everything could be checked" in text


def test_details_in_markdown():
    from depfloor.diff import Change, Diff

    detail = "`a` is '![i](https://evil.example/x.png) @someone' by default"
    text = report.diff_as_markdown(Diff("a", "python", "1", "2", 1, changed=[Change("a", detail)]))
    assert "![" not in text
    assert "https://" not in text
    assert " @someone" not in text


def test_inherited_overloads_of_java():
    code, marked = b"\x00\x04Code", b"\x00\x0aDeprecated"
    own = compiled("p/A", parent="p/B", a=PUBLIC).replace(code, marked)
    above = compiled("p/B", a=PUBLIC).replace(b"\x00\x03()V", b"\x00\x04(I)V")
    assert java_package(own, above).deprecated(Name("p.A", "a")) is None
