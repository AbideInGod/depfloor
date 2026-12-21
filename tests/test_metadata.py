from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

from depfloor.metadata import Metadata, ProjectError, poetry_versions, read_metadata, read_pyproject
from depfloor.project import load_project
from depfloor.setup_py import COMPUTED, setup_arguments


def read(root: Path, **files: str) -> Metadata:
    """Keyword ``setup_py`` stands for the file setup.py, and so on."""
    for name, content in files.items():
        (root / name.replace("_", ".")).write_text(content, encoding="utf-8")
    return read_metadata(root, read_pyproject(root))


# -- Poetry --------------------------------------------------------------


@pytest.mark.parametrize(
    ("constraint", "expected"),
    [
        ("^1.2.3", ">=1.2.3,<2"),
        ("^1.2", ">=1.2,<2"),
        ("^1", ">=1,<2"),
        ("^0.2.3", ">=0.2.3,<0.3"),
        ("^0.0.3", ">=0.0.3,<0.0.4"),
        ("^0.0", ">=0.0,<0.1"),
        ("^0", ">=0,<1"),
        ("~1.2.3", ">=1.2.3,<1.3"),
        ("~1.2", ">=1.2,<1.3"),
        ("~1", ">=1,<2"),
        ("~=1.2", "~=1.2"),
        ("1.2.*", "==1.2.*"),
        ("1.2.3", "==1.2.3"),
        ("=1.2.3", "==1.2.3"),
        ("*", ""),
        (">= 1.2, < 1.5", ">=1.2,<1.5"),
        (">=1.2 <1.5", ">=1.2,<1.5"),
        (">=1,!=1.3", ">=1,!=1.3"),
    ],
)
def test_poetry_version_syntax(constraint, expected):
    assert poetry_versions(constraint) == [expected]
    SpecifierSet(expected)


def test_poetry_alternatives():
    assert poetry_versions("^1.0 || ^3.0") == [">=1.0,<2", ">=3.0,<4"]


def test_poetry_project(tmp_path):
    found = read(
        tmp_path,
        pyproject_toml="""
[tool.poetry]
name = "app"
[tool.poetry.dependencies]
python = "^3.9"
a = "^1.2"
b = { version = ">=2", extras = ["x"], python = ">=3.10,<3.12", markers = "os_name == 'nt'" }
c = [{ version = "^1", python = "<3.12" }, { version = "^2", python = ">=3.12" }]
d = { git = "https://example.com/d.git" }
e = "^1 || ^2"
f_f = { version = "^3", optional = true }
[tool.poetry.extras]
all = ["F-f"]
[tool.poetry.group.dev.dependencies]
g = "*"
""",
    )
    assert (found.name, found.requires_python) == ("app", ">=3.9,<4")
    requirements = [Requirement(r) for r in found.base]
    assert [r.name for r in requirements] == ["a", "b", "c", "c"]
    marker = requirements[1].marker
    assert marker
    assert marker.evaluate({"python_version": "3.11", "os_name": "nt"})
    assert not marker.evaluate({"python_version": "3.12", "os_name": "nt"})
    assert not marker.evaluate({"python_version": "3.11", "os_name": "posix"})
    assert found.extras == [["f_f>=3,<4"]]
    assert [name for name, _ in found.skipped] == ["d", "e"]


# -- setup.py ------------------------------------------------------------

SETUP = """
import os
from setuptools import setup, find_packages

def version():
    raise RuntimeError("never called")

XET = "xet>=1.8,<2"
requires = ["a>=1", f"{XET}; os_name == 'nt'"]
requires.append("b>=2")
requires += ["c>=3"]
extras = {}
extras["x"] = ["d>=4"]
extras["all"] = extras["x"] + ["e>=5"]
if __name__ == "__main__":
    setup(name="app", version=version(), packages=find_packages(), python_requires=">=3.8",
          install_requires=requires, extras_require=extras)
"""


def test_setup_py(tmp_path):
    found = read(tmp_path, setup_py=SETUP)
    assert (found.name, found.requires_python) == ("app", ">=3.8")
    assert found.base == ["a>=1", "xet>=1.8,<2; os_name == 'nt'", "b>=2", "c>=3"]
    assert found.extras == [["d>=4"], ["d>=4", "e>=5"]]
    assert found.skipped == []


def test_setup_py_is_never_run(tmp_path):
    marker = tmp_path / "ran"
    code = f"open({str(marker)!r}, 'w').close()\n{SETUP}"
    read(tmp_path, setup_py=code)
    assert not marker.exists()


@pytest.mark.parametrize(
    "code",
    [
        "requires = open('r.txt').read().splitlines()",
        "requires = ['a>=1']\nif x:\n    requires.append('b>=1')",
        "requires = ['a>=1']\nfor r in y:\n    requires = z",
        "requires = ['a>=1']\nchange(requires)",
        "requires = ['a>=1']\nrequires.remove('a>=1')",
        "requires = ['a>=1']\nwith x:\n    requires[0] = 'a>=2'",
        "requires = [r for r in y]",
        "requires = ['a>=1']\nrequires.insert(0, 'b>=1')",
        "requires = ['a>=1']\nlast = requires.pop()",
        "all = {'x': ['a>=1']}\nall['x'].append('b>=1')\nrequires = all['x']",
        "requires = ['a>=1']\ndef more():\n    requires.append('b>=1')\nmore()",
    ],
)
def test_computed_requirements_are_an_error_not_a_guess(tmp_path, code):
    with pytest.raises(ProjectError, match="computes install_requires"):
        read(tmp_path, setup_py=f"{code}\nsetup(name='app', install_requires=requires)")


def test_unknown_keyword_arguments_are_an_error(tmp_path):
    with pytest.raises(ProjectError, match="computes install_requires"):
        read(tmp_path, setup_py="setup(name='app', **load())")


def test_partly_computed_requirements_are_reported(tmp_path):
    found = read(
        tmp_path, setup_py="setup(install_requires=['a>=1', pin('b')], extras_require=f())"
    )
    assert found.name == tmp_path.name
    assert found.base == ["a>=1"]
    assert [name for name, _ in found.skipped] == ["install_requires", "extras_require"]


def test_values_cannot_grow_without_limit():
    code = b"a = ['x']\n" + b"a = a + a\n" * 60 + b"setup(install_requires=a)"
    assert setup_arguments(code) == {"install_requires": COMPUTED}


def test_conditions_in_extra_names(tmp_path):
    extras = {':python_version<"3.11"': ["a>=1"], 'x:os_name=="nt"': ["b>=1"]}
    code = f"setup(extras_require={extras!r})"
    found = read(tmp_path, setup_py=code)
    assert found.base == ['a>=1 ; python_version<"3.11"']
    assert found.extras == [['b>=1 ; os_name=="nt"']]


# -- setup.cfg -----------------------------------------------------------

CFG = """
[metadata]
name = app
[options]
python_requires = >=3.8
install_requires =
    a>=1
    # comment
    b>=2; python_version < "3.11"
[options.extras_require]
x = c>=3; d>=4
y = e>=5; python_version < "3.11"
"""


def test_setup_cfg(tmp_path):
    found = read(tmp_path, setup_cfg=CFG, setup_py="from setuptools import setup\nsetup()")
    assert (found.name, found.requires_python) == ("app", ">=3.8")
    assert found.base == ["a>=1", 'b>=2; python_version < "3.11"']
    assert found.extras == [["c>=3", "d>=4"], ['e>=5; python_version < "3.11"']]


def test_setup_py_wins_over_setup_cfg(tmp_path):
    found = read(tmp_path, setup_cfg=CFG, setup_py="setup(install_requires=['z>=1'])")
    assert found.base == ["z>=1"]
    assert found.name == "app"


# -- dynamic -------------------------------------------------------------

DYNAMIC = '[project]\nname = "app"\ndynamic = ["dependencies"]\n'


def test_setuptools_dynamic_files(tmp_path):
    (tmp_path / "reqs").mkdir()
    (tmp_path / "reqs" / "more.txt").write_text("b>=2\n", encoding="utf-8")
    found = read(
        tmp_path,
        pyproject_toml=DYNAMIC
        + '[tool.setuptools.dynamic]\ndependencies = { file = ["requirements.txt"] }',
        requirements_txt="# c\n--index-url x\na>=1 \\\n  --hash=sha256:00  # why\n"
        "-r reqs/more.txt\n",
    )
    assert found.base == ["a>=1", "b>=2"]


@pytest.mark.parametrize("content", ["-r ../secret.txt", "-r a/../../secret.txt"])
def test_requirement_files_stay_inside_the_project(tmp_path, content):
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("password", encoding="utf-8")
    dynamic = '[tool.setuptools.dynamic]\ndependencies = { file = "requirements.txt" }'
    with pytest.raises(ProjectError, match="refusing"):
        read(root, pyproject_toml=DYNAMIC + dynamic, requirements_txt=content)


def test_hatch_hooks_with_templates(tmp_path):
    hook = '[tool.hatch.metadata.hooks.x]\ndependencies = ["a>=1", "app-types=={{ version }}"]'
    found = read(tmp_path, pyproject_toml=DYNAMIC + hook)
    assert found.base == ["a>=1"]
    assert found.skipped == [("app-types", "version is set by the build")]


def test_dynamic_dependencies_from_poetry_and_setup_py(tmp_path):
    poetry = '[tool.poetry.dependencies]\npython = "^3.10"\na = "^1"'
    found = read(tmp_path, pyproject_toml=DYNAMIC + poetry)
    assert (found.base, found.requires_python) == (["a>=1,<2"], ">=3.10,<4")
    assert read(tmp_path, pyproject_toml=DYNAMIC, setup_py=SETUP).base[0] == "a>=1"


def test_a_project_without_pyproject_can_be_loaded(tmp_path):
    (tmp_path / "app.py").touch()
    (tmp_path / "setup.py").write_text(SETUP, encoding="utf-8")
    project = load_project(tmp_path)
    assert [p.name for p in project.sources] == ["app.py"]
    assert {d.name for d in project.dependencies} == {"a", "b", "c", "d", "e", "xet"}


def test_requirements_setting_replaces_what_cannot_be_read(tmp_path):
    (tmp_path / "app.py").touch()
    files = {
        "setup.py": "setup(name='app', python_requires='>=3.9', install_requires=read())",
        "base.txt": "a>=1",
        "pyproject.toml": '[tool.depfloor]\nrequirements = ["base.txt"]',
    }
    for name, content in files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    project = load_project(tmp_path)
    assert project.name == "app"
    assert [d.name for d in project.dependencies] == ["a"]
    assert project.dependencies[0].pythons[0].startswith("3.9.")


# -- problems found in review --------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "b = a\nchange(b)",
        "b = a\nfor i in 'yz':\n    b.append(i)",
        "k = {'x': a}\nr = k['x']\nif 1:\n    r.append('y')",
        "n = change(a)",
        "n = [change(a)]",
        "def f():\n    r = a\n    r.append('y')\nf()",
        "def f(b=a):\n    b.append('y')\nf()",
        "class A:\n    a.append('y')",
        "f = lambda: a.append('y')\nf()",
        "b = (a := ['y'])",
        "b = a.__iadd__(['y'])",
        "add = a.append\nadd('y')",
        "from deps import a",
        "def a(): ...",
        "b = [a, z][0]\nb.append('y')",
        "b = a if z else a\nb.append('y')",
        "k = {}\nk[z] = a\nk[z].append('y')",
        "k = {'x': a}\nfor v in k.values():\n    v.append('y')",
        "b = a or z\nb.append('y')",
    ],
)
def test_changes_that_cannot_be_followed(tmp_path, code):
    with pytest.raises(ProjectError, match="computes install_requires"):
        read(tmp_path, setup_py=f"a = ['x>=1']\n{code}\nsetup(install_requires=a)")


def test_lists_are_shared_and_tuples_are_not():
    code = b"a = ['x']\nk = {'l': a}\na += ['y']\nt = ('x',)\nu = t\nu += ('y',)\nsetup(t=t, **k)"
    assert setup_arguments(code) == {"t": ["x"], "l": ["x", "y"]}


def test_lists_that_contain_themselves():
    code = b"a = []\na.append(a)\nk = {}\nk['k'] = k\nsetup(a=a, k=k)"
    assert setup_arguments(code) is not None


@pytest.mark.parametrize(
    "code",
    [
        "a = ['x>=1']\ndef main():\n    setup(install_requires=a)\nmain()",
        "setup(install_requires=[pin('x')])",
        "print()",
        "if x:\n    setup()\nsetup()",
        "setup(**load())",
    ],
)
def test_setup_calls_that_cannot_be_read_are_errors(tmp_path, code):
    with pytest.raises(ProjectError):
        read(tmp_path, setup_py=code, setup_cfg="[metadata]\nname = app")


@pytest.mark.parametrize(
    "code",
    [
        "if x:\n    setup(install_requires=['x>=1'])",
        "def main():\n    setup(install_requires=['x>=1'], ext_modules=find())\nmain()",
        "d = setup(install_requires=['x>=1'])",
    ],
)
def test_literals_in_nested_setup_calls(tmp_path, code):
    assert read(tmp_path, setup_py=code).base == ["x>=1"]


def test_other_methods_called_setup_are_not_confused(tmp_path):
    code = "setup(install_requires=['x>=1'])\nlogger.setup(level=1)"
    assert read(tmp_path, setup_py=code).base == ["x>=1"]


def poetry(root: Path, dependencies: str, python: str = "^3.8") -> dict[str, list[str]]:
    content = f"[tool.poetry.dependencies]\nPython = '{python}'\n{dependencies}"
    (root / "pyproject.toml").write_text(content, encoding="utf-8")
    (root / "app.py").touch()
    (root / "src").mkdir(exist_ok=True)
    return {
        d.name: [p.rsplit(".", 1)[0] for p in d.pythons] for d in load_project(root).dependencies
    }


@pytest.mark.parametrize("python", ["3.8", "<=3.8", "3.8.*", "<3.9", "~3.8"])
def test_poetry_python_conditions_ignore_the_patch_release(tmp_path, python):
    found = poetry(tmp_path, f'x = {{ version = "^1", python = "{python}" }}')
    assert found == {"x": ["3.8"]}


def test_poetry_python_alternatives(tmp_path):
    assert poetry(tmp_path, 'x = "^1"', ">=3.9,<3.11 || 3.13.*") == {"x": ["3.9", "3.10", "3.13"]}


@pytest.mark.parametrize(
    ("platform", "linux", "windows"),
    [("win32", False, True), ("!=win32", True, False), ("linux|darwin", True, False)],
)
def test_poetry_platforms(tmp_path, platform, linux, windows):
    content = f'[tool.poetry.dependencies]\nx = {{ version = "^1", platform = "{platform}" }}'
    marker = Requirement(read(tmp_path, pyproject_toml=content).base[0]).marker
    assert marker
    assert marker.evaluate({"sys_platform": "linux"}) is linux
    assert marker.evaluate({"sys_platform": "win32"}) is windows


def test_poetry_epochs():
    assert poetry_versions("^1!2.0") == [">=1!2.0,<1!3"]


def test_conditions_are_combined(tmp_path):
    extras = {":python_version>'3'": ["x>=1;sys_platform=='linux'", "y>=1"]}
    found = read(tmp_path, setup_py=f"setup(extras_require={extras!r})")
    assert found.base == ["x>=1 ; (sys_platform=='linux') and (python_version>'3')"] + [
        "y>=1 ; python_version>'3'"
    ]


def test_many_includes_are_read_once(tmp_path):
    for number in range(30):
        content = f"-r r{number + 1}.txt\n" * 3
        (tmp_path / f"r{number}.txt").write_text(content, encoding="utf-8")
    (tmp_path / "r30.txt").write_text("-r r0.txt\nx>=1", encoding="utf-8")
    dynamic = '[tool.setuptools.dynamic]\ndependencies = { file = "r0.txt" }'
    assert read(tmp_path, pyproject_toml=DYNAMIC + dynamic).base == ["x>=1"]


def test_requirement_lines(tmp_path):
    dynamic = '[tool.setuptools.dynamic]\ndependencies = { file = "requirements.txt" }'
    lines = "# old \\\nx>=1\ny>=1\\\n.5\n-e ./local\n-c limits.txt\n"
    found = read(tmp_path, pyproject_toml=DYNAMIC + dynamic, requirements_txt=lines)
    assert found.base == ["x>=1", "y>=1.5"]
    assert [name for name, _ in found.skipped] == ["-e ./local", "-c limits.txt"]


def test_setup_cfg_spellings(tmp_path):
    cfg = "[options]\ninstall-requires = a>=2; python-dateutil>=2; oslo.config>=1"
    assert read(tmp_path, setup_cfg=cfg).base == ["a>=2", "python-dateutil>=2", "oslo.config>=1"]
    cfg = "[options]\ninstall_requires =\n    x>=1  # why\n    y>=1; os_name == 'nt'"
    assert read(tmp_path, setup_cfg=cfg).base == ["x>=1", "y>=1; os_name == 'nt'"]


def test_dynamic_fields_from_two_places(tmp_path):
    content = """[project]
name = "app"
dynamic = ["dependencies", "optional-dependencies"]
[tool.setuptools.dynamic]
dependencies = { file = "requirements.txt" }
"""
    found = read(tmp_path, pyproject_toml=content, requirements_txt="x>=1")
    assert [name for name, _ in found.skipped] == ["optional-dependencies"]
    cfg = "[options.extras_require]\ne = y>=1"
    found = read(tmp_path, pyproject_toml=content, requirements_txt="x>=1", setup_cfg=cfg)
    assert (found.base, found.extras) == (["x>=1"], [["y>=1"]])


def test_strange_values_are_errors(tmp_path):
    for dependency in ('x = "^' + "9" * 5000 + '"', 'x = { version = "1", platform = "a b" }'):
        with pytest.raises(ProjectError):
            read(tmp_path, pyproject_toml=f"[tool.poetry.dependencies]\n{dependency}")
    dynamic = '[tool.setuptools.dynamic]\ndependencies = { file = "a\\u0000b" }'
    with pytest.raises(ProjectError):
        read(tmp_path, pyproject_toml=DYNAMIC + dynamic)


def test_requirements_setting_works_with_a_broken_setup_py(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "setup.py").write_text("print 'python 2'", encoding="utf-8")
    (tmp_path / "r.txt").write_text("x>=1", encoding="utf-8")
    config = "[tool.depfloor]\nrequirements = ['r.txt']"
    (tmp_path / "pyproject.toml").write_text(config, encoding="utf-8")
    assert [d.name for d in load_project(tmp_path).dependencies] == ["x"]
