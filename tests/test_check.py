# ruff: noqa: E501
import pytest
from conftest import symbols
from packaging.version import Version

from depfloor.check import suggested_floors
from depfloor.usage import find_flags, find_usages


def lib(old: str, new: str, middle: str | None = None) -> dict:
    versions = {"1.0": {"lib/__init__.py": old}, "3.0": {"lib/__init__.py": new}}
    if middle is not None:
        versions["2.0"] = {"lib/__init__.py": middle}
    return {"lib": versions}


OLD = "def f(a): ...\nclass C:\n    def __init__(self, a): ...\n    def m(self): ...\n"
NEW = (
    "def f(a, b=1): ...\ndef g(): ...\nclass C:\n"
    "    def __init__(self, a, b=1): ...\n    def m(self): ...\n    def n(self): ...\n"
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("from lib import g", ["lib.g"]),
        ("import lib\nlib.g()", ["lib.g"]),
        ("import lib as l\nl.g()", ["lib.g"]),
        ("import lib\nlib.f(1, b=2)", ["lib.f(b=)"]),
        ("from lib import f as h\nh(1, b=2)", ["lib.f(b=)"]),
        ("from lib import C\nC(1, b=2)", ["lib.C(b=)"]),
        ("from lib import C\nC.n", ["lib.C.n"]),
        ("def x():\n    from lib import g\n    g(z=1)", ["lib.g"]),
        ("import lib\n@lib.g\ndef x(): ...", ["lib.g"]),
        (
            "if TYPE_CHECKING:\n    from lib import g\n"
            "def __getattr__(name):\n    from lib import g\n    return g",
            ["lib.g"],
        ),
        ("try:\n    import lib\nexcept ImportError:\n    lib = None\nlib.g()", ["lib.g"]),
        ("import lib\nx = [lib.g() for _ in y]", ["lib.g"]),
        # Fine at both ends.
        ("import lib\nlib.f(a=1)\nlib.C(a=1).m()", []),
        # Missing everywhere is not a matter of versions.
        ("import lib\nlib.nope\nlib.f(nope=1)", []),
        ("import lib\nlib.__version__", []),
    ],
)
def test_finds_symbols_newer_than_the_floor(run, code, expected):
    assert symbols(run(code, lib(OLD, NEW))) == expected


@pytest.mark.parametrize(
    "code",
    [
        "try:\n    from lib import g\nexcept ImportError:\n    g = None",
        "try:\n    from lib import g\nexcept Exception:\n    from lib import f as g",
        "import lib\nif hasattr(lib, 'g'):\n    lib.g()",
        "import lib\nif LIB_VERSION >= (2,):\n    lib.g()\nelse:\n    lib.f()",
        "import lib\nx = lib.g if hasattr(lib, 'g') else None",
        "import lib\ndef x():\n    if not hasattr(lib, 'g'):\n        return\n    lib.g()",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from lib import g",
        "import contextlib\nwith contextlib.suppress(ImportError):\n    from lib import g",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import lib\ndef x(a: lib.g): ...",
        "from __future__ import annotations\nimport lib\ndef x(a: lib.g) -> lib.g: ...",
        "from lib import g  # depfloor: ignore",
        "from lib import g  # depfloor: ignore\ng(z=1)",
        "x = '\f'\nfrom lib import g  # depfloor: ignore",
        "try:\n    from lib import g\nexcept ImportError:\n    g = None\nif g:\n    g(z=1)",
        "import lib\ndef x():\n    try:\n        lib.g\n    except AttributeError:\n"
        "        return\n    lib.g()",
    ],
)
def test_guarded_uses_are_not_reported(run, code):
    assert symbols(run(code, lib(OLD, NEW))) == []


@pytest.mark.parametrize(
    "code",
    [
        "import lib\ndef x(lib):\n    lib.g()",
        "import lib\ndef x():\n    global lib\n    lib = fake\ndef y():\n    lib.g()",
        "from lib import f\nfrom .compat import *\nf(b=1)",
        "import lib\nlib = other()\nlib.g()",
        "def x():\n    from lib import f\ndef y():\n    f(b=1)",
        "import lib\nx = [lib.g for lib in y]",
        "from lib import f\nclass K:\n    def f(self): ...\n    x = f(b=1)",
        "from .lib import g",
    ],
)
def test_other_bindings_with_the_same_name_are_not_confused(run, code):
    assert symbols(run(code, lib(OLD, NEW))) == []


@pytest.mark.parametrize(
    "old",
    [
        "def __getattr__(name): ...",
        "globals()['g'] = 1",
        "from elsewhere import *",
        "import sys\nsys.modules[__name__] = object()",
        "locals().update(g=1)",
        "helper(locals())",
        "for n in names:\n    setattr(me, n, 1)",
        "g = 1",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .x import g",
        "if x:\n    def g(): ...",
        "try:\n    from ._speed import g\nexcept ImportError:\n    pass",
        "for g in range(3): ...",
        "with open('x') as g: ...",
        "(g := 1)",
        "__all__ = ['g']",
        "def init():\n    global g\n    g = 1",
        "def (",
    ],
)
def test_an_uncertain_floor_is_not_reported(run, old):
    assert symbols(run("from lib import g", lib(old, NEW))) == []


@pytest.mark.parametrize(
    "old",
    [
        "for n, v in list(locals().items()): ...",
        "def x(o):\n    setattr(o, 'g', 1)",
        "def x():\n    return locals()",
    ],
)
def test_harmless_dynamic_code_does_not_hide_problems(run, old):
    assert symbols(run("from lib import g", lib(old, NEW))) == ["lib.g"]


@pytest.mark.parametrize("base", ["NamedTuple", "Generic[T]", "ABC"])
def test_members_of_classes_with_well_known_bases(run, base):
    old = (
        f"from typing import NamedTuple, Generic\nfrom abc import ABC\nclass C({base}):\n    a: int"
    )
    code = "import lib\nlib.C.a\nlib.C.n"
    assert symbols(run(code, lib(old, old + "\n    n: int = 1"))) == ["lib.C.n"]


@pytest.mark.parametrize(
    "old",
    [
        "def f(a, **kwargs): ...",
        "import functools\n@functools.wraps(x)\ndef f(a): ...",
        "from elsewhere import f",
        "f = make()",
        "def f(a): ...\ntry:\n    from ._speed import *\nexcept ImportError:\n    pass",
        "if x:\n    def f(a): ...\nelse:\n    def f(a, b): ...",
    ],
)
def test_uncertain_signatures_are_not_reported(run, old):
    assert symbols(run("import lib\nlib.f(b=1)", lib(old, NEW))) == []


@pytest.mark.parametrize(
    "old",
    [
        "from elsewhere import B\nclass C(B): ...",
        "class C(metaclass=M): ...",
        "@decorate\nclass C: ...",
        "class C: ...\nC.n = 1",
        "class C: ...\nsetattr(C, 'n', 1)",
        "class C: ...\ndef patch(c):\n    setattr(c, 'n', 1)",
        "class B:\n    def n(self): ...\nclass C(B): ...",
        "class C: ...\ndef p():\n    C.n = 1",
        "class B:\n    def __init_subclass__(cls):\n        cls.n = 1\nclass C(B): ...",
        "class C:\n    __slots__ = ('n',)",
    ],
)
def test_uncertain_classes_are_not_reported(run, old):
    assert symbols(run("import lib\nlib.C.n", lib(old, NEW))) == []


@pytest.mark.parametrize(
    "old",
    [
        "from elsewhere import E\nclass B:\n    def __init__(self): ...\nclass C(E, B): ...",
        "class B:\n    def __init__(self): ...\nclass C(dict, B): ...",
        "class A:\n    def __init__(self): ...\nclass X(A): ...\n"
        "class Y(A):\n    def __init__(self, b): ...\nclass C(X, Y): ...",
        "class C:\n    __new__ = make\n    def __init__(self): ...",
    ],
)
def test_uncertain_constructors_are_not_reported(run, old):
    assert symbols(run("import lib\nlib.C(b=1)", lib(old, NEW))) == []


def test_the_order_of_star_imports_is_not_guessed(run):
    def files(a: str, b: str) -> dict[str, str]:
        init = "from .a import *\nfrom .b import *"
        return {"lib/__init__.py": init, "lib/a.py": a, "lib/b.py": b}

    good, bad = "def f(a, b): ...", "def f(a): ..."
    packages = {"lib": {"1": files(bad, good), "2": files(good, good)}}
    assert symbols(run("import lib\nlib.f(b=1)", packages)) == []


def test_modules_shared_with_other_distributions(run):
    init = "__path__ = __import__('pkgutil').extend_path(__path__, __name__)"
    packages = {
        "lib": {"1": {"ns/__init__.py": init}, "2": {"ns/__init__.py": init, "ns/x.py": ""}}
    }
    assert symbols(run("import ns.x", packages)) == []


def test_names_that_a_parent_package_adds(run):
    init = "from . import core\ncore.g = 1"
    old = {"lib/__init__.py": init, "lib/core.py": ""}
    packages = {"lib": {"1": old, "2": {**old, "lib/core.py": "g = 1"}}}
    assert symbols(run("from lib.core import g", packages)) == []


def test_top_level_modules_that_come_and_go(run):
    packages = {
        "lib": {
            "1": {"lib/__init__.py": "", "before.py": "a = 1"},
            "2": {"lib/__init__.py": "", "after.py": "a = 1"},
        }
    }
    result = run("from before import a\nfrom after import a", packages)
    assert [(f.kind, str(f.symbol)) for f in result.findings] == [
        ("removed", "before"),
        ("too-new", "after"),
    ]


def test_own_modules_are_not_confused_with_a_dependency(run):
    packages = {"lib": {"1": {"lib.py": ""}, "2": {"lib.py": "", "app.py": "g = 1"}}}
    assert symbols(run("import lib\nfrom app import g", packages)) == []


def test_enum_members(run):
    old = "import enum\nclass E(enum.Enum):\n    A = 1\n"
    code = "import lib\nlib.E.A\nlib.E.B\nlib.E.__members__"
    assert symbols(run(code, lib(old, old + "    B = 2\n"))) == ["lib.E.B"]


def test_inherited_and_overloaded_signatures(run):
    template = (
        "from typing import overload\nclass B:\n    @overload\n    def __init__(self): ...\n"
        "    def __init__(self, a{}): ...\nclass C(B): ...\n"
    )
    packages = lib(template.format(""), template.format(", b=1"))
    assert symbols(run("import lib\nlib.C(b=1)", packages)) == ["lib.C(b=)"]


def test_symbols_are_followed_through_reexports(run):
    packages = {
        "lib": {
            v: {
                "lib/__init__.py": "from ._api import *\nfrom ._impl import f",
                "lib/_api.py": api,
                "lib/_impl.py": impl,
            }
            for v, api, impl in [
                ("1.0", "", "def f(a): ..."),
                ("2.0", "def g(): ...", "def f(a, b): ..."),
            ]
        }
    }
    assert symbols(run("import lib\nlib.g()\nlib.f(b=1)", packages)) == ["lib.f(b=)", "lib.g"]


def test_missing_module_is_reported_once(run):
    packages = {
        "lib": {
            "1.0": {"lib/__init__.py": ""},
            "2.0": {"lib/__init__.py": "", "lib/new.py": "def f(a): ..."},
        }
    }
    code = "import lib.new\nfrom lib.new import f\nf(a=1)"
    assert symbols(run(code, packages)) == ["lib.new"]


def test_two_ways_to_import_a_module_are_one_finding(run):
    packages = {
        "lib": {
            "1.0": {"lib/__init__.py": ""},
            "2.0": {"lib/__init__.py": "", "lib/new.py": ""},
        }
    }
    result = run("import lib.new\nfrom lib import new", packages)
    assert symbols(result) == ["lib.new"]
    assert [u.line for u in result.findings[0].usages] == [1, 2]


def test_boundary_and_suggestion(run):
    result = run("from lib import g", lib(OLD, NEW, middle=NEW))
    assert result.findings[0].boundary == Version("2.0")
    assert suggested_floors(result) == {"lib": Version("2.0")}


UNREADABLE = {"lib/__init__.py": "def __getattr__(n): ..."}
IGNORE = '[tool.depfloor]\nignore = ["lib.g"]\n'


def test_an_uncertain_boundary_suggests_the_first_proven_version(run):
    packages = lib(OLD, NEW)
    packages["lib"]["3.0rc1"] = UNREADABLE
    packages["lib"]["2.9"] = {"lib/__init__.py": OLD}
    packages["lib"]["3.1"] = packages["lib"].pop("3.0")
    packages["lib"]["3.0"] = UNREADABLE
    result = run("from lib import g", packages)
    assert result.findings[0].boundary is None
    assert suggested_floors(result) == {"lib": Version("3.1")}


def test_no_suggestion_to_skip_a_major_version_that_may_do(run):
    result = run("from lib import g", lib(OLD, NEW, middle=UNREADABLE["lib/__init__.py"]))
    assert result.findings[0].floor == Version("3.0")
    assert suggested_floors(result) == {}


def test_uncertain_names_are_listed(run):
    packages = lib(OLD, "def __getattr__(n): ...")
    result = run("import lib\nlib.g\nlib.g.h\nlib.g(x=1)\n", packages)
    assert result.findings == []
    assert result.unsure == [("lib", "lib.g")]
    unreadable = {"lib": {"1.0": {"lib.pyd": ""}, "2.0": {"lib.pyd": ""}}}
    result = run("import lib, collections\nlib.g\ncollections.OrderedDict\n", unreadable)
    assert {name for name, _ in result.unsure} <= {"lib"}
    assert not any("collections" in symbol for _, symbol in result.unsure)
    assert run("import lib\nif hasattr(lib, 'g'): lib.g\n", packages).unsure == []
    assert run("import lib\nlib.g\n", packages, extra=IGNORE).unsure == []
    assert run("import lib\nlib.g\n", lib(OLD, NEW)).unsure == []


def test_no_suggestion_when_the_boundary_is_very_uncertain(run):
    packages = lib(OLD, NEW)
    for minor in range(20):
        packages["lib"][f"2.{minor}"] = {"lib/__init__.py": "def __getattr__(n): ..."}
    result = run("from lib import g", packages)
    assert [str(f.symbol) for f in result.findings] == ["lib.g"]
    assert suggested_floors(result) == {}


def test_locating_goes_around_releases_that_cannot_be_read(run):
    packages = lib(OLD, NEW)
    unclear = {5, 9, 10, 11}
    for minor in range(20):
        code = "def __getattr__(n): ..." if minor in unclear else OLD if minor < 13 else NEW
        packages["lib"][f"2.{minor}"] = {"lib/__init__.py": code}
    assert run("from lib import g", packages).findings[0].boundary == Version("2.13")


def test_removed_at_the_newest_version(run):
    result = run("from lib import g", lib(NEW, OLD))
    assert [f.kind for f in result.findings] == ["removed"]
    assert suggested_floors(result) == {}


def test_a_dependency_without_floor_is_skipped_visibly(run):
    result = run("from lib import g", lib(OLD, NEW), dependencies='"lib"')
    assert result.findings == []
    assert result.skipped == [("lib", "no lower bound declared")]


def test_upper_bounds_and_exclusions_are_respected(run):
    result = run("from lib import g", lib(OLD, NEW, OLD), dependencies='"lib>=1,<3,!=1.0"')
    assert result.checked == [("lib", Version("2.0"), Version("2.0"))]


def test_shared_namespace_is_not_blamed_on_the_wrong_distribution(run):
    module = {"ns/__init__.py": "", "ns/x.py": ""}
    packages = {
        "one": {"1": {"ns/__init__.py": ""}, "2": module},
        "two": {"1": module, "2": module},
    }
    result = run("import ns.x", packages, dependencies='"one>=1", "two>=1"')
    assert result.findings == []


def test_namespace_package_without_init_is_uncertain(run):
    packages = {"lib": {"1": {"ns/a.py": ""}, "2": {"ns/a.py": "", "ns/b.py": ""}}}
    assert symbols(run("import ns.b", packages)) == []


@pytest.mark.parametrize("entry", ["lib", "Lib", "lib.g"])
def test_ignore_setting(run, entry):
    extra = f'[tool.depfloor]\nignore = ["{entry}"]\n'
    assert run("from lib import g\ng(z=1)", lib(OLD, NEW), extra=extra).findings == []


def test_unparsable_source_is_reported_as_skipped(run):
    result = run("def (", lib(OLD, NEW))
    assert len(result.unparsed) == 1


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ("import lib\nNEW = lib.VERSION >= (3,)", []),
        ("try:\n    import lib.x\n    NEW = True\nexcept ImportError:\n    NEW = False", []),
        ("import os\nNEW = os.name == 'nt'", ["lib.g"]),
    ],
)
def test_version_flags_from_other_files_are_guards(tmp_path, flag, expected):
    (tmp_path / "compat.py").write_text(flag, encoding="utf-8")
    code = "import lib\nfrom .compat import NEW\nif NEW:\n    lib.g()\n"
    (tmp_path / "use.py").write_text(code, encoding="utf-8")
    flags = find_flags(tmp_path / "compat.py")
    usages = find_usages(tmp_path / "use.py", flags)
    assert [str(u.symbol) for u in usages if str(u.symbol) == "lib.g" and not u.guarded] == expected


@pytest.mark.parametrize(
    ("compat", "use", "guarded"),
    [
        ("NEW: bool = VERSION >= (2, 0)", "from .a import NEW as N\nif N: lib.g()", True),
        ("NEW = VERSION >= (2, 0)", "from . import a\nif a.NEW: lib.g()", True),
        ("ok = VERSION >= (2, 0)", "def f(ok):\n    if ok: lib.g()", False),
        ("ok = VERSION >= (2, 0)", "if self.ok: lib.g()", False),
        ("ok = VERSION >= (2, 0)", "ok = 1\nif ok: lib.g()", False),
        ("client = make(api_version='3')", "from .a import client\nif client: lib.g()", False),
        ("try: x()\nexcept OSError: ok = False", "from .a import ok\nif ok: lib.g()", False),
    ],
)
def test_flags_only_count_where_they_are_visible(tmp_path, compat, use, guarded):
    (tmp_path / "a.py").write_text(compat, encoding="utf-8")
    (tmp_path / "b.py").write_text(f"import lib\n{use}", encoding="utf-8")
    usages = find_usages(tmp_path / "b.py", find_flags(tmp_path / "a.py"))
    assert [u.guarded for u in usages if str(u.symbol) == "lib.g"] == [guarded]


DATACLASS = (
    "from dataclasses import dataclass, field\nfrom typing import ClassVar\n@dataclass\nclass D:\n"
)


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("    a: int\n", "    a: int\n    b: int = 1\n", ["lib.D(b=)"]),
        ("    a: int\n", "    a: int\n    b: int = field(init=False)\n", []),
        ("    a: int\n", "    a: int\n    b: ClassVar[int] = 1\n", []),
        (
            "    a: int\n    def __init__(self, a): ...\n",
            "    a: int\n    def __init__(self, a, b): ...\n",
            ["lib.D(b=)"],
        ),
        ("    def __init__(self, **k): ...\n", "    b: int = 1\n", []),
    ],
)
def test_dataclasses(run, old, new, expected):
    result = run("import lib\nlib.D(b=1)", lib(DATACLASS + old, DATACLASS + new))
    assert symbols(result) == expected


def test_inherited_dataclass_fields_are_uncertain(run):
    old = DATACLASS.replace("class D:", "class D(Base):") + "    a: int\n"
    result = run("import lib\nlib.D(b=1)", lib(old, DATACLASS + "    b: int\n"))
    assert symbols(result) == []


GETATTR = "OLD = {'x': 1}\ndef __getattr__(name):\n"


@pytest.mark.parametrize(
    "old",
    [
        "    if name == 'x':\n        from os import path\n        return path\n"
        "    raise AttributeError(name)",
        "    if name in OLD:\n        return OLD[name]\n    raise AttributeError(name)",
        "    if name not in OLD:\n        raise AttributeError(name)\n    return load(name)",
        "    if name == 'x' or name in ('y', 'z'):\n        return load(name)\n"
        "    else:\n        raise AttributeError(name)",
    ],
)
def test_module_getattr_that_can_be_read(run, old):
    assert symbols(run("from lib import g", lib(GETATTR + old, NEW))) == ["lib.g"]
    # The names that it provides do exist.
    assert symbols(run("from lib import x", lib(GETATTR + old, "x = 1"))) == []


@pytest.mark.parametrize(
    "old",
    [
        "    return load(name)",
        "    if name == 'x':\n        return 1",
        "    if name in OLD:\n        return 1\n    return load(name)",
        "    if name in OLD:\n        return 1\n    value = load(name)\n    raise value",
        "    if name in OLD:\n        return 1\n    raise AttributeError\nOLD['g'] = 1",
        "    if name in OLD:\n        return 1\n    raise AttributeError\nOLD.update(more)",
        "    if name in 'fgh':\n        return 1\n    raise AttributeError",
        "    if name in OTHER:\n        return 1\n    raise AttributeError",
        "    if name.startswith('g'):\n        return 1\n    raise AttributeError",
        "    try:\n        return load(name)\n    except KeyError:\n        raise AttributeError",
    ],
)
def test_module_getattr_that_cannot_be_read(run, old):
    assert symbols(run("from lib import g", lib(GETATTR + old, NEW))) == []


def test_functions_that_only_read_the_namespace(run):
    reads = "def go(n):\n    print([k for k, v in n.items()])\ngo(locals())"
    writes = "def go(n):\n    n['g'] = 1\ngo(locals())"
    assert symbols(run("from lib import g", lib(reads, NEW))) == ["lib.g"]
    assert symbols(run("from lib import g", lib(writes, NEW))) == []


def test_code_for_running_a_file_as_a_script_does_not_count(run):
    old = "def f(a): ...\nif __name__ == '__main__':\n    from x import f, g"
    result = run("import lib\nlib.f(b=1)\nlib.g()", lib(old, NEW))
    assert symbols(result) == ["lib.f(b=)", "lib.g"]


@pytest.mark.parametrize(
    "before", ["class E(Exception):", "from typing import final\n@final\nclass E:"]
)
def test_constructors_of_exceptions_and_final_classes(run, before):
    old = f"{before}\n    def __init__(self, a): ..."
    new = f"{before}\n    def __init__(self, a, b): ..."
    assert symbols(run("import lib\nlib.E(b=1)", lib(old, new))) == ["lib.E(b=)"]


def test_what_is_only_used_with_a_guard_is_not_downloaded(run):
    result = run("try:\n    import lib\nexcept ImportError:\n    pass", lib(OLD, NEW))
    assert (result.unused, result.checked) == (["lib"], [])


def test_variants_of_one_package_are_skipped(run):
    packages = {name: lib(OLD, NEW)["lib"] for name in ("lib-cpu", "lib-gpu")}
    result = run("import lib\nlib.g()", packages, '"lib-cpu>=1", "lib-gpu>=1"')
    assert not result.findings
    assert result.skipped[0] == ("lib-cpu", "cannot be told apart from lib-gpu")


FROM_LITERAL = "_L = {'a': 1}\ndef __getattr__(name):\n    if name in _L: return 1\n    raise AttributeError(name)\n"


@pytest.mark.parametrize(
    "extra",
    [
        "import sys\nif sys.version_info >= (3, 8): _L = {'a': 1, 'g': 2}",
        "def add(d): d['g'] = 1\nadd(_L)",
        "M = _L\nM['g'] = 1",
        "for _L in [{'g': 1}]: pass",
        "_L, x = ['a', 'g'], 1",
    ],
)
def test_getattr_with_names_that_change_is_uncertain(run, extra):
    assert symbols(run("from lib import g", lib(NEW, FROM_LITERAL))) == ["lib.g"]
    assert symbols(run("from lib import g", lib(NEW, FROM_LITERAL + extra))) == []


@pytest.mark.parametrize(
    "code",
    [
        "def _i(self, a, b=1): ...\n@dataclass\nclass C:\n    a: int\n    __init__ = _i",
        "def _i(self, a, b=1): ...\n@dataclass\nclass C:\n    a: int\nsetattr(C, '__init__', _i)",
        "@dataclass\nclass C:\n    a: int\n    while True:\n        b: int = 1\n        break",
    ],
)
def test_dataclasses_with_a_replaced_init_are_uncertain(run, code):
    packages = lib(NEW, "from dataclasses import dataclass\n" + code)
    assert symbols(run("from lib import C\nC(1, b=2)", packages)) == []


def test_locating_downloads_only_so_much(monkeypatch):
    from depfloor.api import State
    from depfloor.check import MAX_LOCATE, Finding, _locate

    loaded = []

    class Releases:
        versions = list(range(500))

        def package(self, version):
            loaded.append(version)
            return self

        def state(self, symbol):
            return State.UNKNOWN

    finding = Finding("lib", "", "g", "too-new", 0, 499, None, [])
    _locate(Releases(), finding)
    assert len(loaded) <= MAX_LOCATE
    assert finding.boundary is None and finding.floor is None


HTTPX = """
from ._client import *
__all__ = ["Client"]
names = locals()
for name in __all__:
    setattr(names[name], "__module__", "lib")
"""


@pytest.mark.parametrize(
    ("package", "found"),
    [
        (HTTPX, ["lib.Client(new=)"]),
        (HTTPX + "names['Client'] = other\n", []),
        (HTTPX + "names.update(other)\n", []),
        (HTTPX.replace('"__module__"', '"__init__"'), []),
        (HTTPX + "from .other import *\n", ["lib.Client(new=)"]),
        (HTTPX + "from elsewhere import *\n", []),
    ],
)
def test_star_imports_listed_in_all(run, package: str, found: list[str]) -> None:
    def files(parameters: str) -> dict[str, str]:
        return {
            "lib/__init__.py": package,
            "lib/_client.py": f"class Client:\n    def __init__(self{parameters}): pass\n",
            "lib/other.py": "def f(): pass\n",
        }

    versions = {"1.0": files(""), "2.0": files(", new=None")}
    assert symbols(run("import lib\nlib.Client(new=1)\n", {"lib": versions})) == found


@pytest.mark.parametrize(
    ("exports", "found"),
    [
        ('__all__ = ["f"]', ["lib.g"]),
        ('__all__ = ("f",)', ["lib.g"]),
        ("", []),
        ('__all__ = ["f"]\n__all__ += other', []),
        ('__all__ = ["f"]\n__all__.append("g")', []),
        ('if x:\n    __all__ = ["f"]', []),
        ('__all__ = ["f", *other]', []),
    ],
)
def test_star_imports_only_bring_what_all_lists(run, exports: str, found: list[str]) -> None:
    def files(text: str) -> dict[str, str]:
        module = f"def f(): pass\ndef g(): pass\n{text}\n"
        return {"lib/__init__.py": "from .a import *\n", "lib/a.py": module}

    versions = {"1.0": files(exports), "2.0": files('__all__ = ["f", "g"]')}
    assert symbols(run("import lib\nlib.f()\nlib.g()\n", {"lib": versions})) == found


@pytest.mark.parametrize(
    "more",
    [
        {"lib/a.pyi": '__all__ = ["f"]\ndef f(): ...\n'},
        {"lib/b.py": "from . import a\na.__all__.append('g')\n"},
        {"lib/b.py": "globals()['__all__'] += ['g']\n"},
    ],
)
def test_lists_of_names_that_may_be_wrong(run, more: dict[str, str]) -> None:
    listed = '["f", "g"]' if "lib/a.pyi" in more else '["f"]'
    module = f"def f(): pass\ndef g(): pass\n__all__ = {listed}\n"
    old = {"lib/__init__.py": "from .a import *\n", "lib/a.py": module, **more}
    new = {"lib/__init__.py": "def g(): pass\n"}
    assert symbols(run("import lib\nlib.g()\n", {"lib": {"1.0": old, "2.0": new}})) == []


@pytest.mark.parametrize("call", ["add(C)", "tools.add(C, 1)"])
def test_functions_may_add_to_a_class(run, call: str) -> None:
    old, new = f"class C: pass\n{call}\n", "class C:\n    def f(self): pass\n"
    versions = {"1.0": {"lib/__init__.py": old}, "2.0": {"lib/__init__.py": new}}
    assert symbols(run("import lib\nlib.C.f\n", {"lib": versions})) == []


COMPUTES = "def add(c):\n    for k in names: setattr(c, k, 1)\n"


@pytest.mark.parametrize("call", ["add(C)", "for c in (C,): add(c)", "x = add(C)", "add(c=C)"])
def test_other_modules_may_add_to_a_class(run, call: str) -> None:
    old = {
        "lib/__init__.py": f"from .c import C\nfrom .u import add\n{call}\n",
        "lib/c.py": "class C: pass\n",
        "lib/u.py": COMPUTES,
    }
    new = {"lib/__init__.py": "class C:\n    def f(self): pass\n"}
    versions = {"1.0": old, "2.0": new}
    assert symbols(run("import lib\nlib.C.f\n", {"lib": versions})) == []
    assert symbols(run("import lib\nlib.C().f\n", {"lib": versions})) == []
    versions["1.0"] = old | {"lib/__init__.py": "from .c import C\n"}
    assert symbols(run("import lib\nlib.C.f\n", {"lib": versions})) == ["lib.C.f"]
