"""Order lab results by the sender's report time and hold what cannot be ordered."""

import sqlite3
import time
from collections.abc import Callable

from .mapping import Result
from .outbox import STALE, Conflict, NewerObservation, Outcome, _digest, _schedule

RANK = {"P": 0, "F": 1, "C": 2}


def _decide(event: Result, versions: list[tuple]) -> tuple[str, str | None]:
    """Compare a new version with those already accepted for the same result."""
    if not versions:
        return "pending", None
    patient, visit, status, reported = max(versions, key=lambda row: row[3])
    if (event.patient, event.visit) != (patient, visit):
        return "held", "result moved to another patient or visit"
    if any(event.reported_at == row[3] for row in versions):
        return "held", "two versions with one report time"
    if event.reported_at < reported:
        if RANK[event.status] > RANK[status]:
            return "held", "status and report time disagree"
        # An older version that arrives late never replaces what came after it.
        return "superseded", None
    if RANK[event.status] < RANK[status] or (event.status, status) == ("F", "F"):
        return "held", "change after a final result must be marked corrected"
    return "pending", None


def accept_result(
    db: sqlite3.Connection, event: Result, *, now: int | None = None
) -> str | None:
    """Commit before acknowledging. Returns the state, or None for a repeat.

    A held result is saved for an analyst before Conflict is raised.
    """
    stamp = int(time.time()) if now is None else now
    digest = _digest(event.raw)
    with db:
        db.execute("BEGIN IMMEDIATE")
        known = db.execute(
            "SELECT digest FROM results WHERE message=?", (event.message,)
        ).fetchall()
        if (digest,) in known:
            return None
        if known:
            state, reason = "held", "message identifier reused"
        elif db.execute(
            "SELECT 1 FROM admissions WHERE visit=? AND patient<>?",
            (event.visit, event.patient),
        ).fetchone():
            state, reason = "held", "visit belongs to another patient"
        else:
            versions = db.execute(
                """
                SELECT patient, visit, status, reported_at FROM results
                WHERE filler=? AND code=? AND state<>'held'
            """,
                (event.order, event.code),
            ).fetchall()
            state, reason = _decide(event, versions)
        db.execute(
            """
            INSERT INTO results(message, digest, patient, visit, filler, code, status,
                value, unit, reported_at, raw, state, reason, received_at, eligible_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                event.message,
                digest,
                event.patient,
                event.visit,
                event.order,
                event.code,
                event.status,
                event.value,
                event.unit,
                event.reported_at,
                event.raw,
                state,
                reason,
                stamp,
                stamp,
            ),
        )
    # Raise outside the transaction so the held result is not rolled back.
    if state == "held":
        raise Conflict(f"Hold result: {reason}")
    return state


# Ready when its admission is confirmed and no earlier version is still unsent.
READY = """
    SELECT r.rowid, r.message, r.patient, r.visit, r.filler, r.code, r.status,
        r.value, r.unit, r.reported_at, r.attempts
    FROM results r
    WHERE r.state='pending' AND r.eligible_at <= ?
        AND EXISTS (SELECT 1 FROM admissions a WHERE a.patient=r.patient
            AND a.visit=r.visit AND a.state='sent')
        AND NOT EXISTS (SELECT 1 FROM results e WHERE e.filler=r.filler
            AND e.code=r.code AND e.state IN ('pending', 'review')
            AND e.reported_at < r.reported_at)
    ORDER BY r.reported_at, r.rowid LIMIT 1
"""


def dispatch_results(
    db: sqlite3.Connection,
    send: Callable[[Result], Outcome | NewerObservation],
    limit: int = 50,
    *,
    now: int | None = None,
) -> bool:
    """Deliver each result's versions in order. Never hold a write lock during I/O.

    Returns False if the partner refused authorization and the pass stopped.
    """
    if not 1 <= limit <= 500:
        raise ValueError("Invalid batch size")
    for _ in range(limit):
        tick = int(time.time()) if now is None else now
        row = db.execute(READY, (tick,)).fetchone()
        if not row:
            break
        key, message, patient, visit, order, code, status, value, unit, at, tries = row
        outcome = send(
            Result(message, patient, visit, order, code, status, value, unit, at)
        )
        if outcome == "blocked":
            return False
        finished = int(time.time()) if now is None else now
        reason = version = None
        if isinstance(outcome, NewerObservation):
            state, eligible = "review", finished
            reason, version = STALE, outcome.version
        else:
            state, eligible = _schedule(outcome, tries, finished)
            if state == "review":
                reason = (
                    "delivery requires review"
                    if outcome == "review"
                    else "retry limit reached"
                )
        with db:
            db.execute(
                """UPDATE results SET attempts=attempts+1, state=?, eligible_at=?, sent_at=?,
                   reason=?, partner_version=? WHERE rowid=?""",
                (
                    state,
                    eligible,
                    finished if state == "sent" else None,
                    reason,
                    version,
                    key,
                ),
            )
    return True


def result_counts(db: sqlite3.Connection) -> dict[str, int]:
    return dict(db.execute("SELECT state, COUNT(*) FROM results GROUP BY state"))
