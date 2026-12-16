"""FHIR delivery without logging clinical content."""

import httpx

from .outbox import Outcome


def deliver(client: httpx.Client, bundle: dict) -> Outcome:
    try:
        response = client.post(
            "/",
            json=bundle,
            headers={
                "Content-Type": "application/fhir+json",
                "Accept": "application/fhir+json",
            },
        )
    except httpx.DecodingError:
        # The partner may have committed before returning an unreadable response.
        return "review"
    except httpx.TransportError:
        return "retry"
    if response.status_code in (408, 429) or response.status_code >= 500:
        return "retry"
    if response.status_code != 200:
        return "review"
    try:
        body = response.json()
        entries = body["entry"]
        if (
            body["resourceType"] == "Bundle"
            and body["type"] == "transaction-response"
            and len(entries) == len(bundle["entry"])
            and all(
                item["response"]["status"].split()[0] in {"200", "201"}
                for item in entries
            )
        ):
            return "sent"
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        pass
    return "review"
