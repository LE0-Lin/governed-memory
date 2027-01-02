"""Watch-mode safety and retries without a running graph."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from neo4j.exceptions import ServiceUnavailable

from governed_memory.cli import graph_operation, parser
from governed_memory.graph_adapter import ProjectionPoller

from .conftest import approve, propose


async def test_watch_rechecks_admin_before_next_claim(context, monkeypatch):
    ledger, _, tokens = context
    graph = SimpleNamespace(initialize=AsyncMock(), close=AsyncMock(), upsert=AsyncMock())
    settings = SimpleNamespace(graph=lambda: graph, token=tokens["admin"])
    args = parser().parse_args(["project", "--project", "demo", "--watch"])
    approve(context, propose(context))
    calls = []

    async def pause(delay):
        calls.append(delay)
        if len(calls) > 1:
            pytest.fail("watch continued with a reader token")
        settings.token = tokens["reader"]

    monkeypatch.setattr(asyncio, "sleep", pause)
    with pytest.raises(PermissionError):
        await graph_operation(settings, ledger, args)
    graph.upsert.assert_awaited_once()
    graph.close.assert_awaited_once()
    assert calls == [0]


async def test_poller_only_backs_off_on_transient_failures(context):
    ledger, _, _ = context
    graph = SimpleNamespace(upsert=AsyncMock(side_effect=ServiceUnavailable("sensitive")))
    worker = ProjectionPoller(ledger, graph, "demo")
    approve(context, propose(context))
    assert await worker.poll() == {"projected": 0, "failed": 1}
    assert 0.0625 <= worker.delay <= 0.125
    with ledger.engine.connect() as conn:
        assert (
            conn.exec_driver_sql("SELECT error FROM projection_jobs").scalar_one()
            == "ServiceUnavailable: projection failed"
        )
    graph.upsert.side_effect = ValueError("invalid record")
    assert await worker.poll() == {"projected": 0, "failed": 1}
    assert worker.delay == (0.25 if ledger.engine.dialect.name == "sqlite" else 0)
    if ledger.engine.dialect.name == "postgresql":
        assert await worker.poll() == {"projected": 0, "failed": 0}
        assert worker.delay > 0
        with ledger.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE projection_jobs SET ready_at=now()")
    graph.upsert.side_effect = None
    assert await worker.poll() == {"projected": 1, "failed": 0}
    assert worker.delay == 0
