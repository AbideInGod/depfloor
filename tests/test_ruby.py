from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
import time
from pathlib import Path

import pytest

from depfloor.api import ArchiveError, State
from depfloor.index import PackageIndexError
from depfloor.metadata import ProjectError
from depfloor.ruby import registry as registry_module
from depfloor.ruby.check import check
from depfloor.ruby.package import GemPackage, RubySymbol
from depfloor.ruby.project import load_project
from depfloor.ruby.registry import GemRegistry, read_gem
from depfloor.ruby.tokens import tokenize
from depfloor.ruby.usage import read_file
from depfloor.ruby.version import GemVersion, Requirement
from depfloor.upgrade import Upgrade


def make_package(source: str | dict[str, str]) -> GemPackage:
    files = source if isinstance(source, dict) else {"lib/a.rb": source}
    return GemPackage({path: text.encode() for path, text in files.items()})


def state(package: GemPackage, text: str) -> State:
    name, _, member = text.partition(".")
    return package.state(RubySymbol(name, member or None))


# -- versions ----------------------------------------------------------------


def test_version_order():
    order = "0.9 1.0.a 1.0.a.2 1.0.b1 1.0.0-rc1 1.0.rc1 1 1.0.1 1.2.b 1.2 1.10 2.0.0.pre 2"
    versions = [GemVersion.parse(text) for text in order.split()]
    assert versions == sorted(versions)
    assert GemVersion.parse("1.0.0-rc1") < GemVersion.parse("1.0.rc1")
    assert GemVersion.parse("1.0.0") == GemVersion.parse("1")
    assert hash(GemVersion.parse("1.0.0")) == hash(GemVersion.parse("1"))
    assert GemVersion.parse("1.0.a10") > GemVersion.parse("1.0.a9")
    assert GemVersion.parse("1.a.0") == GemVersion.parse("1.a")
    assert GemVersion.parse("5").release == (5, 0, 0)


@pytest.mark.parametrize("text", ["", "a", "1..2", "1.2 3", "v1", "1." + "9" * 400])
def test_what_is_not_a_version(text):
    with pytest.raises(ValueError):
        GemVersion.parse(text)


@pytest.mark.parametrize(
    ("parts", "allowed", "refused"),
    [
        (["~> 2.1"], "2.1 2.1.0 2.9.9", "2.0.9 3.0 3.0.0.rc1 2.2.0.beta1"),
        (["~> 2.1.3"], "2.1.3 2.1.10", "2.2.0 2.1.2"),
        (["~> 2"], "2.0 2.9", "3.0 1.9"),
        (["~> 2.1.0.rc1"], "2.1.0.rc1 2.1.0 2.1.5", "2.2.0 2.1.0.beta1"),
        ([">= 1.0", "< 3"], "1.0 2.9", "3.0 0.9 3.0.0.a"),
        ([">= 1.0, < 3"], "1.0 2.9", "3.0"),
        ([">= 1.0", "!= 1.5"], "1.4 1.6", "1.5 1.5.0"),
        (["1.2"], "1.2 1.2.0", "1.2.1"),
        (["> 1.2.a"], "1.2.b 1.2", "1.2.a"),
        ([], "0.1 9", "1.a"),
    ],
)
def test_requirements(parts, allowed, refused):
    requirement = Requirement.parse(parts)
    for text in allowed.split():
        assert requirement.allows(GemVersion.parse(text)), text
    for text in refused.split():
        assert not requirement.allows(GemVersion.parse(text)), text


def test_lower_bounds():
    assert Requirement.parse(["~> 1.0"]).has_floor
    assert not Requirement.parse([]).has_floor
    assert not Requirement.parse([">= 0", "< 3"]).has_floor
    for text in ("latest", ">= ", "=> 1", "~> x"):
        with pytest.raises(ValueError):
            Requirement.parse([text])


# -- tokens ------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "x = a / b / c\nclass A; end",
        "x = foo /end class/\nclass A; end",
        "return /end/ if x\nclass A; end",
        "puts(<<~X, <<-'Y')\n  end class #{if a then 'b' end}\n  X\n #{ end\n Y\nclass A; end",
        "x = [%w[end class], %i(if), %q{a {b} end}, %(#{a}) , %r{/end}x]\nclass A; end",
        "x = 5 % w\ny = a %w\nclass A; end",
        "a = b ? 'c' : ?d\nclass A; end",
        "def class; end\ndef self.if = 1\ndef x=(v) ; end\ndef a(b = {}) = b\nclass A; end",
        "x.class.end\nx&.if\nfoo(if: 1, end: 2)\nclass A; end",
        "while a.b { |c| c } do d end\nuntil x\n  y do end\nend\nclass A; end",
        "x = if a then b else c end\ny if z\nbegin; end while q\nclass A; end",
        "=begin\nend end\n=end\nclass A; end\n__END__\nend end {",
        "Given /^end [/]$/ do |x| end\nx = A /b\nclass A; end".replace("[/]", ""),
        "foo\n  # end\n  .bar do |x| x end\nclass A; end",
        '`end #{x}`; $\'; $"; @a; @@b; :"end"; :[]=; :end\nclass A; end',
        "def /(other) end\ndef `(x) end\nalias / end\nundef if\nclass A; end",
        "x <<1\nx << FOO\nclass << self; end\nclass A; end",
        'x = "a #{"b #{{c: 1}[:c]} end"} end"\nclass A; end',
        "case x\nin {a:} if a then 1\nend\nfor i in 1..2 do i end\nclass A; end",
        "{'end': 1, \"if\": 2}\nclass A; end",
        "eval <<-'end;', b\n x\nend;\nclass A; end",
    ],
)
def test_tokens_that_are_easy_to_get_wrong(source):
    assert tokenize(source).reliable
    package = make_package(source)
    assert state(package, "A") is State.EXISTS
    assert state(package, "A::B") is State.MISSING


@pytest.mark.parametrize(
    "source",
    ["class A", "end", "x = 'a", "x = (1]", 'x = "#{a', "x = <<~A\nb", "=begin\n", "def\n1"],
)
def test_what_cannot_be_followed_is_unknown(source):
    package = make_package({"lib/a.rb": source, "lib/b.rb": "module B; end"})
    if source != "x = <<~A\nb":  # Without its end, this is a shift.
        assert not tokenize(source).reliable
        assert state(package, "B::C") is State.UNKNOWN
    assert state(package, "B") is State.EXISTS


@pytest.mark.parametrize(
    "source",
    ["<<A\n" * 20000 + "A\n", "#\n" * 200000, "x = <<B\n" * 20000, "(" * 100000, '"#{' * 50000,
     "class A::" * 20000, "A = " * 50000, "/" * 100000, "%w" * 100000, "a ?" * 50000,
     "class A " + ", " * 100000, "A," * 50000, ":" * 100000, "#{" * 100000],
)  # fmt: skip
def test_hostile_source_does_not_take_long(source):
    start = time.monotonic()
    make_package(source)
    assert time.monotonic() - start < 15


# -- what a gem has ----------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "name", "expected"),
    [
        ("module A; class B; C = 1; end; end", "A::B::C", State.EXISTS),
        ("module A; class B; end; end", "A::C", State.MISSING),
        ("module A; end; class A::B; end", "A::B", State.EXISTS),
        ("module A; module B; end; module C; class B::D; end; end; end", "A::B::D", State.EXISTS),
        ("module A; class E < StandardError; end; F = Class.new(E); end", "A::F", State.EXISTS),
        ("module A; class E < StandardError; end; end", "A::E::X", State.MISSING),
        ("module A; class E < Other::Base; end; end", "A::E::X", State.UNKNOWN),
        ("module A; module M; X = 1; end; class B; include M; end; end", "A::B::X", State.EXISTS),
        ("module A; module M; X = 1; end; B = M; end", "A::B::X", State.EXISTS),
        ("module A; autoload :B, 'a/b'; end", "A::B", State.EXISTS),
        ("module A; autoload :B, 'a/b'; end", "A::B::C", State.UNKNOWN),
        ("module A; def self.const_missing(n) end; end", "A::B", State.UNKNOWN),
        ("module A; const_set(name, 1); end", "A::B", State.UNKNOWN),
        ("module A; const_set(:B, 1); end", "A::B", State.EXISTS),
        ("module A; end\nA.const_set(name, 1)", "A::B", State.UNKNOWN),
        ("module A; end\nA.const_set('B', 1)", "A::B", State.UNKNOWN),
        ('module A; end\nx.const_set("#{y}Error", 1)', "A::BError", State.UNKNOWN),
        ("module A; eval(code); end", "A::B", State.UNKNOWN),
        ('module A; eval "class #{x}; end"; end', "A::B", State.UNKNOWN),
        ("module A; class_eval <<~R\n def #{x}; end\n R\nend", "A::B", State.MISSING),
        ("module A; class_eval do; end; end", "A::B", State.MISSING),
        ("module A; NAMES = %w[B]; end", "A::B", State.UNKNOWN),
        ("module A; NAMES = %i[b_c]; end; x.const_set(y, z)", "A::BC", State.UNKNOWN),
        ("module A; X, Y = 1, 2; end", "A::X", State.UNKNOWN),
        ("module A; B = 1; private_constant :B; end", "A::B", State.UNKNOWN),
        ("module A; class << self; B = 1; end; end", "A::B", State.UNKNOWN),
        ("module A; # B is gone\nend", "A::B", State.MISSING),
        ("module A; S = Struct.new(:a) do; def b; end; end; end", "A::S", State.EXISTS),
        ("module A; class E; extend Z::Errors; end; end", "A::E::B", State.UNKNOWN),
        ("module A; class B; end; end; module Z; class C; end; end", "A::C", State.UNKNOWN),
        ("module A; def self.f; end; end", "A.f", State.EXISTS),
        ("module A; class << self; def f; end; end; end", "A.f", State.EXISTS),
        ("module A; extend self; def f; end; end", "A.f", State.EXISTS),
        ("module A; module_function\n def f; end; end", "A.f", State.EXISTS),
        ("module A; def self.f; end; end", "A.g", State.MISSING),
        ("module A; def g; end; end", "A.g", State.UNKNOWN),
        ("module A; def self.method_missing(*) end; end", "A.g", State.UNKNOWN),
        ("module A; end", "A.name", State.UNKNOWN),
        ("class A < B; end", "A.g", State.UNKNOWN),
        ("module A; extend Forwardable; end", "A.g", State.UNKNOWN),
        ("module A; attr_accessor :g; end", "A.g", State.UNKNOWN),
    ],
)
def test_state(source, name, expected):
    assert state(make_package(source), name) is expected


def test_files_that_define_names_in_other_ways():
    package = make_package({"lib/a.rb": "module A; end", "lib/a/http_client.rb": "x = 1"})
    assert state(package, "A::HTTPClient") is State.UNKNOWN
    package = make_package({"lib/a.rb": "module A; end", "lib/a/a.so": ""})
    assert state(package, "A::B") is State.UNKNOWN
    code = 'm = rb_define_module("A"); c = rb_define_class_under(m, "B", rb_cObject);'
    package = make_package({"lib/a.rb": "module A; end", "ext/a/a.c": code})
    assert state(package, "A::B") is State.EXISTS
    assert state(package, "A::C") is State.UNKNOWN
    package = make_package({"lib/a.rb": "module A; end", "spec/b.rb": "class A::B; end"})
    assert state(package, "A::B") is State.MISSING
    too_large = GemPackage({"lib/a.rb": b"module A; end", "lib/b.rb": None})
    assert state(too_large, "A::B") is State.UNKNOWN


def test_many_parents_do_not_take_long():
    modules = "".join(f"include X{i}\n" for i in range(60))
    start = time.monotonic()
    package = make_package(f"module A; {modules} class B < C; include D; end; end")
    assert state(package, "A::B::E") is State.UNKNOWN
    assert time.monotonic() - start < 5


def test_parents_in_a_circle():
    package = make_package("module A; class B < C; end; class C < B; end; D = E; E = D; end")
    assert state(package, "A::B::X") is State.MISSING
    assert state(package, "A::D::X") in (State.MISSING, State.UNKNOWN)


# -- gems and the registry ---------------------------------------------------


def tar(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def make_gem(files: dict[str, str], requires: dict[str, str] | None = None) -> bytes:
    text = "--- !ruby/object:Gem::Specification\nname: a\ndependencies:\n"
    for name, declared in (requires or {}).items():
        operator, version = declared.split()
        text += (
            f"- !ruby/object:Gem::Dependency\n  name: {name}\n"
            "  requirement: !ruby/object:Gem::Requirement\n    requirements:\n"
            f'    - - "{operator}"\n      - !ruby/object:Gem::Version\n'
            f"        version: '{version}'\n  type: :runtime\n  prerelease: false\n"
        )
    text += "require_paths:\n- lib\nrubygems_version: 3\n"
    data = gzip.compress(tar({name: content.encode() for name, content in files.items()}))
    return tar({"metadata.gz": gzip.compress(text.encode()), "data.tar.gz": data})


class Server:
    """Answers like rubygems.org, from ``{gem: {version: files}}``."""

    def __init__(self) -> None:
        self.answers: dict[str, bytes] = {}
        self.listed: dict[str, list[dict[str, object]]] = {}

    def add(
        self, name: str, version: str, source: str, requires: dict[str, str] | None = None
    ) -> None:
        data = make_gem({f"lib/{name}.rb": source}, requires)
        entry = {"number": version, "platform": "ruby", "sha": hashlib.sha256(data).hexdigest()}
        self.listed.setdefault(name, []).append(entry)
        self.answers[f"https://gems.test/downloads/{name}-{version}.gem"] = data

    def get(self, url: str, limit: int, headers: object = None) -> tuple[bytes, object, str]:
        name = url.rpartition("/")[2].removesuffix(".json")
        if "/versions/" in url and name in self.listed:
            return json.dumps(self.listed[name]).encode(), {}, url
        if url not in self.answers:
            raise PackageIndexError(f"HTTP 404 for {url}")
        return self.answers[url], {}, url


@pytest.fixture
def server(monkeypatch):
    found = Server()
    monkeypatch.setattr(registry_module, "get", found.get)
    return found


@pytest.fixture
def registry(server, tmp_path):
    return GemRegistry("https://gems.test", tmp_path / "cache")


def test_descriptions_with_other_margins():
    text = """dependencies:
  - !ruby/object:Gem::Dependency
    name: b
    requirement: !ruby/object:Gem::Requirement
      requirements:
        -
          - ">="
          - !ruby/object:Gem::Version
            version: 6.1.0
    type: :runtime
    version_requirements: !ruby/object:Gem::Requirement
      requirements:
        -
          - ">="
          - !ruby/object:Gem::Version
            version: 7.0
require_paths:
  - other
"""
    data = gzip.compress(tar({"other/a.rb": b"A = 1", "lib/b.rb": b"B = 1"}))
    package = read_gem(tar({"metadata.gz": gzip.compress(text.encode()), "data.tar.gz": data}))
    assert {name: r.text for name, r in package.requires.items()} == {"b": ">= 6.1.0"}
    assert state(package, "A") is State.EXISTS
    assert state(package, "B") is State.UNKNOWN


def test_checksums_and_platforms(server, registry):
    server.add("a", "1.0", "module A; end")
    server.listed["a"].append({"number": "2.0", "platform": "java", "sha": "0" * 64})
    server.listed["a"].append({"number": "x", "platform": "ruby", "sha": "0" * 64})
    releases = registry.releases("a")
    assert [str(v) for v in releases] == ["1.0"]
    server.answers["https://gems.test/downloads/a-1.0.gem"] += b"x"
    with pytest.raises(PackageIndexError, match="checksum"):
        registry.package(releases[GemVersion.parse("1.0")])
    with pytest.raises(PackageIndexError, match="invalid gem name"):
        registry.releases("../a")


@pytest.mark.parametrize(
    "data",
    [b"", b"x" * 1000, tar({}), tar({"data.tar.gz": b"x", "metadata.gz": b"y"}),
     tar({"data.tar.gz": b"x", "metadata.gz": gzip.compress(b"a: 1")}),
     tar({"data.tar.gz": gzip.compress(tar({})), "metadata.gz": gzip.compress(b"a" * 2**23)})],
)  # fmt: skip
def test_archives_that_are_not_gems(data):
    with pytest.raises(ArchiveError):
        read_gem(data)


# -- projects ----------------------------------------------------------------


def write(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def test_gemspec(tmp_path):
    text = """
    Gem::Specification.new do |s|
      s.add_dependency "a", "~> 1.0", ">= 1.0.2"
      s.add_runtime_dependency("b".freeze, [">= 2"])
      s.add_dependency 'c'
      s.add_development_dependency "d", "1"
      s.add_dependency "e", VERSION
      s.add_dependency "f", "~> #{x}"
      s.add_dependency name, "1"
      s.add_dependency "g", "1" if x
      s.add_dependency "h", "~> 1" # depfloor: ignore
    end
    """
    project = load_project(write(tmp_path, {"x.gemspec": text, "lib/x.rb": "", "spec/y.rb": ""}))
    declared = {d.name: d.declared for d in project.dependencies}
    assert declared == {"a": "~> 1.0, >= 1.0.2", "b": ">= 2", "c": ">= 0", "g": "1"}
    assert [name for name, _ in project.skipped] == ["e", "f", "line 9 of x.gemspec"]
    assert project.ignore == {"h"}
    assert [p.name for p in project.sources] == ["x.rb"]


def test_gemfile(tmp_path):
    text = """
    source "https://rubygems.org"
    gem "a", "~> 1.0"
    gem "b", "~> 1.0", group: :test
    gem "c", git: "https://example.org/c.git"
    gem "d", ">= 1", "< 3", require: false
    group :development, :test do
      gem "e", "1"
    end
    group :production do
      gem "f", "2"
    end
    source "https://gems.example.org" do
      gem "g", "2"
    end
    gem "h", :path => "h"
    """
    project = load_project(write(tmp_path, {"Gemfile": text, "app/x.rb": ""}))
    assert {d.name: d.declared for d in project.dependencies} == {
        "a": "~> 1.0", "d": ">= 1, < 3", "f": "2",
    }  # fmt: skip
    assert [name for name, _ in project.skipped] == ["c", "g", "h"]


def test_a_private_source_is_not_looked_up_elsewhere(tmp_path):
    text = 'source "https://gems.example.org"\ngem "a", "1"\n'
    project = load_project(write(tmp_path, {"Gemfile": text}))
    assert not project.dependencies and project.skipped


def test_manifests_that_cannot_be_read(tmp_path):
    with pytest.raises(ProjectError):
        load_project(tmp_path)
    with pytest.raises(ProjectError):
        load_project(write(tmp_path, {"x.gemspec": "Gem::Specification.new do |s|"}))


OLD = "module Lib; class Error < StandardError; end; end"
NEW = "module Lib; class Error < StandardError; end; class Retry; LIMIT = 1; end; end"


def run(root: Path, registry: GemRegistry, code: str, **others: str) -> list[str]:
    manifest = 'Gem::Specification.new do |s|\n  s.add_dependency "lib", "~> 1.0"\nend\n'
    files = {f"lib/{name}.rb": text for name, text in others.items()}
    write(root, {"x.gemspec": manifest, "lib/main.rb": code, **files})
    result = check(load_project(root), registry)
    assert not result.failed and not result.unparsed
    return [f"{f.symbol} {f.kind} {f.boundary}" for f in result.findings]


@pytest.fixture
def lib(server):
    server.add("lib", "1.0.0", OLD)
    server.add("lib", "1.1.0", NEW)
    server.add("lib", "1.2.0", NEW)
    server.add("lib", "2.0.0", "module Lib; end")
    return server


@pytest.mark.parametrize(
    "code",
    [
        "Lib::Retry.new",
        "Lib::Retry::LIMIT",
        "module App; class A < Lib::Retry; end; end",
        "module App; def a; b; rescue ::Lib::Retry; end; end",
        "module Lib; class Mine; def a = Retry.new; end; end",
        'x = "#{Lib::Retry}"',
        "x = <<~A\n  #{Lib::Retry}\nA",
        "begin; Lib::Retry; rescue ArgumentError; end",
    ],
)
def test_findings(code, lib, registry, tmp_path):
    assert run(tmp_path, registry, code) == ["Lib::Retry too-new 1.1.0"]


@pytest.mark.parametrize(
    "code",
    [
        "Lib::Error",
        "# Lib::Retry\nx = 'Lib::Retry'",
        "Lib::Retry if defined?(Lib::Retry)",
        "Lib::Retry if Lib.const_defined?(:Retry)",
        "Lib::Retry if Object.const_defined?('Lib::Retry')",
        "Lib::Retry if Gem::Version.new(Lib::VERSION) > Gem::Version.new('1')",
        "Lib::Retry if Lib::VERSION > '1.1'",
        "Lib::Retry if Gem.loaded_specs['lib'].version > x",
        "Lib::Retry if Lib.respond_to?(:x)",
        "begin; Lib::Retry; rescue NameError; end",
        "def a; Lib::Retry; rescue NameError; end",
        "Lib::Retry # depfloor: ignore",
        "module App; module Lib; end; Lib::Retry; end",
        "module Lib; class Retry; end; end; Lib::Retry",
        "module App; class A < Base; Lib2::Retry; end; end",
        "foo::Retry; self.class::Retry",
    ],
)
def test_no_findings(code, lib, registry, tmp_path):
    assert run(tmp_path, registry, code) == []


def test_files_that_are_only_loaded_for_some_versions(lib, registry, tmp_path):
    code = "require 'lib'\nrequire_relative 'retrying' if Lib::VERSION > '1.1'"
    assert run(tmp_path, registry, code, retrying="Lib::Retry") == []
    code = "module App; def self.a = defined?(Lib::Error) ? Retrying : nil; end"
    assert run(tmp_path, registry, code, retrying="module App::Retrying; Lib::Retry; end") == []


def test_constants_that_moved_to_another_gem(server, registry, tmp_path):
    server.add("lib", "1.0", OLD, {"extra": ">= 1"})
    server.add("lib", "1.1", NEW)
    server.add("extra", "1.0", "module Lib; class Retry; end; end")
    assert run(tmp_path, registry, "Lib::Retry") == []


def test_constants_that_moved_to_a_gem_that_is_optional_now(server, registry, tmp_path):
    server.add("lib", "1.0", NEW)
    server.add("lib", "1.1", OLD, {"extra": ">= 1"})
    server.add("lib", "1.2", OLD)
    server.add("extra", "1.0", "module Lib; class Retry; end; end")
    assert run(tmp_path, registry, "Lib::Retry") == []


def test_constants_that_may_come_from_a_gem_that_is_not_read(lib, registry, tmp_path):
    text = 'gem "lib", "~> 1.0"\ngem "lib-retry", path: "x"\n'
    write(tmp_path, {"Gemfile": text, "lib/a.rb": "Lib::Retry"})
    result = check(load_project(tmp_path), registry)
    assert not result.findings and result.unsure == [("lib", "Lib::Retry")]


def test_upgrades(lib, registry, tmp_path):
    lib.add("lib", "3.0.0.rc1", "")
    write(tmp_path, {"Gemfile": 'gem "lib", "~> 1.0"', "lib/a.rb": "Lib::Retry; Lib"})
    result = check(load_project(tmp_path), registry, upgrade=Upgrade.parse(["lib"]))
    assert [str(v) for v in result.versions["lib"]] == ["1.2.0", "2.0.0"]
    assert [(str(f.symbol), f.kind) for f in result.findings] == [("Lib::Retry", "removed")]


def test_gems_that_consist_of_others(server, registry, tmp_path):
    server.add("lib", "1.0", "", {"part": "= 1.0"})
    server.add("lib", "1.1", "", {"part": "= 1.1"})
    server.add("part", "1.0", OLD.replace("Lib", "Part"))
    server.add("part", "1.1", NEW.replace("Lib", "Part"))
    assert run(tmp_path, registry, "Part::Retry") == ["Part::Retry too-new 1.1"]


def test_places_and_guards(tmp_path):
    path = tmp_path / "a.rb"
    path.write_text("x = 1\nputs A::B.c, D\n", encoding="utf-8")
    places = read_file(path).places
    found = [(p.used.reference.names, p.used.member, p.line, p.column) for p in places]
    assert found == [(("A", "B"), "c", 2, 6), (("D",), None, 2, 14)]
