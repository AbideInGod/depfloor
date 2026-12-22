# ruff: noqa: E501
from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import time
import tracemalloc

import pytest

from depfloor import cli
from depfloor.api import State
from depfloor.index import PackageIndexError
from depfloor.javascript import package as package_module
from depfloor.javascript import registry as registry_module
from depfloor.javascript.check import NpmReleases
from depfloor.javascript.package import JsPackage, JsSymbol
from depfloor.javascript.project import JsDependency, is_inside, load_project
from depfloor.javascript.registry import Budget, Registry, Tarball, read_package
from depfloor.javascript.semver import Range, SemVer
from depfloor.javascript.tokens import TokenCache, tokenize
from depfloor.javascript.usage import find_usages

# -- versions ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "allowed", "refused"),
    [
        # Taken from the documentation of node-semver.
        ("1.2.3 - 2.3.4", ["1.2.3", "2.3.4"], ["1.2.2", "2.3.5"]),
        ("1.2 - 2.3.4", ["1.2.0"], ["1.1.9"]),
        ("1.2.3 - 2.3", ["2.3.9"], ["2.4.0"]),
        ("1.2.3 - 2", ["2.9.9"], ["3.0.0"]),
        ("*", ["0.0.0", "9.9.9"], ["1.0.0-beta"]),
        ("", ["1.0.0"], []),
        ("1.x", ["1.0.0", "1.9.9"], ["2.0.0", "0.9.9"]),
        ("1.2.x", ["1.2.0"], ["1.3.0"]),
        ("1", ["1.5.0"], ["2.0.0"]),
        ("~1.2.3", ["1.2.3", "1.2.9"], ["1.3.0", "1.2.2"]),
        ("~1.2", ["1.2.0"], ["1.3.0"]),
        ("~1", ["1.9.0"], ["2.0.0"]),
        ("~0.2.3", ["0.2.5"], ["0.3.0"]),
        ("^1.2.3", ["1.2.3", "1.9.0"], ["2.0.0", "2.0.0-0", "1.2.2"]),
        ("^0.2.3", ["0.2.9"], ["0.3.0"]),
        ("^0.0.3", ["0.0.3"], ["0.0.4"]),
        ("^0.0.x", ["0.0.9"], ["0.1.0"]),
        ("^0.0", ["0.0.9"], ["0.1.0"]),
        ("^0.x", ["0.9.0"], ["1.0.0"]),
        ("^1.2.3-beta.2", ["1.2.3-beta.4", "1.2.3"], ["1.2.4-beta.2", "1.2.3-beta.1"]),
        (">1.2.7 <1.3.0", ["1.2.8"], ["1.2.7", "1.3.0"]),
        (">= 1.2.7", ["1.2.7"], ["1.2.6"]),
        (">1.2", ["1.3.0"], ["1.2.9"]),
        ("<=1.2", ["1.2.9"], ["1.3.0"]),
        ("^1.0.0 || ^3.0.0", ["1.1.0", "3.1.0"], ["2.0.0"]),
        ("v1.2.3", ["1.2.3"], ["1.2.4"]),
    ],
)
def test_ranges(declared, allowed, refused):
    parsed = Range.parse(declared)
    assert [v for v in allowed if not parsed.allows(SemVer.parse(v))] == []
    assert [v for v in refused if parsed.allows(SemVer.parse(v))] == []


@pytest.mark.parametrize(
    "declared",
    ["latest", "workspace:*", "git+https://x/y", "file:../x", "npm:other@^1", "user/repo"],
)
def test_what_is_not_a_range(declared):
    with pytest.raises(ValueError, match="invalid range"):
        Range.parse(declared)


def test_version_order():
    order = "1.0.0-alpha 1.0.0-alpha.1 1.0.0-beta 1.0.0-beta.2 1.0.0-beta.11 1.0.0-rc.1 1.0.0"
    versions = [SemVer.parse(v) for v in order.split()]
    assert sorted(reversed(versions)) == versions


# -- tokens ------------------------------------------------------------------


def test_tokens_skip_comments_strings_templates_and_regexes():
    source = (
        "a /* import */ // import\n"
        "b = `import ${ `x` + '}' } import`;\n"
        "c = /import[/]'/g; d = 4 / 2 / 1;\n"
        "e = '\\'import'"
    )
    assert "import" not in [t.text for t in tokenize(source)]
    assert [t.text for t in tokenize(source) if t.kind == "name"] == list("abcde")


@pytest.mark.parametrize(
    "piece",
    [
        "(",
        "{",
        "`${",
        '"\\',
        "/*",
        "/[",
        "a.b(",
        "exports=",
        "try{",
        "exports={...a,",
        "Object.keys(a).forEach(",
        "Object.assign(exports,require('./a'),",
        "__export(",
        "x1=exports=1;",
        "/x(",
        "if(a)",
        "`${a}`/",
    ],
)
def test_strange_files_do_not_take_forever(tmp_path, piece):
    from depfloor.javascript.usage import find_usages

    source = piece * 20_000
    (tmp_path / "a.js").write_text(source, encoding="utf-8")
    start = time.monotonic()
    find_usages(tmp_path / "a.js")
    package({"index.js": source}).state(JsSymbol("lib", "a"))
    assert time.monotonic() - start < 10


# -- what a package exports --------------------------------------------------


def package(files: dict[str, str], **manifest: object) -> JsPackage:
    raw = {"package.json": json.dumps({"name": "lib", **manifest}), **files}
    return JsPackage({path: text.encode() for path, text in raw.items()})


def states(found: JsPackage, *names: str, specifier: str = "lib") -> str:
    """One letter for each name: exists, missing or unknown."""
    return "".join(found.state(JsSymbol(specifier, name)).value[0] for name in names)


@pytest.mark.parametrize(
    "source",
    [
        "export const a = 1, z = 2;",
        "export function a() {}",
        "export async function* a() {}",
        "export class a {}",
        "const b = 1; export { b as a };",
        "export { a } from './other.js';",
        "export * as a from './other.js';",
    ],
)
def test_names_in_modules(source):
    found = package({"index.js": source, "other.js": "export const a = 1;"}, type="module")
    assert states(found, "a", "missing") == "em"


@pytest.mark.parametrize(
    "source",
    [
        "exports.a = 1;",
        "module.exports.a = 1;",
        "exports['a'] = 1;",
        "module.exports = { a, b: 2 };",
        "module.exports = { a() {} };",
        "Object.defineProperty(exports, 'a', { get() { return 1; } });",
        "function f() {}\nf.a = 1;\nmodule.exports = f;",
        "var f = module.exports = {};\nexports = module.exports;\nexports.a = 1;",
        "0 && (module.exports = { a });",
        "__exportStar(require('./other'), exports);",
        "module.exports = require('./other');",
        "const o = require('./b'); o.a = 1; module.exports = o;",
    ],
)
def test_names_in_commonjs(source):
    found = package({"index.js": source, "other.js": "exports.a = 1;", "b.js": ""})
    assert states(found, "a", "missing") == "em"


@pytest.mark.parametrize(
    "source",
    [
        "for (const k of names) exports[k] = 1; var a;",
        "module.exports = build(); /* a */",
        "Object.assign(exports, others); var a;",
        "module.exports = { ...others }; var a;",
        "helper(exports); var a;",
        "module.exports = /* a */",
        "var f = module.exports = function () {}; merge(f, { a });",
        "const f = {}; if (enableA) { f.a = 1; } module.exports = f;",
        "if (!stable) { exports.a = 1; }",
    ],
)
def test_names_that_code_composes_are_uncertain(source):
    assert states(package({"index.js": source}), "a") == "u"


def test_members_that_another_file_may_add():
    files = {"index.js": "module.exports = require('./a.js');", "a.js": "exports.b = 1;"}
    assert states(package(files), "b", "c") == "em"
    files["c.js"] = "require('./a.js').c = 1;"
    assert states(package(files), "b", "c") == "eu"


@pytest.mark.parametrize(
    "source",
    [
        "exports.a = 1;",
        "Object.defineProperty(exports, '__esModule', { value: true }); exports.a = b.c;",
        "exports = module.exports = f; function f() {} f.a = 1; exports.b = f.a;",
        "var f = module.exports = function () {}; f.a = 1; f();",
        "module.exports = { a, ...require('./other.js') };",
        "const lib = require('./other.js'); exports.a = lib.x; lib.y(); (0, lib.z)();",
        "var lib = _interopRequireDefault(require('./other.js')); exports.a = lib.default.x;",
        "var __assign = (this && this.__assign) || 1; exports.a = 1; function g() { this.x = 1; }",
        "_export(exports, { a: function () { return a; } });",
        "Object.defineProperty(exports, Symbol.toStringTag, { value: 1 }); exports.a = 1;",
        "const lib = exports; lib.a = 1;",
        "exports.a = 1; class A { constructor(o) { this[k] = o; Object.assign(this, o); } }",
        "exports.a = function () { Base.call(this, 1); this.x = 1; return this[0]; };",
        "module.exports = f\nf.a = 1\nfunction f() {}",
        "module.exports = async (x) => x; module.exports.a = 1;",
        "module.exports = f; f.a = 1; f.default = f; function f() {}",
        "exports.a = 1; const s = 'x' + '.'; const p = require(name); p.x(); require(other);",
        "(function (global, factory) { typeof exports === 'object' ? factory(exports) : 0; })"
        "(this, (function (exports) { exports.a = 1; }));",
    ],
)
def test_nothing_else_can_add_to_these_commonjs_modules(source):
    files = {"index.js": source + " // q", "other.js": "exports.z = 1;"}
    assert states(package(files), "a", "q") == "em"


@pytest.mark.parametrize(
    "source",
    [
        "exports[k] = 1;",
        "helper(exports);",
        "this.q = 1;",
        "(() => { this.q = 1; })();",
        "eval('exports.' + n + ' = 1');",
        "var f = module.exports = function () {}; merge(f, x);",
        "var f = module.exports = function () {}; var g = f; g[k] = 1;",
        "x.f = module.exports = {}; x.f[k] = 1;",
        "module.exports = class extends Base {};",
        "module.exports = exports.b;",
        "module.exports = { ...x };",
        "const f = {}; [f.b, f[k]] = x; module.exports = f;",
        "for (exports[k] of x) {}",
        "module.exports = make();",
        "module.exports = new Lib();",
        "const f = make(); module.exports = f;",
        "const f = {}; Object.assign(f, x); module.exports = f;",
        "const { exports: e } = module; e[k] = 1;",
        "require(name)[k] = 1;",
        "const p = require(name); p[k] = 1;",
        "const lib = exports; lib[k] = 1;",
        "const f = {}; module.exports = f || g; g[k] = 1; const g = make();",
        "module.exports = f\n(g)",
        "require.cache[k].exports[n] = 1;",
        "exports.init = function () { this.q = 1; }; exports.init();",
        "exports.init = function () { var self = this; self.q = 1; };",
        "exports.extend = function (o) { for (var k in o) this[k] = o[k]; };",
        "exports.extend = function (o) { Object.assign(this, o); };",
        "exports.init = function () { addTo(this); };",
        "exports.init = function () { addTo(1, this); };",
        "exports.init = function () { this.q ||= 1; };",
        "var f = {}; exportAll(f); module.exports = f; function exportAll(o) { o[k] = 1; }",
        "module.parent.exports[n] = 1;",
    ],
)
def test_something_may_add_to_these_commonjs_modules(source):
    source = "exports.a = 1; " + source + " // q"
    assert states(package({"index.js": source}), "q") == "u"


@pytest.mark.parametrize(
    "source",
    [
        "const lib = require('./index.js'); lib[k] = 1;",
        "const lib = require('./index'); add(lib);",
        "require('.')[k] = 1;",
        "add(require('./index.js'));",
        "const lib = _interopRequireDefault(require('./')); lib.default[k] = 1;",
        "import lib from './index.js'; lib[k] = 1;",
        "import { default as lib } from './index.js'; add(lib);",
        "import * as all from './index.js'; add(all.default);",
        "exports.lib = require('./index.js');",
        "const x = { lib: require('./index.js') }; x.lib[k] = 1;",
    ],
)
def test_other_files_may_add_to_a_commonjs_module(source):
    files = {"index.js": "exports.a = 1; // q", "other.js": source}
    assert states(package(files), "a", "q") == "eu"


def test_functions_of_other_files_get_the_module_as_this():
    files = {"index.js": "exports.extend = require('./extend'); // q"}
    writes = "module.exports = function (o) { for (var k in o) this[k] = o[k]; };"
    assert states(package({**files, "extend.js": writes}), "extend", "q") == "eu"
    reads = "module.exports = function (o) { return this.a; };"
    assert states(package({**files, "extend.js": reads}), "extend", "q") == "em"


def test_an_object_behind_other_variables():
    # This is how React 16 was built.
    source = """var React = { a: f }; React.b = 1;
        var React$2 = Object.freeze({ default: React });
        var React$3 = (React$2 && React) || React$2;
        var react = React$3.default || React$3;
        module.exports = react; var c;"""
    assert states(package({"index.js": source}), "a", "b", "c") == "eem"
    source = "var o = { a: 1 }; var x = make(o) || o.p; module.exports = x;"
    assert states(package({"index.js": source}), "a") == "u"


def test_names_of_other_packages_are_uncertain_unless_they_can_be_read():
    files = {"package.json": b'{"name": "lib", "dependencies": {"x": "^1"}}'}
    other = package({"index.js": "export const a = 1;"}, name="x")
    for source in ("export * from 'x';", "module.exports = require('x');"):
        files["index.js"] = source.encode()
        assert states(JsPackage(files), "a", "b") == "uu"
        assert states(JsPackage(files, lambda name, declared: other), "a", "b") == "em"


def test_default_and_members_of_functions():
    module = package({"index.js": "export const a = 1;"}, type="module")
    common = package({"index.js": "module.exports = function () {};"})
    assert states(module, "default") == "m"
    assert states(common, "default", "call", "on") == "euu"
    assert module.state(JsSymbol("lib", "nope", of_default=True)) is State.UNKNOWN


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("exports.a = 1; function R() {}; R.prototype.render = function () {}", "m"),
        ("exports.a = 1; function R() { this.render = 1 }", "u"),
        ("function R() {}; R.prototype.render = function () {}; module.exports = new R()", "u"),
        ("function R() {}; R.prototype.render = f; exports = module.exports = new R", "u"),
        ("function R() {}; R.prototype.render = f; var r = new R(); module.exports = r", "u"),
        (
            "function R() {}; R.prototype.render = f; module.exports = Object.create(R.prototype)",
            "u",
        ),
        ("function R() {}; R.prototype.render = f; Object.assign(exports, R.prototype)", "u"),
        ("function R() {}; var p = R.prototype; p.render = f; module.exports = p", "e"),
        ("function R() {}; R.prototype.render = f; module.exports = R.prototype", "u"),
        ("function R() {}; R.prototype.render = f; module.exports = make(R)", "u"),
        ("function R() {}; R.prototype.render = f; R.call(exports)", "u"),
        ("function R() {}; R.prototype.render = f; exports['__proto__'] = R.prototype", "u"),
        ("function R() {}; R.prototype.render = f; module.exports = {__proto__: R.prototype}", "u"),
        ("function R() {}; R.prototype.render = f; exports.__proto__ = R.prototype", "u"),
        (
            "function R() {}; R.prototype.render = f; Object.setPrototypeOf(exports, R.prototype)",
            "u",
        ),
    ],
)
def test_methods_of_objects_are_no_exports(source, expected):
    assert states(package({"index.js": source}), "render") == expected


def test_exports_map():
    found = package(
        {"dist/a.js": "export const a = 1;", "dist/x/y.js": "export const b = 1;"},
        type="module",
        exports={".": {"types": "./a.d.ts", "import": "./dist/a.js"}, "./x/*": "./dist/x/*.js"},
    )
    assert states(found, "a", "b") == "em"
    assert states(found, "b", specifier="lib/x/y") == "e"
    assert found.state(JsSymbol("lib/other")) is State.MISSING
    # The file is there, and older tools would load it.
    assert found.state(JsSymbol("lib/dist/a.js")) is State.UNKNOWN


def test_names_that_only_some_builds_have_are_uncertain():
    files = {"a.js": "export const a = 1, b = 1;", "b.js": "export const a = 1;"}
    found = package(files, exports={"browser": "./a.js", "default": "./b.js"})
    assert states(found, "a", "b", "c") == "eum"


def test_without_an_exports_map_every_file_can_be_imported():
    found = package({"index.js": "", "sub/index.js": "exports.a = 1", "b.js": ""}, main="index")
    assert states(found, "a", specifier="lib/sub") == "e"
    assert found.state(JsSymbol("lib/b")) is State.EXISTS
    assert found.state(JsSymbol("lib/c")) is State.MISSING


def test_files_that_cannot_be_read_make_answers_uncertain():
    files = {"package.json": b"{}", "index.js": b"module.exports = load();", "big.js": None}
    assert states(JsPackage(files), "a") == "u"


def test_cyclic_modules():
    files = {"index.js": "export * from './b.js';", "b.js": "export * from './index.js';"}
    assert states(package(files, type="module"), "a") == "m"


@pytest.mark.parametrize(
    "source",
    [
        "class A { g() {} } module.exports = new A();",
        "module.exports = function () { return { g: 1 } }();",
        "exports.default = { g() {} }; module.exports = exports.default;",
        "var c = { g: 1 }; module['exports'] = c;",
        "Object.assign(module.exports, require('./a'), require('./b'));",
        "const o = wrap(require('./a')); module.exports = o; /* g */",
        "f.extend({ g: function(){} }); module.exports = f;",
        "exports.g ??= 1;",
        "(function (factory) { factory(exports); })(function (lib) { lib['g'] = 1; });",
        "module.exports = { get g() { return 1 } };",
        "module.exports = { async g() {} };",
        "module.exports = { *g() {} };",
        "module.exports = require('./names.json');",
    ],
)
def test_commonjs_names_are_never_missing_by_mistake(source):
    found = package({"index.js": source, "a.js": "", "b.js": "exports.g = 1;"})
    assert states(found, "g") in ("e", "u")


@pytest.mark.parametrize(
    "source",
    [
        "export const q = s => `x${s.replace(/`/g, '')}`;",
        'let i=1,r=i++/2,s={u:"a/b"};',
        "function f(t){ if (t) /`/.test(t); }",
        "function f(t){}\n/[`{]/.test('a');",
        "const a=`${ x /* ` */ }`;",
        "export const a = () => import('./a.js'), b = x.const,\n c = import.meta.url;",
        "const o = { type: new X(), a: `${`}`}` };",
    ],
)
def test_module_names_after_difficult_code(source):
    found = package({"index.js": source + "export const g = 1;"}, type="module")
    assert states(found, "g") in ("e", "u")
    found = package({"index.js": f"export const y = 1;{source}export const g = 1;"})
    assert states(found, "g") in ("e", "u")


def test_lists_continue_after_imports():
    source = "export const a = () => import('./a.js'), g = 2, b = x.const, c = 3;"
    assert states(package({"index.js": source}), "a", "g", "b", "c", "d") == "eeeem"


def test_packages_that_pass_each_other_on_do_not_take_forever():
    names = range(80)
    files = {f"s{n}.js": "".join(f"export * from 'lib/s{m}.js';" for m in names) for n in names}
    raw = {k: v.encode() for k, v in files.items()}
    raw["package.json"] = b'{"name": ["x"], "main": "s0.js", "dependencies": {"lib": "*"}}'
    found = JsPackage(raw, lambda name, declared: found)
    start = time.monotonic()
    assert states(found, "a") in ("u", "m")
    assert time.monotonic() - start < 10


def test_the_build_for_server_components_does_not_make_names_uncertain():
    files = {"a.js": "export const a = 1;", "server.js": "export const b = 1;"}
    found = package(files, exports={"react-server": "./server.js", "default": "./a.js"})
    assert states(found, "a", "b", "c") == "eum"


# -- whole projects ----------------------------------------------------------


class FakeRegistry:
    def __init__(self, packages: dict[str, dict[str, dict[str, str]]], latest: str | None = None):
        self.packages = packages
        self.latest = SemVer.parse(latest) if latest else None

    def releases(self, name):
        if name not in self.packages:
            raise PackageIndexError("HTTP 404")
        found = {SemVer.parse(v): (name, v) for v in self.packages[name]}
        return found, self.latest or max(found)

    def package(self, tarball):
        name, version = tarball
        return package(self.packages[name][version], type="module")


OLD = {"index.js": "export const f = 1; export default class { old() {} }"}
NEW = {"index.js": "export const f = 1, g = 2; export default class { }", "sub.js": ""}
RELEASES = {"lib": {"1.0.0": OLD, "1.1.0": OLD, "1.2.0": NEW, "1.3.0": NEW}}


@pytest.fixture
def project(tmp_path, monkeypatch):
    def write(code: str, declared: str = "^1.0.0", latest: str | None = None, name="index.ts"):
        manifest = {"name": "app", "dependencies": {"lib": declared}}
        (tmp_path / "package.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (tmp_path / name).write_text(code, encoding="utf-8")
        monkeypatch.setattr(cli, "Registry", lambda url: FakeRegistry(RELEASES, latest))
        return tmp_path

    return write


def found(root, capsys) -> list[str]:
    cli.main([str(root), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert data["failed"] == []
    return [f"{f['symbol']} {f['boundary_version']}" for f in data["findings"]]


@pytest.mark.parametrize(
    "code",
    [
        "import { g } from 'lib';",
        "import { f, g as h } from 'lib';",
        "import x, { g } from 'lib';",
        "import * as lib from 'lib'; lib.g();",
        "const { g } = require('lib'); g();",
        "const lib = require('lib'); new lib.g();",
        "require('lib').g();",
        "export { g } from 'lib';",
        "import * as L from 'lib'; const x = <L.g a='1'>it's</L.g>;",
    ],
)
def test_new_names_are_found(project, capsys, code):
    assert found(project(code), capsys) == ["lib.g 1.2.0"]


def test_new_files_are_found(project, capsys):
    assert found(project("import 'lib/sub';"), capsys) == ["lib/sub 1.2.0"]


@pytest.mark.parametrize(
    "code",
    [
        "import { f } from 'lib';",
        "import { nowhere } from 'lib';",
        "import type { g } from 'lib';",
        "import { type g, f } from 'lib';",
        "import * as lib from 'lib'; if (lib.g) lib.g();",
        "import * as lib from 'lib'; const x = lib.g ? lib.g() : 1;",
        "import * as lib from 'lib'; 'g' in lib && lib.g();",
        "import * as lib from 'lib'; lib.g?.();",
        "import * as lib from 'lib'; typeof lib.g === 'function' && lib.g();",
        "import * as lib from 'lib'; function x(lib) { lib.g(); }",
        "import * as lib from 'lib'; x.map((lib) => lib.g());",
        "let lib; try { lib = require('lib').g(); } catch {}",
        "import { g } from 'lib'; // depfloor: ignore",
        "// import { g } from 'lib';",
        "const text = `import { g } from 'lib';`;",
        "import { g } from './lib';",
        "import * as lib from 'lib'; function x() { const [lib] = load(); lib.g(); }",
        "import * as lib from 'lib'; function x([lib]) { lib.g(); }",
        "import * as lib from 'lib'; for (const { lib } of xs) { lib.g(); }",
        "function a() { const m = require('./o'); m.g(); } function b() { const m = require('lib'); m.f(); }",
        "let m = require('lib'); if (old) m = require('./shim'); m.g();",
        "const { g = () => 1 } = require('lib'); g();",
        "import * as lib from 'lib'; if (isFunction(lib.g)) lib.g();",
        "import * as lib from 'lib'; if (lib['g']) lib.g();",
        "import * as lib from 'lib'; if (Object.hasOwn(lib, 'g')) lib.g();",
        "import * as lib from 'lib'; if (lib.version >= '2') lib.g();",
        "import * as lib from 'lib'; if (libVersion > 1) { lib.g(); }",
        "import * as lib from 'lib'; const a: Array<lib.g> = [];",
    ],
)
def test_no_false_alarms(project, capsys, code):
    assert found(project(code), capsys) == []


def test_uncertain_names_are_shown(project, capsys, monkeypatch):
    root = project("import { a, b, c, d } from 'lib';")
    unclear = {"index.js": "export const { a, b, c, d } = f();"}
    registry = FakeRegistry({"lib": {"1.0.0": unclear, "1.1.0": unclear}})
    monkeypatch.setattr(cli, "Registry", lambda url: registry)
    assert cli.main([str(root)]) == 0
    assert (
        "not sure about 4 of 5 names: lib.a, lib.b, lib.c and 1 more\n" in capsys.readouterr().out
    )
    assert cli.main([str(root), "--verbose"]) == 0
    assert "not sure about 4 of 5 names: lib.a, lib.b, lib.c, lib.d\n" in capsys.readouterr().out
    assert cli.main([str(root), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["names"] == 5 and data["unsure"][0] == {"package": "lib", "symbol": "lib.a"}


def test_npm_prefers_the_latest_tag(project, capsys):
    assert found(project("import { g } from 'lib';", latest="1.1.0"), capsys) == []


def test_tests_and_other_packages_are_not_sources(project, capsys):
    root = project("import { f } from 'lib';")
    for path in ("a.test.ts", "node_modules/z/a.js", "packages/b/a.js", "types.d.ts"):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("import { g } from 'lib';", encoding="utf-8")
    (root / "packages/b/package.json").write_text("{}", encoding="utf-8")
    assert found(root, capsys) == []


def test_what_cannot_be_checked_is_not_a_pass(project, capsys):
    assert cli.main([str(project("import 'lib';", "latest"))]) == 2
    assert "latest is not a range of versions" in capsys.readouterr().out
    assert cli.main([str(project("import 'lib';", "*"))]) == 2
    assert "no lower bound declared" in capsys.readouterr().out


# -- registry ----------------------------------------------------------------


def tarball(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


def test_registry_reads_and_verifies(monkeypatch, tmp_path):
    data = tarball({"package/package.json": '{"type": "module"}', "package/index.js": "export{a}"})
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    dist = {"tarball": "https://registry.npmjs.org/lib.tgz", "integrity": integrity}
    answer = {
        "dist-tags": {"latest": "1.0.0"},
        "versions": {"1.0.0": {"dist": dist}, "bad": {"dist": dist}, "2.0.0": {}, "3.0.0": None},
    }
    bodies = {"lib": json.dumps(answer).encode(), "lib.tgz": data}

    def fake_get(url, limit, headers=None):
        return bodies[url.rsplit("/", 1)[1]], {}, url

    monkeypatch.setattr(registry_module, "get", fake_get)
    registry = Registry(cache=tmp_path)
    releases, latest = registry.releases("lib")
    assert list(releases) == [latest] == [SemVer((1, 0, 0))]
    assert states(registry.package(releases[latest]), "a", "b") == "em"

    # Served from the cache, but not if somebody changed that.
    bodies["lib.tgz"] = b"other"
    registry.fetch(releases[latest])
    next((tmp_path / "npm").iterdir()).write_bytes(b"changed")
    with pytest.raises(PackageIndexError, match="checksum mismatch"):
        registry.fetch(releases[latest])


@pytest.mark.parametrize("name", ["../x", "a/b", "@a/b/c", "a b", ".npmrc", "", "a?b"])
def test_strange_package_names_are_refused(name):
    with pytest.raises(PackageIndexError, match="invalid package name"):
        Registry().releases(name)


def test_archives_with_another_top_directory():
    files = {"react/package.json": "{}", "react/index.js": "exports.a = 1"}
    assert states(read_package(tarball(files)), "a") == "e"


def test_old_releases_have_only_a_sha1():
    item = {"tarball": "/x.tgz", "shasum": "A" * 40}
    base = "https://registry.npmjs.org/x"
    assert registry_module._tarball(item, base) == Tarball(
        "https://registry.npmjs.org/x.tgz", "sha1", "a" * 40
    )


def option(source: str, name: str = "a", position: int = 0, **files: str) -> str:
    found = package({"index.js": source, **{f"{k}.js": v for k, v in files.items()}})
    return found.state(JsSymbol("lib", "f", keyword=name, position=position)).value


@pytest.mark.parametrize(
    "source",
    [
        "export function f({ a, b: c = 1 }) {}",
        "export function f({ a, b } = {}) {}",
        "export const f = async ({ a, b }) => a;",
        "export const f = (o) => o.a + o.b;",
        "export const f = o => { const { a, b } = o; };",
        "function g(o) { if (!o) return; if (o && o.a) o.b(); }\nexport { g as f };",
        "exports.f = f;\nfunction f(o) { if (o) return o.a || o.b; }",
        "exports.f = void 0; const f = function (o) { return o.a + o?.b; }; exports.f = f;",
        "module.exports = { f({ a }) {}, f: ({ a, b }) => 1 }".replace("f({ a }) {}, ", ""),
        "Object.defineProperty(exports, 'f', { get: function () { return g; } });"
        "function g({ a, b }) {}",
        "export class f { x = 1; constructor(o) { this.a = o.a; this.b = o.b; } }",
        "export function f(o) { return g(1, o); } function g(x, { a, b }) {}",
    ],
)
def test_options_that_a_function_reads(source):
    assert (option(source, "a"), option(source, "q")) == ("exists", "missing")


def test_options_of_functions_in_other_files():
    other = "export function g({ a }) {}"
    for source in (
        "export { g as f } from './other.js';",
        "import { g } from './other.js'; export const f = g;",
        "import { g } from './other.js'; export function f(o) { g(o); }",
    ):
        assert option(source, "a", other=other) == "exists"
        assert option(source, "q", other=other) == "missing"
    stars = "export * from './other.js';"
    assert option(stars, "q", other="export function f({ a }) {}") == "missing"
    assert option("export function f(x, { a }) {}", "q", position=1) == "missing"


@pytest.mark.parametrize(
    "source",
    [
        "export function f({ a, ...rest }) {}",
        "export function f({ a, [k]: b }) {}",
        "export function f(o) { send(o); }",
        "export function f(o) { this.o = o; }",
        "export function f(o) { return { ...o }; }",
        "export function f(o) { return o[k]; }",
        "export function f(o) { return !o['q']; }",
        "export function f(o) { o = defaults(o); return o.a; }",
        "export function f(o) { return () => o; }",
        "export function f(o) { return arguments[0].q; }",
        "export function f({ a }) { return arguments[0].q; }",
        "export function f(...o) { return o.a; }",
        "export function f() { }",
        "export const f = wrap(({ a }) => 1);",
        "export let f = ({ a }) => 1; f = other;",
        "export class f extends Base {}",
        "export function f(o) { f(o); }",
        "export function f(o) { for (const k in o) x(k); }",
        "export function f(o) { const p = o; return p.q; }",
        "export function f(o) { return o || {}; }",
        "export function f(o) { g(...[1, 2], o); } function g(x, { a }, { q }) {}",
    ],
)
def test_options_that_are_uncertain(source):
    assert option(source, "q") == "unknown"


def test_new_options_are_found(project, monkeypatch, capsys):
    root = project("import { f } from 'lib';\nf('x', { a: 1, b });\nf({ b })")
    releases = {
        "1.0.0": {"index.mjs": "export function f(x, { a }) {}"},
        "1.1.0": {"index.mjs": "export function f(x, { a, b }) {}"},
    }
    monkeypatch.setattr(cli, "Registry", lambda url: FakeRegistry({"lib": releases}))
    assert found(root, capsys) == ["lib.f({ b }) 1.1.0"]


# -- hostile input -----------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "'" + "\\\n\\'" * 40_000,
        "import {" + "get " * 200_000 + "} from 'lib'",
        "if (version) {}" + " else if (version) {}" * 30_000,
        "try {} catch {} import 'lib';" * 30_000,
        "} = require('lib');" * 50_000,
        "import * this " * 40_000,
    ],
    ids=["quotes", "modifiers", "versions", "try", "braces", "import"],
)
def test_reading_a_hostile_file_is_fast(tmp_path, code):
    path = tmp_path / "a.js"
    path.write_text(code, encoding="utf-8")
    start = time.monotonic()
    find_usages(path)
    assert time.monotonic() - start < 15  # It took minutes.


def test_branches_about_versions_are_guards(tmp_path):
    path = tmp_path / "a.js"
    path.write_text(
        "import * as lib from 'lib';\n"
        "if (a) { lib.a(); } else if (version > 1) { lib.b(); } else { lib.c(); }\nlib.d();\n"
    )
    guarded = {u.symbol.name: u.guarded for u in find_usages(path) if u.symbol.name}
    assert guarded == {"a": False, "b": True, "c": True, "d": False}


@pytest.mark.parametrize(
    "files",
    [
        {"b.js": "".join(f"v{i} = require('./index');" for i in range(30_000))},
        {"b.js": "'./d';" * 3_000, "d/package.json": '{"a": [' + "1," * 200_000 + "1]}"},
        {"index.js": "exports.a = 1;" + "{" * 20_000 + "this.a;" * 20_000 + "}" * 20_000},
        {"index.js": "exports.a = 1;" + "factory(exports);" * 20_000},
    ],
    ids=["variables", "manifests", "this", "factory"],
)
def test_asking_a_hostile_package_is_fast(files):
    found = package({"index.js": "exports.a = 1;", **files})
    start = time.monotonic()
    assert states(found, "a") == "e"
    states(found, "z")
    assert time.monotonic() - start < 15


def test_many_versions_are_compared_quickly():
    class Many:
        def releases(self, name):
            versions = [SemVer((1, 0, i)) for i in range(40_000)]
            return dict.fromkeys(versions), versions[-2]

    start = time.monotonic()
    releases = NpmReleases(JsDependency("lib", [Range.parse("^1.0.0")]), Many())
    assert len(releases.versions) == 39_999
    assert time.monotonic() - start < 15


def test_ranges_with_too_many_conditions():
    assert Range.parse(" || ".join(["1.0.0"] * 100))
    for separator in ("||", " "):
        with pytest.raises(ValueError, match="too many"):
            Range.parse(separator.join(["1.0.0"] * 300))


def test_long_targets_are_not_multiplied():
    found = package({"a.js": ""}, exports={"./*": "*" * 1_000_000})
    tracemalloc.start()
    try:
        assert states(found, "z", specifier="lib/" + "a" * 1_000) == "u"
        assert tracemalloc.get_traced_memory()[1] < 10_000_000
    finally:
        tracemalloc.stop()


def test_packages_that_pass_on_others_cannot_ask_for_any_number(monkeypatch, tmp_path):
    bodies, downloads = {}, []

    def fake_get(url, limit, headers=None):
        name = url.rsplit("/", 1)[1]
        if name.endswith(".tgz"):
            downloads.append(name)
            return bodies[name], {}, url
        others = [f"{name}-{i}" for i in range(9)]
        manifest = {"name": name, "dependencies": dict.fromkeys(others, "1.0.0")}
        code = "".join(f"export * from '{other}';" for other in others)
        data = tarball({"p/package.json": json.dumps(manifest), "p/index.js": code})
        bodies[f"{name}.tgz"] = data
        dist = {"tarball": f"/{name}.tgz", "shasum": hashlib.sha1(data).hexdigest()}
        return json.dumps({"versions": {"1.0.0": {"dist": dist}}}).encode(), {}, url

    monkeypatch.setattr(registry_module, "get", fake_get)
    registry = Registry(cache=tmp_path)
    registry.budget = Budget(packages=30)
    releases, _ = registry.releases("lib")
    found = registry.package(releases[SemVer((1, 0, 0))])
    assert states(found, "z") == "u"
    assert len(downloads) == 31


def test_files_that_were_not_read_are_unknown(monkeypatch):
    monkeypatch.setattr(package_module, "MAX_READ", 10)
    found = package({"index.mjs": "export const a = 1;"}, main="index.mjs")
    assert states(found, "a", "default", "other") == "uum"


def test_only_some_tokens_are_kept(monkeypatch):
    cache = TokenCache(10)
    monkeypatch.setattr(package_module, "TOKENS", cache)
    files = {f"{i}.js": f"var a{i} = require('./index');" for i in range(5)}
    found = package({"index.js": "exports.a = 1;", **files})
    assert states(found, "a", "z") == "em"
    assert len(cache.files) == 1 and cache.size == sum(map(len, cache.files.values()))


def test_a_large_file_is_not_read(project, capsys):
    root = project("import { g } from 'lib';" + " " * 5 * 2**20)
    assert cli.main([str(root)]) == 2
    assert "larger than 4 MB" in capsys.readouterr().out


def test_links_out_of_the_project_are_not_read(tmp_path):
    root = tmp_path / "app"
    root.mkdir()
    (tmp_path / "secret.js").write_text("import 'lib';")
    (root / "a.js").write_text("import 'lib';")
    (root / "package.json").write_text("{}")
    try:
        (root / "b.js").symlink_to(tmp_path / "secret.js")
        (root / "c.js").symlink_to(root / "a.js")
    except OSError:
        pytest.skip("links are not allowed here")
    found = load_project(root)
    assert found.sources == [root / "a.js", root / "c.js"]
    assert found.skipped == [("b.js", "is a link to a file outside of the project")]


def test_sources_outside_of_the_project_are_refused(tmp_path, capsys):
    (tmp_path / "app").mkdir()
    manifest = {"depfloor": {"source": [".."]}}
    (tmp_path / "app/package.json").write_text(json.dumps(manifest))
    assert is_inside(tmp_path / "app/x", tmp_path / "app")
    assert cli.main([str(tmp_path / "app")]) == 2
    assert "outside of the project" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("integrity", "algorithm"),
    [
        ("sha256-" + "A" * 43 + "=", "sha256"),
        ("sha1-x sha384-" + "A" * 64, "sha384"),
        ("sha256-x sha512-" + "A" * 86 + "==?x", "sha512"),
        ("sha1-AAAA", "sha1"),
        ("", "sha1"),
        ("sha512-AAAA", ""),
        ("md5-AAAA", ""),
    ],
)
def test_the_best_checksum_counts(integrity, algorithm, tmp_path):
    item = {"tarball": "/x.tgz", "shasum": "a" * 40, "integrity": integrity}
    found = registry_module._tarball(item, "https://r.example/x")
    if algorithm:
        assert found.algorithm == algorithm and found.digest
        return
    with pytest.raises(PackageIndexError, match="no usable checksum"):
        Registry(cache=tmp_path).fetch(found)


@pytest.mark.parametrize("line", ["import typeof A from './a';", "import type { A } from './a';"])
def test_flow_types_in_a_commonjs_file(line):
    code = f"'use strict';\n{line}\nmodule.exports = {{ get View() {{ return 1; }} }};\n"
    found = package({"index.js": code})
    assert found.state(JsSymbol("lib", "View")) is not State.MISSING
