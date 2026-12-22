import anyio


async def read(path: str) -> str:
    return await anyio.Path(path).read_text()
