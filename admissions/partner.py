"""FHIR delivery without logging clinical content."""

import json
import math
import re
import time
from datetime import UTC
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs

import httpx

from .mapping import Admission, Result, observation, transaction
from .outbox import Outcome, RetryAfter

HEADERS = {"Accept": "application/fhir+json"}
MAX_RETRY_AFTER = 3600


def _post(client: httpx.Client, content: str) -> httpx.Response:
    return client.post(
        "/",
        content=content,
        headers={**HEADERS, "Content-Type": "application/fhir+json"},
    )


def deliver(client: httpx.Client, bundle: dict) -> Outcome:
    try:
        response = _post(client, json.dumps(bundle))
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
        wait = response.headers.get("Retry-After", "").strip()
        if not wait:
            return "retry"
        try:
            if wait.isascii() and wait.isdecimal():
                digits = wait.lstrip("0") or "0"
                if len(digits) > len(str(MAX_RETRY_AFTER)):
                    return RetryAfter(MAX_RETRY_AFTER)
                seconds = int(digits)
            else:
                date = parsedate_to_datetime(wait)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=UTC)
                seconds = math.ceil(date.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            return "retry"
        return RetryAfter(max(0, min(seconds, MAX_RETRY_AFTER)))
    if response.status_code != 200:
        return "review"
    return None


def _search_match(result: dict) -> dict:
    """Only informational and warning outcomes can accompany a single match."""
    matches = []
    for item in result["entry"]:
        if item.get("search", {}).get("mode") != "outcome":
            matches.append(item)
            continue
        outcome = item["resource"]
        issues = outcome["issue"]
        if (
            outcome["resourceType"] != "OperationOutcome"
            or not isinstance(issues, list)
            or not issues
            or any(
                issue["severity"] not in {"information", "warning"} or not issue["code"]
                for issue in issues
            )
        ):
            raise ValueError("Unconfirmed search result")
    (match,) = matches
    return match


def deliver_result(client: httpx.Client, result: Result) -> Outcome:
    """Confirm the admission's records, then write this version of the result."""
    admission = transaction(Admission(result.message, result.patient, result.visit))
    linked = _find_linked(client, admission)
    if not isinstance(linked, tuple):
        return linked
    bundle = observation(result, linked[0]["id"], linked[1]["id"])
    quantity = bundle["entry"][0]["resource"]["valueQuantity"]
    # Send the lab's digits as a JSON number. A float would drop trailing zeros.
    number, quantity["value"] = quantity["value"], "__value__"
    try:
        response = _post(client, json.dumps(bundle).replace('"__value__"', number))
    except httpx.DecodingError:
        return "review"
    except httpx.TransportError:
        return "retry"
    if failure := _failure(response):
        return failure
    try:
        body = response.json()
        (entry,) = body["entry"]
        if (
            body["resourceType"] == "Bundle"
            and body["type"] == "transaction-response"
            and entry["response"]["status"].split()[0] in {"200", "201"}
        ):
            return "sent"
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        pass
    return "review"


def _confirm_link(client: httpx.Client, bundle: dict) -> Outcome:
    linked = _find_linked(client, bundle)
    return "sent" if isinstance(linked, tuple) else linked


def _find_linked(client: httpx.Client, bundle: dict) -> tuple[dict, dict] | Outcome:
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
            result = response.json()
            match = _search_match(result)
            resource = match["resource"]
            system, value = identifier.split("|", 1)
            if not (
                result["resourceType"] == "Bundle"
                and result["type"] == "searchset"
                and result.get("total", 1) == 1
                and not any(
                    link["relation"] == "next" for link in result.get("link", [])
                )
                and match.get("search", {}).get("mode", "match") == "match"
                and resource["resourceType"] == kind
                and re.fullmatch(r"[A-Za-z0-9.-]{1,64}", resource["id"])
                and any(
                    item.get("system") == system and item.get("value") == value
                    for item in resource["identifier"]
                )
            ):
                return "review"
            found.append(resource)
        except (ValueError, TypeError, KeyError, AttributeError):
            return "review"
    patient, encounter = found
    try:
        reference = encounter["subject"]["reference"]
        relative = f"Patient/{patient['id']}"
        absolute = str(client.base_url.join(relative))
        if reference in (relative, absolute):
            return patient, encounter
        return "review"
    except (TypeError, KeyError):
        return "review"
