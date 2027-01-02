import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import case, func, or_, select, text, update
from sqlalchemy.orm import Session

from governed_memory import dependencies, lineage
from governed_memory.db import id_filter
from governed_memory.errors import Conflict as Conflict
from governed_memory.evidence import Evidence as Evidence
from governed_memory.evidence import (
    approved_source_map,
    approved_sources,
    make_evidence,
    source_reference,
)
from governed_memory.identity import Denied, authenticate
from governed_memory.models import (
    Candidate,
    EntityResolution,
    FactHead,
    FactVersion,
    GovernanceEvent,
    MemoryDependency,
    ProjectionJob,
    Source,
    SourceEvent,
    SourceSupport,
)
from governed_memory.policy import BuiltinPolicy, Decision


def instant(value: str | datetime) -> datetime:
    result = (
        datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    )
    if result.tzinfo is None:
        raise ValueError("timestamps must include an explicit timezone")
    return result.astimezone(UTC)


def stable_id(*parts: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(parts, ensure_ascii=False)))


class Ledger:
    def __init__(
        self, engine, clock: Callable[[], datetime] | None = None, policy=None, authorizer=None
    ):
        self.engine = engine
        # Each authority check gets a fresh snapshot across all its SELECTs.
        self._read_engine = (
            engine.execution_options(isolation_level="REPEATABLE READ")
            if engine.dialect.name == "postgresql"
            else engine
        )
        self.clock = clock or (lambda: datetime.now(UTC))
        self.policy = policy or BuiltinPolicy()
        self.authorizer = authorizer

    def authenticate(self, session, token, project, roles=()):
        return authenticate(session, token, project, roles, authorizer=self.authorizer)

    def _lock_project(self, session, project, *, shared=False):
        # Decisions read candidates only after taking the exclusive project lock.
        # Only single-source staging can share it.
        if self.engine.dialect.name == "postgresql":
            key = int.from_bytes(
                hashlib.sha256(f"project:{project}".encode()).digest()[:8], "big", signed=True
            )
            statement = (
                "SELECT pg_advisory_xact_lock_shared(:key)"
                if shared
                else "SELECT pg_advisory_xact_lock(:key)"
            )
            session.execute(text(statement), {"key": key})

    def _writer(self, session, token, project, roles, *, shared=False):
        # A queued writer may lose its grant. Check after the wait, then hold
        # the grant against deletion until this transaction commits.
        self._lock_project(session, project, shared=shared)
        return authenticate(
            session, token, project, roles, authorizer=self.authorizer, lock_grant=True
        )

    def propose(
        self,
        token: str,
        project: str,
        *,
        subject: str,
        predicate: str,
        value: str,
        valid_from: str | datetime,
        valid_until: str | datetime | None = None,
        locator: str = "mcp:proposal",
        body: str | None = None,
        fragment: str = "proposal",
        audience: list[str] | None = None,
        parent_ids: list[str] | None = None,
    ) -> dict:
        return self.propose_many(
            token,
            project,
            [
                {
                    "subject": subject,
                    "predicate": predicate,
                    "value": value,
                    "valid_from": valid_from,
                    "valid_until": valid_until,
                    "locator": locator,
                    "body": body,
                    "fragment": fragment,
                    "audience": audience,
                    "parent_ids": parent_ids,
                }
            ],
        )[0]

    def propose_many(self, token: str, project: str, proposals: list[dict]) -> list[dict]:
        """Stage all proposals in one transaction; any failure rolls back the batch."""
        with Session(self.engine) as session, session.begin():
            # Multi-source batches keep exclusive access so opposite input
            # orders cannot form a cycle of source locks.
            single = len(proposals) == 1
            actor = self._writer(
                session, token, project, ("agent", "approver", "admin"), shared=single
            )
            return [
                self._stage_proposal(session, actor, project, lock_source=single, **proposal)
                for proposal in proposals
            ]

    def _stage_proposal(
        self,
        session: Session,
        actor,
        project: str,
        *,
        lock_source: bool = False,
        subject: str,
        predicate: str,
        value: str,
        valid_from: str | datetime,
        valid_until: str | datetime | None = None,
        locator: str = "mcp:proposal",
        body: str | None = None,
        fragment: str = "proposal",
        audience: list[str] | None = None,
        parent_ids: list[str] | None = None,
    ) -> dict:
        start = instant(valid_from)
        end = instant(valid_until) if valid_until else None
        if end is not None and end <= start:
            raise ValueError("valid interval must be nonempty and left closed, right open")
        if not all(
            isinstance(field, str) and field.strip()
            for field in (subject, predicate, value, locator, fragment)
        ):
            raise ValueError("fact and source fields must be nonempty text")
        if body is not None and not isinstance(body, str):
            raise ValueError("source body must be text")
        if sum(map(len, (subject, predicate, value, body or ""))) > 100_000:
            raise ValueError("proposal exceeds 100000 characters")
        payload = json.dumps([subject, predicate, value, start.isoformat(), str(end)])
        body = body if body is not None else payload
        digest = hashlib.sha256(body.encode()).hexdigest()
        source_id = stable_id(project, locator, digest)
        fact_id = stable_id(project, subject.strip().casefold(), predicate.strip().casefold())
        candidate_id = stable_id(source_id, payload, fragment)
        if parent_ids:
            candidate_id = stable_id(candidate_id, json.dumps(sorted(parent_ids)))
        if audience and actor.role != "admin":
            raise Denied("only administrators may set source audience")
        if lock_source and self.engine.dialect.name == "postgresql":
            # A missing source has no row to lock. Use the two-int key space
            # so a source lock can never collide with a bigint project lock.
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:project), hashtext(:source))"),
                {"project": project, "source": source_id},
            )
        # A candidate cannot predate its source. Check both idempotency keys
        # in the same snapshot after acquiring the source lock.
        match = session.execute(
            select(Source, Candidate)
            .outerjoin(
                Candidate, (Candidate.source_id == Source.id) & (Candidate.id == candidate_id)
            )
            .where(Source.id == source_id)
        ).one_or_none()
        source, candidate = match if match else (None, None)
        if source is not None:
            self._source_access(source, actor)
            if source.revoked_at:
                raise Conflict("source has been withdrawn; use a new source revision")
            if audience is not None and audience != source.audience:
                raise Conflict("idempotent import cannot change a source audience")
        else:
            session.add(
                Source(
                    id=source_id,
                    project=project,
                    locator=locator,
                    content_hash=digest,
                    body=body,
                    audience=audience or [],
                    created_at=instant(self.clock()),
                )
            )
            session.flush()
        if candidate is None:
            candidate = Candidate(
                id=candidate_id,
                fact_id=fact_id,
                project=project,
                source_id=source_id,
                proposer=actor.id,
                subject=subject.strip(),
                predicate=predicate.strip(),
                value=value.strip(),
                fragment=fragment,
                valid_from=start,
                valid_until=end,
                proposed_at=instant(self.clock()),
                state="proposed",
                revision=0,
                protected=False,
            )
            session.add(candidate)
            session.flush()
            dependencies.stage(session, candidate, parent_ids or [], actor, instant(self.clock()))
            session.flush()
            self._event(session, candidate, actor.id, "proposed", "staged; no trusted projection")
        return self._candidate(candidate)

    @staticmethod
    def _source_access(source, actor):
        if source.audience and actor.id not in source.audience and actor.role != "admin":
            raise Denied("source is not accessible")

    @staticmethod
    def _candidate(c):
        return {
            key: getattr(c, key)
            for key in (
                "id",
                "fact_id",
                "project",
                "source_id",
                "subject",
                "predicate",
                "value",
                "valid_from",
                "valid_until",
                "state",
                "revision",
                "protected",
            )
        }

    def _event(self, s, candidate, actor, action, reason):
        audit = self._audit(candidate, actor, action, reason)
        s.add(audit)
        lineage.record(s, candidate, action, audit.id, audit.occurred_at)

    def _audit(self, candidate, actor, action, reason):
        return GovernanceEvent(
            id=str(uuid4()),
            candidate_id=candidate.id,
            actor=actor,
            action=action,
            revision=candidate.revision,
            occurred_at=instant(self.clock()),
            reason=reason,
        )

    @staticmethod
    def _queue_versions(session, ids):
        # Reopen jobs atomically even if a worker acknowledges an older
        # generation during this transaction.
        session.flush()
        if session.get_bind().dialect.name == "postgresql":
            changed = session.execute(
                text("""UPDATE projection_jobs SET completed=false, error=NULL,
                    generation=generation+1, claim_id=NULL, lease_until=NULL,
                    ready_at=statement_timestamp()
                    WHERE id=ANY(CAST(:ids AS varchar[]))"""),
                {"ids": list(ids)},
            )
        else:
            changed = session.execute(
                update(ProjectionJob)
                .where(id_filter(session, ProjectionJob.id, ids))
                .values(completed=False, error=None, generation=ProjectionJob.generation + 1)
                .execution_options(synchronize_session=False)
            )
        if changed.rowcount == 0:
            session.add_all(ProjectionJob(id=key) for key in ids)
        elif changed.rowcount != len(ids):
            existing = session.scalars(
                select(ProjectionJob.id).where(id_filter(session, ProjectionJob.id, ids))
            )
            session.add_all(ProjectionJob(id=key) for key in ids.difference(existing))

    def _insert_version(self, s, c, start, end, now, *, original=None):
        v = FactVersion(
            id=str(uuid4()),
            candidate_id=c.id,
            fact_id=c.fact_id,
            project=c.project,
            source_id=c.source_id,
            text=(original.text if original else f"{c.subject} | {c.predicate}: {c.value}"),
            valid_from=start,
            valid_until=end,
            system_from=now,
            system_until=None,
        )
        s.add(v)
        self._queue_versions(s, {v.id})
        lineage.record(s, c, "snapshot_created", str(uuid4()), now, version=v)
        return v

    def decide(
        self,
        token: str,
        project: str,
        candidate_id: str,
        action: str,
        expected_revision: int,
        *,
        reason: str,
        protected: bool = False,
        expected_head: int | None = None,
    ) -> dict:
        if action not in {"approve", "reject", "revoke"}:
            raise ValueError("unknown decision")
        if not reason.strip():
            raise ValueError("a decision reason is required")
        with Session(self.engine) as s, s.begin():
            actor = self._writer(s, token, project, ("approver", "admin"))
            row = s.execute(
                select(Candidate, Source)
                .join(Source, Source.id == Candidate.source_id)
                .where(Candidate.id == candidate_id, Candidate.project == project)
                .with_for_update(of=Source)
            ).one_or_none()
            if row is None:
                raise Denied("memory not accessible")
            c, source = row
            self._source_access(source, actor)
            if c.revision != expected_revision:
                raise Conflict("revision changed; inspect the current change set")
            target = {"approve": "active", "reject": "rejected", "revoke": "revoked"}[action]
            protected_fact = self._is_protected(s, c.fact_id)
            self.policy.check(
                Decision(
                    actor.role,
                    action,
                    c.state,
                    protected or protected_fact,
                    source.revoked_at is not None,
                )
            )
            now = instant(self.clock())
            if action == "approve":
                dependencies.check_approval(s, c, actor, now)
                self._advance_head(s, c.fact_id, expected_head)
            self._set_state(s, c, target, expected_revision, protected or protected_fact)
            self._event(s, c, actor.id, target, reason)
            if action == "approve":
                self._activate(s, c, actor, now)
            elif action == "revoke":
                targets = list(
                    s.scalars(
                        select(SourceSupport.candidate_id).where(
                            SourceSupport.evidence_candidate_id == c.id
                        )
                    )
                )
                self._queue_candidates(s, [c.id, *targets], bump_heads=True)
                self._invalidate_dependents(
                    s, [c.id], actor, now, support_id=c.id if targets else None
                )
            return self._candidate(c)

    def approve_support(
        self,
        token: str,
        project: str,
        candidate_id: str,
        target_id: str,
        *,
        expected_revision: int,
        expected_target_revision: int,
        expected_head: int,
        reason: str,
    ) -> dict:
        """Approve a staged source as corroboration, without replacing the fact's timeline."""
        if not reason.strip():
            raise ValueError("a decision reason is required")
        with Session(self.engine) as session, session.begin():
            actor = self._writer(session, token, project, ("admin", "approver"))
            incoming = session.get(Candidate, candidate_id)
            target = session.get(Candidate, target_id)
            if (
                not incoming
                or not target
                or incoming.project != project
                or target.project != project
            ):
                raise Denied("memory not accessible")
            if incoming.fact_id != target.fact_id or incoming.id == target.id:
                raise Conflict("support must refer to the same logical fact")
            if self.engine.dialect.name != "postgresql":
                session.refresh(target)
            if (
                incoming.revision != expected_revision
                or target.revision != expected_target_revision
            ):
                raise Conflict("revision changed; inspect both candidates again")
            fields = ("subject", "predicate", "value", "valid_from", "valid_until")
            if any(getattr(incoming, field) != getattr(target, field) for field in fields):
                raise Conflict(
                    "support must match the entire structured assertion and valid interval"
                )
            if target.state not in {"active", "superseded"} or not session.scalar(
                select(FactVersion.id).where(FactVersion.candidate_id == target.id).limit(1)
            ):
                raise Conflict("support target must be an approved assertion, not another support")
            source = session.get(Source, incoming.source_id, with_for_update=True)
            self._source_access(source, actor)
            self._source_access(session.get(Source, target.source_id), actor)
            if incoming.source_id == target.source_id or session.scalar(
                select(SourceSupport.id).where(
                    SourceSupport.candidate_id == target.id,
                    SourceSupport.source_id == source.id,
                )
            ):
                raise Conflict("this source already supports the assertion")
            protected = self._is_protected(session, target.fact_id)
            self.policy.check(
                Decision(
                    actor.role,
                    "approve_support",
                    incoming.state,
                    protected,
                    source.revoked_at is not None,
                )
            )
            self._advance_head(session, target.fact_id, expected_head)
            if dependencies.dependencies(session, incoming.id):
                raise Conflict("derived evidence cannot be an independent corroborating source")
            self._set_state(session, incoming, "active", expected_revision, protected)
            target.revision += 1
            now = instant(self.clock())
            session.add(
                SourceSupport(
                    id=stable_id(target.id, source.id),
                    candidate_id=target.id,
                    evidence_candidate_id=incoming.id,
                    source_id=source.id,
                    approved_at=now,
                    target_revision=target.revision,
                    actor=actor.id,
                )
            )
            self._event(session, incoming, actor.id, "active", f"supports {target.id}: {reason}")
            self._event(session, target, actor.id, "support_added", reason)
            self._queue_candidates(session, [target.id])
            return {
                "candidate": self._candidate(incoming),
                "supports": target.id,
                "target_revision": target.revision,
            }

    def reconcile_support_dependencies(self, token: str, project: str) -> int:
        """Repair pre-v0.6.1 cascades during an explicit operator upgrade; safe to repeat."""
        with Session(self.engine) as session, session.begin():
            actor = self._writer(session, token, project, ("admin",))
            revoked_supports = list(
                session.scalars(
                    select(SourceSupport.evidence_candidate_id)
                    .join(Candidate, Candidate.id == SourceSupport.evidence_candidate_id)
                    .where(Candidate.project == project, Candidate.state == "revoked")
                )
            )
            now = instant(self.clock())
            return sum(
                self._invalidate_dependents(session, [], actor, now, support_id=identifier)
                for identifier in revoked_supports
            )

    @staticmethod
    def _queue_postgres_candidates(session, candidate_ids, bump_heads):
        # Keep version IDs on the server, including old slices whose graph
        # edges must be removed. Acknowledgements can race the generation bump.
        session.flush()
        params = {"ids": list(candidate_ids)}
        if bump_heads:
            session.execute(
                text("""UPDATE fact_heads SET revision = revision + 1
                    WHERE fact_id IN (SELECT fact_id FROM fact_versions
                        WHERE candidate_id = ANY(CAST(:ids AS varchar[])))"""),
                params,
            )
        session.execute(
            text("""UPDATE projection_jobs j SET completed = false, error = NULL,
                    generation = j.generation + 1, claim_id = NULL, lease_until = NULL,
                    ready_at = statement_timestamp()
                FROM fact_versions v WHERE j.id = v.id
                AND v.candidate_id = ANY(CAST(:ids AS varchar[]))"""),
            params,
        )
        # The project writer lock serializes job creation and rebuilds.
        # Workers only acknowledge existing rows. Repair gaps at generation 0.
        session.execute(
            text("""INSERT INTO projection_jobs (id, attempts, generation, completed)
                SELECT v.id, 0, 0, false FROM fact_versions v
                WHERE v.candidate_id = ANY(CAST(:ids AS varchar[]))
                AND NOT EXISTS (SELECT 1 FROM projection_jobs j WHERE j.id = v.id)"""),
            params,
        )

    def _queue_candidates(self, session, candidate_ids, *, bump_heads=False):
        if self.engine.dialect.name == "postgresql":
            return self._queue_postgres_candidates(session, candidate_ids, bump_heads)
        versions = session.execute(
            select(FactVersion.id, FactVersion.fact_id).where(
                id_filter(session, FactVersion.candidate_id, candidate_ids)
            )
        ).all()
        if not versions:
            return
        if bump_heads:
            session.execute(
                update(FactHead)
                .where(id_filter(session, FactHead.fact_id, {v.fact_id for v in versions}))
                .values(revision=FactHead.revision + 1)
            )
        self._queue_versions(session, {v.id for v in versions})

    @staticmethod
    def _walk_dependents(session, parents, closed_snapshots=None, source_id=None, support_id=None):
        affected, frontier = set(), set(parents)
        if closed_snapshots:
            # An earlier correction may have left several live slices of one approval.
            # Only children bound to the exact snapshots closed now lose their input.
            affected.update(
                session.scalars(
                    select(MemoryDependency.candidate_id).where(
                        id_filter(session, MemoryDependency.parent_version_id, closed_snapshots)
                    )
                )
            )
        if source_id:
            affected.update(
                session.scalars(
                    select(MemoryDependency.candidate_id).where(
                        MemoryDependency.source_id == source_id
                    )
                )
            )
        if support_id:
            # A support approval belongs to one assertion, not every claim in its source.
            # Only derivations bound to that assertion AND source lose this input.
            affected.update(
                session.scalars(
                    select(MemoryDependency.candidate_id)
                    .join(FactVersion, FactVersion.id == MemoryDependency.parent_version_id)
                    .join(SourceSupport, SourceSupport.candidate_id == FactVersion.candidate_id)
                    .where(
                        SourceSupport.evidence_candidate_id == support_id,
                        SourceSupport.source_id == MemoryDependency.source_id,
                    )
                )
            )
        frontier.update(affected)
        while frontier:
            children = (
                set(
                    session.scalars(
                        select(MemoryDependency.candidate_id)
                        .join(FactVersion, FactVersion.id == MemoryDependency.parent_version_id)
                        .where(id_filter(session, FactVersion.candidate_id, frontier))
                    )
                )
                - affected
            )
            affected.update(children)
            frontier = children
        return affected

    def _invalidate_dependents(
        self,
        session,
        parents,
        actor,
        now,
        *,
        closed_snapshots=None,
        replacement_id=None,
        source_id=None,
        support_id=None,
    ):
        """Find direct losses of evidence, then invalidate their full downstream closure."""
        if (
            closed_snapshots
            and not (parents or source_id or support_id)
            and self.engine.dialect.name == "postgresql"
        ):
            affected = dependencies.snapshot_descendants(session, closed_snapshots)
        else:
            affected = self._walk_dependents(
                session, parents, closed_snapshots, source_id, support_id
            )
        if replacement_id in affected:
            raise Conflict("correction would invalidate its own evidence")
        if not affected:
            return 0
        children = self._transition_dependents(session, affected)
        if not children:
            return 0
        changes = [
            (
                child,
                self._audit(
                    child, actor.id, child.state, "dependency changed; review a new derivation"
                ),
            )
            for child in children
        ]
        session.add_all(audit for _, audit in changes)
        lineage.record_cascade(session, changes)
        supports = dict(
            session.execute(
                select(SourceSupport.evidence_candidate_id, SourceSupport.candidate_id).where(
                    id_filter(
                        session, SourceSupport.evidence_candidate_id, [c.id for c in children]
                    )
                )
            ).all()
        )
        # Advance each head once per invalidated assertion with snapshots.
        # Two historical assertions of the same fact need separate bumps.
        seen, batches = Counter(), defaultdict(list)
        for child in children:
            group = batches[seen[child.fact_id]]
            seen[child.fact_id] += 1
            group.append(child.id)
            if child.id in supports:
                group.append(supports[child.id])
        for group in batches.values():
            self._queue_candidates(session, group, bump_heads=True)
        return len(children)

    def _transition_dependents(self, session, affected):
        eligible = (
            id_filter(session, Candidate.id, affected),
            Candidate.state.in_(("proposed", "active", "superseded")),
        )
        if self.engine.dialect.name == "postgresql":
            # The exclusive project lock covers discovery and this update.
            return session.scalars(
                update(Candidate)
                .where(*eligible)
                .values(
                    state=case((Candidate.state == "proposed", "rejected"), else_="revoked"),
                    revision=Candidate.revision + 1,
                )
                .returning(Candidate)
                .execution_options(populate_existing=True, synchronize_session=False)
            ).all()
        children = session.scalars(select(Candidate).where(*eligible)).all()
        for child in children:
            target = "rejected" if child.state == "proposed" else "revoked"
            self._set_state(session, child, target, child.revision, child.protected)
        return children

    @staticmethod
    def _is_protected(session, fact_id):
        return (
            session.scalar(
                select(Candidate.id).where(
                    Candidate.fact_id == fact_id, Candidate.protected.is_(True)
                )
            )
            is not None
        )

    @staticmethod
    def _advance_head(session, fact_id, expected_head):
        head = session.get(FactHead, fact_id)
        if expected_head != (head.revision if head else 0):
            raise Conflict("fact head changed or missing; preview the change set again")
        if head:
            head.revision += 1
        else:
            session.add(FactHead(fact_id=fact_id, revision=1))

    @staticmethod
    def _set_state(session, candidate, target, expected_revision, protected):
        changed = session.execute(
            update(Candidate)
            .where(
                Candidate.id == candidate.id,
                Candidate.revision == expected_revision,
                Candidate.state == candidate.state,
            )
            .values(
                state=target,
                revision=expected_revision + 1,
                protected=candidate.protected or protected,
            )
        )
        if changed.rowcount != 1:
            raise Conflict("concurrent decision; reload the candidate")
        session.refresh(candidate)

    def _activate(self, session, candidate, actor, now):
        """Replace overlapping valid-time intervals while retaining prior system-time beliefs."""
        current = list(
            session.scalars(
                select(FactVersion).where(
                    FactVersion.fact_id == candidate.fact_id,
                    FactVersion.system_until.is_(None),
                    or_(
                        FactVersion.valid_until.is_(None),
                        FactVersion.valid_until > candidate.valid_from,
                    ),
                    *(
                        [FactVersion.valid_from < candidate.valid_until]
                        if candidate.valid_until
                        else []
                    ),
                )
            )
        )
        closures = []
        for old in current:
            if now <= old.system_from:
                raise Conflict("approval time must advance beyond previous fact version")
            prior = session.get(Candidate, old.candidate_id)
            self._source_access(session.get(Source, old.source_id), actor)
            old.system_until = now
            closures.append((prior, old))
            if old.valid_from < candidate.valid_from:
                self._insert_version(
                    session, prior, old.valid_from, candidate.valid_from, now, original=old
                )
            if candidate.valid_until is not None and (
                old.valid_until is None or candidate.valid_until < old.valid_until
            ):
                self._insert_version(
                    session, prior, candidate.valid_until, old.valid_until, now, original=old
                )
            if prior.state == "active":
                prior.state = "superseded"
                prior.revision += 1
                self._event(session, prior, actor.id, "superseded", f"replaced by {candidate.id}")
        if current:
            closed_ids = {old.id for old in current}
            self._queue_versions(session, closed_ids)
            lineage.record_closures(session, closures, now)
            self._invalidate_dependents(
                session,
                [],
                actor,
                now,
                closed_snapshots=closed_ids,
                replacement_id=candidate.id,
            )
        self._insert_version(session, candidate, candidate.valid_from, candidate.valid_until, now)

    def visible(
        self, token: str, project: str, *, valid_at=None, known_at=None, memory_ids=None
    ) -> list[Evidence]:
        """Read currently eligible snapshots, optionally limited to exact snapshot IDs."""
        now = instant(self.clock())
        valid, known = (
            instant(valid_at) if valid_at else now,
            instant(known_at) if known_at else now,
        )
        with Session(self._read_engine) as s:
            actor = self.authenticate(s, token, project)
            if self.engine.dialect.name == "postgresql":
                intervals = (
                    func.tstzrange(FactVersion.valid_from, FactVersion.valid_until).op("@>")(valid),
                    func.tstzrange(FactVersion.system_from, FactVersion.system_until).op("@>")(
                        known
                    ),
                )
            else:
                intervals = (
                    FactVersion.valid_from <= valid,
                    or_(FactVersion.valid_until.is_(None), FactVersion.valid_until > valid),
                    FactVersion.system_from <= known,
                    or_(FactVersion.system_until.is_(None), FactVersion.system_until > known),
                )
            query = (
                select(FactVersion, Candidate)
                .join(Candidate, Candidate.id == FactVersion.candidate_id)
                .where(
                    FactVersion.project == project,
                    *intervals,
                    Candidate.state.in_(("active", "superseded")),
                    Candidate.proposed_at <= known,
                )
            )
            if memory_ids is not None:
                query = query.where(id_filter(s, FactVersion.id, memory_ids))
            result = []
            for rows in s.execute(query.execution_options(yield_per=1024)).partitions():
                candidates = [candidate for _, candidate in rows]
                source_map = approved_source_map(s, candidates, known, actor)
                eligible = dependencies.availability(s, [c.id for c in candidates], known, actor)
                for version, candidate in rows:
                    sources = source_map.get(candidate.id)
                    if not sources or not eligible[candidate.id]:
                        continue
                    item = make_evidence(version, candidate, sources)
                    if item.system_until is not None and item.system_until > known:
                        item = replace(item, system_until=None)
                    result.append(item)
            return result

    def explain(self, token: str, project: str, memory_id: str) -> dict:
        with Session(self._read_engine) as s:
            actor = self.authenticate(s, token, project)
            return self._explain(s, actor, project, memory_id)

    def _explain(self, s, actor, project, memory_id):
        c = s.get(Candidate, memory_id)
        if c is None:
            version = s.get(FactVersion, memory_id)
            c = s.get(Candidate, version.candidate_id) if version else None
        if c is None or c.project != project:
            raise Denied("memory not accessible")
        source = s.get(Source, c.source_id)
        if (
            c.state in {"proposed", "rejected"}
            and c.proposer != actor.id
            and actor.role
            not in {
                "approver",
                "admin",
            }
        ):
            raise Denied("staged memory is not accessible")
        if c.state in {"proposed", "rejected"}:
            self._source_access(source, actor)
            sources = [] if source.revoked_at else [source_reference(c, source)]
        else:
            sources = approved_sources(s, c, instant(self.clock()), actor)
        if not sources or not dependencies.available(s, c.id, instant(self.clock()), actor):
            raise Denied("memory withdrawn or no supporting source is accessible")
        primary = sources[0]
        result = self._candidate(c)
        result["source_id"] = primary.id
        result["source"] = {
            "id": primary.id,
            "locator": primary.locator,
            "sha256": primary.content_hash,
            "fragment": primary.fragment,
        }
        result["additional_sources"] = [asdict(ref) for ref in sources[1:]]
        result["dependencies"] = [
            edge.parent_version_id for edge in dependencies.dependencies(s, c.id)
        ]
        visible_support_revisions = set(
            s.scalars(
                select(SourceSupport.target_revision).where(
                    SourceSupport.candidate_id == c.id,
                    id_filter(s, SourceSupport.source_id, [ref.id for ref in sources]),
                )
            )
        )
        primary_visible = any(ref.id == c.source_id for ref in sources)
        result["events"] = [
            {
                "actor": e.actor,
                "action": e.action,
                "at": e.occurred_at,
                "revision": e.revision,
                "reason": e.reason,
            }
            for e in s.scalars(
                select(GovernanceEvent)
                .where(
                    GovernanceEvent.candidate_id == c.id,
                )
                .order_by(GovernanceEvent.revision)
            )
            if (primary_visible and e.action != "support_added")
            or e.revision in visible_support_revisions
        ]
        return result

    def withdraw_source(self, token: str, project: str, source_id: str):
        with Session(self.engine) as s, s.begin():
            actor = self._writer(s, token, project, ("admin", "approver"))
            source = s.get(Source, source_id, with_for_update=True)
            if source is None or source.project != project:
                raise Denied("source not accessible")
            self._source_access(source, actor)
            protected = s.scalar(
                select(Candidate.id).where(
                    Candidate.source_id == source_id, Candidate.protected.is_(True)
                )
            )
            self.policy.check(
                Decision(
                    actor.role,
                    "withdraw_source",
                    "",
                    bool(protected),
                    source.revoked_at is not None,
                )
            )
            if source.revoked_at is None:
                source.revoked_at = instant(self.clock())
                event_id = str(uuid4())
                s.add(
                    SourceEvent(
                        id=event_id,
                        source_id=source_id,
                        actor=actor.id,
                        action="withdrawn",
                        occurred_at=source.revoked_at,
                    )
                )
                lineage.record_source_withdrawal(s, source, event_id, source.revoked_at)
                targets = list(
                    s.scalars(select(Candidate.id).where(Candidate.source_id == source_id))
                )
                targets += list(
                    s.scalars(
                        select(SourceSupport.candidate_id).where(
                            SourceSupport.source_id == source_id
                        )
                    )
                )
                self._queue_candidates(s, targets, bump_heads=True)
                self._invalidate_dependents(s, [], actor, source.revoked_at, source_id=source.id)

    def claim_projections(self, limit, project):
        """Claim in a short transaction, then hydrate a consistent snapshot."""
        if self.engine.dialect.name != "postgresql":
            return None, self.pending(limit, project)
        claim = uuid4()
        with self.engine.begin() as conn:
            ids = list(
                conn.scalars(
                    text("""
                WITH batch AS (
                    SELECT j.id FROM projection_jobs j
                    JOIN fact_versions v ON v.id = j.id
                    WHERE NOT j.completed AND j.ready_at <= statement_timestamp()
                      AND (j.lease_until IS NULL OR j.lease_until <= statement_timestamp())
                      AND (CAST(:project AS varchar) IS NULL OR v.project = :project)
                    ORDER BY j.ready_at, j.id
                    LIMIT :limit FOR UPDATE OF j SKIP LOCKED
                )
                UPDATE projection_jobs j SET claim_id = :claim,
                    lease_until = statement_timestamp() + interval '60 seconds'
                FROM batch WHERE j.id = batch.id RETURNING j.id
            """),
                    {"project": project, "limit": limit, "claim": claim},
                )
            )
        if not ids:
            return claim, []
        return claim, self._pending(limit, project, claim, ids)

    def finish_projections(self, claim, receipts):
        # A replacement generation clears its lease. Reclaiming an expired
        # batch changes its token even when the generation stays the same.
        # A failed item rejoins the tail. Pace consecutive failures without
        # penalizing later generations for the lifetime attempt count.
        with self.engine.begin() as conn:
            conn.execute(
                text("""
                UPDATE projection_jobs j SET attempts=j.attempts+1,
                    completed=(r.error IS NULL), error=r.error,
                    claim_id=NULL, lease_until=NULL,
                    ready_at=CASE
                        WHEN r.error IS NULL THEN j.ready_at
                        WHEN j.error IS NULL THEN statement_timestamp()
                        ELSE statement_timestamp() + interval '1 second'
                    END
                FROM jsonb_to_recordset(CAST(:receipts AS jsonb))
                    AS r(id varchar, generation integer, error text)
                WHERE j.id=r.id AND j.generation=r.generation
                  AND j.claim_id=:claim AND NOT j.completed
            """),
                {"claim": claim, "receipts": json.dumps(receipts)},
            )

    def pending(self, limit: int = 100, project: str | None = None):
        return self._pending(limit, project, None, None)

    def _pending(self, limit, project, claim, ids):
        with Session(self._read_engine) as s:
            # A failing UUID prefix must not prevent later deletions. Limit the
            # keys before loading candidate and source payloads.
            priority = case((ProjectionJob.error.is_(None), 0), else_=ProjectionJob.attempts)
            jobs = select(
                ProjectionJob.id, ProjectionJob.generation, priority.label("priority")
            ).where(ProjectionJob.completed.is_(False))
            if project:
                jobs = jobs.join(FactVersion).where(FactVersion.project == project)
            if claim is not None:
                jobs = jobs.where(
                    id_filter(s, ProjectionJob.id, ids),
                    text("projection_jobs.claim_id = :claim").bindparams(claim=claim),
                )
            batch = jobs.order_by(priority, ProjectionJob.id).limit(limit).subquery()
            return self._projection_rows(s, batch)

    def _projection_rows(self, s, batch):
        rows = s.execute(
            select(FactVersion, Candidate, Source, batch.c.generation)
            .join(batch, batch.c.id == FactVersion.id)
            .join(Candidate, Candidate.id == FactVersion.candidate_id)
            .join(Source, Source.id == FactVersion.source_id)
            .order_by(batch.c.priority, batch.c.id)
        ).all()
        source_map = approved_source_map(s, [c for _, c, _, _ in rows], instant(self.clock()))
        dependency_map = dependencies.availability(
            s, [c.id for _, c, _, _ in rows], instant(self.clock())
        )
        return [
            (
                make_evidence(
                    v,
                    c,
                    source_map.get(c.id, []) if dependency_map[c.id] else [],
                    fallback=source_reference(c, source),
                ),
                generation,
            )
            for v, c, source, generation in rows
        ]

    def mark_projection(self, version_id: str, generation: int, error: str | None):
        with Session(self.engine) as s, s.begin():
            job = s.get(ProjectionJob, version_id, with_for_update=True)
            job.attempts += 1
            # Success is final for a generation. A delayed failure from a
            # duplicate delivery must not undo it.
            if job.generation == generation and not job.completed:
                job.completed = error is None
                job.error = error

    def requeue(self, token: str, project: str):
        with Session(self.engine) as s, s.begin():
            self._writer(s, token, project, ("admin",))
            versions = s.scalars(select(FactVersion.id).where(FactVersion.project == project))
            for batch in versions.partitions(1024):
                self._queue_versions(s, set(batch))

    def preview(self, token: str, project: str, candidate_id: str):
        with Session(self._read_engine) as s:
            actor = self.authenticate(s, token, project, ("admin", "approver"))
            result = self._explain(s, actor, project, candidate_id)
            head = s.get(FactHead, result["fact_id"])
            result["head_revision"] = head.revision if head else 0
            rows = s.execute(
                select(FactVersion, Candidate, Source)
                .join(
                    Candidate,
                    Candidate.id == FactVersion.candidate_id,
                )
                .join(Source, Source.id == FactVersion.source_id)
                .where(
                    FactVersion.fact_id == result["fact_id"],
                    FactVersion.system_until.is_(None),
                    or_(
                        FactVersion.valid_until.is_(None),
                        FactVersion.valid_until > result["valid_from"],
                    ),
                    *(
                        [FactVersion.valid_from < result["valid_until"]]
                        if result["valid_until"]
                        else []
                    ),
                )
            )
            changes = []
            for version, prior, source in rows:
                self._source_access(source, actor)
                changes.append(
                    {
                        "candidate_id": prior.id,
                        "value": prior.value,
                        "valid_from": version.valid_from,
                        "valid_until": version.valid_until,
                        "source_locator": source.locator,
                        "protected": prior.protected,
                    }
                )
            result["overlapping_versions"] = changes
        return result

    def review_context(self, token, project, candidate_id):
        """All visible current beliefs overlapping a staged fact's valid interval."""
        with Session(self._read_engine) as session:
            actor = self.authenticate(session, token, project, ("admin", "approver"))
            candidate = self._explain(session, actor, project, candidate_id)
            rows = session.execute(
                select(FactVersion, Candidate)
                .join(Candidate, Candidate.id == FactVersion.candidate_id)
                .where(
                    FactVersion.project == project,
                    FactVersion.system_until.is_(None),
                    Candidate.state.in_(("active", "superseded")),
                    or_(
                        FactVersion.valid_until.is_(None),
                        FactVersion.valid_until > candidate["valid_from"],
                    ),
                    *(
                        [FactVersion.valid_from < candidate["valid_until"]]
                        if candidate["valid_until"]
                        else []
                    ),
                )
            ).all()
            now = instant(self.clock())
            source_map = approved_source_map(session, [c for _, c in rows], now, actor)
            eligible = dependencies.availability(session, [c.id for _, c in rows], now, actor)
            evidence = [
                make_evidence(v, c, source_map[c.id])
                for v, c in rows
                if source_map.get(c.id) and eligible[c.id]
            ]
        return candidate, evidence

    def resolve_entity(
        self,
        token,
        project,
        candidate_id,
        target_version_id,
        *,
        expected_revision,
        reason,
    ):
        """Stage a canonical subject while preserving the original proposal's history."""
        if not reason.strip():
            raise ValueError("an entity resolution reason is required")
        with Session(self.engine) as session, session.begin():
            actor = self._writer(session, token, project, ("admin", "approver"))
            original = session.get(Candidate, candidate_id)
            target = session.get(FactVersion, target_version_id)
            if (
                original is None
                or original.project != project
                or target is None
                or target.project != project
            ):
                raise Denied("entity resolution inputs are not accessible")
            source = session.get(Source, original.source_id)
            self._source_access(source, actor)
            parent = session.get(Candidate, target.candidate_id)
            now = instant(self.clock())
            if not approved_sources(session, parent, now, actor) or not dependencies.available(
                session, parent.id, now, actor
            ):
                raise Denied("canonical entity is not accessible")
            if (
                original.state != "proposed"
                or original.revision != expected_revision
                or source.revoked_at
                or target.system_until is not None
            ):
                raise Conflict("resolution inputs changed; inspect them again")
            if original.subject == parent.subject:
                raise Conflict("proposal already uses this canonical subject")
            self.policy.check(
                Decision(actor.role, "reject", original.state, original.protected, False)
            )
            replacement = self._stage_proposal(
                session,
                actor,
                project,
                subject=parent.subject,
                predicate=original.predicate,
                value=original.value,
                valid_from=original.valid_from,
                valid_until=original.valid_until,
                locator=source.locator,
                body=source.body,
                audience=None,
                fragment=f"{original.fragment};entity:{target.id}",
                parent_ids=[
                    edge.parent_version_id
                    for edge in dependencies.dependencies(session, original.id)
                ],
            )
            self._set_state(session, original, "rejected", expected_revision, original.protected)
            self._event(session, original, actor.id, "rejected", f"entity resolution: {reason}")
            session.add(
                EntityResolution(
                    original_id=original.id,
                    replacement_id=replacement["id"],
                    target_version_id=target.id,
                    actor=actor.id,
                    reason=reason,
                    occurred_at=now,
                )
            )
            lineage.record(
                session,
                session.get(Candidate, replacement["id"]),
                "entity_resolved",
                str(uuid4()),
                now,
                extra_inputs=[
                    lineage.dataset(project, "candidate", original.id),
                    lineage.dataset(project, "snapshot", target.id),
                ],
            )
            return {
                "original_id": original.id,
                "replacement": replacement,
                "canonical_subject": parent.subject,
            }
