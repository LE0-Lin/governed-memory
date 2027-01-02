"""Project approved ledger rows through Graphiti's direct node/edge APIs.

No add_episode/add_triplet: both may resolve or rewrite facts using an LLM.
"""

import os
import random

from graphiti_core import Graphiti
from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.edges import EntityEdge
from graphiti_core.llm_client.client import LLMClient
from graphiti_core.nodes import EntityNode
from graphiti_core.search.search_config_recipes import EDGE_HYBRID_SEARCH_RRF
from graphiti_core.search.search_filters import SearchFilters
from neo4j.exceptions import (
    ConstraintError,
    CypherTypeError,
    ServiceUnavailable,
    SessionExpired,
    TransactionError,
    TransientError,
)

from governed_memory.embedding import HashEmbedder, embedding_profile
from governed_memory.ledger import Evidence, stable_id


class ExtractionDisabled(LLMClient):
    def __init__(self):
        super().__init__(None)

    async def _generate_response(self, *args, **kwargs):
        raise RuntimeError("unreviewed LLM extraction is disabled in the trusted projection")


class NeuralRerankingDisabled(CrossEncoderClient):
    async def rank(self, query, passages):
        raise RuntimeError("this adapter uses reciprocal rank fusion, not a cross-encoder")


class GraphProjection:
    def __init__(self, uri: str, user: str, password: str, embedder=None):
        os.environ.setdefault("GRAPHITI_TELEMETRY_ENABLED", "false")
        self.embedder = embedder or HashEmbedder()
        self.embedding_profile = embedding_profile(self.embedder)
        self.graph = Graphiti(
            uri,
            user,
            password,
            embedder=self.embedder,
            llm_client=ExtractionDisabled(),
            cross_encoder=NeuralRerankingDisabled(),
        )

    async def initialize(self):
        await self.graph.build_indices_and_constraints()
        await self.graph.driver.execute_query(
            "CREATE CONSTRAINT IF NOT EXISTS FOR (m:GMProjection) REQUIRE m.uuid IS UNIQUE"
        )

    async def close(self):
        await self.graph.close()

    async def upsert(self, item: Evidence, *, generation: int = 0):
        # Compute embeddings before taking the graph lock.
        if not item.withdrawn:
            nodes, edge = await self._entities(item)
        driver = self.graph.driver
        async with driver.transaction() as tx:
            # Lock before reading the generation. The marker survives edge deletion.
            result = await tx.run(
                "MERGE (m:GMProjection {uuid: $uuid}) "
                "ON CREATE SET m.group_id = $project "
                "SET m._lock = true REMOVE m._lock "
                "WITH m WHERE coalesce(m.generation, -1) <= $generation "
                "SET m.generation = $generation RETURN m.generation",
                uuid=item.id,
                project=item.project,
                generation=generation,
            )
            if await result.single() is None:
                return
            if item.withdrawn:
                await tx.run(
                    "MATCH ()-[e:RELATES_TO {uuid: $uuid}]->() DELETE e",
                    uuid=item.id,
                )
            else:
                for node in nodes:
                    await driver.entity_node_ops.save(driver, node, tx=tx)
                await driver.entity_edge_ops.save(driver, edge, tx=tx)

    _batch_size = 16

    async def _insert_batch(self, prepared):
        driver = self.graph.driver
        async with driver.transaction() as tx:
            result = await tx.run(
                "UNWIND $rows AS row WITH row ORDER BY row.uuid "
                "MERGE (m:GMProjection {uuid: row.uuid}) "
                "ON CREATE SET m.group_id = row.project "
                "SET m._lock = true REMOVE m._lock "
                "WITH m, row WHERE coalesce(m.generation, -1) <= row.generation "
                "SET m.generation = row.generation RETURN m.uuid AS id",
                rows=[
                    dict(uuid=edge.uuid, project=edge.group_id, generation=gen)
                    for _, edge, gen in prepared
                ],
            )
            accepted = {row["id"] async for row in result}
            nodes, edges = {}, []
            for pair, edge, _ in prepared:
                if edge.uuid in accepted:
                    nodes.update((node.uuid, node) for node in pair)
                    # Graphiti bulk uses different endpoint keys. Keep singleton aliases.
                    edge.attributes.update(
                        source_uuid=edge.source_node_uuid, target_uuid=edge.target_node_uuid
                    )
                    edges.append(edge)
            if edges:
                await driver.entity_node_ops.save_bulk(
                    driver, [nodes[k] for k in sorted(nodes)], tx=tx
                )
                await driver.entity_edge_ops.save_bulk(driver, edges, tx=tx)

    async def _insert_receipts(self, batch):
        receipts = []
        for offset in range(0, len(batch), self._batch_size):
            prepared = []
            for item, gen in batch[offset : offset + self._batch_size]:
                try:
                    nodes, edge = await self._entities(item)
                except Exception as exc:
                    receipts.append(dict(id=item.id, generation=gen, error=type(exc)))
                else:
                    prepared.append((nodes, edge, gen))
            if prepared:
                receipts.extend(await self._write_prepared(prepared))
        return receipts

    async def _write_prepared(self, prepared):
        error = None
        try:
            await self._insert_batch(prepared)
        except Exception as exc:
            error = _failure_type(exc)
            if len(prepared) > 1 and issubclass(error, (CypherTypeError, ConstraintError)):
                # Isolate a bad property without repeating embeddings or
                # turning a connection outage into one retry per row.
                receipts = []
                for row in prepared:
                    receipts.extend(await self._write_prepared([row]))
                return receipts
        return [dict(id=edge.uuid, generation=gen, error=error) for _, edge, gen in prepared]

    async def _delete_batch(self, batch):
        # Acquire marker locks in UUID order, then check each generation.
        # A replay of an old deletion must never remove a newer edge.
        rows = [
            dict(uuid=item.id, project=item.project, generation=generation)
            for item, generation in batch
        ]
        async with self.graph.driver.transaction() as tx:
            result = await tx.run(
                "UNWIND $rows AS row WITH row ORDER BY row.uuid "
                "MERGE (m:GMProjection {uuid: row.uuid}) "
                "ON CREATE SET m.group_id = row.project "
                "SET m._lock = true REMOVE m._lock "
                "WITH m, row WHERE coalesce(m.generation, -1) <= row.generation "
                "SET m.generation = row.generation "
                "WITH row MATCH ()-[e:RELATES_TO {uuid: row.uuid}]->() DELETE e",
                rows=rows,
            )
            await result.consume()

    async def _entities(self, item: Evidence):
        nodes = []
        subject_id = stable_id(item.project, "subject", item.subject)
        # One target per snapshot prevents summaries from merging unrelated evidence.
        target_id = stable_id(item.id, "value")
        for node_id, name in ((subject_id, item.subject), (target_id, item.value)):
            nodes.append(
                EntityNode(
                    uuid=node_id,
                    group_id=item.project,
                    name=name,
                    name_embedding=await self.embedder.create(name),
                    labels=["Entity"],
                    summary="",
                    created_at=item.system_from,
                )
            )
        edge = EntityEdge(
            uuid=item.id,
            group_id=item.project,
            source_node_uuid=subject_id,
            target_node_uuid=target_id,
            name="APPROVED_FACT",
            fact=item.text,
            fact_embedding=await self.embedder.create(item.text),
            episodes=[],
            valid_at=item.valid_from,
            invalid_at=item.valid_until,
            created_at=item.system_from,
            expired_at=item.system_until,
            attributes={
                "source_id": item.source_id,
                "candidate_id": item.candidate_id,
                "content_hash": item.content_hash,
                "locator": item.locator,
                "embedding_profile": self.embedding_profile,
                "support_source_ids": [
                    item.source_id,
                    *[ref.id for ref in item.additional_sources],
                ],
            },
        )
        return nodes, edge

    async def rank(self, query: str, project: str, allowed_ids: list[str], limit: int) -> list[str]:
        if not allowed_ids:
            return []
        # Use an implicit read here. Managed retries can block ledger fallback for a minute.
        async with self.graph.driver.session() as session:
            records = await session.run(
                "MATCH ()-[e:RELATES_TO]->() WHERE e.uuid IN $ids AND e.group_id=$project "
                "AND e.embedding_profile=$profile RETURN e.uuid AS uuid",
                ids=allowed_ids,
                project=project,
                profile=self.embedding_profile,
            )
            permitted = {record["uuid"] async for record in records}
        if not permitted:
            return []
        # Push down authority-derived permissions AND bitemporal eligibility before retrieval.
        config = EDGE_HYBRID_SEARCH_RRF.model_copy(deep=True)
        config.limit = limit
        result = await self.graph.search_(
            query,
            config=config,
            group_ids=[project],
            search_filter=SearchFilters(edge_uuids=sorted(permitted)),
        )
        return [edge.uuid for edge in result.edges if edge.uuid in permitted]


async def project_pending(ledger, graph, limit: int = 100, project: str | None = None) -> dict:
    result, _ = await _project_once(ledger, graph, limit, project)
    return result


class ProjectionPoller:
    """One consumer. Wait for delay after poll returns, outside both stores."""

    def __init__(self, ledger, graph, project):
        self.ledger = ledger
        self.graph = graph
        self.project = project
        self.delay = 0.0
        self._ceiling = 0.0

    async def poll(self):
        result, unavailable = await _project_once(self.ledger, self.graph, 8, self.project)
        if unavailable:
            self._ceiling = min(0.5, 2 * self._ceiling or 0.125)
            self.delay = random.uniform(self._ceiling / 2, self._ceiling)
        elif not sum(result.values()):
            self.delay = 0.25
        else:
            # SQLite lacks the PostgreSQL per-job retry deadline.
            self._ceiling = 0.0
            self.delay = (
                0.25
                if not result["projected"] and self.ledger.engine.dialect.name == "sqlite"
                else 0.0
            )
        return result


def _failure_type(exc):
    # Graphiti may roll back an already closed transaction after commit failed.
    if isinstance(exc, TransactionError) and exc.__context__ is not None:
        return type(exc.__context__)
    return type(exc)


def _message(error):
    return f"{error.__name__}: projection failed" if error else None


async def _project_once(ledger, graph, limit, project):
    claim, batch = ledger.claim_projections(limit, project)
    # Custom adapters can transform IDs or group membership in upsert.
    bulk = (
        claim is not None
        and len(batch) > 1
        and getattr(graph.upsert, "__func__", None) is GraphProjection.upsert
    )
    if bulk:
        # A mixed claim must not turn into one graph transaction per row
        # before the worker gets a chance to back off.
        deletes = [(item, gen) for item, gen in batch if item.withdrawn]
        inserts = [(item, gen) for item, gen in batch if not item.withdrawn]
        receipts = []
        if deletes:
            error = None
            try:
                await graph._delete_batch(deletes)
            except Exception as exc:
                error = _failure_type(exc)
            receipts.extend(dict(id=item.id, generation=gen, error=error) for item, gen in deletes)
        if inserts:
            receipts.extend(await graph._insert_receipts(inserts))
    else:
        receipts = []
        for item, generation in batch:
            error = None
            try:
                await graph.upsert(item, generation=generation)
            except Exception as exc:
                error = _failure_type(exc)
            if claim is None:
                ledger.mark_projection(item.id, generation, _message(error))
            receipts.append(dict(id=item.id, generation=generation, error=error))
    # Keep exception classes only until classification. Never persist messages.
    errors = [r["error"] for r in receipts if r["error"]]
    transient = (ConnectionError, TimeoutError, ServiceUnavailable, SessionExpired, TransientError)
    unavailable = (
        bool(errors)
        and len(errors) == len(receipts)
        and all(issubclass(error, transient) for error in errors)
    )
    if claim is not None and receipts:
        for receipt in receipts:
            receipt["error"] = _message(receipt["error"])
        ledger.finish_projections(claim, receipts)
    return {"projected": len(receipts) - len(errors), "failed": len(errors)}, unavailable
