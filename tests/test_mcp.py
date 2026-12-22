import io
import json
from pathlib import Path

import pytest
from conftest import FakeIndex

from depfloor import __version__, cli, history, mcp, snippet


def talk(*messages: object) -> list[dict]:
    lines = [m if isinstance(m, bytes) else json.dumps(m).encode() for m in messages]
    target = io.BytesIO()
    assert mcp.serve(io.BytesIO(b"\n".join(lines) + b"\n"), target) == 0
    return [json.loads(line) for line in target.getvalue().splitlines()]


def ask(method: str, **params: object) -> dict:
    [answer] = talk({"jsonrpc": "2.0", "id": 7, "method": method, "params": params})
    assert answer["id"] == 7
    return answer.get("result") or answer["error"]


def call(tool: str, **arguments: object) -> dict:
    return ask("tools/call", name=tool, arguments=arguments)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib>=1"]\n'
    )
    (tmp_path / "app.py").write_text("import lib\nlib.new()\n")
    index = FakeIndex({"lib": {"1.0": {"lib.py": ""}, "1.5": {"lib.py": "def new(): pass"}}})
    monkeypatch.setattr(cli, "Index", lambda url: index)
    monkeypatch.setattr(history, "Index", lambda url: index)
    return str(tmp_path)


def test_start():
    assert ask("initialize", protocolVersion="2025-06-18")["protocolVersion"] == "2025-06-18"
    found = ask("initialize", protocolVersion="1999-01-01")
    assert found["protocolVersion"] == mcp.PROTOCOLS[0]
    assert found["serverInfo"] == {"name": "depfloor", "version": __version__}
    assert not talk({"jsonrpc": "2.0", "method": "notifications/initialized"})
    names = [tool["name"] for tool in ask("tools/list")["tools"]]
    assert names == [
        "check_project",
        "check_upgrade",
        "when_added",
        "check_code",
        "find_safe_versions",
        "check_security",
        "compare_versions",
    ]


def test_tools(project):
    found = json.loads(call("check_project", path=project)["content"][0]["text"])
    assert found["suggested_floors"] == {"lib": "1.5"}
    found = json.loads(call("check_project", path=project, all=True)["content"][0]["text"])
    assert found["projects"][0]["path"] == "."
    found = json.loads(call("check_upgrade", path=project, packages=["lib"])["content"][0]["text"])
    assert found["upgrade"] is True
    answer = call("when_added", package="lib", name="lib.new", language="python")
    assert json.loads(answer["content"][0]["text"])["added"] == "1.5"


@pytest.mark.parametrize(
    ("tool", "arguments", "code"),
    [
        ("nothing", {}, -32602),
        ("check_project", {}, -32602),
        ("check_project", {"path": 1}, -32602),
        ("check_project", {"path": ".", "fix": True}, -32602),
        ("check_upgrade", {"path": ".", "packages": [1]}, -32602),
    ],
)
def test_invalid_calls(tool, arguments, code):
    assert call(tool, **arguments)["code"] == code


def test_nothing_can_become_an_option(project):
    before = Path(project, "pyproject.toml").read_text()
    for arguments in (
        {"path": "--fix"}, {"path": project, "language": "python --fix"},
    ):  # fmt: skip
        assert call("check_project", **arguments)["isError"]
    assert call("check_upgrade", path=project, packages=["--fix"])["isError"]
    assert call("when_added", package="--help", name="x", language="python")["isError"]
    assert Path(project, "pyproject.toml").read_text() == before


@pytest.mark.parametrize(
    ("line", "code"), [(b"{", -32700), (b"[" * 99999, -32700), (b"[]", -32600), (b"1", -32600)]
)
def test_what_is_not_a_request(line, code):
    assert talk(line)[0]["error"]["code"] == code


def test_other_methods_and_long_lines():
    assert ask("resources/list")["code"] == -32601
    assert mcp.serve(io.BytesIO(b"x" * (mcp.MAX_LINE + 5)), io.BytesIO()) == 2


def test_the_plugin_has_the_same_version():
    root = Path(__file__).parent.parent
    plugin = json.loads((root / ".claude-plugin" / "plugin.json").read_text())
    assert plugin["version"] == __version__
    assert plugin["mcpServers"]["depfloor"]["args"] == [f"depfloor@{__version__}", "mcp"]


def test_code_that_is_in_no_file(project, monkeypatch):
    monkeypatch.setattr(snippet, "Index", lambda url: cli.Index(url))
    answer = call("check_code", code="import lib\nlib.new()\nlib.old()\n")
    assert answer["isError"] is False
    found = json.loads(answer["content"][0]["text"])
    assert [p["symbol"] for p in found["problems"]] == ["lib.old"]
    assert call("check_code", code="import (")["isError"] is True
    assert call("check_code", code="x", language="piet")["isError"] is True


def test_safe_versions(project):
    answer = call("find_safe_versions", path=project)
    assert "lib" in answer["content"][0]["text"]
