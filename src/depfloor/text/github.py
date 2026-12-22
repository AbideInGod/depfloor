"""Releases that are only tags of a repository on GitHub. Nothing downloaded is ever executed."""

from __future__ import annotations

import re
from pathlib import Path

from ..index import MAX_INDEX, PackageIndexError, cache_dir, get
from . import engine

DEFAULT_REGISTRY = "https://github.com/"
ARCHIVES = "https://codeload.github.com/"
REPOSITORY = re.compile(r"[A-Za-z0-9][\w-]{0,99}/[\w.-]{1,100}")
ADDRESS = re.compile(
    r"(?:https?://(?:www\.)?github\.com/|(?:ssh://)?git@github\.com[:/])([\w-]+/[\w.-]+?)(?:\.git)?/?"
)


def repository(address: str) -> str | None:
    """The owner and the name in an address, if it is on GitHub."""
    match = ADDRESS.fullmatch(address.strip())
    return match[1] if match else None


# The archives of GitHub do not have these, but most are not for those who use the package.
NOT_FOR_USE = re.compile(
    r"(?i)(?:^|/)(?:\w*tests?|test[\w-]*|third[_-]?party|3rd\w*|externals?|extern|vendor|deps|fuzz\w*"
    r"|docs?|examples?|bench\w*|tools?|ci|scripts?|\.\w+|framework|krb5|wycheproof|gost-engine"
    r"|pyca-cryptography|cloudflare-quiche|oqs-provider|tlsfuzzer|tlslite-ng|python-ecdsa"
    r"|pkcs11-provider)(?:/|$)"
)


def has_submodules(text: str) -> bool:
    """Whether code that belongs to the package itself is in other repositories."""
    paths = re.findall(r"^[ \t]*path[ \t]*=[ \t]*(\S+)", text, re.MULTILINE)
    is_known = len(paths) >= text.count("[submodule")
    return not is_known or any(not NOT_FOR_USE.search(path) for path in paths)


class GitHub:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.archives = ARCHIVES if self.url == DEFAULT_REGISTRY else self.url
        self.cache = cache or cache_dir()

    def tags(self, name: str) -> dict[str, str]:
        """The commit of each tag, as git itself asks for them, which has no limit."""
        if not REPOSITORY.fullmatch(name) or ".." in name:
            raise PackageIndexError(f"invalid repository {name!r}")
        try:
            address = f"{self.url}{name}.git/info/refs?service=git-upload-pack"
            body = get(address, MAX_INDEX)[0].decode("utf-8", "replace")
        except PackageIndexError as exc:
            if str(exc).startswith(("HTTP 404", "HTTP 401")):
                raise ValueError("there is no such public repository") from exc
            raise
        found: dict[str, str] = {}
        for line in body.split("\n"):
            match = re.search(r"([0-9a-f]{40}) refs/tags/([^\0\s^]+)(\^\{\})?$", line)
            # What a tag with a message points to comes after it.
            if match and (match[3] or match[2] not in found):
                found[match[2]] = match[1]
        return found

    def files(self, name: str, commit: str, endings: tuple[str, ...]) -> engine.Files:
        data = engine.fetch(f"{self.archives}{name}/tar.gz/{commit}", self.cache)
        return engine.unpack(data, endings)
