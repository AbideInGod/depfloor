from __future__ import annotations

import pytest

from depfloor import cli, shell

HEAD = "#!/usr/bin/env bash\n"


def names(tmp_path, text: str, name: str = "a.sh") -> list[tuple[str, str]]:
    (tmp_path / name).write_bytes(text.encode())
    return [(str(f.symbol), str(f.boundary)) for f in shell.check(tmp_path).findings]


@pytest.mark.parametrize(
    ("code", "version"),
    [
        ("mapfile -t a < b", "4.0"), ("readarray a < b", "4.0"), ("declare -A a", "4.0"),
        ('echo "${a^^}"', "4.0"), ('echo "${a,,}"', "4.0"), ("a |& b", "4.0"), ("a &>> b", "4.0"),
        ("coproc a", "4.0"), ("local -n a=b", "4.3"), ("[[ -v a ]]", "4.2"), ("wait -n", "4.3"),
        ('echo "${a@Q}"', "4.4"), ('echo "$EPOCHSECONDS"', "5.0"), ('echo "${a:0:-1}"', "4.2"),
        ("case a in a) b ;& c) d ;; esac", "4.0"),
    ],
)  # fmt: skip
def test_newer_features(tmp_path, code, version):
    found = names(tmp_path, HEAD + code + "\n")
    assert [v for _, v in found] == [version]
    # Whoever says that the script needs it has no problem.
    assert names(tmp_path, f"{HEAD}# depfloor: bash >= {version}\n{code}\n") == []


@pytest.mark.parametrize(
    "code",
    [
        "# mapfile -t a", "echo 'mapfile -t a'", 'echo "mapfile |& &>> -v"', "echo mapfile",
        "cat <<'X'\nmapfile a\n${a^^}\nX", "my_mapfile a", "echo '&lt;&gt;'", "a=b;c",
        'echo "${EPOCHSECONDS:-$(date)}"', "[[ -n $(grep -v a) ]]", "declare -a b", "a & b;",
        "mapfile a < b # depfloor: ignore", "echo ${a:0:1} ${a:-b} ${a/^/b} ${a%,}", "((a = b, c))",
    ],
)  # fmt: skip
def test_what_every_bash_has(tmp_path, code):
    assert names(tmp_path, f"{HEAD}{code}\n") == []


def test_other_shells_are_left_out(tmp_path):
    (tmp_path / "a.sh").write_bytes(b"#!/bin/sh\nmapfile a\n")
    (tmp_path / "b.sh").write_bytes(b"mapfile a\n")
    (tmp_path / "c.sh").write_bytes(b"#!/bin/zsh\nmapfile a\n")
    result = shell.check(tmp_path)
    assert (result.findings, result.checked, len(result.skipped)) == ([], [], 3)
    assert cli.main([str(tmp_path)]) == 2


def test_scripts_that_ask_for_the_version(tmp_path):
    guard = "if ((BASH_VERSINFO[0] < 4)); then exit 1; fi\n"
    assert names(tmp_path, HEAD + guard + "mapfile a < b\n") == []
    assert [n for n, _ in names(tmp_path, HEAD + guard + "local -n a=b\n")] != []


def test_scripts_without_an_ending(tmp_path, capsys):
    (tmp_path / "tool").write_bytes(b"#!/bin/bash\nmapfile a < b\n")
    (tmp_path / "data").write_bytes(b"\0mapfile a < b\n")
    assert len(shell.check(tmp_path).checked) == 1
    assert cli.main([str(tmp_path), "--language", "shell"]) == 1
    assert "added in 4.0" in capsys.readouterr().out


def test_one_script(tmp_path):
    (tmp_path / "a.sh").write_bytes(f"{HEAD}mapfile a < b\n".encode())
    assert cli.main([str(tmp_path / "a.sh")]) == 1
    assert cli.main([str(tmp_path)]) == 1
    (tmp_path / "package.json").write_text("{}")
    assert cli._language(tmp_path) == "javascript"


@pytest.mark.parametrize(
    "code",
    [
        "export -n A",
        "readonly -a A=(1)",
        "mapfile() { :; }\nmapfile a",
        "readarray () {\n:\n}\nreadarray a",
        "shopt -s globstar 2>/dev/null",
        "shopt -s globstar || true",
        'echo "\\${a^^} \\$BASHPID"',
        'cat <<"END-CONF"\nmapfile a\nEND-CONF',
        "[[ $x =~ ^a|&b ]]",
        'echo "$(printf \'%s\' "mapfile a")"',
        "echo $((1 << 2))",
        "a=\"${b:-it's}\"; echo 'declare -A c'",
        "echo ${#a} ${a#b}",
    ],
)
def test_what_only_looks_newer(tmp_path, code):
    assert names(tmp_path, f"{HEAD}{code}\n") == []
    # It must have been read to its end.
    assert names(tmp_path, f"{HEAD}{code}\ndeclare -A last\n") == [("declare -A", "4.0")]


def test_minor_versions_and_very_long_ones(tmp_path):
    guard = "((BASH_VERSINFO[0] > 4 || BASH_VERSINFO[1] > 2)) || exit\n"
    assert names(tmp_path, HEAD + guard + "mapfile a < b\n") == []
    long = "9" * 5000
    assert names(tmp_path, f"{HEAD}# depfloor: bash >= {long}.1\nmapfile a\n") != []
    assert names(tmp_path, f"{HEAD}((BASH_VERSINFO[0] > {long})) || exit\nmapfile a\n") == []


def test_scripts_next_to_projects_are_not_the_project(tmp_path, capsys):
    (tmp_path / "build.sh").write_bytes(b"#!/bin/bash\necho a\n")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "package.json").write_text("{}")
    assert cli.main([str(tmp_path)]) == 2
    assert "app" in capsys.readouterr().err
    assert cli.main([str(tmp_path), "--language", "shell"]) == 0
