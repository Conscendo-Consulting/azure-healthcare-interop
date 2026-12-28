"""A durable inbox and delivery queue for a single dispatcher."""

import hashlib
import os
import random
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from .mapping import Admission, transaction

# Waits double from one second to five minutes, so 100 attempts span about 7.7 hours.
MAX_WAIT = 300
MAX_ATTEMPTS = 100
# Nothing further will happen to these, so they have no backlog age.
DONE = {"sent", "superseded"}


@dataclass(frozen=True)
class RetryAfter:
    """A transient failure for which the partner asked for a minimum wait."""

    seconds: int


Outcome = Literal["sent", "retry", "review", "blocked"] | RetryAfter


STALE = "newer partner version confirmed"


@dataclass(frozen=True)
class NewerObservation:
    version: str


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
        CREATE TABLE IF NOT EXISTS events (
            message TEXT PRIMARY KEY,
            raw TEXT NOT NULL,
            digest TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS conflict_links (
            message TEXT NOT NULL,
            original TEXT NOT NULL,
            PRIMARY KEY (message, original)
        );
        CREATE TABLE IF NOT EXISTS inspections (
            inspected_at INTEGER NOT NULL,
            actor TEXT NOT NULL,
            message TEXT NOT NULL,
            records INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS dismissals (
            dismissed_at INTEGER NOT NULL,
            actor TEXT NOT NULL,
            message TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS results (
            message TEXT NOT NULL,
            digest TEXT NOT NULL,
            patient TEXT NOT NULL,
            visit TEXT NOT NULL,
            filler TEXT NOT NULL,
            code TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('P', 'F', 'C')),
            value TEXT NOT NULL,
            unit TEXT NOT NULL,
            reported_at INTEGER NOT NULL,
            raw TEXT NOT NULL,
            state TEXT NOT NULL
                CHECK(state IN ('pending', 'sent', 'review', 'held', 'superseded')),
            reason TEXT,
            received_at INTEGER NOT NULL,
            eligible_at INTEGER NOT NULL,
            sent_at INTEGER,
            attempts INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (message, digest)
        );
        CREATE INDEX IF NOT EXISTS by_result ON results(filler, code, reported_at);
        CREATE TABLE IF NOT EXISTS conflicts (
            message TEXT NOT NULL,
            raw TEXT NOT NULL,
            digest TEXT NOT NULL,
            received_at INTEGER NOT NULL,
            PRIMARY KEY (message, digest)
        );
    """)

    # Preserve pre-upgrade reviews and audit rows without inferring evidence.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if "partner_version" not in {
            row[1] for row in db.execute("PRAGMA table_info(results)")
        }:
            db.execute("ALTER TABLE results ADD COLUMN partner_version TEXT")
        if "justification" not in {
            row[1] for row in db.execute("PRAGMA table_info(dismissals)")
        }:
            db.execute("ALTER TABLE dismissals ADD COLUMN justification TEXT")
            db.execute("ALTER TABLE dismissals ADD COLUMN partner_version TEXT")


def bind_partner(db: sqlite3.Connection, origin: str) -> None:
    """Never send an unbound backlog to an implicitly selected destination."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS destination (origin TEXT PRIMARY KEY)")
        rows = db.execute("SELECT origin FROM destination").fetchall()
        if rows == [(origin,)]:
            return
        if (
            rows
            or db.execute(
                "SELECT 1 FROM admissions UNION ALL SELECT 1 FROM results LIMIT 1"
            ).fetchone()
        ):
            raise Conflict("Use a fresh queue for each partner")
        db.execute("INSERT INTO destination VALUES (?)", (origin,))


def _digest(raw: str) -> str:
    """Fingerprint a message without MSH-7, which a sender may restamp on retry."""
    header, separator, rest = raw.rstrip("\r").partition("\r")
    fields = header.split("|")
    if len(fields) > 6:
        fields[6] = ""
    return hashlib.sha256(("|".join(fields) + separator + rest).encode()).hexdigest()


def accept(db: sqlite3.Connection, event: Admission, *, now: int | None = None) -> bool:
    """Commit before acknowledging. A repeat of the same content is harmless.

    A conflicting message is saved for an analyst before Conflict is raised.
    """
    stamp = int(time.time()) if now is None else now
    digest = _digest(event.raw) if event.raw else ""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT patient, visit FROM admissions WHERE message=?", (event.message,)
        ).fetchone()
        original = db.execute(
            "SELECT digest FROM events WHERE message=?", (event.message,)
        ).fetchone()
        # Queues from earlier releases kept no events, so only fields can be compared.
        unchanged = not (digest and original) or original == (digest,)
        if row == (event.patient, event.visit) and unchanged:
            return False
        owner = db.execute(
            "SELECT message FROM admissions WHERE visit=? AND patient<>? ORDER BY rowid LIMIT 1",
            (event.visit, event.patient),
        ).fetchone()
        # A rejected ID stays reserved even when a correction changes the visit.
        reserved = db.execute(
            "SELECT 1 FROM conflict_links WHERE message=? UNION ALL SELECT 1 FROM conflicts WHERE message=? LIMIT 1",
            (event.message, event.message),
        ).fetchone()
        conflict = row or owner or reserved
        if conflict:
            if owner:
                db.execute(
                    "INSERT OR IGNORE INTO conflict_links VALUES (?, ?)",
                    (event.message, owner[0]),
                )
            if event.raw:
                db.execute(
                    "INSERT OR IGNORE INTO conflicts VALUES (?, ?, ?, ?)",
                    (event.message, event.raw, digest, stamp),
                )
        else:
            db.execute(
                "INSERT INTO admissions(message, patient, visit, received_at, eligible_at) VALUES (?, ?, ?, ?, ?)",
                (event.message, event.patient, event.visit, stamp, stamp),
            )
            if event.raw:
                db.execute(
                    "INSERT INTO events VALUES (?, ?, ?)",
                    (event.message, event.raw, digest),
                )
    # Raise outside the transaction so the saved conflict is not rolled back.
    if conflict:
        raise Conflict("Quarantine conflicting admission")
    return True


def _schedule(outcome: Outcome, attempts: int, finished: int) -> tuple[str, int]:
    """Turn a delivery outcome into the next state and the earliest retry time."""
    if outcome != "retry" and not isinstance(outcome, RetryAfter):
        return outcome, finished
    asked = outcome.seconds if isinstance(outcome, RetryAfter) else 0
    delay = min(2 ** min(attempts, 16), MAX_WAIT)
    if delay == MAX_WAIT:
        delay -= random.randint(0, 5)
    state = "review" if attempts + 1 >= MAX_ATTEMPTS else "pending"
    return state, finished + max(asked, delay)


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
        state, eligible = _schedule(state, attempts, finished)
        with db:
            db.execute(
                "UPDATE admissions SET attempts=attempts+1, state=?, eligible_at=?, sent_at=? WHERE message=?",
                (state, eligible, finished if state == "sent" else None, message),
            )
    return True


def _split_key(key: str) -> tuple[str, str]:
    match = re.fullmatch(r"(ADT|LAB):([A-Za-z0-9-]{1,48})", key)
    if not match:
        raise ValueError("Expected ADT:message or LAB:message")
    return match[1], match[2]


def replay(db: sqlite3.Connection, key: str) -> None:
    """Requeue one reviewed delivery within its feed."""
    feed, message = _split_key(key)
    table = "admissions" if feed == "ADT" else "results"
    reset = ", reason=NULL, partner_version=NULL" if feed == "LAB" else ""
    with db:
        found = db.execute(
            f"""
            UPDATE {table} SET state='pending', attempts=0, eligible_at=unixepoch(){reset}
            WHERE message=? AND state='review'
            """,
            (message,),
        ).rowcount
        if found != 1:
            raise ValueError("Only one reviewed item can be requeued")


def _actor() -> str:
    return f"uid:{os.getuid()}" if hasattr(os, "getuid") else os.getlogin()


def dismiss(db: sqlite3.Connection, key: str, justification: str) -> None:
    """Close only a stale lab review, atomically with its audit record."""
    feed, message = _split_key(key)
    if feed != "LAB":
        raise ValueError("Only lab results can be dismissed")
    note = justification.strip()
    if not note or len(note) > 240 or not note.isprintable():
        raise ValueError("Provide a single-line justification of 1 to 240 characters")
    actor = _actor()
    with db:
        rows = db.execute(
            """
            UPDATE results SET state='superseded', reason='dismissed after review'
            WHERE message=? AND state='review' AND reason=? AND partner_version IS NOT NULL
            RETURNING partner_version
            """,
            (message, STALE),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("Dismissal requires a confirmed newer partner version")
        db.execute(
            """INSERT INTO dismissals (dismissed_at, actor, message, justification, partner_version)
               VALUES (unixepoch(), ?, ?, ?, ?)""",
            (actor, key, note, rows[0][0]),
        )


def reviewed(db: sqlite3.Connection) -> list[str]:
    rows = db.execute("""
        SELECT 'ADT:' || message FROM admissions WHERE state='review'
        UNION ALL SELECT 'LAB:' || message FROM results WHERE state='review'
    """)
    return [message for (message,) in rows]


def report(db: sqlite3.Connection, *, now: int | None = None) -> list[dict]:
    """Include message IDs and omit patient IDs, visit IDs and message bodies."""
    tick = int(time.time()) if now is None else now
    rows = db.execute("""
        SELECT 'ADT', message, state, attempts, received_at, sent_at, NULL
        FROM admissions ORDER BY rowid
    """).fetchall()
    rows += db.execute("""
        SELECT 'ADT', message, 'conflict', 0, received_at, NULL, NULL
        FROM conflicts ORDER BY rowid
    """).fetchall()
    # A pending result whose admission is not confirmed cannot be sent yet.
    rows += db.execute("""
        SELECT 'LAB', r.message,
            CASE WHEN r.state='pending' AND NOT EXISTS (
                SELECT 1 FROM admissions a WHERE a.patient=r.patient
                    AND a.visit=r.visit AND a.state='sent'
            ) THEN 'waiting' ELSE r.state END,
            r.attempts, r.received_at, r.sent_at, r.reason
        FROM results r ORDER BY r.rowid
    """).fetchall()
    return [
        {
            "facility": "NORTH",
            "feed": feed,
            "message": message,
            "state": state,
            "reason": reason,
            "attempts": attempts,
            "received_at": received or None,
            "sent_at": sent,
            "age_seconds": tick - received if state not in DONE and received else None,
        }
        for feed, message, state, attempts, received, sent, reason in rows
    ]


def oldest_waiting(rows: list[dict]) -> dict | None:
    """The unfinished report row that has waited longest."""
    ages = [row for row in rows if row["age_seconds"] is not None]
    return max(ages, key=lambda row: row["age_seconds"], default=None)


def originals(db: sqlite3.Connection, message: str) -> list[tuple[str, str]]:
    """Commit a local audit record before returning any message to the CLI."""
    actor = _actor()
    with db:
        db.execute("BEGIN IMMEDIATE")
        feed, key = _split_key(message)
        if feed == "ADT":
            found = db.execute(
                """
                SELECT a.message, e.raw FROM admissions a
                LEFT JOIN events e ON e.message=a.message
                WHERE a.message=? OR a.message IN (
                    SELECT original FROM conflict_links WHERE message=?
                ) ORDER BY a.rowid
            """,
                (key, key),
            ).fetchall()
            records = [
                (f"Received {key}", raw or "[Original unavailable]")
                for key, raw in found
            ]
            records.extend(
                ("Conflicting", raw)
                for (raw,) in db.execute(
                    "SELECT raw FROM conflicts WHERE message=? ORDER BY rowid", (key,)
                )
            )
        else:
            records = [
                (f"Result {state}", raw)
                for state, raw in db.execute(
                    "SELECT state, raw FROM results WHERE message=? ORDER BY rowid",
                    (key,),
                )
            ]
        db.execute(
            "INSERT INTO inspections VALUES (unixepoch(), ?, ?, ?)",
            (actor, message, len(records)),
        )
    return records


def counts(db: sqlite3.Connection) -> dict[str, int]:
    return dict(db.execute("SELECT state, COUNT(*) FROM admissions GROUP BY state"))
