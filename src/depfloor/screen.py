"""Show results on the whole screen of a terminal, to go through with the arrow keys."""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field

UP, DOWN, PAGE_UP, PAGE_DOWN, FIRST, LAST = "up", "down", "page up", "page down", "first", "last"
HELP = "up/down: choose   r: check again   q: quit"
KEYS = {
    "k": UP, "j": DOWN, "g": FIRST, "G": LAST, " ": PAGE_DOWN, "b": PAGE_UP,
    "\x1b[A": UP, "\x1b[B": DOWN, "\x1b[5~": PAGE_UP, "\x1b[6~": PAGE_DOWN,
    "\x1b[H": FIRST, "\x1b[F": LAST, "\x1bOA": UP, "\x1bOB": DOWN,
    "\x1b[1~": FIRST, "\x1b[4~": LAST, "\x03": "q", "\x04": "q", "\x1b": "q",
}  # fmt: skip
OF_WINDOWS = {"H": UP, "P": DOWN, "I": PAGE_UP, "Q": PAGE_DOWN, "G": FIRST, "O": LAST}


@dataclass
class Item:
    """One line in the list, and what is shown about it."""

    title: str
    kind: str = "problem"  # or "warning" or "note"
    details: list[str] = field(default_factory=list)


@dataclass
class View:
    title: str
    items: list[Item]
    selected: int = 0
    top: int = 0  # the first line of the list that is shown

    def move(self, key: str, height: int) -> None:
        page = max(1, self._listed(height) - 1)
        steps = {UP: -1, DOWN: 1, PAGE_UP: -page, PAGE_DOWN: page}
        last = max(0, len(self.items) - 1)
        wanted = {FIRST: 0, LAST: last}.get(key, self.selected + steps.get(key, 0))
        self.selected = min(max(wanted, 0), last)

    def _listed(self, height: int) -> int:
        """How many lines the list gets: at most half of the screen."""
        return max(1, min(len(self.items) or 1, (height - 4) // 2))

    def draw(self, width: int, height: int, color: bool = True) -> list[str]:
        """Exactly ``height`` lines, none of them wider than the screen."""

        def painted(text: str, code: str) -> str:
            text = _fit(text, width)
            return f"\x1b[{code}m{text}\x1b[0m" if color else text

        if height < 6 or width < 20:
            return [_fit("too small", width)] + [""] * (height - 1)
        listed = self._listed(height)
        self.top = min(max(self.top, self.selected - listed + 1), self.selected)
        lines = [painted(self.title, "1")]
        colors = {"problem": "31", "warning": "33", "note": "2"}
        for index in range(self.top, self.top + listed):
            if index >= len(self.items):
                lines.append("")
                continue
            item = self.items[index]
            mark = ">" if index == self.selected else " "
            code = "7" if index == self.selected else colors[item.kind]
            lines.append(painted(f"{mark} {item.title}", code))
        lines.append(painted("-" * width, "2"))
        details: list[str] = []
        if self.items:
            chosen = self.items[self.selected]
            for text in (chosen.title, "", *chosen.details):
                details += _wrapped(text, width)
        room = height - len(lines) - 1
        if len(details) > room:
            details = [*details[: room - 1], "..."]
        lines += [_fit(d, width) for d in details] + [""] * (room - len(details))
        position = f"{self.selected + 1} of {len(self.items)}   " if self.items else ""
        return [*lines, painted(position + HELP, "2")]


def _fit(text: str, width: int) -> str:
    text = text.expandtabs(4)
    return text if len(text) <= width else text[: max(0, width - 3)] + "..."


def _wrapped(text: str, width: int) -> list[str]:
    if len(text) <= width or text.startswith("  "):  # Code is cut off instead.
        return [text]
    lines, line = [], ""
    for word in text.split(" "):
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    return [*lines, line]


def keys_in(text: str) -> list[str]:
    """What was pressed, which can be several keys if one is held down. Nothing is the end."""
    found = re.findall(r"\x1b(?:\[[0-9;]*[A-Za-z~]|O[A-Z])|.", text, re.DOTALL)
    # A code that is not known begins with the one of the escape key, but is not that key.
    return [KEYS.get(key, key) for key in found] or ["q"]


# -- the terminal ----------------------------------------------------------

if sys.platform == "win32":
    import ctypes
    import msvcrt

    class _Terminal:
        """Turns on the codes that move the cursor, which are off in older consoles."""

        def __enter__(self) -> _Terminal:
            kernel = ctypes.windll.kernel32
            self.handle = kernel.GetStdHandle(-11)
            self.mode = ctypes.c_uint32()
            self.is_known = bool(kernel.GetConsoleMode(self.handle, ctypes.byref(self.mode)))
            if self.is_known:
                kernel.SetConsoleMode(self.handle, self.mode.value | 0x4)
            return self

        def __exit__(self, *given: object) -> None:
            if self.is_known:
                ctypes.windll.kernel32.SetConsoleMode(self.handle, self.mode.value)

        def key(self) -> str:
            text = msvcrt.getwch()
            if text in ("\x00", "\xe0"):
                return OF_WINDOWS.get(msvcrt.getwch(), "")
            return KEYS.get(text, text)

else:
    import termios
    import tty

    class _Terminal:
        """Gives each key at once, without showing it."""

        def __enter__(self) -> _Terminal:
            self.input = sys.stdin.fileno()
            self.waiting: list[str] = []
            self.mode = termios.tcgetattr(self.input)
            tty.setcbreak(self.input)
            return self

        def __exit__(self, *given: object) -> None:
            termios.tcsetattr(self.input, termios.TCSADRAIN, self.mode)

        def key(self) -> str:
            if not self.waiting:
                self.waiting = keys_in(os.read(self.input, 256).decode("utf-8", "replace"))
            return self.waiting.pop(0)


def show(load: Callable[[], View]) -> None:
    """``load`` checks the project."""
    view = load()
    write = sys.stdout.write
    with _Terminal() as terminal:
        write("\x1b[?1049h\x1b[?25l")  # another screen, without a cursor
        try:
            while True:
                size = shutil.get_terminal_size()
                lines = view.draw(size.columns, size.lines, "NO_COLOR" not in os.environ)
                write("\x1b[H" + "\r\n".join(f"{line}\x1b[K" for line in lines))
                sys.stdout.flush()
                key = terminal.key()
                if key == "q":
                    return
                if key == "r":
                    write("\x1b[H\x1b[2Kchecking again ...")
                    sys.stdout.flush()
                    chosen = view.selected
                    view = load()
                    view.selected = min(chosen, max(0, len(view.items) - 1))
                else:
                    view.move(key, size.lines)
        except KeyboardInterrupt:
            return
        finally:
            write("\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
