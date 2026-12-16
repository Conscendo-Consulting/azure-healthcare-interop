import sqlite3
from contextlib import closing
from urllib.parse import parse_qs

import httpx
import pytest

from admissions.__main__ import SAMPLE
from admissions.mapping import Admission, InvalidAdmission, parse, transaction
from admissions.outbox import Conflict, accept, counts, dispatch, initialize, replay
from admissions.partner import deliver


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        initialize(connection)
        accept(connection, parse(SAMPLE))
        yield connection


@pytest.mark.parametrize(
    "old,new",
    [
        ("A01", "A03"),
        ("NORTH", "OTHER"),
        ("V1\r", "\r"),
        ("|I|", "|O|"),
        ("P1^^^NORTH^MR", "P1^^^NORTH^MR~P2^^^NORTH^MR"),
        ("2.5.1", "2.3"),
        ("M1", "a b"),
        ("PID", "ZID"),
    ],
)
def test_rejects_out_of_profile(old, new):
    with pytest.raises(InvalidAdmission):
        parse(SAMPLE.replace(old, new))


def test_fhir_reference_resolves_inside_transaction():
    event = parse(SAMPLE)
    assert event == Admission("M1", "P1", "V1")
    patient, visit = transaction(event)["entry"]
    assert visit["resource"]["subject"]["reference"] == patient["fullUrl"]
    assert visit["resource"]["class"]["code"] == "IMP"
    assert parse_qs(visit["request"]["ifNoneExist"]) == {
        "identifier": ["https://north.example.org/encounter|V1"]
    }
    assert transaction(event) == transaction(parse(SAMPLE.replace("M1", "M2")))


def test_conflicting_identifiers_never_replace_original(db):
    assert not accept(db, parse(SAMPLE))
    for event in (Admission("M1", "P1", "V2"), Admission("M2", "P2", "V1")):
        with pytest.raises(Conflict):
            accept(db, event)
    assert counts(db) == {"pending": 1}


def test_restart_after_lost_acknowledgement(tmp_path):
    path = tmp_path / "outbox.sqlite"
    sent = []

    def lose_response(bundle):
        sent.append(bundle)
        raise RuntimeError("process interrupted")

    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        accept(db, parse(SAMPLE))
        with pytest.raises(RuntimeError):
            dispatch(db, lose_response)
    with closing(sqlite3.connect(path)) as db:

        def recover(bundle):
            assert sent == [bundle]
            return "sent"

        dispatch(db, recover)
        assert counts(db) == {"sent": 1}


def test_manual_replay_after_three_failures(db):
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    for offset in (0, 1, 3):
        dispatch(db, lambda _: "retry", now=start + offset)
    assert counts(db) == {"review": 1}
    dispatch(db, lambda _: pytest.fail("No automatic replay"))
    replay(db, "M1")
    dispatch(db, lambda _: "sent")
    with pytest.raises(ValueError):
        replay(db, "M1")


@pytest.mark.parametrize(
    "status,outcome", [(401, "review"), (429, "retry"), (503, "retry"), (200, "review")]
)
def test_http_failure_or_incomplete_response(status, outcome):
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json={}))
    with httpx.Client(
        transport=transport, base_url="https://partner.example.org"
    ) as client:
        assert deliver(client, transaction(parse(SAMPLE))) == outcome


def test_partner_must_confirm_both_entries():
    def partner(request):
        assert request.headers["content-type"] == "application/fhir+json"
        return httpx.Response(
            200,
            json={
                "resourceType": "Bundle",
                "type": "transaction-response",
                "entry": [
                    {"response": {"status": "200 OK"}},
                    {"response": {"status": "201 Created"}},
                ],
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(partner), base_url="https://partner.example.org"
    ) as client:
        assert deliver(client, transaction(parse(SAMPLE))) == "sent"


@pytest.mark.parametrize(
    "visit", ["V1^^^SOUTH", "V1~V2", "V1^^^NORTH&OTHER", "V1^^^NORTH~V2"]
)
def test_ambiguous_visit_cannot_share_an_encounter(visit):
    with pytest.raises(InvalidAdmission):
        parse(SAMPLE.replace("V1\r", visit + "\r"))


def test_explicit_local_authority_matches_unqualified_visit():
    assert parse(SAMPLE.replace("V1\r", "V1^^^NORTH\r")) == parse(SAMPLE)


def test_retry_makes_progress_under_continuous_arrivals(db):
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    dispatch(db, lambda _: "retry", now=start)
    dispatch(db, lambda _: pytest.fail("Too early"), now=start)
    for i in range(10):
        accept(db, Admission(f"new{i}", "P1", f"visit{i}"), now=start + i)
        dispatch(db, lambda _: "sent", limit=1, now=start + i)
    assert db.execute("SELECT state FROM admissions WHERE message='M1'").fetchone() == (
        "sent",
    )


def test_partner_commit_survives_lost_response(tmp_path):
    from admissions.__main__ import simulate

    simulate(tmp_path)
    with closing(sqlite3.connect(tmp_path / "partner.sqlite")) as remote:
        assert remote.execute("SELECT COUNT(*) FROM patients").fetchone() == (1,)
        assert remote.execute("SELECT COUNT(*) FROM encounters").fetchone() == (1,)
    with closing(sqlite3.connect(tmp_path / "queue.sqlite")) as db:
        assert db.execute(
            "SELECT attempts,received_at,sent_at FROM admissions"
        ).fetchone() == (2, 100, 101)


def test_upgrade_preserves_pending_work():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE admissions(message TEXT PRIMARY KEY, patient TEXT, visit TEXT, attempts INTEGER, state TEXT)"
        )
        with db:
            db.execute("INSERT INTO admissions VALUES ('M1','P1','V1',1,'pending')")
        initialize(db)
        initialize(db)
        dispatch(db, lambda _: "sent")
        assert counts(db) == {"sent": 1}


@pytest.mark.parametrize(
    "old,new",
    [
        ("M1", "M1~M2"),
        ("M1", "M1^M2"),
        ("NORTH^MR", "NORTH&1.2.3&ISO^MR"),
        ("|NORTH|", "|NORTH&OTHER|"),
    ],
)
def test_identifiers_are_validated_before_normalization(old, new):
    with pytest.raises(InvalidAdmission):
        parse(SAMPLE.replace(old, new))


def test_existing_queue_cannot_be_redirected(db):
    from admissions.outbox import bind_partner

    with pytest.raises(Conflict):
        bind_partner(db, "partner-a")
    with closing(sqlite3.connect(":memory:")) as empty:
        initialize(empty)
        bind_partner(empty, "partner-a")
        bind_partner(empty, "partner-a")
        with pytest.raises(Conflict):
            bind_partner(empty, "partner-b")


@pytest.mark.parametrize("mode", ["T", "D", "", "P^T", "P~T"])
def test_nonproduction_messages_cannot_claim_a_control_id(mode):
    with closing(sqlite3.connect(":memory:")) as queue:
        initialize(queue)
        with pytest.raises(InvalidAdmission):
            accept(queue, parse(SAMPLE.replace("|P|2.5.1", f"|{mode}|2.5.1")))
        assert accept(queue, parse(SAMPLE))


def test_corrupt_acknowledgement_does_not_block_later_work(tmp_path):
    from admissions.simulator import Partner

    path = tmp_path / "queue.sqlite"
    with (
        closing(sqlite3.connect(path)) as queue,
        closing(sqlite3.connect(":memory:")) as remote,
    ):
        initialize(queue)
        accept(queue, parse(SAMPLE), now=1)
        accept(queue, Admission("M2", "P1", "V2"), now=2)
        partner = Partner(remote)

        def respond(request):
            response = partner(request)
            if remote.execute("SELECT COUNT(*) FROM encounters").fetchone()[0] == 1:
                return httpx.Response(
                    200, headers={"Content-Encoding": "gzip"}, content=b"broken"
                )
            return response

        with httpx.Client(
            base_url="https://partner.invalid", transport=httpx.MockTransport(respond)
        ) as client:
            dispatch(queue, lambda bundle: deliver(client, bundle), now=3)
    with closing(sqlite3.connect(path)) as queue:
        assert queue.execute(
            "SELECT message, state, attempts FROM admissions ORDER BY message"
        ).fetchall() == [("M1", "review", 1), ("M2", "sent", 1)]
