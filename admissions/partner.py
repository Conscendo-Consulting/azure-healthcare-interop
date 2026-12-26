"""FHIR delivery without logging clinical content."""

from urllib.parse import parse_qs

import httpx

from .outbox import Outcome, RetryAfter

HEADERS = {"Accept": "application/fhir+json"}
MAX_RETRY_AFTER = 3600


def deliver(client: httpx.Client, bundle: dict) -> Outcome:
    try:
        response = client.post(
            "/",
            json=bundle,
            headers={**HEADERS, "Content-Type": "application/fhir+json"},
        )
    except httpx.DecodingError:
        # The partner may have committed before returning an unreadable response.
        return "review"
    except httpx.TransportError:
        return "retry"
    if failure := _failure(response):
        return failure
    try:
        body = response.json()
        entries = body["entry"]
        statuses = [item["response"]["status"].split()[0] for item in entries]
        if not (
            body["resourceType"] == "Bundle"
            and body["type"] == "transaction-response"
            and len(statuses) == len(bundle["entry"])
            and all(status in {"200", "201"} for status in statuses)
        ):
            return "review"
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return "review"
    # A 200 means the encounter already existed and ours was ignored.
    if statuses[1] == "200":
        return _confirm_link(client, bundle)
    return "sent"


def _failure(response: httpx.Response) -> Outcome | None:
    """Classify a response that cannot be read as an answer about the admission."""
    if response.status_code in (401, 403):
        return "blocked"
    if response.status_code in (408, 429) or response.status_code >= 500:
        wait = response.headers.get("Retry-After", "")
        if wait.isdecimal():
            return RetryAfter(min(int(wait), MAX_RETRY_AFTER))
        return "retry"
    if response.status_code != 200:
        return "review"
    return None


def _confirm_link(client: httpx.Client, bundle: dict) -> Outcome:
    """Read both records back and check the encounter belongs to this patient."""
    found = []
    for entry in bundle["entry"]:
        kind = entry["request"]["url"]
        identifier = parse_qs(entry["request"]["ifNoneExist"])["identifier"][0]
        try:
            response = client.get(
                f"/{kind}", params={"identifier": identifier}, headers=HEADERS
            )
        except httpx.DecodingError:
            return "review"
        except httpx.TransportError:
            return "retry"
        if failure := _failure(response):
            return failure
        try:
            (resource,) = [
                item["resource"]
                for item in response.json()["entry"]
                if item["resource"]["resourceType"] == kind
            ]
            found.append(resource)
        except (ValueError, TypeError, KeyError, AttributeError):
            return "review"
    patient, encounter = found
    try:
        linked = encounter["subject"]["reference"].split("/")[-2:]
        return "sent" if linked == ["Patient", patient["id"]] else "review"
    except (TypeError, KeyError, AttributeError):
        return "review"
