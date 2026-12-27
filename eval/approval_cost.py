"""PostgreSQL approval phase timings and committed-state checks."""

import argparse
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from itertools import product
from pathlib import Path
from random import Random
from threading import Barrier, local
from time import perf_counter

from sqlalchemy import event, insert, select
from sqlalchemy.orm import Session

from eval.write_locks import isolated
from governed_memory.identity import bootstrap, issue_credential
from governed_memory.ledger import Ledger, instant, stable_id
from governed_memory.models import (
    Candidate,
    FactHead,
    FactVersion,
    GovernanceEvent,
    LineageDelivery,
    LineageEvent,
    MemoryDependency,
    ProjectionJob,
    Source,
)

SIZE = 8
SHAPES = {"none": 0, "wide8": 8, "wide32": 32, "chain8": 8}
START = instant("2025-01-01T00:00:00Z")
NOW = instant("2025-02-01T00:00:00Z")
PROJECT = "approvals"


def seed(engine, shape, clients):
    token = bootstrap(engine, "operator", PROJECT)
    tokens = [
        issue_credential(engine, token, f"review{i}", PROJECT, "approver") for i in range(clients)
    ]
    issue_credential(engine, token, "writer", PROJECT, "agent")
    data = {
        model: []
        for model in (Source, Candidate, FactHead, FactVersion, ProjectionJob, MemoryDependency)
    }
    corrections = []
    for n in range(SIZE + 1):
        for j in range(-1, SHAPES[shape] + 1):
            subject = f"node-{n}-{max(j, 0)}"
            key = f"{n}:{j}"
            fact = stable_id(PROJECT, subject, "owner")
            source = stable_id(key, "source")
            value = "new" if j < 0 else "old"
            data[Source].append(
                dict(
                    id=source,
                    project=PROJECT,
                    locator=key,
                    content_hash=source,
                    body=value,
                    audience=[],
                    created_at=START,
                )
            )
            shared = dict(project=PROJECT, fact_id=fact, source_id=source, valid_from=START)
            data[Candidate].append(
                dict(
                    id=key,
                    **shared,
                    proposer="writer",
                    subject=subject,
                    predicate="owner",
                    value=value,
                    fragment="record",
                    proposed_at=START,
                    state="proposed" if j < 0 else "active",
                    revision=int(j >= 0),
                )
            )
            if j < 0:
                corrections.append(key)
                continue
            data[FactHead].append(dict(fact_id=fact, revision=1))
            data[FactVersion].append(
                dict(
                    id="v" + key,
                    **shared,
                    candidate_id=key,
                    text=f"{subject} | owner: old",
                    system_from=START,
                )
            )
            data[ProjectionJob].append(dict(id="v" + key, completed=True, generation=0, attempts=1))
            if j:
                parent = f"{n}:{j - 1 if shape == 'chain8' else 0}"
                data[MemoryDependency].append(
                    dict(
                        candidate_id=key,
                        parent_version_id="v" + parent,
                        source_id=stable_id(parent, "source"),
                        parent_revision=1,
                    )
                )
    with engine.begin() as conn:
        for model, rows in data.items():
            if rows:
                conn.execute(insert(model), rows)
    return tokens, corrections, data


def verify(engine, data):
    expected = {
        c["id"]: ("active", 1)
        if c["state"] == "proposed"
        else ("superseded" if c["id"].endswith(":0") else "revoked", 2)
        for c in data[Candidate]
    }
    parents = {e["candidate_id"]: e["parent_version_id"] for e in data[MemoryDependency]}
    with Session(engine) as s:
        assert {c.id: (c.state, c.revision) for c in s.scalars(select(Candidate))} == expected
        assert {h.fact_id: h.revision for h in s.scalars(select(FactHead))} == {
            h["fact_id"]: 2 for h in data[FactHead]
        }
        versions = {v.candidate_id: v for v in s.scalars(select(FactVersion))}
        assert set(versions) == set(expected)
        for key, v in versions.items():
            assert v.system_until == (NOW if expected[key][0] == "superseded" else None)
        assert {j.id: (j.completed, j.generation) for j in s.scalars(select(ProjectionJob))} == {
            v.id: (False, int(expected[key][0] != "active")) for key, v in versions.items()
        }
        audit = list(s.scalars(select(GovernanceEvent)))
        assert len(audit) == len(expected)
        assert {a.candidate_id: (a.action, a.revision) for a in audit} == expected
        events = {e.id: e.payload for e in s.scalars(select(LineageEvent))}
        assert len(events) == len(expected) + 2 * (SIZE + 1)
        assert {d.id: d.completed for d in s.scalars(select(LineageDelivery))} == dict.fromkeys(
            events, False
        )
        for a in audit:
            payload = events[a.id]
            key = a.candidate_id
            assert (
                payload["run"]["runId"] == a.id and payload["job"]["name"] == "memory." + a.action
            )
            if key in parents:
                assert [d["name"] for d in payload["inputs"]] == [
                    "source/" + versions[key].source_id,
                    "snapshot/" + parents[key],
                ]
                assert {d["name"] for d in payload["outputs"]} == {
                    "candidate/" + key,
                    "snapshot/" + versions[key].id,
                }


def category(sql):
    if sql.startswith("SELECT"):
        if "FROM memory_dependencies" in sql:
            return "dependencies"
        if "FROM fact_versions" in sql:
            return "versions"
        return "other_reads"
    if "projection_jobs" in sql or "fact_heads" in sql:
        return "heads_jobs"
    if "UPDATE candidates" in sql:
        return "states"
    return "audit_lineage"


class Profile(Ledger):
    def __init__(self, engine):
        super().__init__(engine, lambda: NOW)
        self.trace = local()
        commit = engine.dialect.do_commit

        def timed_commit(conn):
            start = perf_counter()
            commit(conn)
            self.trace.end = perf_counter()
            self.trace.commit = self.trace.end - start

        engine.dialect.do_commit = timed_commit
        event.listen(engine, "before_cursor_execute", self.before)
        event.listen(engine, "after_cursor_execute", self.after)

    def before(self, conn, cursor, sql, *args):
        self.trace.sent = perf_counter()

    def after(self, conn, cursor, sql, *args):
        t = self.trace
        if "pg_advisory_xact_lock" in sql:
            t.locked = perf_counter()
            t.wait = t.locked - t.sent
        if getattr(t, "inside", False):
            group = category(sql)
            t.sql[group] += perf_counter() - t.sent
            t.count[group] += 1

    def _activate(self, *args):
        start = perf_counter()
        super()._activate(*args)
        self.trace.activation = perf_counter() - start

    def _invalidate_dependents(self, *args, **kwargs):
        t = self.trace
        t.inside = True
        start = perf_counter()
        result = super()._invalidate_dependents(*args, **kwargs)
        t.cascade = perf_counter() - start
        t.inside = False
        return result

    def approve(self, token, key):
        t = self.trace
        t.sql, t.count = Counter(), Counter()
        start = perf_counter()
        self.decide(token, PROJECT, key, "approve", 0, reason="correction", expected_head=1)
        hold = t.end - t.locked
        times = dict(
            total=perf_counter() - start,
            wait=t.wait,
            hold=hold,
            commit=t.commit,
            cascade=t.cascade,
            history=t.activation - t.cascade,
            other=hold - t.activation - t.commit,
        )
        return dict(
            key=key,
            **{k: round(v * 1000, 3) for k, v in times.items()},
            sql_ms={k: round(v * 1000, 3) for k, v in t.sql.items()},
            calls=t.count,
        )


def measure(engine, shape, clients):
    tokens, keys, data = seed(engine, shape, clients)
    with ExitStack() as stack:
        for _ in tokens:
            stack.enter_context(engine.connect())
    ledger = Profile(engine)
    ledger.approve(tokens[0], keys.pop())
    start = []
    ready = Barrier(clients, action=lambda: start.append(perf_counter()), timeout=30)

    def worker(i):
        ready.wait()
        rows = [ledger.approve(tokens[i], key) for key in keys[i::clients]]
        return perf_counter(), rows

    with ThreadPoolExecutor(max_workers=clients) as pool:
        parts = list(pool.map(worker, range(clients)))
    seconds = max(end for end, _ in parts) - start[0]
    verify(engine, data)
    return dict(
        shape=shape,
        clients=clients,
        seconds=round(seconds, 6),
        rows=[r for _, rows in parts for r in rows],
    )


def schedule():
    rng = Random(23)
    for repeat in range(3):
        cells = list(product(SHAPES, (1, 4, 8)))
        rng.shuffle(cells)
        for shape, clients in cells:
            yield repeat, shape, clients


def run(out):
    url = os.environ["GM_EVAL_DATABASE_URL"]
    with out.open("x", encoding="utf-8", newline="\n") as stream:
        for repeat, shape, clients in schedule():
            with isolated(url, clients) as (engine, _, _):
                result = measure(engine, shape, clients)
            print(json.dumps(dict(repeat=repeat, **result)), file=stream, flush=True)
            print(repeat, shape, clients, result["seconds"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
