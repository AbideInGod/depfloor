import pytest
from conftest import symbols


def both(old: str, new: str) -> dict:
    return {"lib": {"1.0": {"lib.py": old}, "2.0": {"lib.py": new}}}


@pytest.mark.parametrize(
    ("old", "new", "call", "reason"),
    [
        ("def f(a, b=1): pass", "def f(a): pass", "f(1, 2)", "at most 1 positional argument,"),
        ("def f(a, b=1): pass", "def f(a, *, b=1): pass", "f(1, 2)", "at most 1 positional"),
        ("def f(a, b=1): pass", "def f(a, *, b=1): pass", "f(1, b=2)", None),
        ("def f(a): pass", "def f(a, b): pass", "f(1)", "requires `b`"),
        ("def f(a): pass", "def f(a, b): pass", "f(1, b=2)", "no parameter `b`"),
        ("def f(a): pass", "def f(a, *, b): pass", "f(1)", "requires `b`"),
        ("def f(a): pass", "def f(a, *, b=1): pass", "f(1)", None),
        ("def f(a): pass", "def f(a, *b): pass", "f(1, 2)", "at most 1 positional argument,"),
        ("def f(a, b=1): pass", "def f(b, a=1): pass", "f(1, b=2)", "`b` is given twice"),
        ("def f(a): pass", "def f(a, b): pass", "f(*x)", None),
        ("def f(a): pass", "def f(a, b): pass", "f(**x)", None),
        ("def f(a): pass", "@deco\ndef f(a, b): pass", "f(1)", None),
        ("def f(a): pass", "def f(a, b): pass\nf = other(f)", "f(1)", None),
        ("def f(a): pass", "if x:\n def f(a): pass\nelse:\n def f(a, b): pass", "f(1)", None),
        ("def f(a): pass", "def f(): pass\nglobals()['f'] = g", "f(1)", None),
        ("def f(a): pass", "def f(): pass\nimport sys\nsys.modules[__name__].f = g", "f(1)", None),
        ("class f:\n def __init__(self, a): pass",
         "class B:\n def __init_subclass__(cls): wrap(cls)\nclass f(B):\n def __init__(self): pass",
         "f(1)", None),
        ("class f:\n def m(self, a): pass",
         "class f:\n def m(self): pass\n def __getattribute__(self, n): pass", "f().m(1)", None),
        # Classes
        ("class f:\n def __init__(self, a): pass", "class f:\n def __init__(self): pass",
         "f(1)", "at most 0 positional arguments, not 1"),
        ("class f:\n def __init__(self, a): pass", "class f:\n pass", "f(1)", None),
        ("class f:\n def __init__(self, a): pass",
         "class f(metaclass=M):\n def __init__(self): pass", "f(1)", None),
        ("class f:\n def __init__(self, a): pass",
         "class B(metaclass=M): pass\nclass f(B):\n def __init__(self): pass", "f(1)", None),
        ("class f:\n def m(self, a): pass", "class f:\n def m(self): pass",
         "f().m(1)", "at most 0 positional"),
        ("class f:\n def m(self, a): pass", "class f:\n def m(self): pass", "f.m(x, 1)",
         "at most 1 positional argument,"),
        ("class f:\n @classmethod\n def m(c, a): pass", "class f:\n @classmethod\n def m(c): pass",
         "f.m(1)", "at most 0 positional"),
        ("class f:\n @staticmethod\n def m(a): pass", "class f:\n @staticmethod\n def m(): pass",
         "f().m(1)", "at most 0 positional"),
        ("class f:\n def m(self): pass", "class f:\n def m(*args): pass", "f().m(1)", None),
    ],
)  # fmt: skip
def test_changed_functions(run, old, new, call, reason):
    result = run(f"import lib\nlib.{call}\n", both(old, new))
    if reason is None:
        assert not result.findings
        return
    [finding] = result.findings
    text = finding.reason or f"no parameter `{finding.symbol.keyword}`"
    assert reason in text
    assert str(finding.boundary) == "2.0"


def test_a_missing_name_is_reported_once(run):
    old, new = "def f(a): pass", "def f(a, *, b): pass"
    result = run("import lib\nlib.f(1, b=2)\n", both(old, new))
    assert symbols(result) == ["lib.f(b=)"]
    result = run("import lib\nlib.g(1, b=2)\n", both(old, "def g(a, b): pass"))
    assert symbols(result) == ["lib.g"]


@pytest.mark.parametrize("call", ["f(1, 2)", "f(1, b=2)"])
def test_another_package_may_have_the_function(run, call):
    """Such as pandas and pandas-stubs."""
    stubs = {"1.0": {"lib-stubs/__init__.pyi": ""}, "2.0": {"lib-stubs/__init__.pyi": ""}}
    real = {"1.0": {"lib/__init__.py": "@deco\ndef f(a, b): pass"}}
    old = {"1.0": {"lib/__init__.py": "def f(a, b): pass"}, "2.0": {"lib/__init__.py": ""}}
    packages = {"lib": real, "other": old, "third": stubs}
    result = run(f"import lib\nlib.{call}\n", packages, '"lib>=1", "other>=1"')
    assert not result.findings


@pytest.mark.parametrize(
    "patch", ["lib.f = g", "lib.C.m = g", "lib.C.__init__ = g", "setattr(lib, 'f', g)\nlib.C.m = 1"]
)
def test_another_module_may_replace_it(run, patch):
    old = "def f(a): pass\nclass C:\n def __init__(self, a): pass\n def m(self, a): pass"
    new = "def f(): pass\nclass C:\n def __init__(self): pass\n def m(self): pass"
    call = {"lib.f = g": "lib.f(1)", "lib.C.__init__ = g": "lib.C(1)"}.get(patch, "lib.C.m(x, 1)")
    versions = {
        v: {"lib/__init__.py": text, "lib/other.py": f"import lib\n{patch if v == '2.0' else ''}"}
        for v, text in (("1.0", old), ("2.0", new))
    }
    assert not run(f"import lib\n{call}\n", {"lib": versions}).findings


def test_guards(run):
    code = "import lib\ntry:\n    lib.f(1, 2)\nexcept TypeError:\n    lib.f(1)\n"
    assert not run(code, both("def f(a, b=1): pass", "def f(a): pass")).findings
