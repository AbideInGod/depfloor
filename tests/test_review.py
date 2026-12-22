import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import FakeIndex

from depfloor import cli, report, web
from depfloor import review as review_module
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
    assert review.after == {"x-example/y": ["v1.2.0"]}


def test_a_language_with_one_version_of_each(repo, monkeypatch):
    from depfloor.pinned import PinnedDependency, PinnedProject

    review = Review(before={"x/y": ["v1.0.0"]}, after={"x/y": ["v1.2.0"]}, changed={"x/y"})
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


# -- what a review of this code found -------------------------------------


def test_a_commit_with_a_file_outside_of_the_project(repo):
    def raw(*words: str, data: bytes) -> str:
        command = ["git", "-C", str(repo), *words]
        return subprocess.run(command, input=data, capture_output=True, check=True).stdout.decode()

    blob = raw("hash-object", "-w", "--stdin", data=b"x = 1\n").strip()
    entry = b"100644 /planted.toml\0" + bytes.fromhex(blob)
    tree = raw("hash-object", "-t", "tree", "-w", "--literally", "--stdin", data=entry).strip()
    target = repo / "target"
    target.mkdir()
    commit(repo, requirements_dot_txt="lib==1.0\n")
    _, left = review_module._write(repo, tree, target, Path())
    assert left == ["/planted.toml"]
    assert not [f for f in target.rglob("*") if f.is_file()]


def test_a_lock_file_with_several_versions():
    review = Review(before={"r": ["0.7", "0.9"]}, after={"r": ["0.8", "0.9"]}, changed={"r"})
    every = ["0.7", "0.8", "0.9"]
    assert review.choose("r", ["0.8"], every) == ["0.7", "0.8"]
    # The one in use may have been 0.7. If it was 0.9 already, then no problem can be found.
    assert review.choose("r", ["0.9"], every) == every
    review = Review(before={"r": ["0.9"]}, after={"r": ["0.8", "0.9"]}, changed={"r"})
    assert review.choose("r", ["0.9"], every) == ["0.9"]


def test_what_changed_but_cannot_be_compared(repo, capsys):
    commit(repo, requirements_dot_txt="lib @ git+https://x.example/lib@v1\n")
    commit(repo, requirements_dot_txt="lib @ git+https://x.example/lib@v2\n")
    given = ["review", "--base", "HEAD~1", "--comment", "c.md"]
    assert cli.main(given) == 2
    assert "lib: it changed, but cannot be compared" in capsys.readouterr().err
    comment = (repo / "c.md").read_text(encoding="utf-8")
    assert "not everything could be checked" in comment
    commit(repo, other_dot_txt="")
    assert cli.main(given) == 0
    assert (repo / "c.md").read_text() == ""


def test_a_lock_file_that_is_gone(repo, capsys):
    lock = '[[package]]\nname = "lib"\nversion = "1.0"\n'
    commit(repo, pyproject_dot_toml=project("lib"), uv_dot_lock=lock)
    (repo / "uv.lock").unlink()
    commit(repo)
    assert cli.main(["review", "--base", "HEAD~1"]) == 2
    assert "uv.lock: it is gone" in capsys.readouterr().err


def test_new_dependencies_are_named(repo, capsys):
    commit(repo)
    commit(repo, requirements_dot_txt="lib==2.0\n")
    assert cli.main(["review", "--base", "HEAD~1", "--summary", "s.md"]) == 0
    assert "nothing to compare: lib" in capsys.readouterr().out
    assert "every dependency is new" in (repo / "s.md").read_text()


def test_code_that_cannot_be_read_is_no_pass(repo, capsys):
    (repo / "bad.py").write_text("def (")
    (repo / "app.py").write_text("import lib\nlib.b()\n")
    commit(repo, requirements_dot_txt="lib==1.0\n")
    commit(repo, requirements_dot_txt="lib==2.0\n")
    given = ["--comment", "c.md", "--html", "r.html", "--sarif", "r.sarif"]
    assert cli.main(["review", "--base", "HEAD~1", *given]) == 2
    comment = (repo / "c.md").read_text(encoding="utf-8")
    assert "not everything could be checked" in comment
    assert "bad.py" in comment
    assert "Not everything could be checked" in (repo / "r.html").read_text(encoding="utf-8")
    run = json.loads((repo / "r.sarif").read_text())["runs"][0]
    assert run["invocations"] == [{"executionSuccessful": False}]
    assert run["automationDetails"]["id"].startswith("depfloor/review/")


BASH = shutil.which("bash")
if BASH and "system32" in BASH.lower():  # That is WSL, which has other paths.
    BASH = None


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="needs bash")
@pytest.mark.parametrize("login", ["", "somebody"])
def test_the_script_for_comments(tmp_path, login):
    """With a program that takes the place of GitHub's."""
    gh = tmp_path / "gh"
    log = tmp_path / "log"
    gh.write_text(
        "#!/bin/bash\n"
        f'if [ "$2" = user ]; then echo "{login}"; [ -n "{login}" ]; exit; fi\n'
        f'echo "$*" >> {log}\n'
        'if [ "$2" = --paginate ]; then [ -z "$KNOWN" ] || echo "$KNOWN"; fi\n'
    )
    gh.chmod(0o755)
    text = tmp_path / "c.md"
    script = Path(__file__).parents[1] / ".github" / "comment.sh"

    def run(content: str, known: str = "", path: str = ".") -> list[str]:
        text.write_text(content)
        log.write_text("")
        more = {
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "KNOWN": known,
            "GITHUB_REPOSITORY": "o/r", "DEPFLOOR_PULL": "7", "DEPFLOOR_PATH": path,
            "DEPFLOOR_LANGUAGE": "auto",
        }  # fmt: skip
        subprocess.run([BASH, str(script), str(text)], env={**os.environ, **more}, check=True)
        return log.read_text().splitlines()

    calls = run("<!-- depfloor -->\nhello\n")
    assert ('user.login == "somebody"' if login else 'user.type == "Bot"') in calls[0]
    assert "--method POST repos/o/r/issues/7/comments" in calls[1]
    first = text.read_text()
    assert first.endswith(" -->\nhello\n")
    assert "PATCH repos/o/r/issues/comments/12" in run("<!-- depfloor -->\nx\n", known="12")[1]
    run("<!-- depfloor -->\nhello\n", path="web")
    assert text.read_text().splitlines()[0] != first.splitlines()[0]
    # Nothing to say, and nothing said before.
    assert len(run("")) == 1
    run("", known="12")
    assert "no longer changes" in text.read_text()


def test_a_project_that_was_moved(repo, capsys):
    (repo / "old").mkdir()
    (repo / "app.py").rename(repo / "old" / "app.py")
    more = "".join(f"# line {n}\n" for n in range(9))
    commit(repo, old_in_requirements_dot_txt=f"{more}lib==1.0\n")
    git(repo, "mv", "old", "new")
    commit(repo, new_in_requirements_dot_txt=f"{more}lib==2.0\n")
    assert cli.main(["review", "--base", "HEAD~1", "--path", "new"]) == 1
    text = capsys.readouterr().out
    assert "lib 1.0 -> 2.0: 1 problem" in text
    assert "was in old before" in text


def test_a_new_lock_file(repo, capsys):
    commit(repo, requirements_dot_txt="lib==1.0\n")
    (repo / "requirements.txt").unlink()
    lock = '[[package]]\nname = "lib"\nversion = "2.0"\n'
    commit(repo, pyproject_dot_toml=project("lib>=1"), uv_dot_lock=lock)
    assert cli.main(["review", "--base", "HEAD~1"]) == 1
    assert "lib 1.0 -> 2.0: 1 problem" in capsys.readouterr().out


def test_no_password_gets_into_a_comment(repo, capsys):
    line = "lib @ git+https://user:secret@x.example/lib@v{}\n"
    commit(repo, requirements_dot_txt=line.format(1))
    commit(repo, requirements_dot_txt=line.format(2))
    assert cli.main(["review", "--base", "HEAD~1", "--comment", "c.md"]) == 2
    text = capsys.readouterr().err + (repo / "c.md").read_text(encoding="utf-8")
    assert "x.example" in text
    assert "secret" not in text
