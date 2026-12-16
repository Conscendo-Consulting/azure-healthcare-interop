import argparse
import re
import sqlite3
from contextlib import closing
from functools import partial

import httpx
from azure.identity import AzureCliCredential

from .mapping import parse
from .outbox import accept, counts, dispatch, initialize
from .partner import deliver

SAMPLE = (
    "MSH|^~\\&|ADT|NORTH|PARTNER|EAST|20261201120000+0000||ADT^A01|M1|P|2.5.1\r"
    "PID|1||P1^^^NORTH^MR\rPV1|1|I|||||||||||||||||V1\r"
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fhir", help="Azure FHIR service URL for one synthetic transaction"
    )
    args = parser.parse_args()
    with closing(sqlite3.connect(":memory:")) as db:
        initialize(db)
        event = parse(SAMPLE)
        accept(db, event)
        print("Duplicate accepted as new:", accept(db, event))
        dispatch(db, lambda _: "retry")
        print("During outage:", counts(db))
        if args.fhir:
            if not re.fullmatch(
                r"https://[a-z0-9-]+\.fhir\.azurehealthcareapis\.com", args.fhir
            ):
                parser.error(
                    "Expected a public Azure FHIR service origin without a trailing slash"
                )
            token = AzureCliCredential().get_token(f"{args.fhir}/.default")
            with httpx.Client(
                base_url=args.fhir,
                timeout=15,
                headers={"Authorization": f"Bearer {token.token}"},
            ) as client:
                dispatch(db, partial(deliver, client))
        else:
            dispatch(db, lambda _: "sent")
        print("After recovery:", counts(db))
        if counts(db) != {"sent": 1}:
            raise SystemExit(
                "Check authorization or reconcile the transaction before retry."
            )


if __name__ == "__main__":
    main()
