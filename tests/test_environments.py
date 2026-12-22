import json
from pathlib import Path

import pytest
from conftest import FakeIndex, symbols

from depfloor import cli, environments, notebook
from depfloor.check import check
from depfloor.project import load_project
from depfloor.upgrade import read_lock
from depfloor.usage import find_usages

LIB = {
    "1.0": {"lib/__init__.py": "def a(): pass"},
    "1.5": {"lib/__init__.py": "def a(): pass\ndef b(): pass"},
    "2.0": {"lib/__init__.py": "def b(): pass"},
}
CODE = "import lib\nlib.b()\n"


def book(*cells: str, **metadata: object) -> str:
    listed = [{"cell_type": "markdown", "source": ["# Title"]}]
    listed += [{"cell_type": "code", "source": c.splitlines(keepends=True)} for c in cells]
    return json.dumps({"cells": listed, "metadata": metadata, "nbformat": 4})


def checked(folder: Path):
    return check(load_project(folder), FakeIndex({"lib": LIB}))  # type: ignore[arg-type]


MANIFESTS = {
    "requirements.txt": "lib>=1.0  # why\n",
    "requirements.in": "lib>=1.0\n",
    "Pipfile": '[packages]\nlib = ">=1.0"\n[dev-packages]\npytest = "*"\n[requires]\n'
    'python_version = "3.12"\n',
    "pixi.toml": '[workspace]\nname = "x"\n[dependencies]\npython = ">=3.10"\nlib = ">=1.0"\n',
    "environment.yml": "name: x\nchannels:\n  - conda-forge\ndependencies:\n  - python=3.12\n"
    "  - conda-forge::lib>=1.0\n",
}


@pytest.mark.parametrize("name", MANIFESTS)
def test_a_project_that_only_lists_what_it_needs(name, tmp_path, monkeypatch, capsys):
    (tmp_path / name).write_text(MANIFESTS[name])
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "run.py").write_text(CODE)
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "bad.py").write_text("import nothing")
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": LIB}))
    assert cli.main([str(tmp_path)]) == 1
    text = capsys.readouterr().out
    assert "lib.b does not exist in lib 1.0" in text
    assert ("Conda" in text) == (name in ("pixi.toml", "environment.yml"))


def test_pixi_in_a_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.pixi.pypi-dependencies]\nlib = ">=1.0"\n')
    (tmp_path / "run.py").write_text(CODE)
    assert symbols(checked(tmp_path)) == ["lib.b"]


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("", ""),
        ("*", ""),
        ("=1.2", "==1.2.*"),
        ("==1.2", "==1.2"),
        ("1.2.*", "==1.2.*"),
        ("1.2", "==1.2"),
        ("=1.2=py39_0", "==1.2"),
        (">=1.2, <2", ">=1.2,<2"),
        (">= 1.2,<2.0a0", ">=1.2,<2.0a0"),
        (">=1.2.*", ">=1.2"),
        ("1.2|1.3", None),
        ("nonsense!", None),
    ],
)
def test_versions_of_conda(declared, expected):
    assert environments.conda_specifier(declared) == expected


def test_what_an_environment_of_conda_has(tmp_path):
    (tmp_path / "environment.yml").write_text(
        "dependencies:\n- pytorch>=2\n- cudatoolkit=11\n- numpy 1.2.*\n- weird|1\n"
        '- "pandas >=1"\n- pip\n- pip:\n    - requests>=2 # x\n    - -r other.txt\n'
        "    - git+https://x.example/y\nprefix: /home\n"
    )
    found = environments.read(tmp_path, "environment.yml")
    assert found.base == ["torch>=2", "numpy==1.2.*", "pandas>=1", "pip", "requests>=2"]
    assert len(found.skipped) == 3


@pytest.mark.parametrize("text", ["dependencies: [a]\n", "dependencies:\n  - a\n    b: 1\n"])
def test_an_environment_that_is_not_understood_is_an_error(text, tmp_path, capsys):
    (tmp_path / "environment.yml").write_text(text)
    (tmp_path / "run.py").write_text(CODE)
    assert cli.main([str(tmp_path)]) == 2
    assert "cannot read environment.yml" in capsys.readouterr().err


def test_a_pipfile_with_what_is_not_from_an_index(tmp_path):
    (tmp_path / "Pipfile").write_text(
        '[packages]\na = {version = "~=1.2", extras = ["x"], markers = "os_name == \'nt\'"}\n'
        'b = {git = "https://x.example"}\nc = "*"\nd = "1.0"\ne = {path = "."}\nf = 3\n'
    )
    found = environments.read(tmp_path, "Pipfile")
    assert found.base == ["a~=1.2 ; (os_name == 'nt')", "c", "d==1.0"]
    assert [name for name, _ in found.skipped] == ["b", "e", "f"]


LOCKS = {
    "Pipfile.lock": '{"default": {"Lib": {"version": "==1.5"}, "x": {}}}',
    "pixi.lock": "packages:\n- conda: https://conda.example/noarch/lib-1.5-pyh_0.conda\n"
    "- pypi: https://files.example/other.whl\n  name: other\n  version: 2.0\n",
    "conda-lock.yml": "version: 1\npackage:\n- name: lib\n  version: 1.5\n  manager: conda\n"
    "- name: other\n  version: '2.0'\n  manager: pip\n",
}


@pytest.mark.parametrize("name", LOCKS)
def test_lock_files(name, tmp_path):
    (tmp_path / name).write_text(LOCKS[name])
    shown, versions = read_lock(tmp_path, "python")
    assert shown == name
    assert versions["lib"] == ["1.5"]


def test_what_pip_compile_made_is_a_lock_file(tmp_path):
    (tmp_path / "requirements.txt").write_text("lib==1.5 \\\n    --hash=sha256:00\n")
    assert read_lock(tmp_path, "python") == ("", {})
    (tmp_path / "requirements.in").write_text("lib\n")
    assert read_lock(tmp_path, "python") == ("requirements.txt", {"lib": ["1.5"]})


def test_the_frontend_does_not_hide_the_python_code(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "requirements.txt").write_text("lib")
    assert cli._language(tmp_path) == "javascript"
    (tmp_path / "manage.py").write_text("")
    assert cli._language(tmp_path) == "python"
    assert cli._languages(tmp_path) == ["javascript", "python"]


# -- notebooks -------------------------------------------------------------


def test_a_notebook_is_checked_as_one_module(tmp_path, monkeypatch, capsys):
    (tmp_path / "requirements.txt").write_text("lib>=1.0")
    cells = "%matplotlib inline\n!pip install lib\nimport lib", "%%bash\nlib.x", "x = 1\n\nlib.b()"
    (tmp_path / "work.ipynb").write_text(book(*cells))
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": LIB}))
    assert cli.main([str(tmp_path)]) == 1
    assert "work.ipynb:cell 4, line 3:1" in capsys.readouterr().out
    cli.main([str(tmp_path), "--format", "github"])
    assert "work.ipynb,line=1,title" in capsys.readouterr().out
    cli.main([str(tmp_path), "--format", "json"])
    place = json.loads(capsys.readouterr().out)["findings"][0]["usages"][0]
    assert (place["cell"], place["line"], place["column"]) == (4, 3, 1)


@pytest.mark.parametrize(
    "cell",
    [
        "files = !ls\nlib.b",
        "x = %time 1\nlib.b",
        "%%time\nlib.b",
        "lib.b?\nlib.b",
        "?lib\nlib.b",
        "x = (10\n% 3)\nlib.b",
        "if 1:\n    !ls \\\n  -l\nlib.b",
        "await lib.b",
    ],
)
def test_what_only_notebooks_have(cell, tmp_path):
    path = tmp_path / "a.ipynb"
    path.write_text(book("import lib", cell))
    assert "lib.b" in [str(u.symbol) for u in find_usages(path)]


def test_notebooks_of_other_languages_and_broken_ones(tmp_path):
    path = tmp_path / "a.ipynb"
    path.write_text(book("library(lib)", kernelspec={"language": "R"}))
    assert find_usages(path) == []
    path.write_text(book("fine = 1", "def ("))
    with pytest.raises(SyntaxError, match="cell 3 is not valid Python"):
        find_usages(path)
    for text in ("{", "[]", '{"cells": 3}'):
        path.write_text(text)
        with pytest.raises(ValueError, match="not a valid notebook"):
            notebook.read(path)


def test_old_notebooks(tmp_path):
    path = tmp_path / "a.ipynb"
    cells = [{"cell_type": "code", "input": ["import lib\n", "lib.b"]}]
    path.write_text(json.dumps({"worksheets": [{"cells": cells}], "nbformat": 3}))
    assert [(u.cell, u.line) for u in find_usages(path)] == [(1, 1), (1, 2)]


def test_a_comment_in_a_notebook_can_ignore_a_line(tmp_path):
    path = tmp_path / "a.ipynb"
    path.write_text(book("import lib", "lib.b()  # depfloor: ignore"))
    assert [u.guarded for u in find_usages(path) if str(u.symbol) == "lib.b"] == [True]


def test_pixi_tables_for_platforms_and_features():
    content = {
        "target": {"linux": {"dependencies": {"scipy": "*"}}},
        "feature": {
            name: {"dependencies": {f"lib-{name}": "*"}} for name in ("latest", "docker", "test")
        },
    }
    found = environments.pixi(content)
    names = {text for extra in found.extras for text in extra}
    assert names == {"scipy", "lib-latest", "lib-docker"}


@pytest.mark.parametrize(
    "line",
    [
        "git+https://user:secret@x.example/a.git",
        "git+https://x.example/a.git@v1#egg=other",
        "https://x.example/a-1.0-py3-none-any.whl",
        "./a-1.0-py3-none-any.whl",
        "a-1.0.tar.gz ; python_version > '3'",
        "../a",
        "C:\\a",
    ],
)
def test_addresses_and_files_in_requirements(tmp_path, line):
    (tmp_path / "requirements.txt").write_text(f"{line}\nlib>=1.0\n")
    (tmp_path / "x.py").write_text("")
    project = load_project(tmp_path)
    assert [d.name for d in project.dependencies] == ["lib"]
    assert len(project.skipped) == 1
    assert "secret" not in str(project.skipped)
