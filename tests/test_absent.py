import json

from conftest import symbols

from depfloor import report

LIB = {
    "1.0": {"lib.py": "def a(): pass\nclass C:\n    def m(self): pass"},
    "2.0": {"lib.py": "def a(): pass\nclass C:\n    def m(self): pass"},
}


def absent(result) -> list[str]:
    return [str(a.symbol) for a in result.absent]


def test_names_that_no_allowed_version_has(run, tmp_path):
    result = run("import lib\nlib.a()\nlib.b()\nlib.D().x()\nlib.C().n()\n", {"lib": LIB})
    assert symbols(result) == []
    assert absent(result) == ["lib.C().n", "lib.D", "lib.b"]
    text = report.text(result, tmp_path)
    assert "warning: lib.b does not exist in lib 1.0, nor in 2.0" in text
    found = json.loads(report.as_json(result, tmp_path))
    assert [a["symbol"] for a in found["absent"]] == ["lib.C().n", "lib.D", "lib.b"]


def test_a_version_that_is_pinned(run, tmp_path):
    result = run("import lib\nlib.b()\n", {"lib": LIB}, '"lib==1.0"')
    assert "warning: lib.b does not exist in lib 1.0\n" in report.text(result, tmp_path)


def test_what_the_code_expects_or_ignores(run):
    code = "import lib\nif hasattr(lib, 'b'):\n    lib.b()\nlib.c()  # depfloor: ignore\n"
    assert absent(run(code, {"lib": LIB})) == []
    code = "import lib\nlib.b()\n"
    assert absent(run(code, {"lib": LIB}, extra='[tool.depfloor]\nignore = ["lib.b"]\n')) == []


def test_names_that_another_file_adds(run):
    lib = {"1.0": {"lib.py": "globals().update(x=1)"}, "2.0": {"lib.py": "globals().update(x=1)"}}
    assert absent(run("import lib\nlib.b()\n", {"lib": lib})) == []
