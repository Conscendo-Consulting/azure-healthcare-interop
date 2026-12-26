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

from .mapping import parse
from .outbox import (
    Conflict,
    accept,
    bind_partner,
    counts,
    dispatch,
    initialize,
    originals,
    replay,
    report,
    reviewed,
)
from .partner import deliver
from .simulator import Partner

SAMPLE = (
    "MSH|^~\\&|ADT|NORTH|PARTNER|EAST|20261201120000+0000||ADT^A01|M1|P|2.5.1\r"
    "PID|1||P1^^^NORTH^MR\rPV1|1|I|||||||||||||||||V1\r"
)


def simulate(directory: Path) -> None:
    """Lose the first acknowledgement after the partner commits, then restart."""
    path = directory / "queue.sqlite"
    with closing(sqlite3.connect(directory / "partner.sqlite")) as remote:
        partner = Partner(remote)

        def lose_ack(request: httpx.Request) -> httpx.Response:
            if partner(request).status_code != 200:
                raise RuntimeError("Partner rejected synthetic transaction")
            raise httpx.ReadTimeout("Acknowledgement lost")

        with closing(sqlite3.connect(path)) as db:
            initialize(db)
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
        metavar="MESSAGE",
        help="Requeue a reviewed message ID in --queue. Repeat for more",
    )
    requeue.add_argument(
        "--replay-all",
        action="store_true",
        help="Requeue every reviewed item in --queue",
    )
    requeue.add_argument(
        "--report",
        action="store_true",
        help="Print CSV with message IDs, excluding patient and visit IDs",
    )
    requeue.add_argument(
        "--inspect",
        metavar="MESSAGE",
        help="Audit the lookup and print linked messages containing identifiers",
    )
    args = parser.parse_args()
    if args.report or args.inspect:
        if args.fhir or not args.queue or not args.queue.is_file():
            parser.error("Reports need an existing --queue file and no --fhir")
        with closing(sqlite3.connect(args.queue)) as db:
            initialize(db)
            if args.report:
                columns = (
                    "facility,message,state,attempts,received_at,sent_at,age_seconds"
                )
                writer = csv.DictWriter(
                    sys.stdout, columns.split(","), lineterminator="\n"
                )
                writer.writeheader()
                writer.writerows(report(db))
                return
            if not re.fullmatch(r"[A-Za-z0-9-]{1,48}", args.inspect):
                parser.error("Invalid message ID")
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
            print("Queue:", counts(db))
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
        except Conflict as error:
            parser.error(str(error))
        token = AzureCliCredential().get_token(f"{args.fhir}/.default")
        with httpx.Client(
            base_url=args.fhir,
            timeout=15,
            headers={"Authorization": f"Bearer {token.token}"},
        ) as client:
            authorized = dispatch(db, partial(deliver, client))
        summary = counts(db)
        print("Delivery:", summary)
        if not authorized:
            raise SystemExit(
                "Authorization refused. Work stays pending. Check the tenant and role."
            )
        if "pending" in summary or "review" in summary:
            raise SystemExit("Inspect pending or review items before retrying.")


if __name__ == "__main__":
    main()
