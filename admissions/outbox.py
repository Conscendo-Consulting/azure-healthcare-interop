"""A durable inbox and delivery queue for a single dispatcher."""

import sqlite3
from collections.abc import Callable
from typing import Literal

from .mapping import Admission, transaction

Outcome = Literal["sent", "retry", "review"]


class Conflict(ValueError):
    """A control ID changed meaning or a visit belongs to another patient."""


def initialize(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS admissions (
            message TEXT PRIMARY KEY,
            patient TEXT NOT NULL,
            visit TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'pending'
                CHECK(state IN ('pending', 'sent', 'review'))
        );
        CREATE INDEX IF NOT EXISTS by_visit ON admissions(visit);
    """)


def accept(db: sqlite3.Connection, event: Admission) -> bool:
    """Commit before acknowledging. Identical normalized retries are harmless."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT patient, visit FROM admissions WHERE message=?", (event.message,)
        ).fetchone()
        if row == (event.patient, event.visit):
            return False
        if (
            row
            or db.execute(
                "SELECT 1 FROM admissions WHERE visit=? AND patient<>?",
                (event.visit, event.patient),
            ).fetchone()
        ):
            raise Conflict("Quarantine conflicting admission")
        db.execute(
            "INSERT INTO admissions(message, patient, visit) VALUES (?, ?, ?)",
            (event.message, event.patient, event.visit),
        )
    return True


def dispatch(
    db: sqlite3.Connection, send: Callable[[dict], Outcome], limit: int = 50
) -> None:
    """Run one bounded pass per operator tick. Never hold a write lock during I/O."""
    if not 1 <= limit <= 500:
        raise ValueError("Invalid batch size")
    rows = db.execute(
        """
        SELECT message, patient, visit, attempts FROM admissions
        WHERE state='pending' ORDER BY attempts, rowid LIMIT ?
    """,
        (limit,),
    ).fetchall()
    for message, patient, visit, attempts in rows:
        state = send(transaction(Admission(message, patient, visit)))
        if state == "retry":
            state = "review" if attempts >= 2 else "pending"
        with db:
            db.execute(
                "UPDATE admissions SET attempts=attempts+1, state=? WHERE message=?",
                (state, message),
            )


def replay(db: sqlite3.Connection, message: str) -> None:
    with db:
        result = db.execute(
            """
            UPDATE admissions SET state='pending', attempts=0
            WHERE message=? AND state='review'
        """,
            (message,),
        )
        if not result.rowcount:
            raise ValueError("Only reviewed items can be requeued")


def counts(db: sqlite3.Connection) -> dict[str, int]:
    return dict(db.execute("SELECT state, COUNT(*) FROM admissions GROUP BY state"))
