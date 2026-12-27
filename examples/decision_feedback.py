"""Show why a replacement needs evidence independent of the decision it retires."""

from datetime import UTC, datetime, timedelta

from governed_memory.db import create_db, initialize
from governed_memory.errors import Conflict
from governed_memory.identity import bootstrap, issue_credential
from governed_memory.ledger import Ledger


def run(engine):
    initialize(engine)
    now = start = datetime(2030, 1, 1, tzinfo=UTC)
    ledger = Ledger(engine, lambda: now)
    admin = bootstrap(engine, "operator", "demo")
    agent = issue_credential(engine, admin, "developer", "demo", "agent")

    def review(subject, value, parents=()):
        nonlocal now
        now += timedelta(days=1)
        proposal = ledger.propose(
            agent,
            "demo",
            subject=subject,
            predicate="choice",
            value=value,
            valid_from=start,
            parent_ids=list(parents),
            locator="build-report.json" if parents else f"adr-{now.day}.md",
        )
        preview = ledger.preview(admin, "demo", proposal["id"])
        ledger.decide(
            admin,
            "demo",
            proposal["id"],
            "approve",
            preview["revision"],
            expected_head=preview["head_revision"],
            reason="reviewed migration plan",
        )

    def current():
        return {row.subject: row for row in ledger.visible(agent, "demo")}

    review("database", "SQLite")
    review("driver", "sqlite3", [current()["database"].id])
    original = current()
    try:
        review("database", "PostgreSQL", [original["driver"].id])
    except Conflict as exc:
        print(f"Blocked correction: {exc}")
    else:
        raise AssertionError("the replacement invalidated its own driver evidence")
    assert current() == original
    print("After rollback:", [original[key].value for key in ("database", "driver")])

    review("database", "PostgreSQL")
    remaining = current()
    assert set(remaining) == {"database"}
    print("After independent approval:", remaining["database"].value)


if __name__ == "__main__":
    db = create_db("sqlite:///:memory:")
    try:
        run(db)
    finally:
        db.dispose()
