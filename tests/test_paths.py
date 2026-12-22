"""Where depfloor looks for a project, and where it must not look."""

import json
import os
from pathlib import Path

import pytest

from depfloor import cli
from depfloor.metadata import is_remote

REMOTE = r"\\evil.example\share"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (REMOTE, True),
        ("//evil.example/share", True),
        ("\\/evil.example", True),
        (r"\\?\UNC\evil.example\share", True),
        (r" \\evil.example", True),
        ("src/a", False),
        ("/src", False),
        (r"src\\a", False),
    ],
)
def test_what_is_remote(path, expected):
    assert is_remote(path) is expected


PYTHON = '[project]\nname = "a"\ndependencies = []\n'
MANIFESTS = {
    "source": ("pyproject.toml", f"{PYTHON}[tool.depfloor]\nsource = ['{REMOTE}']"),
    "requirements": ("pyproject.toml", f"{PYTHON}[tool.depfloor]\nrequirements = ['{REMOTE}']"),
    "javascript": ("package.json", json.dumps({"depfloor": {"source": [REMOTE]}})),
    "php": ("composer.json", json.dumps({"extra": {"depfloor": {"source": [REMOTE]}}})),
    "rust": (
        "Cargo.toml",
        f"[package]\nname = 'a'\n[package.metadata.depfloor]\nsource = ['{REMOTE}']",
    ),
    "library": ("Cargo.toml", f"[package]\nname = 'a'\n[lib]\npath = '{REMOTE}'"),
}


@pytest.mark.parametrize("kind", MANIFESTS)
def test_no_other_computer_is_asked(tmp_path, monkeypatch, capsys, kind):
    name, text = MANIFESTS[kind]
    (tmp_path / name).write_text(text)
    real = os.stat

    def stat(path, *args, **kwargs):
        assert "evil" not in str(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    assert cli.main([str(tmp_path)]) == 2
    error = capsys.readouterr().err
    assert "internal error" not in error
    assert "on another computer" in error or kind == "library"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["a.csproj", "package.json"], "csharp"),
        (["a.sln", "package.json"], "javascript"),
        (["a.sln", "setup.py"], "python"),
        (["a.sln"], "csharp"),
        (["go.mod", "package.json"], "go"),
        (["pom.xml", "package.json"], "java"),
        (["build.gradle.kts"], "java"),
        (["a.gemspec", "package.json"], "ruby"),
        (["Gemfile", "package.json"], "javascript"),
        (["Gemfile", "pyproject.toml"], "ruby"),
        (["Gemfile"], "ruby"),
        (["Gemfile", "pubspec.yaml"], "dart"),
    ],
)
def test_which_language(tmp_path, files, expected):
    for name in files:
        (tmp_path / name).write_text("")
    assert cli._language(tmp_path) == expected


def test_a_directory_without_a_project(tmp_path, capsys):
    assert cli.main([str(tmp_path)]) == 2
    assert "looked for pyproject.toml" in capsys.readouterr().err
    for name in ("web/package.json", "api/go.mod", "docs/a.md", ".x/go.mod"):
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text("")
    assert cli.main([str(tmp_path)]) == 2
    assert capsys.readouterr().err.endswith("check one of its directories instead: api, web\n")


@pytest.mark.parametrize(
    "language", ["python", "javascript", "php", "rust", "go", "java", "csharp", "ruby", "dart"]
)
def test_the_examples_are_recognized(language):
    example = Path(__file__).parent.parent / "examples" / language
    assert cli._language(example) == language


def test_values_in_yaml_files_need_no_quotes():
    """GitHub refuses the whole file if there is a colon and a space in a plain value."""
    root = Path(__file__).parent.parent
    files = [root / "action.yml", *(root / ".github").rglob("*.yml")]
    assert len(files) > 4
    for file in files:
        block = None  # the indentation of a key whose text follows below it
        for line in file.read_text(encoding="utf-8").splitlines():
            indent = len(line) - len(line.lstrip(" "))
            if block is not None and (not line.strip() or indent > block):
                continue
            if line.lstrip().startswith("#"):
                continue
            key, _, value = line.partition(": ")
            block = len(key) - len(key.lstrip(" -")) if value[:1] in ("|", ">") else None
            is_plain = value[:1] not in ("", "'", '"', "[", "{", "|", ">", "#")
            assert not (is_plain and ": " in value.split(" #")[0]), f"{file.name}: {line}"
