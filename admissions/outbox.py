"""A durable inbox and delivery queue for a single dispatcher."""

import random
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .mapping import Admission, transaction

# Waits double from one second to five minutes, so 100 attempts span about 7.7 hours.
MAX_WAIT = 300
MAX_ATTEMPTS = 100


@dataclass(frozen=True)
class RetryAfter:
    """A transient failure for which the partner asked for a minimum wait."""

    seconds: int


Outcome = Literal["sent", "retry", "review", "blocked"] | RetryAfter


class Conflict(ValueError):
    """A control ID changed meaning or a visit belongs to another patient."""


def initialize(db: sqlite3.Connection) -> None:
    # Existing demo queues have no historical timestamps. Zero means unknown.
    columns = {row[1] for row in db.execute("PRAGMA table_info(admissions)")}
    if columns and "received_at" not in columns:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "ALTER TABLE admissions ADD COLUMN received_at INTEGER NOT NULL DEFAULT 0"
            )
            db.execute(
                "ALTER TABLE admissions ADD COLUMN eligible_at INTEGER NOT NULL DEFAULT 0"
            )
            db.execute("ALTER TABLE admissions ADD COLUMN sent_at INTEGER")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS admissions (
            message TEXT PRIMARY KEY,
            patient TEXT NOT NULL,
            visit TEXT NOT NULL,
            received_at INTEGER NOT NULL,
            eligible_at INTEGER NOT NULL,
            sent_at INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'pending'
                CHECK(state IN ('pending', 'sent', 'review'))
        );
        CREATE INDEX IF NOT EXISTS ready ON admissions(state, eligible_at);
        CREATE INDEX IF NOT EXISTS by_visit ON admissions(visit);
    """)


def bind_partner(db: sqlite3.Connection, origin: str) -> None:
    """Never send an unbound backlog to an implicitly selected destination."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS destination (origin TEXT PRIMARY KEY)")
        rows = db.execute("SELECT origin FROM destination").fetchall()
        if rows == [(origin,)]:
            return
        if rows or db.execute("SELECT 1 FROM admissions LIMIT 1").fetchone():
            raise Conflict("Use a fresh queue for each partner")
        db.execute("INSERT INTO destination VALUES (?)", (origin,))


def accept(db: sqlite3.Connection, event: Admission, *, now: int | None = None) -> bool:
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
        stamp = int(time.time()) if now is None else now
        db.execute(
            "INSERT INTO admissions(message, patient, visit, received_at, eligible_at) VALUES (?, ?, ?, ?, ?)",
            (event.message, event.patient, event.visit, stamp, stamp),
        )
    return True


def dispatch(
    db: sqlite3.Connection,
    send: Callable[[dict], Outcome],
    limit: int = 50,
    *,
    now: int | None = None,
) -> bool:
    """Run one bounded pass per operator tick. Never hold a write lock during I/O.

    Returns False if the partner refused authorization and the pass stopped.
    """
    if not 1 <= limit <= 500:
        raise ValueError("Invalid batch size")
    tick = int(time.time()) if now is None else now
    rows = db.execute(
        """
        SELECT message, patient, visit, attempts FROM admissions
        WHERE state='pending' AND eligible_at <= ? ORDER BY eligible_at, rowid LIMIT ?
    """,
        (tick, limit),
    ).fetchall()
    for message, patient, visit, attempts in rows:
        state = send(transaction(Admission(message, patient, visit)))
        # The fault is in the setup, not this admission. Leave all work as it was.
        if state == "blocked":
            return False
        finished = int(time.time()) if now is None else now
        eligible = finished
        if state == "retry" or isinstance(state, RetryAfter):
            asked = state.seconds if isinstance(state, RetryAfter) else 0
            delay = min(2 ** min(attempts, 16), MAX_WAIT)
            if delay == MAX_WAIT:
                delay -= random.randint(0, 5)
            eligible += max(asked, delay)
            state = "review" if attempts + 1 >= MAX_ATTEMPTS else "pending"
        with db:
            db.execute(
                "UPDATE admissions SET attempts=attempts+1, state=?, eligible_at=?, sent_at=? WHERE message=?",
                (state, eligible, finished if state == "sent" else None, message),
            )
    return True


def replay(db: sqlite3.Connection, message: str) -> None:
    with db:
        result = db.execute(
            """
            UPDATE admissions SET state='pending', attempts=0, eligible_at=unixepoch()
            WHERE message=? AND state='review'
        """,
            (message,),
        )
        if not result.rowcount:
            raise ValueError("Only reviewed items can be requeued")


def reviewed(db: sqlite3.Connection) -> list[str]:
    rows = db.execute(
        "SELECT message FROM admissions WHERE state='review' ORDER BY rowid"
    )
    return [message for (message,) in rows]


def counts(db: sqlite3.Connection) -> dict[str, int]:
    return dict(db.execute("SELECT state, COUNT(*) FROM admissions GROUP BY state"))
