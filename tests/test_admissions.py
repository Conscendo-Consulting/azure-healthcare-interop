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
    for _ in range(3):
        dispatch(db, lambda _: "retry")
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
