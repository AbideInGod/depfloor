"""Whitespace, INTERCAL and Piet."""

from __future__ import annotations

import json
import struct
import time
import zlib
from pathlib import Path

import pytest

from depfloor import cli, intercal, piet, whitespace

EXAMPLES = Path(__file__).parent.parent / "examples" / "esoteric"


def findings(path: Path, capsys: pytest.CaptureFixture[str], *more: str) -> list[str]:
    cli.main([str(path), "--format", "json", *more])
    found = json.loads(capsys.readouterr().out)["findings"]
    return [f"{f['symbol']} {f['boundary_version']}" for f in found]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("hi.ws", "copy does not exist in Whitespace 0.2, which `Whitespace-0.2` allows"),
        ("loop.i", "COME FROM does not exist in INTERCAL 72, which `INTERCAL-72` allows"),
        ("colours.png", "#FF8800 is not one of the 20 colours of Piet"),
        ("cat.lol", "BUKKIT does not exist in LOLCODE 1.2"),
    ],
)
def test_examples(capsys, name, expected):
    assert cli.main([str(EXAMPLES / name)]) == 1
    assert capsys.readouterr().out.startswith(expected)


# -- Whitespace --------------------------------------------------------------


def code(text: str) -> str:
    return text.replace("s", " ").replace("t", "\t").replace("l", "\n")


OLD = (
    "ssstl sls slt sll tsss tssl tstt tts ttt tlss tltt lsststl lststl lslstl ltstl lttstl ltl lll"
)


@pytest.mark.parametrize(
    ("commands", "expected"),
    [
        (OLD, []),
        ("stsstl", [("copy", 0)]),
        ("ssstl stlttl", [("slide", 5)]),
        ("sssts tstl", []),  # What looks like copy is a part of the number.
        ("ssstl l", []),  # An editor added the line at the end.
        ("ssst", []),
        ("", []),
    ],
)
def test_whitespace_commands(commands, expected):
    assert whitespace.new_commands(code(commands.replace(" ", ""))) == expected


def test_what_is_no_whitespace():
    with pytest.raises(ValueError, match="line 1 "):
        whitespace.new_commands("\t\t\n")


def test_whitespace_versions(tmp_path, capsys):
    program = tmp_path / "a.ws"
    for comment, expected in (("Whitespace-0.2", ["copy 0.3"]), ("whitespace-v0.3", [])):
        program.write_text(comment + code("stsstllll"), newline="")
        assert findings(program, capsys) == expected
        assert findings(tmp_path, capsys) == expected
    program.write_text(code("stsstllll"), newline="")
    assert cli.main([str(tmp_path)]) == 2
    assert "it needs version 0.3 or newer" in capsys.readouterr().out
    assert cli.main([str(tmp_path), "--fix"]) == 2


# -- INTERCAL ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("DO COME FROM (10)", "COME FROM 5"),
        ("PLEASE DO COME FROM (10) (20) DO FORGET #1", "COME FROM 5"),
        ("DO COME FROM .1~#1", "COME FROM (computed) 25"),
        ("DO COME FROM COMING FROM", "COME FROM (a gerund) 26"),
        ("DO NEXT FROM (10)", "NEXT FROM 26"),
        ("DO READ OUT ,1", "text input and output 7"),
        ("DO WRITE IN .1 + ,1", "text input and output 7"),
        ("DO .1 <- #1 ONCE", "ONCE 25"),
        ("DON'T GIVE UP AGAIN\n(5) DO FORGET #1", "AGAIN 25"),
        ("PLEASE TRY AGAIN\n", "TRY AGAIN 25"),
        ("DO ABSTAIN #1 FROM (10)", "ABSTAIN (computed) 25"),
        ("MAYBE DON'T GIVE UP", "MAYBE 25"),
        ("MAYBE GIVE UP", "MAYBE 25"),
        ("DO GO BACK", "GO BACK 25"),
        ("DO .1 <- .2/#1", "operand overloading 26"),
        ("DO PIN :2", "PIN 26"),
        ("DO (10) NEXT WHILE .1 <- #1", "WHILE 27"),
        ("DO CREATE (5) SWITCH .1 WITH .2", "CREATE 28"),
        # All of this is in INTERCAL-72.
        ("DO (10) NEXT", ""),
        ("DO %50 READ OUT #1", ""),
        ("DO READ OUT ,1 SUB #1 + .2", ""),
        ("DO ,1 <- #13", ""),
        ("DO ABSTAIN FROM (10)", ""),
        ("DO ABSTAIN FROM ABSTAINING + REINSTATING", ""),
        # And these are comments.
        ("PLEASE NOTE COME FROM (10)", ""),
        ("PLEASE NOTE THIS HAPPENS ONCE", ""),
        ("DOUBT THIS COME FROM (10)", ""),
        ("PLEASE NOTE WE MAYBE WAIT A WHILE", ""),
        ("COME FROM (10)", ""),
    ],
)
def test_intercal_features(line, expected):
    found = [f"{name} {version}" for name, version, _ in intercal.new_features(line)]
    assert " | ".join(found) == expected


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("PLEASE NOTE INTERCAL-72", ["NEXT FROM C-INTERCAL 0.26", "ONCE C-INTERCAL 0.25"]),
        ("PLEASE NOTE: THIS IS C-INTERCAL 0.25", ["NEXT FROM 0.26"]),
        ("DO NOTE C-INTERCAL-0.29", []),
        ("PLEASE NOTE THIS IS NOT INTERCAL-72", []),
    ],
)
def test_intercal_versions(tmp_path, capsys, note, expected):
    text = f"{note}\nDO NEXT FROM (1)\nDO .1 <- #1 ONCE\nPLEASE GIVE UP\n"
    (tmp_path / "a.i").write_text(text)
    assert sorted(findings(tmp_path, capsys)) == expected


def test_intercal_positions_and_bases(tmp_path, capsys):
    program = tmp_path / "a.3i"
    program.write_text("PLEASE NOTE INTERCAL-72\n(1) DO COME FROM (1)\nPLEASE GIVE UP\n")
    assert cli.main([str(program)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "TriINTERCAL (.3i)" in lines[0]
    assert "    a.3i:2:5" in lines


def test_other_tools_use_the_same_ending(tmp_path, capsys):
    (tmp_path / "swig.i").write_text("%module a\n#define DO 1\nint f();\n")
    assert cli.main([str(tmp_path)]) == 2
    assert "no project found" in capsys.readouterr().err


# -- Piet --------------------------------------------------------------------


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width, height, rows: bytes, depth=8, colour=2, palette=b"", interlaced=0) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlaced)
    return b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            chunk(b"IHDR", header),
            chunk(b"PLTE", palette) if palette else b"",
            chunk(b"IDAT", zlib.compress(rows)),
            chunk(b"IEND", b""),
        ]
    )


RED, ODD = (255, 0, 0), (1, 2, 3)
R, O = bytes(RED), bytes(ODD)  # noqa: E741


@pytest.mark.parametrize(
    "data",
    [
        png(2, 2, b"\0" + R + R + b"\0" + R + O),
        png(2, 2, b"\1" + R + b"\0\0\0" + b"\2" + b"\0\0\0" + bytes([2, 2, 3])),
        png(2, 2, b"\3" + R + bytes([128, 0, 0]) + b"\4" + b"\0\0\0" + bytes([2, 2, 3])),
        png(2, 2, b"\0" + R + b"\xff" + R + b"\xff\0" + R + b"\xff" + O + b"\xff", colour=6),
        png(2, 2, b"\0\0\0\0\0\1", depth=8, colour=3, palette=R + O),
        png(2, 2, b"\0\x00\0\x40", depth=1, colour=3, palette=R + O),
        png(2, 2, b"\0" + R + b"\0" + R + b"\0" + R + O, interlaced=1),
        # A GIF with the codes: clear, 0, 0, 0, 1, end.
        b"GIF89a\2\0\2\0\x80\0\0" + R + O + b",\0\0\0\0\2\0\2\0\0\2\3\x04\x10\x05\0;",
    ],
    ids=["none", "sub-up", "mean-paeth", "alpha", "palette", "bits", "interlaced", "gif"],
)  # fmt: skip
def test_pictures(data):
    assert [list(row) for row in piet.read_rows(data)] == [[RED, RED], [RED, ODD]]
    assert piet.other_colours(data) == {ODD: (2, 2)}


def test_there_are_20_colours():
    assert len(piet.COLOURS) == 20
    assert {(255, 192, 192), (0, 192, 192), (255, 0, 255)} <= piet.COLOURS


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"GIF89a",
        b"\x89PNG\r\n\x1a\n",
        png(2, 2, b"\0"),
        png(2, 2, b"\7" * 14),
        png(2, 2, b"\0\5\5\0\5\5", colour=3, palette=R),
        png(9, 9, b"", depth=3),
        png(100_000, 100_000, b""),
        png(2, 2, b"")[:40],
        b"GIF89a\2\0\2\0\x80\0\0" + R + O + b",\0\0\0\0\2\0\2\0\0\2\1\xff\0;",
    ],
)
def test_damaged_pictures(tmp_path, capsys, data):
    (tmp_path / "a.png").write_bytes(data)
    assert cli.main([str(tmp_path / "a.png")]) == 2
    assert "failed a.png" in capsys.readouterr().out


def test_pictures_are_not_taken_for_programs(tmp_path, capsys):
    many = b"".join(b"\0" + bytes([i, i, 7]) for i in range(60))
    (tmp_path / "photo.png").write_bytes(png(1, 60, many))
    assert cli.main([str(tmp_path)]) == 2
    assert "no project found" in capsys.readouterr().err
    assert cli.main([str(tmp_path), "--language", "piet"]) == 2
    assert "too many other colours" in capsys.readouterr().out


def test_strange_files_do_not_take_forever():
    started = time.perf_counter()
    for piece in ("DO ", "DO COME FROM ", "ONCE ", "DO READ OUT ,1 + ", "MAYBE", "+", " ", "DO ("):
        list(intercal.new_features("DO READ OUT " + piece * 20_000))
        list(intercal.new_features(piece * 20_000))
    for piece in (" ", "   \t\n", "\n"):
        whitespace.new_commands(piece * 20_000)
    assert time.perf_counter() - started < 10
