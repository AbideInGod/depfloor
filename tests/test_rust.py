from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from depfloor import index
from depfloor.api import State
from depfloor.cli import main
from depfloor.javascript.semver import SemVer
from depfloor.rust import registry as registry_module
from depfloor.rust.crate import Crate, RustSymbol
from depfloor.rust.registry import CrateRegistry, parse_requirement
from depfloor.rust.tokens import tokenize, use_tree
from depfloor.rust.usage import find_usages


def make_crate(source: str | dict[str, str], manifest: str = "", **others: Crate) -> Crate:
    files = source if isinstance(source, dict) else {"src/lib.rs": source}
    contents = {path: text.encode() for path, text in files.items()}
    text = '[package]\nname = "lib"\nedition = "2021"\n' + manifest
    return Crate({"Cargo.toml": text.encode(), **contents}, lambda name, _: others.get(name))


def state(crate: Crate, path: str) -> State:
    return crate.state(RustSymbol(("lib", *path.split("::"))))


@pytest.mark.parametrize(
    ("source", "path", "expected"),
    [
        ("pub fn f() {}", "f", State.EXISTS),
        ("pub fn f() {}", "g", State.MISSING),
        ("fn f() {}", "f", State.MISSING),
        ("pub(crate) fn f() {}", "f", State.MISSING),
        ("pub(crate) fn f() {} pub fn g() {}", "g", State.EXISTS),
        ("pub const unsafe extern \"C\" fn f() -> [u8; 2] { [0; 2] }", "f", State.EXISTS),
        ("pub const A: S = S { a: 1 }; pub static mut B: u8 = 1;", "B", State.EXISTS),
        ("pub struct S; pub struct T(u8); pub struct U<T> where T: A { a: T }", "U", State.EXISTS),
        ("pub enum E { A(u8), #[doc = \"x\"] B { c: u8 }, C = 3 }", "E::C", State.EXISTS),
        ("pub enum E { A(u8), B { c: u8 } }", "E::D", State.MISSING),
        ("pub enum E { A } impl E { pub fn new() {} }", "E::new", State.EXISTS),
        ("pub mod a { pub mod b { pub fn f() {} } }", "a::b::f", State.EXISTS),
        ("pub mod a { pub mod b { } }", "a::b::f", State.MISSING),
        ("mod a { pub fn f() {} } pub use a::f;", "f", State.EXISTS),
        ("mod a { pub fn f() {} } pub use a::f;", "a", State.MISSING),
        ("mod a { pub fn f() {} } pub use self::a::*;", "f", State.EXISTS),
        ("mod a { pub fn f() {} } pub use crate::a::*;", "g", State.MISSING),
        ("mod a { pub fn f() {} } use a::*;", "f", State.MISSING),
        ("pub mod a { pub use super::b::*; } mod b { pub use super::a::*; }",
         "a::x", State.MISSING),
        ("mod a { pub enum E { A } } pub use a::E::{self, *};", "A", State.EXISTS),
        ("pub use std::fmt::*;", "f", State.UNKNOWN),
        ("pub use other::*;", "f", State.UNKNOWN),
        ("#[macro_export] macro_rules! m { () => {} }", "m", State.EXISTS),
        ("macro_rules! m { () => {} }", "m", State.MISSING),
        ("macro_rules! m { ($n:ident) => { pub fn $n() {} } } m!(f);", "f", State.UNKNOWN),
        ("macro_rules! m { ($n:ident) => { pub fn $n() {} } } m!(f);", "g", State.MISSING),
        ("outside::m!(f);", "g", State.UNKNOWN),
        ("include!(\"other.rs\");", "g", State.UNKNOWN),
        ("macro_rules! m { () => { paste! {} } } m!();", "g", State.UNKNOWN),
        ("cfg_if::cfg_if! { if #[cfg(unix)] { pub fn f() {} } }", "f", State.EXISTS),
        ("#[outside] pub fn f() {}", "g", State.UNKNOWN),
        ("#[derive(Debug, Clone)] pub struct S;", "T", State.MISSING),
        ("#[derive(Builder)] pub struct S;", "SBuilder", State.UNKNOWN),
        ("#[cfg(test)] mod a { pub fn f() {} } pub fn g() {}", "g", State.EXISTS),
        ("pub mod a;", "a::f", State.UNKNOWN),
        ("/* /* pub */ fn */ pub fn f<'a>(x: &'a str) { let c = '\"'; }", "f", State.EXISTS),
        ("pub fn f() { r#\"} \" pub fn g() {}\"#; }", "g", State.MISSING),
        ("pub fn f() { ", "g", State.UNKNOWN),
        ("extern \"C\" { pub fn f(); }", "f", State.EXISTS),
        ("pub trait T { fn a(); const B: u8; }", "T::a", State.EXISTS),
        ("pub struct S; impl S { fn a() {} }", "S::b", State.MISSING),
        ("pub struct S; impl S { fn a() {} }", "S::from", State.UNKNOWN),
        ("pub struct S; impl outside::T for S {}", "S::b", State.UNKNOWN),
        ("#[derive(Serialize)] pub struct S;", "S::b", State.UNKNOWN),
        ("pub trait T {} pub struct S; impl T for S {}", "S::b", State.MISSING),
        ("pub trait T: outside::U<u8> {} pub struct S; impl T for S {}", "S::b", State.UNKNOWN),
        ("pub trait T: outside::U {}", "T::b", State.UNKNOWN),
        ("bitflags::bitflags! { pub struct S: u8 { const A = 1; } }", "S::b", State.UNKNOWN),
        ("#[derive(Serialize)] pub enum E { A }", "E::Bcd", State.MISSING),
        ("#[derive(Serialize)] pub enum E { A }", "E::BCD", State.UNKNOWN),
        ("#[cfg_attr(not(test), macro_export)] macro_rules! m { () => {} }", "m", State.EXISTS),
        ("mod a { macro_rules! n { ($n:ident) => { #[macro_export] macro_rules! $n { () => {} } } }"
         " n!(m); }", "m", State.UNKNOWN),
        ("mod a { include!(\"b.rs\"); }", "m", State.UNKNOWN),
        ("fn f() { #[macro_export] macro_rules! m { () => {} } }", "m", State.UNKNOWN),
        ("macro_rules! m { ($n:ident) => { #[derive(Builder)] pub struct $n; } } m!(S);",
         "SBuilder", State.UNKNOWN),
        ("macro_rules! m { ($n:ident) => { outside::gen!{ $n } } } m!(S);", "T", State.UNKNOWN),
        ("macro_rules! m { ($(#[$a:meta])* $n:ident) => { $(#[$a])* pub struct $n; } } m!(S);",
         "T", State.MISSING),
        ("#[cfg_attr(feature = \"b\", bon::builder)] pub fn s() {}", "S", State.UNKNOWN),
        ("mod a { pub struct S; outside::m!(S); } pub use a::S;", "S::b", State.UNKNOWN),
        ("mod a { #[outside] pub struct S; } pub use a::S;", "S::b", State.UNKNOWN),
        ("pub struct S; impl S { outside::m!(); }", "S::b", State.UNKNOWN),
        ("pub struct S; #[outside] impl S { }", "S::b", State.UNKNOWN),
        ("pub struct S; impl S { fn a() { outside::m!(); } }", "S::b", State.MISSING),
        ("pub struct S; mod a { outside::m!(S); }", "S::b", State.UNKNOWN),
        ("macro_rules! m { ($n:ident) => { pub fn $n() {} } } m!(\"https://x\", f);",
         "f", State.UNKNOWN),
        ("mod other {} pub use ::other::*;", "f", State.UNKNOWN),
        ("mod c { e! { pub enum E { A => 1; B => 2 } } } pub use c::E::*;", "B", State.UNKNOWN),
        ("mod a; ", "a", State.MISSING),
        ("mod a { " * 60 + "}" * 60, "f", State.MISSING),
        ("{" * 3000 + "}" * 3000, "f", State.UNKNOWN),
        ("#[outside] pub mod a { }", "a::f", State.UNKNOWN),
        ("mod a { outside::column!(Foo); } pub use a::*;", "FooBuilder", State.UNKNOWN),
        ("macro_rules! file { ($n:ident) => { #[derive(Builder)] struct $n; } } file!(S);",
         "SBuilder", State.UNKNOWN),
        ("macro_rules! m { ($a:meta, $n:ident) => { #[$a] struct $n; } } m!(derive(Builder), S);",
         "SBuilder", State.UNKNOWN),
        ("macro_rules! m { () => { println!(); std::vec![] } } m!();", "f", State.MISSING),
        ("pub mod a { pub use ::*; }", "a::b", State.UNKNOWN),
        ("pub type S = Vec<u8>;", "S::b", State.UNKNOWN),
        ("#[cfg_attr(unix, path = \"b.rs\")] pub mod a { }", "a::b", State.UNKNOWN),
    ],
)  # fmt: skip
def test_items(source: str, path: str, expected: State) -> None:
    assert state(make_crate(source), path) is expected


def test_module_files() -> None:
    crate = make_crate(
        {
            "src/lib.rs": 'pub mod a; pub mod b; #[path = "x/y.rs"] pub mod c;',
            "src/a.rs": "pub mod inner;",
            "src/a/inner.rs": "pub fn f() {}",
            "src/b/mod.rs": "pub fn f() {}",
            "src/x/y.rs": "pub fn f() {}",
        }
    )
    for path in ("a::inner::f", "b::f", "c::f"):
        assert state(crate, path) is State.EXISTS
        assert state(crate, f"{path}2") is State.MISSING


def test_path_attributes_start_at_the_file() -> None:
    files = {"src/lib.rs": "pub mod a;", "src/a.rs": '#[path = "b.rs"] pub mod c;'}
    crate = make_crate({**files, "src/a/b.rs": "", "src/b.rs": "pub fn f() {}"})
    assert state(crate, "a::c::f") is State.EXISTS


@pytest.mark.parametrize(
    "files",
    [
        {"src/lib.rs": '#[path = "x.rs"] mod a;', "src/x.rs": '#[path = "x.rs"] mod a;' * 2},
        {f"src/{n}.rs": f'#[path = "{n + 1}.rs"] mod a;' * 2 for n in range(40)}
        | {"src/lib.rs": '#[path = "0.rs"] mod a;'},
        {"src/lib.rs": "outside::m!();" + "macro_rules! m { () => { #[" + "#[" * 20_000 + "] } }"},
        {
            "src/lib.rs": "".join(
                f"macro_rules! m{n} {{ () => {{ m{n + 1}!{{}} }} }} m{n}!();" for n in range(3000)
            )
        },
        {"src/lib.rs": '"' + '\\"' * 100_000},
    ],
)
def test_hostile_crates_are_unknown_but_quick(files: dict[str, str]) -> None:
    assert state(make_crate(files), "f") is State.UNKNOWN


def test_everything_of_a_2015_crate() -> None:
    files = {
        "Cargo.toml": b'[package]\nname = "lib"\n',
        "src/lib.rs": b"pub mod a { pub use ::*; } pub fn b() {}",
    }
    crate = Crate(dict(files))
    assert state(crate, "a::b") is State.EXISTS
    assert state(crate, "a::c") is State.MISSING


def test_doubts_about_other_crates_are_passed_on() -> None:
    deep = {f"src/{n}.rs": f'#[path = "{n + 1}.rs"] pub mod a;' for n in range(60)}
    other = make_crate({"src/lib.rs": '#[path = "0.rs"] pub mod a;', **deep})
    crate = make_crate("pub use other::*;", '[dependencies]\nother = "1"\n', other=other)
    assert state(crate, "f") is State.UNKNOWN


def test_invalid_manifest() -> None:
    assert state(make_crate("pub fn f() {}", f"x = {'1' * 5000}"), "f") is State.EXISTS


def test_names_of_other_crates() -> None:
    other = make_crate("pub fn f() {} pub mod m { pub fn g() {} }")
    source = "pub use other::*; pub use other::m as n; pub use other;"
    crate = make_crate(source, '[dependencies]\nother = "1"\n', other=other)
    for path in ("f", "m::g", "n::g", "other::m::g"):
        assert state(crate, path) is State.EXISTS
        assert state(crate, f"{path}2") is State.MISSING


def test_use_tree() -> None:
    tokens = tokenize("a::{self, b::{C as D, e::*}, f}, x;")
    found = [("::".join(path), name) for path, name, _ in use_tree(tokens, 0)[0]]
    assert found == [("a", "a"), ("a::b::C", "D"), ("a::b::e", "*"), ("a::f", "f"), ("x", "x")]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("use lib::a::{B, c as d}; fn f() { B::new(); d::e(); }",
         {"lib::a::B", "lib::a::c", "lib::a::B::new", "lib::a::c::e"}),
        ("fn f(x: lib::A) { ::lib::b(); lib::c!(); }", {"lib::A", "lib::b", "lib::c"}),
        ("fn f() { crate::lib::A; x.lib::<A>(); other::lib::B; }", set()),
        ("mod lib { } fn f() { lib::A; }", set()),
        ("#[cfg(test)] mod tests { use lib::A; }", set()),
        ("#![cfg(test)] use lib::A;", set()),
        ("macro_rules! m { ($lib:ident) => { $lib::new(); use $lib::A; } }", set()),
        ("use ::lib::A;", {"lib::A"}),
        ("use ::*;", set()),
        ("use other::Make; use lib::D; fn f() { D::make(); }", {"lib::D"}),
        ("use other::*; use lib::D; fn f() { D::make(); D::Variant; }",
         {"lib::D", "lib::D::Variant"}),
        ("use other::Used; use lib::D; fn f(u: Used) { D::make(); }", {"lib::D", "lib::D::make"}),
        ("// lib::A\n/* lib::B */ const X: &str = \"lib::C\";", set()),
    ],
)  # fmt: skip
def test_usages(tmp_path: Path, source: str, expected: set[str]) -> None:
    path = tmp_path / "a.rs"
    path.write_text(source, encoding="utf-8")
    found = {str(u.symbol) for u in find_usages(path, {"lib", "other"})}
    assert {x for x in found if x.startswith("lib")} == expected


def test_version_conditions_and_comments_are_guards(tmp_path: Path) -> None:
    path = tmp_path / "a.rs"
    path.write_text(
        "#[cfg(has_new)]\nuse lib::A;\nuse lib::B; // depfloor: ignore\n"
        '#[cfg(feature = "x")]\nuse lib::C;\n',
        encoding="utf-8",
    )
    found = {str(u.symbol): u.guarded for u in find_usages(path, {"lib"})}
    assert found == {"lib::A": True, "lib::B": True, "lib::C": False}


@pytest.mark.parametrize(
    ("declared", "allowed", "refused"),
    [
        ("1.2", "1.9.0", "2.0.0"),
        ("0.2", "0.2.9", "0.3.0"),
        ("1.*", "1.9.0", "2.0.0"),
        ("=1.2.3", "1.2.3", "1.2.4"),
        (">= 1.2, < 1.5", "1.4.9", "1.5.0"),
        ("~1.2", "1.2.9", "1.3.0"),
    ],
)
def test_requirements(declared: str, allowed: str, refused: str) -> None:
    parsed = parse_requirement(declared)
    assert parsed.allows(SemVer.parse(allowed))
    assert not parsed.allows(SemVer.parse(refused))


@pytest.mark.parametrize("declared", ["", "1.2 1.3", "1 || 2", "banana", "1,,2"])
def test_invalid_requirements(declared: str) -> None:
    with pytest.raises(ValueError):
        parse_requirement(declared)


@pytest.fixture
def crates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project that needs lib 1.1, and a registry with 1.0.0, 1.1.0 and a yanked 1.2.0."""
    bodies = {"config.json": json.dumps({"dl": "https://files.test/dl"}).encode()}
    lines = []
    for version, source in {
        "1.0.0": "pub fn old() {}",
        "1.1.0": "pub fn old() {} pub fn new() {}",
        "1.2.0": "",
    }.items():
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, text in {"Cargo.toml": "[package]", "src/lib.rs": source}.items():
                info = tarfile.TarInfo(f"lib-{version}/{name}")
                info.size = len(text)
                archive.addfile(info, io.BytesIO(text.encode()))
        data = buffer.getvalue()
        bodies[f"dl/lib/{version}/download"] = data
        lines.append(
            json.dumps(
                {"name": "lib", "vers": version, "yanked": version == "1.2.0",
                 "cksum": hashlib.sha256(data).hexdigest()}
            )
        )  # fmt: skip
    bodies["3/l/lib"] = "\n".join(lines).encode()

    def get(url: str, limit: int) -> tuple[bytes, None, str]:
        return bodies[url.split("/", 3)[3]], None, url

    monkeypatch.setattr(registry_module, "get", get)
    monkeypatch.setenv("DEPFLOOR_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / "app"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "1.0.0"\n\n[dependencies]\n'
        'lib = "1.0"  # keep\n\n[dev-dependencies]\nlib = "1.0"\n',
        encoding="utf-8",
    )
    (root / "src/main.rs").write_text("#[cfg(test)]\nmod checks;\nfn main() { lib::new(); }\n")
    (root / "src/checks.rs").write_text("fn f() { lib::newest(); }\n")
    return root


def test_command_line_and_fix(crates: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(crates)]) == 1
    output = capsys.readouterr().out
    assert "lib::new does not exist in lib 1.0.0" in output
    assert "added in 1.1.0" in output
    assert "newest" not in output
    main([str(crates), "--fix"])
    text = (crates / "Cargo.toml").read_text(encoding="utf-8")
    assert 'lib = "1.1.0"  # keep' in text
    assert text.count('"1.0"') == 1
    capsys.readouterr()
    assert main([str(crates)]) == 0


def test_fix_keeps_details(crates: Path) -> None:
    manifest = crates / "Cargo.toml"
    manifest.write_text(
        '[package]\nname = "app"\n[dependencies.renamed]\npackage = "lib"\n'
        "version = '>=1.0, <2'\nfeatures = [\"1.0\"]\n",
        encoding="utf-8",
    )
    (crates / "src/main.rs").write_text("fn main() { renamed::new(); }\n")
    main([str(crates), "--fix"])
    text = manifest.read_text(encoding="utf-8")
    assert "version = '>=1.1.0, <2'" in text
    assert 'features = ["1.0"]' in text


def test_fix_with_two_versions_of_a_crate(crates: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = crates / "Cargo.toml"
    manifest.write_text(
        '[package]\nname = "app"\n[dependencies]\nnewer = { package = "lib", version = "1.1" }\n'
        'older = { package = "lib", version = "1.0" }\n',
        encoding="utf-8",
    )
    (crates / "src/main.rs").write_text("fn main() { newer::new(); older::new(); }\n")
    main([str(crates), "--fix"])
    text = manifest.read_text(encoding="utf-8")
    assert 'newer = { package = "lib", version = "1.1" }' in text
    assert 'older = { package = "lib", version = "1.1.0" }' in text


def test_traits_of_the_project_add_functions(crates: Path) -> None:
    source = "trait Ext { fn make(); } fn main() { lib::Missing::make(); }"
    (crates / "src/main.rs").write_text(source)
    assert main([str(crates)]) == 0
    (crates / "src/main.rs").write_text("trait Ext { fn new(); } fn main() { lib::new(); }")
    assert main([str(crates)]) == 1


def test_inherited_and_unusual_dependencies(
    crates: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (crates.parent / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["app"]\n[workspace.dependencies]\nlib = "1.0"\n', encoding="utf-8"
    )
    (crates / "Cargo.toml").write_text(
        "[package]\nname = \"app\"\n[target.'cfg(unix)'.dependencies]\n"
        'lib.workspace = true\nlocal = { path = "../local" }\n',
        encoding="utf-8",
    )
    assert main([str(crates), "--verbose"]) == 1
    assert "lib::new" in capsys.readouterr().out
    assert main([str(crates.parent)]) == 2
    assert "each crate" in capsys.readouterr().err


def test_sources_outside_of_src(crates: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (crates / "tool").mkdir()
    (crates / "src/main.rs").replace(crates / "tool/main.rs")
    (crates / "tool/other").mkdir()
    (crates / "tool/other/Cargo.toml").write_text("[package]")
    (crates / "tool/other/lib.rs").write_text("fn f() { lib::unrelated(); }")
    with (crates / "Cargo.toml").open("a", encoding="utf-8") as file:
        file.write('[[bin]]\nname = "tool"\npath = "tool/main.rs"\n')
    assert main([str(crates), "--verbose"]) == 1
    output = capsys.readouterr().out
    assert "tool/main.rs:3:18" in output
    assert "unrelated" not in output


def test_changed_download_is_refused(crates: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = CrateRegistry("https://index.test")
    release = registry.releases("lib")[SemVer.parse("1.0.0")]
    monkeypatch.setattr(registry_module, "get", lambda url, limit: (b"changed", None, url))
    with pytest.raises(index.PackageIndexError, match="checksum"):
        registry.fetch(release)


@pytest.mark.parametrize("name", ["", "../etc", "a/b", "a b"])
def test_invalid_names_are_refused(name: str) -> None:
    with pytest.raises(index.PackageIndexError, match="invalid"):
        CrateRegistry().releases(name)
