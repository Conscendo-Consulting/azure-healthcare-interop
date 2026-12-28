import sqlite3
from contextlib import closing
from functools import partial

import httpx
import pytest

from admissions.__main__ import (
    LATER_RESULTS,
    PRELIMINARY,
    RESULT_ID,
    SAMPLE,
    sample_result,
)
from admissions.mapping import (
    InvalidResult,
    observation,
    parse,
    parse_result,
    transaction,
)
from admissions.outbox import (
    MAX_ATTEMPTS,
    MAX_WAIT,
    Conflict,
    accept,
    bind_partner,
    dismiss,
    dispatch,
    initialize,
    oldest_waiting,
    originals,
    replay,
    report,
)
from admissions.partner import deliver, deliver_result
from admissions.results import accept_result, dispatch_results, result_counts
from admissions.simulator import Partner

FINAL, CORRECTED = LATER_RESULTS


def result(message, status, value="5.0", minute=30):
    return parse_result(sample_result(message, status, value, minute))


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        initialize(connection)
        yield connection


def admit(db):
    accept(db, parse(SAMPLE), now=1)
    dispatch(db, lambda _: "sent", now=1)


def sent(db):
    """Run a pass and record what would have gone to the partner."""
    seen = []

    def send(item):
        seen.append((item.status, item.value))
        return "sent"

    dispatch_results(db, send, now=10**10)
    return seen


def test_result_waits_for_its_confirmed_admission(db):
    accept_result(db, parse_result(PRELIMINARY), now=1)
    assert sent(db) == []
    accept(db, parse(SAMPLE), now=2)
    # Accepted is not confirmed: the partner has no encounter to link to yet.
    assert sent(db) == []
    assert report(db, now=2)[-1]["state"] == "waiting"
    dispatch(db, lambda _: "sent", now=3)
    assert sent(db) == [("P", "5.9")]


def test_late_preliminary_never_replaces_a_correction(db):
    admit(db)
    assert accept_result(db, parse_result(CORRECTED)) == "pending"
    assert sent(db) == [("C", "4.10")]
    assert accept_result(db, parse_result(PRELIMINARY)) == "superseded"
    assert sent(db) == []
    assert accept_result(db, parse_result(PRELIMINARY)) is None


def test_versions_leave_in_report_order_behind_a_blocked_one(db):
    admit(db)
    for raw in (PRELIMINARY, *LATER_RESULTS):
        accept_result(db, parse_result(raw), now=1)
    dispatch_results(db, lambda _: "review", now=2)
    # Nothing overtakes the version that needs an analyst.
    assert result_counts(db) == {"review": 1, "pending": 2}
    assert sent(db) == []
    replay(db, "LAB:R1")
    assert [status for status, _ in sent(db)] == ["P", "F", "C"]


@pytest.mark.parametrize(
    "first,second,reason",
    [
        (("A", "F", "5.0", 30), ("B", "P", "5.1", 40), "marked corrected"),
        (("A", "F", "5.0", 30), ("B", "F", "5.1", 40), "marked corrected"),
        (("A", "C", "5.0", 30), ("B", "F", "5.1", 40), "marked corrected"),
        (("A", "F", "5.0", 30), ("B", "C", "5.1", 30), "one report time"),
        (("A", "P", "5.0", 30), ("B", "C", "5.1", 20), "disagree"),
        (("A", "P", "5.0", 30), ("A", "F", "5.1", 40), "identifier reused"),
    ],
)
def test_unclear_order_is_held(db, first, second, reason):
    admit(db)
    accept_result(db, result(*first))
    with pytest.raises(Conflict, match=reason):
        accept_result(db, result(*second))
    assert result_counts(db)["held"] == 1
    assert sent(db) == [(first[1], first[2])]
    with pytest.raises(ValueError):
        replay(db, "LAB:" + second[0])


def test_result_for_another_patients_visit_is_held(db):
    admit(db)
    wrong = sample_result("W1", "F", "5.0", 30).replace("P1^^^", "P2^^^")
    with pytest.raises(Conflict, match="another patient"):
        accept_result(db, parse_result(wrong))
    assert sent(db) == []
    assert ("Result held", wrong) in originals(db, "LAB:W1")


def test_backlog_shows_the_oldest_unfinished_item(db):
    accept_result(db, parse_result(PRELIMINARY), now=100)
    accept(db, parse(SAMPLE), now=400)
    oldest = oldest_waiting(report(db, now=700))
    assert (oldest["feed"], oldest["message"], oldest["age_seconds"]) == (
        "LAB",
        "R1",
        600,
    )
    dispatch(db, lambda _: "sent", now=700)
    sent(db)
    assert oldest_waiting(report(db)) is None


def test_outage_keeps_results_pending_until_the_retry_limit(db):
    admit(db)
    accept_result(db, parse_result(PRELIMINARY), now=1)
    for attempt in range(MAX_ATTEMPTS):
        assert result_counts(db) == {"pending": 1}
        dispatch_results(db, lambda _: "retry", now=1 + attempt * MAX_WAIT)
    assert result_counts(db) == {"review": 1}
    assert report(db)[-1]["reason"] == "retry limit reached"
    with pytest.raises(ValueError, match="confirmed newer"):
        dismiss(db, "LAB:R1", "Reviewed")
    assert result_counts(db) == {"review": 1}


def test_refused_authorization_stops_without_counting_an_attempt(db):
    admit(db)
    accept_result(db, parse_result(PRELIMINARY), now=1)
    assert not dispatch_results(db, lambda _: "blocked", now=2)
    assert report(db)[-1]["attempts"] == 0


def test_queue_holding_results_cannot_be_rebound(db):
    accept_result(db, parse_result(PRELIMINARY))
    with pytest.raises(Conflict):
        bind_partner(db, "https://demo.fhir.azurehealthcareapis.com")


@pytest.mark.parametrize(
    "old,new",
    [
        ("|R1|", "|R 1|"),
        ("|LAB|", "|ADT|"),
        ("|NM|", "|ST|"),
        ("|5.9|", "|high|"),
        ("|5.9|", "|5.9~6.0|"),
        ("mmol/L", ""),
        ("|||||P\r", "|||||X\r"),
        ("+0000\rOBX", "\rOBX"),
        ("20261201120500", "20261301120500"),
        ("NM|2823-3^Potassium^LN", "NM|2823-3^Potassium^LOCAL"),
    ],
)
def test_rejects_out_of_profile_results(old, new):
    assert old in PRELIMINARY
    with pytest.raises(InvalidResult):
        parse_result(PRELIMINARY.replace(old, new, 1))


def test_observation_is_valid_fhir_and_updates_by_identifier():
    from fhir.resources.R4B.observation import Observation

    entry = observation(parse_result(CORRECTED), "p", "e")["entry"][0]
    Observation.model_validate(entry["resource"])
    assert entry["request"]["method"] == "POST"
    assert entry["request"]["ifNoneExist"].startswith("identifier=")


def test_partner_keeps_each_version_and_the_labs_digits(tmp_path):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        with (
            closing(sqlite3.connect(tmp_path / "q.sqlite")) as db,
            httpx.Client(
                base_url="https://partner.invalid",
                transport=httpx.MockTransport(partner),
            ) as client,
        ):
            initialize(db)
            accept(db, parse(SAMPLE))
            dispatch(db, partial(deliver, client))
            accept_result(db, parse_result(CORRECTED))
            send = partial(deliver_result, client)
            item = parse_result(CORRECTED)
            # A lost acknowledgment repeats the write without adding a version.
            assert send(item) == send(item) == "sent"
            (version,) = partner.history(RESULT_ID)
            assert version["valueQuantity"]["value"] == "4.10"


@pytest.mark.parametrize(
    "status,outcome", [(401, "blocked"), (503, "retry"), (412, "review")]
)
def test_result_write_failures(status, outcome):
    remote = sqlite3.connect(":memory:")
    partner = Partner(remote)
    partner(
        httpx.Request("POST", "https://p.invalid/", json=transaction(parse(SAMPLE)))
    )

    def answer(request):
        return partner(request) if request.method == "GET" else httpx.Response(status)

    with httpx.Client(
        base_url="https://p.invalid", transport=httpx.MockTransport(answer)
    ) as client:
        assert deliver_result(client, parse_result(CORRECTED)) == outcome
    remote.close()


def test_recovery_is_scoped_to_one_feed(db):
    from admissions.outbox import reviewed

    accept(db, parse(SAMPLE))
    accept_result(db, result("M1", "P"))
    with db:
        db.execute("UPDATE admissions SET state='review'")
        db.execute("UPDATE results SET state='review'")
    assert sorted(reviewed(db)) == ["ADT:M1", "LAB:M1"]
    with pytest.raises(ValueError):
        replay(db, "M1")
    assert originals(db, "ADT:M1") == [("Received M1", SAMPLE)]
    assert len(originals(db, "LAB:M1")) == 1
    replay(db, "LAB:M1")
    assert reviewed(db) == ["ADT:M1"]


def test_conflicting_historical_timestamp_requires_review(db):
    accept_result(db, parse_result(FINAL))
    accept_result(db, parse_result(CORRECTED))
    with pytest.raises(Conflict, match="one report time"):
        accept_result(db, result("R4", "F", "8.3", 20))


def test_new_queue_cannot_overwrite_a_remote_correction(db):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        with httpx.Client(
            base_url="https://p.invalid", transport=httpx.MockTransport(partner)
        ) as client:
            assert deliver(client, transaction(parse(SAMPLE))) == "sent"
            send = partial(deliver_result, client)
            assert send(parse_result(CORRECTED)) == "sent"
            admit(db)
            accept_result(db, parse_result(PRELIMINARY))
            dispatch_results(db, send)
            assert result_counts(db) == {"review": 1}
            assert [v["status"] for v in partner.history(RESULT_ID)] == ["corrected"]


def test_concurrent_remote_correction_wins(db):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        with httpx.Client(
            base_url="https://p.invalid", transport=httpx.MockTransport(partner)
        ) as writer:
            assert deliver(writer, transaction(parse(SAMPLE))) == "sent"
            assert deliver_result(writer, parse_result(PRELIMINARY)) == "sent"

            def race(request):
                if request.method == "POST":
                    assert deliver_result(writer, parse_result(CORRECTED)) == "sent"
                return partner(request)

            with httpx.Client(
                base_url="https://p.invalid", transport=httpx.MockTransport(race)
            ) as client:
                assert deliver_result(client, parse_result(FINAL)) == "review"
            assert [v["status"] for v in partner.history(RESULT_ID)] == [
                "preliminary",
                "corrected",
            ]


def test_dismissing_stale_versions_releases_the_ones_behind(db):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        with httpx.Client(
            base_url="https://p.invalid", transport=httpx.MockTransport(partner)
        ) as client:
            assert deliver(client, transaction(parse(SAMPLE))) == "sent"
            send = partial(deliver_result, client)
            assert send(parse_result(CORRECTED)) == "sent"
            admit(db)
            for raw in (PRELIMINARY, FINAL, CORRECTED):
                accept_result(db, parse_result(raw))
            dispatch_results(db, send)
            assert result_counts(db) == {"review": 1, "pending": 2}

            # Replaying a stale version only sends it back to review.
            assert report(db)[1]["reason"] == "newer partner version confirmed"
            replay(db, "LAB:R1")
            dispatch_results(db, lambda _: "review")
            with pytest.raises(ValueError, match="confirmed newer"):
                dismiss(db, "LAB:R1", "Old evidence must not apply")
            replay(db, "LAB:R1")
            dispatch_results(db, send)
            assert result_counts(db) == {"review": 1, "pending": 2}

            dismiss(db, "LAB:R1", "Verified correction")
            dispatch_results(db, send)
            dismiss(db, "LAB:R2", "Verified correction")
            dispatch_results(db, send)
            assert result_counts(db) == {"superseded": 2, "sent": 1}
            assert [v["status"] for v in partner.history(RESULT_ID)] == ["corrected"]
    audit = db.execute("SELECT actor, message FROM dismissals").fetchall()
    assert [message for _, message in audit] == ["LAB:R1", "LAB:R2"]
    assert all(actor for actor, _ in audit)
    assert (
        db.execute("SELECT justification, partner_version FROM dismissals").fetchall()
        == [("Verified correction", "1")] * 2
    )


@pytest.mark.parametrize("key", ["LAB:R1", "ADT:M1", "R1"])
def test_only_a_reviewed_lab_result_can_be_dismissed(db, key):
    accept(db, parse(SAMPLE))
    accept_result(db, parse_result(PRELIMINARY))
    with db:
        db.execute("UPDATE admissions SET state='review'")
    with pytest.raises(ValueError):
        dismiss(db, key, "Reviewed")
    assert result_counts(db) == {"pending": 1}
    assert db.execute("SELECT COUNT(*) FROM dismissals").fetchone() == (0,)


def test_generic_review_is_not_dismissible(db):
    admit(db)
    accept_result(db, parse_result(CORRECTED))
    dispatch_results(db, lambda _: "review")
    with pytest.raises(ValueError):
        dismiss(db, "LAB:R3", "Reviewed")
    assert result_counts(db) == {"review": 1}


def test_dismissal_needs_a_reason_and_a_successful_audit(db):
    from admissions.outbox import NewerObservation

    admit(db)
    accept_result(db, parse_result(PRELIMINARY))
    dispatch_results(db, lambda _: NewerObservation("17"))
    for note in (" ", "x" * 241, "multiple\nlines"):
        with pytest.raises(ValueError, match="justification"):
            dismiss(db, "LAB:R1", note)
    db.execute(
        "CREATE TRIGGER refuse BEFORE INSERT ON dismissals BEGIN SELECT RAISE(ABORT, 'no audit'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        dismiss(db, "LAB:R1", "Confirmed newer version")
    assert result_counts(db) == {"review": 1}
    assert db.execute("SELECT COUNT(*) FROM dismissals").fetchone() == (0,)


def test_upgrade_never_infers_staleness(db):
    admit(db)
    accept_result(db, parse_result(PRELIMINARY))
    with db:
        db.execute("UPDATE results SET state='review'")
        db.execute("ALTER TABLE results DROP COLUMN partner_version")
        db.execute("ALTER TABLE dismissals DROP COLUMN partner_version")
        db.execute("ALTER TABLE dismissals DROP COLUMN justification")
        db.execute("INSERT INTO dismissals VALUES (1, 'operator', 'LAB:old')")
    initialize(db)
    initialize(db)
    with pytest.raises(ValueError, match="confirmed newer"):
        dismiss(db, "LAB:R1", "Reviewed")
    assert db.execute("SELECT message, justification FROM dismissals").fetchall() == [
        ("LAB:old", None)
    ]


def test_later_preliminary_does_not_authorize_dismissing_a_correction(db):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        with httpx.Client(
            base_url="https://p.invalid", transport=httpx.MockTransport(partner)
        ) as client:
            assert deliver(client, transaction(parse(SAMPLE))) == "sent"
            send = partial(deliver_result, client)
            assert send(result("NEW", "P", minute=55)) == "sent"
            admit(db)
            accept_result(db, parse_result(CORRECTED))
            dispatch_results(db, send)
            with pytest.raises(ValueError, match="confirmed newer"):
                dismiss(db, "LAB:R3", "Reviewed")
            assert result_counts(db) == {"review": 1}


def test_dismiss_command_requires_justification(tmp_path, monkeypatch):
    from admissions.__main__ import main
    from admissions.outbox import NewerObservation

    path = tmp_path / "test.sqlite"
    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        admit(db)
        accept_result(db, parse_result(PRELIMINARY))
        dispatch_results(db, lambda _: NewerObservation("42"))
        command = ["admissions", "--queue", str(path), "--dismiss", "LAB:R1"]
        monkeypatch.setattr("sys.argv", command)
        with pytest.raises(SystemExit) as failure:
            main()
        assert failure.value.code == 2
        assert result_counts(db) == {"review": 1}
        monkeypatch.setattr(
            "sys.argv", [*command, "--justification", "Checked partner"]
        )
        main()
        assert result_counts(db) == {"superseded": 1}
        assert db.execute(
            "SELECT justification,partner_version FROM dismissals"
        ).fetchone() == ("Checked partner", "42")
