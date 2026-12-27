"""Closed-loop PostgreSQL ledger benchmark. See WRITE_LOCKS.md."""

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from itertools import product
from pathlib import Path
from random import Random
from threading import Barrier, Event
from time import perf_counter
from uuid import uuid4

from sqlalchemy import create_engine, func, select, text

from governed_memory.db import initialize
from governed_memory.identity import bootstrap, create_project, issue_credential
from governed_memory.ledger import Ledger
from governed_memory.models import Candidate, FactVersion, GovernanceEvent, ProjectionJob, Source

CALLS = 64
CASES = ("independent", "sharded", "duplicate", "mixed")


@contextmanager
def isolated(url, clients):
    name = "gm_write_" + uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    assert admin.dialect.name == "postgresql"
    with admin.connect() as observer:
        observer.execute(text(f"CREATE SCHEMA {name}"))
        engine = create_engine(
            url,
            pool_size=clients,
            max_overflow=0,
            connect_args={"options": f"-c search_path={name}", "application_name": name},
        )
        try:
            initialize(engine)
            yield engine, observer, name
        finally:
            engine.dispose()
            observer.execute(text(f"DROP SCHEMA {name} CASCADE"))
    admin.dispose()


def measure(engine, observer, name, case, clients):
    ledger = Ledger(engine)
    admin = bootstrap(engine, "admin", "p0")
    projects = [f"p{i}" if case == "sharded" else "p0" for i in range(clients)]
    tokens = []
    for i, project in enumerate(projects):
        if project != "p0":
            create_project(engine, admin, "p0", project)
        tokens.append(issue_credential(engine, admin, f"writer{i}", project, "agent"))

    def propose(i, subject):
        return ledger.propose(
            tokens[i],
            projects[i],
            subject=subject,
            predicate="owner",
            value="infra",
            valid_from="2025-01-01T00:00:00Z",
        )

    with ExitStack() as stack:
        for _ in range(clients):
            stack.enter_context(engine.connect())
    approvals = {n: propose(0, f"review{n}")["id"] for n in range(0, CALLS, 4) if case == "mixed"}
    origin = []
    ready = Barrier(clients + 1, action=lambda: origin.append(perf_counter()), timeout=60)
    done = Event()
    queue = text("""SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid=l.pid
        WHERE a.application_name=:name AND l.locktype='advisory' AND NOT l.granted""")

    def sample():
        samples = []
        ready.wait()
        while not done.wait(0.01):
            samples.append(observer.scalar(queue, {"name": name}))
        return samples

    def worker(i):
        propose(i, f"warm{i}")
        calls = []
        ready.wait()
        for step in range(CALLS // clients):
            n = step * clients + (i + step) % clients
            before = perf_counter()
            if n in approvals:
                result = ledger.decide(
                    admin, "p0", approvals[n], "approve", 0, reason="benchmark", expected_head=0
                )
            else:
                result = propose(i, "shared" if case == "duplicate" else f"item{n}")
            end = perf_counter()
            calls.append((n, result["id"], round((end - before) * 1000, 3)))
        return end, calls

    with ThreadPoolExecutor(max_workers=clients + 1) as pool:
        monitor = pool.submit(sample)
        workers = [pool.submit(worker, i) for i in range(clients)]
        try:
            # Release only after warm-up. The observer participates in the barrier.
            results = [job.result() for job in workers]
        finally:
            done.set()
        samples = monitor.result()

    elapsed = max(end for end, _ in results) - origin[0]
    calls = sorted(call for _, part in results for call in part)
    assert len(calls) == CALLS
    distinct = 1 if case == "duplicate" else CALLS
    assert len({key for _, key, _ in calls}) == distinct
    with engine.connect() as conn:
        for model, expected in [
            (Candidate, clients + distinct),
            (Source, clients + distinct),
            (GovernanceEvent, clients + distinct + len(approvals)),
            (FactVersion, len(approvals)),
            (ProjectionJob, len(approvals)),
        ]:
            assert conn.scalar(select(func.count()).select_from(model)) == expected, model
    return dict(
        case=case,
        clients=clients,
        seconds=round(elapsed, 6),
        waiting=samples,
        ms=[ms for _, _, ms in calls],
        approval_indices=list(approvals),
    )


def run(path):
    url = os.environ["GM_EVAL_DATABASE_URL"]
    rng = Random(17)
    with path.open("x", encoding="utf-8", newline="\n") as out:
        for repeat in range(3):
            cells = list(product(CASES, (1, 4, 8)))
            rng.shuffle(cells)
            for case, clients in cells:
                with isolated(url, clients) as args:
                    row = measure(*args, case, clients)
                print(json.dumps(dict(repeat=repeat, **row)), file=out, flush=True)
                print(repeat, case, clients, round(CALLS / row["seconds"], 1), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    run(parser.parse_args().path)
