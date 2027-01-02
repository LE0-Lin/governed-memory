"""Restore an offline copy of Neo4j without rolling back the ledger."""

import asyncio
import sys
from contextlib import ExitStack

from eval.audit import Fixture, append, graph_client


async def run(out):
    with ExitStack() as stack:
        fixtures = [Fixture(stack), Fixture(stack)]
        g = graph_client()
        before = []
        try:
            await g.initialize()
            for f in fixtures:
                append(f.engine, f.group, f.group, 240)
                append(f.engine, f.group, f.old, 16)
                assert await f.drain(g) == 256
                before.append(set(await f.verify(g)))
        finally:
            await g.close()
        input("Copy the stopped Neo4j data volume. Restart the original and press Enter. ")
        g = graph_client()
        try:
            await g.initialize()
            for f, old in zip(fixtures, before, strict=True):
                f.ledger.withdraw_source(f.token, f.group, f.old)
                append(f.engine, f.group, f.group, 16)
                assert await f.drain(g) == 32
                current = set(await f.verify(g, True))
                assert len(old - current) == len(current - old) == 16
        finally:
            await g.close()
        input("Stop Neo4j and serve the saved volume on the same port. Press Enter when ready. ")
        g = graph_client()
        try:
            await g.initialize()
            for f, old, mode in zip(fixtures, before, ("full", "repair"), strict=True):
                rows, _, _ = await g.graph.driver.execute_query(
                    "MATCH ()-[e:RELATES_TO {group_id:$g}]->() RETURN e.uuid AS id", g=f.group
                )
                assert {r["id"] for r in rows} == old and len(rows) == 256
                assert not f.ledger.pending()
                await f.measure(g, mode, "restore", 272, 0, out)
        finally:
            for f in fixtures:
                await f.cleanup(g)
            await g.close()


if __name__ == "__main__":
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        asyncio.run(run(out))
