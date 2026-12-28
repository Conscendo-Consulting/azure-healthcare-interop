import argparse
import csv
import re
import sqlite3
import sys
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from azure.identity import AzureCliCredential

from .mapping import STATUSES, parse, parse_result
from .outbox import (
    Conflict,
    accept,
    bind_partner,
    counts,
    dismiss,
    dispatch,
    initialize,
    oldest_waiting,
    originals,
    replay,
    report,
    reviewed,
)
from .partner import deliver, deliver_result
from .results import accept_result, dispatch_results, result_counts
from .simulator import Partner

SAMPLE = (
    "MSH|^~\\&|ADT|NORTH|PARTNER|EAST|20261201120000+0000||ADT^A01|M1|P|2.5.1\r"
    "PID|1||P1^^^NORTH^MR\rPV1|1|I|||||||||||||||||V1\r"
)


def sample_result(message: str, status: str, value: str, minute: int) -> str:
    return (
        f"MSH|^~\\&|LAB|NORTH|PARTNER|EAST|20261201120000+0000||ORU^R01|{message}|P|2.5.1\r"
        "PID|1||P1^^^NORTH^MR\rPV1|1|I|||||||||||||||||V1\r"
        f"OBR|1||O1|2823-3^Potassium^LN||||||||||||||||||20261201{12:02d}{minute:02d}00+0000\r"
        f"OBX|1|NM|2823-3^Potassium^LN||{value}|mmol/L|||||{status}\r"
    )


PRELIMINARY = sample_result("R1", "P", "5.9", 5)
LATER_RESULTS = (
    sample_result("R2", "F", "5.8", 20),
    sample_result("R3", "C", "4.10", 45),
)
RESULT_ID = "https://north.example.org/result|O1-2823-3"


def simulate(directory: Path) -> None:
    """Lose the first acknowledgement after the partner commits, then restart.

    A lab result arrives before all this and waits for the admission.
    """
    path = directory / "queue.sqlite"
    with closing(sqlite3.connect(directory / "partner.sqlite")) as remote:
        partner = Partner(remote)

        def lose_ack(request: httpx.Request) -> httpx.Response:
            if partner(request).status_code != 200:
                raise RuntimeError("Partner rejected synthetic transaction")
            raise httpx.ReadTimeout("Acknowledgement lost")

        with closing(sqlite3.connect(path)) as db:
            initialize(db)
            accept_result(db, parse_result(PRELIMINARY), now=99)
            print("Result before its admission:", report(db, now=99)[0]["state"])
            event = parse(SAMPLE)
            accept(db, event, now=100)
            print("Duplicate accepted as new:", accept(db, event, now=100))
            with httpx.Client(
                base_url="https://partner.invalid",
                transport=httpx.MockTransport(lose_ack),
            ) as client:
                dispatch(db, partial(deliver, client), now=100)
            print("After lost acknowledgement:", counts(db))
        with (
            closing(sqlite3.connect(path)) as db,
            httpx.Client(
                base_url="https://partner.invalid",
                transport=httpx.MockTransport(partner),
            ) as client,
        ):
            dispatch(db, partial(deliver, client), now=101)
            print("After restart:", counts(db))
            linked = remote.execute(
                "SELECT COUNT(*) FROM encounters e JOIN patients p ON p.id=e.patient"
            ).fetchone()[0]
            print("Linked encounters:", linked)
            if counts(db) != {"sent": 1} or linked != 1:
                raise SystemExit("Reconciliation failed")
            for raw in LATER_RESULTS:
                accept_result(db, parse_result(raw), now=102)
            dispatch_results(db, partial(deliver_result, client), now=102)
            repeat = accept_result(db, parse_result(PRELIMINARY), now=103)
            print("Replayed preliminary accepted as new:", repeat is not None)
            dispatch_results(db, partial(deliver_result, client), now=103)
            versions = partner.history(RESULT_ID)
            print("Result versions:", ", ".join(v["status"] for v in versions))
            current = versions[-1]["valueQuantity"]
            print("Chart shows:", current["value"], current["unit"])
            expected = [STATUSES[code] for code in "PFC"]
            if [v["status"] for v in versions] != expected:
                raise SystemExit("Result history failed")


def _visible(segment: str) -> str:
    """Show control characters as text so a message cannot drive the terminal."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode()
        for char in segment
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fhir", help="Azure FHIR origin for the synthetic transaction"
    )
    parser.add_argument(
        "--queue", type=Path, help="Dedicated SQLite file required with --fhir"
    )
    requeue = parser.add_mutually_exclusive_group()
    requeue.add_argument(
        "--replay",
        action="append",
        metavar="FEED:MESSAGE",
        help="Requeue a reviewed message ID in --queue. Repeat for more",
    )
    requeue.add_argument(
        "--replay-all",
        action="store_true",
        help="Requeue every reviewed item in --queue",
    )
    requeue.add_argument(
        "--dismiss",
        metavar="LAB:MESSAGE",
        help="Close a confirmed stale lab result with --justification",
    )
    requeue.add_argument(
        "--report",
        action="store_true",
        help="Print CSV with message IDs, excluding patient and visit IDs",
    )
    requeue.add_argument(
        "--inspect",
        metavar="FEED:MESSAGE",
        help="Audit the lookup and print linked messages containing identifiers",
    )
    parser.add_argument(
        "--justification",
        help="Non-sensitive reason for dismissal, up to 240 characters",
    )
    args = parser.parse_args()
    if (args.dismiss is None) != (args.justification is None) or args.dismiss == "":
        parser.error("Use --dismiss LAB:MESSAGE and --justification together")
    if args.report or args.inspect:
        if args.fhir or not args.queue or not args.queue.is_file():
            parser.error("Reports need an existing --queue file and no --fhir")
        with closing(sqlite3.connect(args.queue)) as db:
            initialize(db)
            if args.report:
                columns = (
                    "facility,message,state,attempts,received_at,sent_at,age_seconds,"
                    "feed,reason"
                )
                writer = csv.DictWriter(
                    sys.stdout, columns.split(","), lineterminator="\n"
                )
                writer.writeheader()
                rows = report(db)
                writer.writerows(rows)
                # Kept off stdout so the CSV stays a CSV.
                if oldest := oldest_waiting(rows):
                    print(
                        f"Oldest unfinished: {oldest['feed']} {oldest['message']}, "
                        f"{oldest['state']} for {oldest['age_seconds']} seconds",
                        file=sys.stderr,
                    )
                return
            if not re.fullmatch(r"(ADT|LAB):[A-Za-z0-9-]{1,48}", args.inspect):
                parser.error("Expected ADT:message or LAB:message")
            try:
                found = originals(db, args.inspect)
            except (OSError, sqlite3.Error):
                parser.error("Cannot complete audited inspection")
            if not found:
                parser.error("No stored message with that ID")
            for label, raw in found:
                print(label)
                print(*map(_visible, raw.split("\r")), sep="\n")
        return
    if args.dismiss:
        if args.fhir or not args.queue or not args.queue.is_file():
            parser.error("Dismiss needs an existing --queue file and no --fhir")
        with closing(sqlite3.connect(args.queue)) as db:
            initialize(db)
            try:
                dismiss(db, args.dismiss, args.justification)
            except ValueError as error:
                parser.error(f"{args.dismiss}: {error}")
            print("Results:", result_counts(db))
        return
    if args.replay or args.replay_all:
        if args.fhir or not args.queue or not args.queue.is_file():
            parser.error("Replay needs an existing --queue file and no --fhir")
        with closing(sqlite3.connect(args.queue)) as db:
            initialize(db)
            for message in args.replay or reviewed(db):
                try:
                    replay(db, message)
                except ValueError as error:
                    parser.error(f"{message}: {error}")
            print("Admissions:", counts(db))
            print("Results:", result_counts(db))
        return
    if not args.fhir and not args.queue:
        with TemporaryDirectory() as folder:
            simulate(Path(folder))
        return
    if not args.queue or not re.fullmatch(
        r"https://[a-z0-9-]+\.fhir\.azurehealthcareapis\.com", args.fhir or ""
    ):
        parser.error(
            "Provide --queue and a public Azure --fhir origin without a trailing slash"
        )
    with closing(sqlite3.connect(args.queue)) as db:
        initialize(db)
        try:
            bind_partner(db, args.fhir)
        except Conflict as error:
            parser.error(str(error))
        try:
            accept(db, parse(SAMPLE))
            for raw in (PRELIMINARY, *LATER_RESULTS):
                accept_result(db, parse_result(raw))
        except Conflict as error:
            parser.error(str(error))
        token = AzureCliCredential().get_token(f"{args.fhir}/.default")
        with httpx.Client(
            base_url=args.fhir,
            timeout=15,
            headers={"Authorization": f"Bearer {token.token}"},
        ) as client:
            authorized = dispatch(db, partial(deliver, client)) and dispatch_results(
                db, partial(deliver_result, client)
            )
        summary, results = counts(db), result_counts(db)
        print("Admissions:", summary)
        print("Results:", results)
        if not authorized:
            raise SystemExit(
                "Authorization refused. Work stays pending. Check the tenant and role."
            )
        if {"pending", "review"} & (summary.keys() | results.keys()):
            raise SystemExit("Inspect pending or review items before retrying.")


if __name__ == "__main__":
    main()
