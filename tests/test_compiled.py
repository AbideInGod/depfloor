import pytest
from conftest import make_wheel

from depfloor.api import Symbol, read_wheel

INIT = "PyInit__c\0\1\2"


def ask(files: dict[str, str], *names: str, module: str = "lib._c") -> str:
    package = read_wheel(make_wheel({"lib/__init__.py": "from ._c import *", **files}))
    path = tuple(module.split("."))
    return "".join(package.state(Symbol(path, (name,))).value[0] for name in names)


@pytest.mark.parametrize("name", ["_c.pyd", "_c.cp314-win_amd64.pyd", "_c.abi3.so"])
def test_names_of_compiled_modules(name):
    files = {f"lib/{name}": INIT + "encode\0decode_all\0"}
    assert ask(files, "encode", "vanished", "decode", "abc") == "emuu"
    assert ask(files, "encode", "vanished", module="lib") == "em"


@pytest.mark.parametrize(
    "files",
    [
        {"lib/_c.pyd": "encode\0"},
        {"lib/_c.pyd": INIT + "decompress\0"},
        {"lib/_c.pyd": INIT + "__getattr__\0"},
        {"lib/_c.pyd": INIT, "lib/core.dll": ""},
        {"lib/_c.abi3.so": INIT, "lib/lib/libcore.so.1": ""},
        {"lib/_c.pyd": INIT, "lib/extra.py": "from . import _c\n_c.vanished = 1"},
        {"lib/_c/x.py": "", "lib/_c.pyd": INIT},
    ],
)
def test_compiled_modules_that_may_have_other_names(files):
    assert ask(files, "vanished") == "u"


def test_libraries_of_other_projects_do_not_matter():
    assert ask({"lib/_c.abi3.so": INIT, "lib.libs/libz-1.so.1": ""}, "vanished") == "m"


def test_stubs_of_compiled_modules():
    files = {"lib/_c.pyd": INIT, "lib/_c.pyi": "def shown(): ..."}
    assert ask(files, "shown", "vanished") == "em"
