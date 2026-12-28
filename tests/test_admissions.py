import sqlite3
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from admissions.__main__ import SAMPLE
from admissions.mapping import Admission, InvalidAdmission, parse, transaction
from admissions.outbox import (
    MAX_ATTEMPTS,
    MAX_WAIT,
    Conflict,
    accept,
    counts,
    dispatch,
    initialize,
    replay,
)
from admissions.partner import deliver
from admissions.simulator import Partner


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

    def requests(message):
        entries = transaction(parse(SAMPLE.replace("M1", message)))["entry"]
        return [(item["fullUrl"], item["request"]) for item in entries]

    assert requests("M1") == requests("M2")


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


def test_manual_replay_after_retries_are_exhausted(db):
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    for attempt in range(MAX_ATTEMPTS):
        assert counts(db) == {"pending": 1}
        dispatch(db, lambda _: "retry", now=start + attempt * MAX_WAIT)
    assert counts(db) == {"review": 1}
    dispatch(db, lambda _: pytest.fail("No automatic replay"))
    replay(db, "ADT:M1")
    dispatch(db, lambda _: "sent")
    with pytest.raises(ValueError):
        replay(db, "ADT:M1")


@pytest.mark.parametrize(
    "status,outcome",
    [(401, "blocked"), (429, "retry"), (503, "retry"), (200, "review")],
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


def through(queue, handler, now):
    with httpx.Client(
        base_url="https://partner.invalid", transport=httpx.MockTransport(handler)
    ) as client:
        return dispatch(queue, lambda bundle: deliver(client, bundle), now=now)


def state(queue):
    return queue.execute(
        "SELECT state, attempts, eligible_at FROM admissions WHERE message='M1'"
    ).fetchone()


def test_partner_outage_does_not_flood_manual_review(db):
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]

    def down(request):
        raise httpx.ConnectError("partner offline")

    for tick in range(3600):
        through(db, down, start + tick)
    assert counts(db) == {"pending": 1}
    assert state(db)[1] < 30  # Waits grow instead of hammering the partner.
    with closing(sqlite3.connect(":memory:")) as remote:
        through(db, Partner(remote), start + 3600 + 300)
    assert counts(db) == {"sent": 1}


@pytest.mark.parametrize(
    "header,wait", [("120", 120), ("999999", 3600), ("soon", 1), ("-5", 1)]
)
def test_partner_retry_after_is_honored_within_a_cap(db, header, wait):
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    through(db, lambda _: httpx.Response(429, headers={"Retry-After": header}), start)
    assert state(db) == ("pending", 1, start + wait)


@pytest.mark.parametrize("status", [401, 403])
def test_authorization_failure_stops_the_pass_and_keeps_work(db, status):
    accept(db, Admission("M2", "P1", "V2"))
    calls = []

    def refuse(request):
        calls.append(request)
        return httpx.Response(status)

    start = db.execute("SELECT MAX(received_at) FROM admissions").fetchone()[0]
    assert through(db, refuse, start) is False
    assert len(calls) == 1
    assert counts(db) == {"pending": 2}
    assert state(db)[1] == 0


@pytest.mark.parametrize("owner,expected", [("P1", "sent"), ("someone-else", "review")])
def test_existing_encounter_must_belong_to_the_same_patient(db, owner, expected):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        with remote:
            remote.execute(
                "INSERT INTO encounters VALUES (?, ?)",
                (
                    "https://north.example.org/encounter|V1",
                    f"https://north.example.org/patient|{owner}",
                ),
            )
        through(db, partner, 2_000_000_000)
    assert counts(db) == {expected: 1}


@pytest.mark.parametrize(
    "reply,expected",
    [
        (httpx.Response(503), "pending"),
        (httpx.Response(200, json={}), "review"),
        (httpx.Response(200, json={"entry": []}), "review"),
    ],
)
def test_unverified_existing_encounter_is_never_marked_sent(db, reply, expected):
    def partner(request):
        if request.method == "GET":
            return reply
        return httpx.Response(
            200,
            json={
                "resourceType": "Bundle",
                "type": "transaction-response",
                "entry": [
                    {"response": {"status": "200 OK"}},
                    {"response": {"status": "200 OK"}},
                ],
            },
        )

    through(db, partner, 2_000_000_000)
    assert counts(db) == {expected: 1}


def test_reviewed_items_can_be_requeued_from_the_command_line(
    tmp_path, monkeypatch, capsys
):
    from admissions.__main__ import main

    path = tmp_path / "queue.sqlite"
    with closing(sqlite3.connect(path)) as queue:
        initialize(queue)
        for number in (1, 2, 3):
            accept(queue, Admission(f"M{number}", "P1", f"V{number}"), now=1)
        dispatch(queue, lambda _: "review", now=1)

    def run(*arguments):
        monkeypatch.setattr(
            "sys.argv", ["admissions", "--queue", str(path), *arguments]
        )
        main()

    run("--replay", "ADT:M2")
    assert "{'pending': 1, 'review': 2}" in capsys.readouterr().out
    run("--replay-all")
    assert "{'pending': 3}" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        run("--replay", "ADT:missing")


@pytest.mark.parametrize(
    "case,expected",
    [
        ("same origin", "sent"),
        ("different origin", "review"),
        ("different base path", "review"),
        ("multiple matches", "review"),
        ("next page", "review"),
        ("wrong patient identifier", "review"),
        ("wrong encounter identifier", "review"),
        ("wrong bundle type", "review"),
    ],
)
def test_readback_requires_one_verified_match_per_search(db, case, expected):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        event = transaction(parse(SAMPLE))
        partner(httpx.Request("POST", "https://partner.invalid/", json=event))

        def respond(request):
            reply = partner(request)
            if request.method == "POST":
                return reply
            body = reply.json()
            resource = body["entry"][0]["resource"]
            kind = resource["resourceType"]
            if case == f"wrong {kind.lower()} identifier":
                resource["identifier"] = [{"system": "other", "value": "P1"}]
            if kind == "Encounter":
                prefix = {
                    "same origin": "https://partner.invalid/",
                    "different origin": "https://other.invalid/",
                    "different base path": "https://partner.invalid/other/",
                }.get(case, "")
                subject = resource["subject"]
                subject["reference"] = prefix + subject["reference"]
                if case == "multiple matches":
                    body["total"] = 2
                if case == "next page":
                    body["link"] = [
                        {"relation": "next", "url": "https://partner.invalid/next"}
                    ]
                if case == "wrong bundle type":
                    body["type"] = "collection"
            return httpx.Response(200, json=body)

        through(db, respond, 2_000_000_000)
        assert counts(db) == {expected: 1}


def test_retry_after_http_date(db, monkeypatch):
    monkeypatch.setattr("time.time", lambda: 0.25)
    headers = {"Retry-After": "Thu, 01 Jan 1970 00:02:00 GMT"}
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    through(db, lambda _: httpx.Response(503, headers=headers), start)
    assert state(db) == ("pending", 1, start + 120)


def test_cli_accepts_multiple_sent_items(tmp_path, monkeypatch):
    from admissions import __main__ as cli
    from admissions.outbox import bind_partner

    path = tmp_path / "queue.sqlite"
    origin = "https://demo.fhir.azurehealthcareapis.com"
    with closing(sqlite3.connect(path)) as queue:
        initialize(queue)
        bind_partner(queue, origin)
        accept(queue, Admission("M2", "P1", "V2"))
    monkeypatch.setattr(
        "sys.argv", ["admissions", "--queue", str(path), "--fhir", origin]
    )
    monkeypatch.setattr(
        cli.AzureCliCredential,
        "get_token",
        lambda *_: SimpleNamespace(token="synthetic"),
    )
    client = httpx.Client(
        base_url=origin, transport=httpx.MockTransport(lambda _: httpx.Response(500))
    )
    monkeypatch.setattr(cli.httpx, "Client", lambda **_: client)
    monkeypatch.setattr(cli, "deliver", lambda *_: "sent")
    monkeypatch.setattr(cli, "deliver_result", lambda *_: "sent")
    cli.main()
    with closing(sqlite3.connect(path)) as queue:
        assert counts(queue) == {"sent": 2}


@pytest.mark.parametrize("jitter", [0, 5])
def test_capped_retries_spread_out_without_shortening_partner_wait(
    db, monkeypatch, jitter
):
    from admissions.outbox import RetryAfter

    monkeypatch.setattr("random.randint", lambda low, high: jitter)
    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    db.execute("UPDATE admissions SET attempts=10")
    dispatch(db, lambda _: "retry", now=start)
    assert state(db)[2] == start + MAX_WAIT - jitter
    dispatch(db, lambda _: RetryAfter(600), now=start + MAX_WAIT)
    assert state(db)[2] == start + MAX_WAIT + 600


def stored(queue, table):
    return queue.execute(f"SELECT message, raw FROM {table} ORDER BY rowid").fetchall()


def test_original_event_is_kept_exactly_as_received(db):
    assert stored(db, "events") == [("M1", SAMPLE)]


def test_retransmission_with_a_new_timestamp_is_still_a_duplicate(db):
    resent = SAMPLE.replace("20261201120000", "20261201130000")
    assert not accept(db, parse(resent))
    assert stored(db, "events") == [("M1", SAMPLE)]
    assert stored(db, "conflicts") == []


@pytest.mark.parametrize(
    "old,new",
    [
        ("PID|1||P1^^^NORTH^MR", "PID|1||P1^^^NORTH^MR||DOE^SAM"),
        ("V1\r", "V2\r"),
        ("M1|P|2.5.1\rPID|1||P1", "M2|P|2.5.1\rPID|1||P2"),
    ],
)
def test_conflict_is_saved_for_review_and_original_is_untouched(db, old, new):
    changed = SAMPLE.replace(old, new)
    for _ in range(2):  # A repeated conflict is recorded once.
        with pytest.raises(Conflict):
            accept(db, parse(changed))
    assert stored(db, "conflicts") == [(parse(changed).message, changed)]
    assert stored(db, "events") == [("M1", SAMPLE)]
    assert counts(db) == {"pending": 1}


def test_queue_without_stored_events_still_recognizes_retries(db):
    with db:
        db.execute("DELETE FROM events")
    assert not accept(db, parse(SAMPLE))


def test_fhir_resources_point_back_to_the_source_message():
    for entry in transaction(parse(SAMPLE))["entry"]:
        source = entry["resource"]["meta"]["source"]
        assert source == "https://north.example.org/message#M1"


def test_report_matches_every_admission_to_an_outcome(db):
    from admissions.outbox import report

    start = db.execute("SELECT received_at FROM admissions").fetchone()[0]
    accept(db, Admission("M2", "P1", "V2"), now=start + 5)
    dispatch(db, lambda _: "sent", limit=1, now=start + 10)
    with pytest.raises(Conflict):
        accept(db, parse(SAMPLE.replace("V1\r", "V9\r")), now=start + 20)
    rows = report(db, now=start + 65)
    assert [(r["message"], r["state"], r["age_seconds"]) for r in rows] == [
        ("M1", "sent", None),
        ("M2", "pending", 60),
        ("M1", "conflict", 45),
    ]
    assert not any({"patient", "visit", "raw"} & set(r) for r in rows)


def test_report_and_inspect_from_the_command_line(tmp_path, monkeypatch, capsys):
    from admissions.__main__ import main

    path = tmp_path / "queue.sqlite"
    with closing(sqlite3.connect(path)) as queue:
        initialize(queue)
        accept(queue, parse(SAMPLE))
        with pytest.raises(Conflict):
            accept(queue, parse(SAMPLE.replace("V1\r", "V9\r")))

    def run(*arguments):
        monkeypatch.setattr(
            "sys.argv", ["admissions", "--queue", str(path), *arguments]
        )
        main()
        return capsys.readouterr().out

    out = run("--report")
    assert out.splitlines()[0].startswith("facility,message,state,attempts")
    assert "NORTH,M1,pending" in out and "NORTH,M1,conflict" in out
    assert "P1" not in out and "V9" not in out
    out = run("--inspect", "ADT:M1")
    assert "Received" in out and "Conflicting" in out and "V9" in out
    with pytest.raises(SystemExit):
        run("--inspect", "ADT:missing")


@pytest.mark.parametrize(
    "severities,expected",
    [
        (["warning"], "sent"),
        (["information"], "sent"),
        (["warning", "error"], "review"),
        (["fatal"], "review"),
        ([], "review"),
        (["unknown"], "review"),
    ],
)
def test_search_outcome_must_be_nonblocking(db, severities, expected):
    with closing(sqlite3.connect(":memory:")) as remote:
        partner = Partner(remote)
        event = transaction(parse(SAMPLE))
        partner(httpx.Request("POST", "https://partner.invalid/", json=event))

        def with_warning(request):
            reply = partner(request)
            if request.method == "POST":
                return reply
            body = reply.json()
            body["entry"].append(
                {
                    "resource": {
                        "resourceType": "OperationOutcome",
                        "issue": [
                            {"severity": level, "code": "processing"}
                            for level in severities
                        ],
                    },
                    "search": {"mode": "outcome"},
                }
            )
            return httpx.Response(200, json=body)

        through(db, with_warning, 2_000_000_000)
    assert counts(db) == {expected: 1}


def test_rejected_id_stays_reserved_after_restart(tmp_path):
    path = tmp_path / "queue.sqlite"
    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        accept(db, parse(SAMPLE))
        with pytest.raises(Conflict):
            accept(db, parse(SAMPLE.replace("M1", "M2").replace("P1", "P2")))
    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        corrected = SAMPLE.replace("V1\r", "V2\r")
        with pytest.raises(Conflict):
            accept(db, parse(corrected.replace("M1", "M2")))
        assert accept(db, parse(corrected.replace("M1", "M3")))
        assert not accept(db, parse(SAMPLE))
        assert counts(db) == {"pending": 2}


def test_inspection_links_visit_owner_and_audits_lookups(tmp_path, monkeypatch, capsys):
    from admissions.__main__ import main

    path = tmp_path / "queue.sqlite"
    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        accept(db, parse(SAMPLE))
        with pytest.raises(Conflict):
            accept(db, parse(SAMPLE.replace("M1", "M2").replace("P1", "P2")))

    def inspect(message):
        monkeypatch.setattr(
            "sys.argv", ["admissions", "--queue", str(path), "--inspect", message]
        )
        main()

    inspect("ADT:M2")
    printed = capsys.readouterr().out
    assert "|M1|" in printed and "|M2|" in printed
    with pytest.raises(SystemExit):
        inspect("ADT:missing")
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute(
            "SELECT message, records, actor, inspected_at FROM inspections ORDER BY rowid"
        ).fetchall()
        assert [(m, n) for m, n, _, _ in rows] == [("ADT:M2", 2), ("ADT:missing", 0)]
        assert all(actor and stamp > 0 for _, _, actor, stamp in rows)
        db.execute(
            "CREATE TRIGGER refuse BEFORE INSERT ON inspections BEGIN SELECT RAISE(ABORT,'audit unavailable'); END"
        )
    with pytest.raises(SystemExit):
        inspect("ADT:M2")
    assert capsys.readouterr().out == ""


def test_quarantine_without_raw_content_still_reserves_id(db):
    with pytest.raises(Conflict):
        accept(db, Admission("M2", "P2", "V1"))
    with pytest.raises(Conflict):
        accept(db, Admission("M2", "P2", "V2"))


def test_inspect_marks_unavailable_legacy_original(db):
    from admissions.outbox import originals

    with db:
        db.execute("DELETE FROM events")
    with pytest.raises(Conflict):
        accept(db, parse(SAMPLE.replace("M1", "M2").replace("P1", "P2")))
    first, second = originals(db, "ADT:M2")
    assert first == ("Received M1", "[Original unavailable]")
    assert second[0] == "Conflicting" and "|M2|" in second[1]


def test_same_id_conflict_preserves_exact_retransmissions(db):
    changed = SAMPLE.replace("P1", "P2")
    with pytest.raises(Conflict):
        accept(db, parse(changed))
    assert not accept(db, parse(SAMPLE))
    assert counts(db) == {"pending": 1}


def test_inspect_shows_control_characters_as_text(tmp_path, monkeypatch, capsys):
    from admissions.__main__ import main

    path = tmp_path / "queue.sqlite"
    hostile = "DOE\x1b]0;owned\x07\nReceived M9\u202e^JOSÉ"
    raw = SAMPLE.replace("PID|1||P1^^^NORTH^MR", f"PID|1||P1^^^NORTH^MR||{hostile}")
    with closing(sqlite3.connect(path)) as db:
        initialize(db)
        accept(db, parse(raw))
    monkeypatch.setattr(
        "sys.argv", ["admissions", "--queue", str(path), "--inspect", "ADT:M1"]
    )
    main()
    out = capsys.readouterr().out
    assert all(char == "\n" or char.isprintable() for char in out)
    assert r"DOE\x1b]0;owned\x07\nReceived M9\u202e^JOSÉ" in out
    assert "\nPV1|" in out
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT raw FROM events").fetchone() == (raw,)
