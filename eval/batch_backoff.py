"""Test consumer pacing without holding SQL claims during the pause."""

import asyncio
import sys
from unittest.mock import patch

from eval import stream
from governed_memory.graph_adapter import project_pending


async def paced(*args, **kwargs):
    result = await project_pending(*args, **kwargs)
    if result["failed"] and not result["projected"]:
        await asyncio.sleep(0.25)
    return result


if __name__ == "__main__":
    with (
        open(sys.argv[1], "x", encoding="utf8", newline="\n") as out,
        patch.object(stream, "project_pending", paced),
    ):
        asyncio.run(stream.run(out, [(80, True)]))
