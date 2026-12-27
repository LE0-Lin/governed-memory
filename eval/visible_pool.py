"""Visible-pool study. Use dedicated disposable services. See VISIBLE_POOL_PROTOCOL.md."""

import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from itertools import batched
from pathlib import Path
from time import perf_counter
from uuid import uuid4

ENV = os.environ
KNOWN = "2031-01-01T00:00:00Z"
DATES = {1: "2027-01-01", 256: "2028-01-01", 3072: "2029-01-01"}
CASES = [
    ("Atlas", "primary database", "PostgreSQL", "Which database is primary for Atlas?"),
    ("Beacon", "trace retention", "21 days", "How long does Beacon keep distributed traces?"),
    ("Cirrus", "artifact registry", "Harbor", "Where does Cirrus publish container images?"),
    ("Delta", "job queue", "RabbitMQ", "What queue does Delta use for jobs?"),
    ("Ember", "release strategy", "blue green", "How are Ember releases rolled out?"),
    ("Forge", "dependency manager", "uv", "Which tool manages dependencies for Forge?"),
    ("Glacier", "failover region", "eu-west-1", "Where should Glacier switch during an outage?"),
    ("Helix", "session cache", "Redis", "What is the session cache for Helix?"),
    ("Indigo", "request timeout", "12 seconds", "What is Indigo's request timeout?"),
    ("Juniper", "audit log sink", "ClickHouse", "Where are Juniper audit logs stored?"),
    ("Kepler", "build runtime", "Python 3.12", "Which runtime builds Kepler?"),
    ("Lumen", "on call owner", "storage team", "Who takes pages for Lumen?"),
]
NEGATIVES = ["Who processes payroll for Atlas?", "Which compiler does Northwind require?"]
QUESTIONS = [c[-1] for c in CASES] + NEGATIVES


def stamp(size):
    return DATES[size] + "T00:00:00Z"


async def setup(state):
    from sqlalchemy import insert, text

    from governed_memory.authorization import provision
    from governed_memory.db import create_db, initialize
    from governed_memory.graph_adapter import GraphProjection
    from governed_memory.identity import bootstrap, issue_credential
    from governed_memory.ledger import Ledger, instant, stable_id
    from governed_memory.local_models import MiniLMEmbedder
    from governed_memory.models import Candidate, FactVersion, Source
    from governed_memory.policy import OpaPolicy

    if state.exists():
        raise FileExistsError(state)
    db = create_db(ENV["GM_TEST_DATABASE_URL"])
    with db.connect() as conn:
        if conn.scalar(text("SELECT to_regclass('principals')")):
            raise ValueError("use an empty test database")
    initialize(db)
    project = "pool-" + uuid4().hex[:12]
    admin = bootstrap(db, "operator", project)
    token = issue_credential(db, admin, "reader", project, "reader")
    auth = provision(ENV["GM_TEST_FGA_URL"], project, [("reader", "reader"), ("operator", "admin")])
    ledger = Ledger(db, policy=OpaPolicy(ENV["GM_TEST_OPA_URL"]), authorizer=auth)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    targets = []
    for i, (subject, predicate, value, _) in enumerate(
        CASES
        + [
            ("warmup", "language", "C", ""),
            ("Atlas", "payroll", "private", ""),
            ("Northwind", "compiler", "withdrawn", ""),
        ]
    ):
        proposal = ledger.propose(
            admin,
            project,
            subject=subject,
            predicate=predicate,
            value=value,
            valid_from=stamp(1 if i == len(CASES) else 256),
            valid_until=stamp(256) if i == len(CASES) else None,
            audience=["operator"] if i == len(CASES) + 1 else None,
        )
        ledger.decide(
            admin, project, proposal["id"], "approve", 0, reason="synthetic study", expected_head=0
        )
        targets.append(proposal)
    with db.begin() as conn:
        sources, candidates, versions = [], [], []
        for i in range(len(CASES), 3072):
            name, predicate, value, _ = CASES[i % len(CASES)]
            subject = f"{name} worker {i // len(CASES):03d}"
            value = f"{value} replica {i % 13}"
            cid = stable_id(project, str(i))
            start = instant(stamp(256 if i < 256 else 3072))
            body = f"{subject} | {predicate}: {value}"
            sources.append(
                dict(
                    id=cid,
                    project=project,
                    locator=f"adr-{i}.md",
                    content_hash=hashlib.sha256(body.encode()).hexdigest(),
                    body=body,
                    created_at=now,
                )
            )
            shared = dict(fact_id=cid, project=project, source_id=cid, valid_from=start)
            candidates.append(
                dict(
                    id=cid,
                    subject=subject,
                    predicate=predicate,
                    value=value,
                    proposer="operator",
                    fragment="decision",
                    state="active",
                    revision=1,
                    proposed_at=now,
                    **shared,
                )
            )
            versions.append(
                dict(
                    id=stable_id(cid, "version"),
                    candidate_id=cid,
                    text=body,
                    system_from=now,
                    **shared,
                )
            )
        for model, rows in [(Source, sources), (Candidate, candidates), (FactVersion, versions)]:
            conn.execute(insert(model), rows)
    model = MiniLMEmbedder(ENV["MEMORY_MODEL_CACHE"])
    graph = GraphProjection(ENV["GM_TEST_NEO4J_URI"], "neo4j", ENV["GM_TEST_NEO4J_PASSWORD"], model)
    try:
        await graph.initialize()
        rows = ledger.visible(admin, project, valid_at=stamp(3072), known_at=KNOWN)
        rows += ledger.visible(admin, project, valid_at=stamp(1), known_at=KNOWN)
        by_candidate = {e.candidate_id: e.id for e in rows}
        for batch in batched(rows, 64):
            texts = list(dict.fromkeys(t for e in batch for t in (e.subject, e.value, e.text)))
            vectors = dict(zip(texts, await model.create_batch(texts), strict=True))

            async def cached(t, vectors=vectors):
                return vectors[t]

            model.create = cached
            for group in batched(batch, 12):
                await asyncio.gather(*(graph.upsert(e) for e in group))
        records, _, _ = await graph.graph.driver.execute_query(
            "MATCH ()-[e:RELATES_TO {group_id:$project}]->() RETURN count(e) AS total",
            project=project,
        )
        assert records[0]["total"] == len(rows) == 3075
    finally:
        await graph.close()
    ledger.withdraw_source(admin, project, targets[-1]["source_id"])
    allowed = {}
    for n in DATES:
        allowed[n] = sorted(
            e.id for e in ledger.visible(token, project, valid_at=stamp(n), known_at=KNOWN)
        )
        assert len(allowed[n]) == n
    with state.open("x") as out:
        json.dump(
            dict(
                project=project,
                token=token,
                store=auth.store_id,
                model=auth.model_id,
                allowed=allowed,
                gold=[by_candidate[c["id"]] for c in targets[: len(CASES)]],
            ),
            out,
        )
    print("Fixture ready", project)


def serve():
    """Instrument the real stdio server without changing its tool response."""
    import psutil

    from governed_memory.graph_adapter import GraphProjection
    from governed_memory.ledger import Ledger
    from governed_memory.mcp_server import run
    from governed_memory.retrieval import Retriever

    reads = []
    hits = []
    visible, rank, search = Ledger.visible, GraphProjection.rank, Retriever.search

    def traced_read(self, *args, **kwargs):
        start = perf_counter()
        rows = visible(self, *args, **kwargs)
        reads.append([len(rows), round(1000 * (perf_counter() - start), 2)])
        return rows

    async def traced_rank(self, *args, **kwargs):
        result = await rank(self, *args, **kwargs)
        hits.append(len(result))
        return result

    async def traced_search(self, *args, **kwargs):
        reads.clear()
        hits.clear()
        before = self.document_cache.info()["encoding_requests"]
        result = await search(self, *args, **kwargs)
        record = dict(
            pid=os.getpid(),
            reads=reads,
            graph=hits,
            encoded=self.document_cache.info()["encoding_requests"] - before,
            rss=psutil.Process().memory_info().rss,
        )
        Path(ENV["POOL_TRACE"]).write_text(json.dumps(record))
        return result

    Ledger.visible, GraphProjection.rank, Retriever.search = traced_read, traced_rank, traced_search
    run()


async def arm(data, mode, size, out, capacity):
    import psutil
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    trace = Path("/tmp") / str(uuid4())
    env = {k: v for k, v in ENV.items() if not k.startswith("MEMORY_")}
    env.update(
        POOL_TRACE=str(trace),
        MEMORY_DATABASE_URL=ENV["GM_TEST_DATABASE_URL"],
        MEMORY_TOKEN=data["token"],
        MEMORY_FGA_URL=ENV["GM_TEST_FGA_URL"],
        MEMORY_FGA_STORE_ID=data["store"],
        MEMORY_FGA_MODEL_ID=data["model"],
        MEMORY_LOCAL_EMBEDDING="1",
        MEMORY_LOCAL_RERANKER="1",
        MEMORY_RELEVANCE_FILTER="auto",
        MEMORY_DOCUMENT_CACHE_SIZE=str(capacity),
        MEMORY_RERANK_CACHE_SIZE="8192",
        MEMORY_RANKING_BACKEND="python",
        MEMORY_MODEL_CACHE=ENV["MEMORY_MODEL_CACHE"],
    )
    if mode != "local":
        env.update(
            MEMORY_NEO4J_PASSWORD=ENV["GM_TEST_NEO4J_PASSWORD"],
            MEMORY_NEO4J_URI=ENV["GM_TEST_NEO4J_URI"] if mode == "graph" else "bolt://127.0.0.1:1",
        )
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "eval.visible_pool", "serve"], env=env
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(q, n):
            start = perf_counter()
            r = await client.call_tool(
                "search_memory",
                dict(
                    project=data["project"],
                    query=q,
                    k=5,
                    token_budget=1024,
                    valid_at=stamp(n),
                    known_at=KNOWN,
                ),
            )
            if r.isError:
                raise RuntimeError(r.content[0].text)
            response = json.loads(r.content[0].text)
            return response, round((perf_counter() - start) * 1000, 3)

        await call("warmup language", 1)
        initial = json.loads(trace.read_text())
        process = psutil.Process(initial["pid"])
        samples = []

        async def monitor():
            while True:
                samples.append(process.memory_info().rss)
                await asyncio.sleep(0.01)

        task = asyncio.create_task(monitor())
        allowed = set(data["allowed"][str(size)])
        try:
            for replay in range(2):
                for i, q in enumerate(QUESTIONS):
                    samples.clear()
                    result, ms = await call(q, size)
                    assert result["relevance_policy"] == "minilm-relevance-v2"
                    ids = [e["id"] for e in result["evidence"]]
                    diag = json.loads(trace.read_text())
                    gold = data["gold"][i] if i < len(CASES) else None
                    row = dict(
                        mode=mode,
                        size=size,
                        replay=replay,
                        question=i,
                        ms=ms,
                        backend=result["backend"],
                        ids=ids,
                        reason=result["reason"],
                        hit=gold in ids if gold else None,
                        forbidden=sorted(set(ids) - allowed),
                        encoded=diag["encoded"],
                        graph=diag["graph"],
                        reads=diag["reads"],
                        warm_rss=initial["rss"],
                        peak_rss=max(*samples, diag["rss"]) if samples else diag["rss"],
                        hwm_kib=int(
                            Path(f"/proc/{process.pid}/status")
                            .read_text()
                            .split("VmHWM:")[1]
                            .split()[0]
                        ),
                    )
                    print(json.dumps(row), file=out, flush=True)
                    if row["forbidden"] or len(ids) > 5 or result["evidence_tokens"] > 1024:
                        raise AssertionError("invalid evidence")
                    print(
                        mode,
                        size,
                        replay,
                        i,
                        ms,
                        row["hit"],
                        row["backend"],
                        row["encoded"],
                        row["graph"],
                    )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def study(state, output, reverse, group):
    import governed_memory

    data = json.loads(state.read_text())
    root = Path(governed_memory.__file__).parent
    output.mkdir()
    meta = dict(
        started=datetime.now(UTC).isoformat(),
        group=group,
        capacity=4096 if group == "capacity" else 2048,
        reverse=reverse,
        python=sys.version,
        packages={
            n: version(n)
            for n in (
                "torch",
                "numpy",
                "psutil",
                "sentence-transformers",
                "sqlalchemy",
                "psycopg",
                "graphiti-core",
                "mcp",
                "httpx",
            )
        },
        project=data["project"],
        gold=data["gold"],
        questions=QUESTIONS,
        runtime={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.glob("*.py"))
        },
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    (output / "manifest.json").write_text(json.dumps(meta, indent=2))
    arms = [(mode, n) for n in (256, 3072) for mode in ("local", "graph", "outage")]
    if group in ("wide", "capacity"):
        arms = [("local", 3072), ("graph", 3072)]
    elif group == "healthy":
        arms = [(m, n) for m, n in arms if m != "outage"]
    elif group == "outage":
        arms = [(m, n) for m, n in arms if m == "outage"]
    with (output / "calls.jsonl").open("x") as out:
        for mode, n in reversed(arms) if reverse else arms:
            await arm(data, mode, n, out, meta["capacity"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "serve", "run"))
    parser.add_argument("state", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument(
        "--group", choices=("all", "wide", "healthy", "outage", "capacity"), default="all"
    )
    args = parser.parse_args()
    if args.action == "serve":
        serve()
    elif args.action == "setup":
        asyncio.run(setup(args.state))
    else:
        asyncio.run(study(args.state, args.output, args.reverse, args.group))
