import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import FakeIndex

from depfloor import cli, report, web
from depfloor.check import Finding, Result
from depfloor.review import Review
from depfloor.usage import Usage

if shutil.which("git") is None:
    pytest.skip("needs git", allow_module_level=True)

LIB = {
    "1.0": {"lib.py": "def a(): pass\ndef b(): pass"},
    "1.5": {"lib.py": "def a(): pass\ndef b(): pass"},
    "2.0": {"lib.py": "def b(): pass"},
    "3.0": {"lib.py": "def b(): pass"},
}


def git(folder: Path, *words: str) -> None:
    options = ("-c", "user.name=x", "-c", "user.email=x@x.example", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "-C", str(folder), *options, *words], check=True, capture_output=True)


def project(dependency: str) -> str:
    return f'[project]\nname = "app"\nversion = "0"\ndependencies = ["{dependency}"]\n'


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "Index", lambda url: FakeIndex({"lib": LIB}))
    monkeypatch.chdir(tmp_path)
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "app.py").write_text("import lib\nlib.a()\nlib.b()\n")
    return tmp_path


def commit(repo: Path, **files: str) -> None:
    for name, text in files.items():
        (repo / name.replace("_dot_", ".").replace("_in_", "/")).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x")


def test_ranges_without_a_lock_file(repo, capsys):
    commit(repo, pyproject_dot_toml=project("lib<2"))
    git(repo, "switch", "-qc", "update")
    commit(repo, pyproject_dot_toml=project("lib<3"))
    assert cli.main(["review", "--base", "main"]) == 1
    text = capsys.readouterr().out
    assert "lib.a no longer exists in lib 2.0; you use 1.5; removed in 2.0" in text
    assert "compared with the versions in main" in text


def test_a_lock_file(repo, capsys):
    lock = '[[package]]\nname = "lib"\nversion = "{}"\n[[package]]\nname = "deep"\nversion = "{}"\n'
    commit(repo, pyproject_dot_toml=project("lib"), uv_dot_lock=lock.format("1.0", "1"))
    # Only what the project itself needs is compared.
    commit(repo, uv_dot_lock=lock.format("1.0", "2"))
    assert cli.main(["review", "--base", "HEAD~1"]) == 0
    assert "no dependency has another version" in capsys.readouterr().out
    commit(repo, uv_dot_lock=lock.format("2.0", "2"))
    assert cli.main(["review", "--base", "HEAD~1", "--comment", "c.md"]) == 1
    assert "lib 1.0 -> 2.0: 1 problem" in capsys.readouterr().out
    comment = (repo / "c.md").read_text(encoding="utf-8")
    assert comment.startswith("<!-- depfloor -->\n### depfloor: this breaks 1 thing")
    assert "| `lib` | `1.0` | `2.0` | ❌ 1 problem |" in comment
    assert "`app.py:2`" in comment


def test_requirements_with_one_version_each(repo, capsys):
    commit(repo, requirements_dot_txt="lib==1.0\n")
    commit(repo, requirements_dot_txt="lib==2.0\n")
    assert cli.main(["review", "--base", "HEAD~1", "--format", "json"]) == 1
    found = json.loads(capsys.readouterr().out)
    assert [f["symbol"] for f in found["findings"]] == ["lib.a"]


def test_a_step_back_is_not_compared(repo, capsys):
    commit(repo, requirements_dot_txt="lib==2.0\n")
    commit(repo, requirements_dot_txt="lib==1.0\n")
    assert cli.main(["review", "--base", "HEAD~1"]) == 2
    assert "goes back from 2.0 to 1.0" in capsys.readouterr().out


def test_a_new_project_and_a_new_dependency(repo, capsys):
    commit(repo)
    commit(repo, requirements_dot_txt="lib==2.0\n")
    assert cli.main(["review", "--base", "HEAD~1", "--comment", "c.md"]) == 0
    assert (repo / "c.md").read_text() == ""


def test_what_the_other_branch_changed_does_not_count(repo, capsys):
    commit(repo, requirements_dot_txt="lib==1.0\n")
    git(repo, "switch", "-qc", "update")
    commit(repo, other_dot_txt="")
    git(repo, "switch", "-q", "main")
    commit(repo, requirements_dot_txt="lib==2.0\n")
    git(repo, "switch", "-q", "update")
    assert cli.main(["review", "--base", "main"]) == 0


def test_a_project_in_a_directory_and_all_of_them(repo, capsys):
    for name in ("one", "two"):
        (repo / name).mkdir()
        (repo / name / "x.py").write_text("import lib\nlib.a()\n")
    commit(repo, one_in_requirements_dot_txt="lib==1.0", two_in_requirements_dot_txt="lib==1.0")
    commit(repo, one_in_requirements_dot_txt="lib==2.0")
    assert cli.main(["review", "--base", "HEAD~1", "--path", "one"]) == 1
    assert cli.main(["review", "--base", "HEAD~1", "--path", "two"]) == 0
    capsys.readouterr()
    assert cli.main(["review", "--base", "HEAD~1", "--all", "--sarif", "x.sarif"]) == 1
    assert "1 project checked, 1 problem found" in capsys.readouterr().out
    found = json.loads((repo / "x.sarif").read_text())["runs"][0]["results"]
    place = found[0]["locations"][0]["physicalLocation"]
    assert place["artifactLocation"]["uri"] == "one/x.py"
    assert place["region"] == {"startLine": 2, "startColumn": 1}
    assert cli.main(["review", "--base", "HEAD", "--all"]) == 0


@pytest.mark.parametrize("base", ["--upload-pack=x", "nowhere", "a b"])
def test_a_wrong_base(repo, base, capsys):
    commit(repo, requirements_dot_txt="lib==1.0\n")
    assert cli.main(["review", f"--base={base}"]) == 2


def test_a_go_module(repo, monkeypatch, capsys):
    monkeypatch.setattr(
        cli.go_check, "check", lambda module, *given: seen.append((module, given[-1]))
    )
    monkeypatch.setattr(cli, "_look", cli._check)
    seen: list = []
    text = "module x\n\ngo 1.21\n\nrequire x.example/y {}\n"
    (repo / "x.go").write_text("package main\n")
    commit(repo, go_dot_mod=text.format("v1.0.0"))
    commit(repo, go_dot_mod=text.format("v1.2.0"))
    cli.main(["review", "--base", "HEAD~1", "--language", "go"])
    module, review = seen[0]
    assert module.dependencies[0].version == "v1.0.0"
    assert review.after == {"x-example/y": "v1.2.0"}


def test_a_language_with_one_version_of_each(repo, monkeypatch):
    from depfloor.pinned import PinnedDependency, PinnedProject

    review = Review(before={"x/y": "v1.0.0"}, after={"x/y": "v1.2.0"}, changed={"x/y"})
    found = PinnedProject(repo, [PinnedDependency("x/y", "v1.2.0")], [])
    review.adapt(found)
    assert found.dependencies[0].version == "v1.0.0"
    assert review.choose("x/y", ["v1.0.0"], ["v1.0.0", "v1.1.0", "v1.2.0"]) == [
        "v1.0.0",
        "v1.1.0",
        "v1.2.0",
    ]


# -- files -----------------------------------------------------------------


def test_a_comment_cannot_be_used_to_write_something_else(tmp_path):
    path = tmp_path / "x|`<img>.py"
    usage = Usage("s", path, 1, 1)

    class Symbol:
        keyword = None

        def __str__(self):
            return "lib.<script>[x](http://evil.example) @someone | ::error::"

    finding = Finding("lib", "1", Symbol(), "removed", "2", "1", "2", [usage])
    result = Result([finding], [("lib", "1", "2")])
    text = report.comment([web.Part("x", result)], tmp_path, "main")
    assert "<script>" not in text
    assert "<img>" not in text.replace("`x|'<img>.py:1`", "")
    assert "\\[x\\](http:&#47;&#47;evil.example)" in text
    page = report.web_page([web.Part("<b>", result)], tmp_path)
    assert "<script>" not in page
    assert "<img>" not in page
    assert "&lt;b&gt;" in page


def test_the_web_page_and_the_file_for_the_security_tab(repo, capsys):
    (repo / "pyproject.toml").write_text(project("lib"))
    (repo / "uv.lock").write_text('[[package]]\nname = "lib"\nversion = "1.0"\n')
    (repo / "app.py").write_text("import lib\n# <b>\nlib.a()\n")
    assert cli.main(["upgrade", "--html", "r.html", "--sarif", "r.sarif"]) == 1
    page = (repo / "r.html").read_text(encoding="utf-8")
    assert '<span class="hit"><i>3</i> lib.a()</span>' in page
    assert "# &lt;b&gt;" in page
    assert "<td>1.0<td>3.0" in page
    content = json.loads((repo / "r.sarif").read_text())
    assert content["version"] == "2.1.0"
    entry = content["runs"][0]["results"][0]
    assert entry["ruleId"] == "removed"
    assert "lib.a no longer exists" in entry["message"]["text"]
    rules = {r["id"] for r in content["runs"][0]["tool"]["driver"]["rules"]}
    assert entry["ruleId"] in rules


def test_a_project_that_cannot_be_checked_is_on_the_web_page(repo):
    (repo / "bad").mkdir()
    (repo / "bad" / "pyproject.toml").write_text("[project")
    (repo / "bad" / "x.py").write_text("")
    assert cli.main(["--all", "--html", "r.html"]) == 2
    assert "Not checked: cannot read" in (repo / "r.html").read_text(encoding="utf-8")
