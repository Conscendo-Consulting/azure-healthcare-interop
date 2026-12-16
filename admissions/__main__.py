import argparse
import re
import sqlite3
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from azure.identity import AzureCliCredential

from .mapping import parse
from .outbox import Conflict, accept, bind_partner, counts, dispatch, initialize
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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fhir", help="Azure FHIR origin for the synthetic transaction"
    )
    parser.add_argument(
        "--queue", type=Path, help="Dedicated SQLite file required with --fhir"
    )
    args = parser.parse_args()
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
        accept(db, parse(SAMPLE))
        token = AzureCliCredential().get_token(f"{args.fhir}/.default")
        with httpx.Client(
            base_url=args.fhir,
            timeout=15,
            headers={"Authorization": f"Bearer {token.token}"},
        ) as client:
            dispatch(db, partial(deliver, client))
        print("Delivery:", counts(db))
        if counts(db) != {"sent": 1}:
            raise SystemExit("Inspect pending or review items before retrying.")


if __name__ == "__main__":
    main()
