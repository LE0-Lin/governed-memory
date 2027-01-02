"""Compare acknowledged SQL snapshots to their graph projections."""

from collections import Counter

from sqlalchemy import literal, select
from sqlalchemy.orm import Session

from governed_memory.db import id_filter
from governed_memory.ledger import stable_id
from governed_memory.models import FactVersion, ProjectionJob

PAGE = 256
READ = """
UNWIND $ids AS id
OPTIONAL MATCH (m:GMProjection {uuid:id})
OPTIONAL MATCH (s)-[e:RELATES_TO {uuid:id}]->(t)
RETURN id, m IS NOT NULL AS marked, m.group_id AS owner, m.generation AS generation,
       s.uuid AS subject, t.uuid AS target, s.group_id AS sg, t.group_id AS tg,
       s.name AS subject_name, t.name AS target_name,
       s.name_embedding IS NOT NULL AND t.name_embedding IS NOT NULL
         AND e.fact_embedding IS NOT NULL AS vectors,
       e{.group_id,.name,.fact,.source_id,.candidate_id,.content_hash,.locator,
         .support_source_ids,.embedding_profile,.valid_at,.invalid_at,
         .created_at,.expired_at} AS edge
"""


def _difference(item, generation, row, profile):
    marker = row["generation"]
    if row["marked"] and (
        row["owner"] != item.project
        or (marker is not None and (type(marker) is not int or marker > generation))
    ):
        return "conflict"
    edge = row["edge"]
    if edge is not None:
        if (
            any(owner != item.project for owner in (edge["group_id"], row["sg"], row["tg"]))
            or row["subject"] != stable_id(item.project, "subject", item.subject)
            or row["target"] != stable_id(item.id, "value")
        ):
            return "conflict"
        if item.withdrawn:
            return "unexpected"
    elif not item.withdrawn:
        return "missing"
    if marker != generation:
        return "marker"
    if not item.withdrawn:
        if (
            not row["vectors"]
            or row["subject_name"] != item.subject
            or row["target_name"] != item.value
        ):
            return "properties"
        expected = dict(
            group_id=item.project,
            name="APPROVED_FACT",
            fact=item.text,
            source_id=item.source_id,
            candidate_id=item.candidate_id,
            content_hash=item.content_hash,
            locator=item.locator,
            support_source_ids=[item.source_id, *[s.id for s in item.additional_sources]],
            embedding_profile=profile,
            valid_at=item.valid_from,
            invalid_at=item.valid_until,
            created_at=item.system_from,
            expired_at=item.system_until,
        )
        if edge != expected:
            return "properties"
    return "ok"


def _page(ledger, token, project, after):
    with Session(ledger._read_engine) as s:
        ledger.authenticate(s, token, project, ("admin",))
        jobs = (
            select(FactVersion.id, ProjectionJob.generation, ProjectionJob.completed)
            .outerjoin(ProjectionJob)
            .where(FactVersion.project == project, FactVersion.id > after)
            .order_by(FactVersion.id)
            .limit(PAGE)
            .subquery()
        )
        rows = s.execute(select(jobs).order_by(jobs.c.id)).all()
        if not rows:
            return [], []
        batch = (
            select(jobs.c.id, jobs.c.generation, literal(0).label("priority"))
            .where(jobs.c.completed)
            .subquery()
        )
        return rows, ledger._projection_rows(s, batch)


def _queue(ledger, token, project, expected):
    with Session(ledger.engine) as s, s.begin():
        ledger._writer(s, token, project, ("admin",))
        current = s.execute(
            select(ProjectionJob.id, ProjectionJob.generation)
            .join(FactVersion)
            .where(
                FactVersion.project == project,
                ProjectionJob.completed,
                id_filter(s, ProjectionJob.id, list(expected)),
            )
            .order_by(ProjectionJob.id)
            .with_for_update(of=ProjectionJob)
        )
        ids = {key for key, gen in current if expected[key] == gen}
        if ids:
            ledger._queue_versions(s, ids)
        return len(ids)


async def reconcile(ledger, token, project, driver, profile, *, repair=False):
    counts = Counter(scanned=0, ok=0, pending=0, conflict=0, drift=0, queued=0, skipped=0)
    after = ""
    while True:
        rows, batch = _page(ledger, token, project, after)
        if not rows:
            break
        counts["scanned"] += len(rows)
        counts["pending"] += sum(row.completed is False for row in rows)
        counts["conflict"] += sum(row.completed is None for row in rows)
        after = rows[-1].id
        if not batch:
            continue
        records, _, _ = await driver.execute_query(
            READ, ids=[item.id for item, _ in batch], database_="neo4j"
        )
        found = {}
        for row in records:
            key = row["id"]
            found[key] = row if key not in found else None
        expected = {}
        for item, generation in batch:
            row = found[item.id]
            status = "conflict" if row is None else _difference(item, generation, row, profile)
            counts[status] += 1
            if status not in ("ok", "conflict"):
                expected[item.id] = generation
        counts["drift"] += len(expected)
        if repair and expected:
            queued = _queue(ledger, token, project, expected)
            counts["queued"] += queued
            counts["skipped"] += len(expected) - queued
    return dict(counts)
