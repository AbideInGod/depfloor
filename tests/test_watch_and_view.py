import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FakeIndex

from depfloor import cli, report, screen, watch
from depfloor.check import check
from depfloor.project import load_project
from depfloor.screen import Item, View


class Clock:
    def __init__(self, *actions) -> None:
        self.now = 0.0
        self.actions = list(actions)

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.actions:
            self.actions.pop(0)()


def loop(root: Path, rounds: int, clock: Clock, **more) -> tuple[int, list[str]]:
    said: list[str] = []
    codes = iter(range(1, 10))
    given = {"minutes": 60.0, "ignored": set(), **more}
    code = watch.loop(
        root, lambda: next(codes), said.append, rounds=rounds, sleep=clock.sleep,
        clock=lambda: clock.now, **given,
    )  # fmt: skip
    return code, said


def test_a_change_starts_another_run(tmp_path):
    file = tmp_path / "x.py"
    clock = Clock(lambda: None, lambda: file.write_text("1"))
    code, said = loop(tmp_path, 2, clock)
    assert code == 2
    assert said[-1] == "\nx.py changed"


def test_what_is_written_or_made_does_not_count(tmp_path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / ".git").mkdir()

    def write():
        for name in ("node_modules/x.js", ".git/x", "r.html", ".x"):
            (tmp_path / name).write_text("1")

    clock = Clock(write)
    code, said = loop(tmp_path, 2, clock, minutes=1, ignored={tmp_path / "r.html"})
    assert code == 2
    assert said[-1] == "\nlooking for new releases"
    assert clock.now >= 60


def test_stop(tmp_path):
    def stop():
        raise KeyboardInterrupt

    assert loop(tmp_path, 0, Clock(stop))[0] == 1


def project(root: Path, monkeypatch: pytest.MonkeyPatch) -> FakeIndex:
    (root / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\ndependencies = ["lib>=1"]\n'
    )
    (root / "app.py").write_text("import lib\nlib.new()\n")
    index = FakeIndex({"lib": {"1.0": {"lib.py": ""}, "1.5": {"lib.py": "def new(): pass"}}})
    monkeypatch.setattr(cli, "Index", lambda url: index)
    return index


def test_the_watch_command(tmp_path, monkeypatch, capsys):
    project(tmp_path, monkeypatch)
    args = cli._parse(["watch", str(tmp_path)])
    assert cli._watch(args, rounds=1) == 1
    assert "lib.new does not exist in lib 1.0" in capsys.readouterr().out
    assert cli.main(["watch", "migrate"]) == 2
    assert cli.main(["watch", "--every", "0"]) == 2


# -- the whole screen ------------------------------------------------------


def items(count: int) -> list[Item]:
    return [Item(f"number {i}", "problem", ["x.py:1", "  > 1 code"]) for i in range(count)]


@pytest.mark.parametrize("size", [(80, 24), (20, 6), (10, 3), (200, 60), (30, 7)])
@pytest.mark.parametrize("count", [0, 1, 100])
def test_it_fills_the_screen_and_no_more(size, count):
    width, height = size
    view = View("depfloor " * 9, items(count))
    for key in ("down", "last", "up", "page up", "first", "page down", "?"):
        lines = view.draw(width, height, color=False)
        assert len(lines) == height
        assert all(len(line) <= width for line in lines)
        view.move(key, height)


def test_the_chosen_line_is_always_shown():
    view = View("t", items(30))
    for _ in range(40):
        view.move("down", 16)
        assert f"> number {view.selected}" in view.draw(80, 16, color=False)
    assert view.selected == 29
    view.move("first", 16)
    assert "> number 0" in view.draw(80, 16, color=False)


def test_what_it_shows(tmp_path, monkeypatch):
    index = project(tmp_path, monkeypatch)
    (tmp_path / "app.py").write_text("import lib\n# \x1b[2J\nlib.new()\n")
    result = check(load_project(tmp_path), index)
    view = report.view(result, tmp_path, "app")
    text = "\n".join(view.draw(100, 30, color=False))
    assert "depfloor: app: 1 problem" in text
    assert "app.py:3" in text
    assert ">    3 lib.new()" in text
    assert "\x1b" not in text


class Keys:
    def __init__(self, *keys: str) -> None:
        self.keys = list(keys)

    def __enter__(self):
        return self

    def __exit__(self, *given: object) -> None:
        pass

    def key(self) -> str:
        return self.keys.pop(0)


def test_keys(monkeypatch, capsys):
    monkeypatch.setattr(screen, "_Terminal", lambda: Keys("down", "down", "r", "x", "q"))
    loads = [View("first", items(3)), View("second", items(1))]
    screen.show(lambda: loads.pop(0))
    text = capsys.readouterr().out
    assert "second" in text
    # The screen of before comes back.
    assert text.endswith("\x1b[?25h\x1b[?1049l")
    assert not loads


def test_the_view_command_needs_a_terminal(tmp_path, monkeypatch, capsys):
    project(tmp_path, monkeypatch)
    assert cli.main(["view", str(tmp_path)]) == 2
    assert "needs a terminal" in capsys.readouterr().err
    assert cli.main(["view", "age"]) == 2
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(screen, "_Terminal", lambda: Keys("q"))
    assert cli.main(["view", str(tmp_path)]) == 1


def test_several_keys_at_once():
    assert screen.keys_in("\x1b[B\x1b[Bjq") == ["down", "down", "down", "q"]
    assert screen.keys_in("\x1b") == ["q"]
    assert screen.keys_in("") == ["q"]
    assert "q" not in screen.keys_in("\x1b[15~")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has other terminals")
def test_a_real_terminal():
    import pty
    import termios

    code = (
        "from depfloor.screen import Item, View, show\n"
        "show(lambda: View('t', [Item('one'), Item('two')]))"
    )
    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    process = subprocess.Popen([sys.executable, "-c", code], stdin=slave, stdout=slave)
    text = b""
    while b"> one" not in text:
        text += os.read(master, 4096)
    os.write(master, b"\x1b[B")
    while b"> two" not in text:
        text += os.read(master, 4096)
    os.write(master, b"q")
    assert process.wait(20) == 0
    assert termios.tcgetattr(slave) == before
    os.close(slave)
    os.close(master)
