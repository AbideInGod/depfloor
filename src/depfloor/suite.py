"""Run a project's tests with the oldest and the newest versions that it allows.

This is the only part of depfloor that installs and runs anything, and only if asked to.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .metadata import ProjectError, read_pyproject, table

LEADS_ELSEWHERE = {
    "UV_PYTHON", "UV_SYSTEM_PYTHON", "UV_BREAK_SYSTEM_PACKAGES", "UV_TARGET", "UV_PREFIX",
    "UV_PROJECT_ENVIRONMENT", "UV_PROJECT", "UV_WORKING_DIRECTORY", "UV_WORKING_DIR",
    "UV_RESOLUTION", "UV_OVERRIDE", "UV_CONSTRAINT", "UV_VENV_SEED", "CONDA_PREFIX",
    "CONDA_DEFAULT_ENV",
}  # fmt: skip
USUAL_GROUPS = ("test", "tests", "testing", "dev")


@dataclass
class Run:
    title: str
    outcome: str  # "passed", "failed", or "broken" if it could not be installed
    detail: str = ""
    versions: list[str] = field(default_factory=list)  # as in "anyio==3.0.0"


def run(
    root: Path,
    command: list[str],
    pythons: list[str],
    at: list[str],
    extra_packages: list[str],
    groups: list[str],
    only: str | None = None,
) -> list[Run]:
    uv = shutil.which("uv")
    if uv is None:
        raise ProjectError("this needs uv: https://docs.astral.sh/uv/getting-started/installation/")
    for text in (*at, *extra_packages, *groups, *pythons):
        if text.startswith("-"):
            raise ProjectError(f"not a name or version: {text}")
    ends = [end for end in ("oldest", "newest") if only in (None, end)]
    plans = [(f"{end} versions", end, "") for end in ends]
    plans += [(f"newest versions, with {pin}", "newest", pin) for pin in at]
    options = _options(root, groups)
    runs = []
    for python in pythons or [""]:
        for title, end, pin in plans:
            if python:
                title = f"Python {python}, {title}"
            print(f"== {title}", flush=True)
            # Not in the project, whose own environment and lock file stay as they are.
            with tempfile.TemporaryDirectory(
                prefix="depfloor-", ignore_cleanup_errors=True
            ) as folder:
                place = _Place(uv, root, Path(folder) / "env")
                runs.append(place.run(title, command, python, end, pin, extra_packages, options))
            print(flush=True)
    return runs


def _options(root: Path, groups: list[str]) -> tuple[list[str], str]:
    """How to install what the tests need: options for groups, and the extras."""
    content = read_pyproject(root)
    known = table(content, "dependency-groups")
    extras = table(content, "project", "optional-dependencies")
    if not groups:
        groups = [name for name in USUAL_GROUPS if name in known or name in extras][:1]
    options, chosen = [], []
    for name in groups:
        if name in known:
            options += ["--group", name]
        elif name in extras:
            chosen.append(name)
        else:
            raise ProjectError(f"the project has no dependency group or extra {name}")
    return options, f"[{','.join(chosen)}]" if chosen else ""


class _Place:
    """A new environment."""

    def __init__(self, uv: str, root: Path, folder: Path) -> None:
        self.uv = uv
        self.root = root
        self.folder = folder
        self.programs = folder / ("Scripts" if os.name == "nt" else "bin")

    def run(
        self,
        title: str,
        command: list[str],
        python: str,
        end: str,
        pin: str,
        extra_packages: list[str],
        options: tuple[list[str], str],
    ) -> Run:
        venv = ["venv", "--quiet", *(["--python", python] if python else []), str(self.folder)]
        lowest = ["--resolution", "lowest-direct"] if end == "oldest" else []
        project = ["--editable", ".", *([pin] if pin else [])]
        steps = [venv, ["pip", "install", "--quiet", *lowest, *project]]
        chosen: list[str] = []
        # In a second step: the tools for the tests need not be old, and leave the rest alone.
        groups, extras = options
        more = [*extra_packages, *(["--editable", f".{extras}"] if extras else [])]
        if groups or more:
            steps.append(["pip", "install", "--quiet", *groups, *more])
        for number, step in enumerate(steps):
            if number == 2:
                chosen = self._versions()
            if problem := self._add(step, chosen) if number == 2 else self._uv(step):
                print(problem, file=sys.stderr)
                last = problem.strip().splitlines()[-1:] or [""]
                return Run(title, "broken", f"cannot install it: {last[0].strip()}")
        versions = self._versions()
        path = f"{self.programs}{os.pathsep}{os.environ.get('PATH', '')}"
        if command[0] == "pytest" and not shutil.which("pytest", path=str(self.programs)):
            chosen = chosen or versions
            if self._add(["pip", "install", "--quiet", "pytest"], chosen):
                return Run(title, "broken", "cannot install pytest", versions)
            versions = self._versions()
        program = shutil.which(command[0], path=path)
        if program is None:
            return Run(title, "broken", f"there is no program {command[0]}", versions)
        detail = self._replaced(chosen, versions)
        env = {**self._env(), "PATH": path}
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        done = subprocess.run([program, *command[1:]], cwd=self.root, env=env, check=False)  # noqa: S603
        if done.returncode:
            detail = f"exit code {done.returncode}{'; ' * bool(detail)}{detail}"
            return Run(title, "failed", detail, versions)
        return Run(title, "passed", detail, versions)

    def _add(self, step: list[str], chosen: list[str]) -> str:
        """Install more, and keep the versions that are there if that is possible."""
        fixed = self.folder / "depfloor-constraints.txt"
        fixed.write_text("\n".join(v for v in chosen if "==" in v), encoding="utf-8")
        if not self._uv([*step, "--constraint", str(fixed)]):
            return ""
        return self._uv(step)

    def _replaced(self, chosen: list[str], versions: list[str]) -> str:
        """What the tests need in another version than the one to try."""
        now = dict(v.split("==", 1) for v in versions if "==" in v)
        pairs = (v.split("==", 1) for v in chosen if "==" in v)
        other = [f"{n} {now[n]} instead of {v}" for n, v in pairs if n in now and now[n] != v]
        return f"but with {', '.join(other)}, as the tests need that" if other else ""

    def _env(self) -> dict[str, str]:
        """Without settings that would lead uv to another environment."""
        kept = {k: v for k, v in os.environ.items() if k.upper() not in LEADS_ELSEWHERE}
        return {**kept, "VIRTUAL_ENV": str(self.folder), "UV_NO_PROGRESS": "1"}

    def _here(self) -> list[str]:
        name = "python.exe" if os.name == "nt" else "python"
        return ["--python", str(self.programs / name)]

    def _uv(self, step: list[str]) -> str:
        """Run uv; returns what is wrong, if anything is."""
        env = self._env()
        command = [self.uv, *step, *(self._here() if step[0] == "pip" else [])]
        done = subprocess.run(  # noqa: S603
            command, cwd=self.root, env=env, capture_output=True, check=False
        )
        text = done.stderr.decode("utf-8", "replace")
        return text or f"exit code {done.returncode}" if done.returncode else ""

    def _versions(self) -> list[str]:
        env = self._env()
        done = subprocess.run(  # noqa: S603
            [self.uv, "pip", "freeze", "--exclude-editable", *self._here()],
            cwd=self.root,
            env=env,
            capture_output=True,
            check=False,
        )
        return done.stdout.decode("utf-8", "replace").split("\n")[:-1]
