"""Accept the agreed ADT subset and produce a FHIR R4 transaction."""

import re
from dataclasses import dataclass
from urllib.parse import urlencode
from uuid import NAMESPACE_URL, uuid5

import hl7
from fhir.resources.R4B.bundle import Bundle


class InvalidAdmission(ValueError):
    """The sender must correct the event before resubmission."""


@dataclass(frozen=True)
class Admission:
    message: str
    patient: str
    visit: str


def parse(raw: str) -> Admission:
    if not raw.startswith("MSH|^~\\&|") or len(raw) > 65536:
        raise InvalidAdmission("Unexpected envelope")
    try:
        event = hl7.parse(raw)
        if any(len(event.segments(name)) != 1 for name in ("MSH", "PID", "PV1")):
            raise InvalidAdmission("Expected one admission")
        expected = {
            "MSH.3": "ADT",
            "MSH.4": "NORTH",
            "MSH.9.1.1": "ADT",
            "MSH.9.1.2": "A01",
            "MSH.12": "2.5.1",
            "PID.3.1.4": "NORTH",
            "PID.3.1.5": "MR",
            "PV1.2": "I",
        }
        if any(event[key] != value for key, value in expected.items()):
            raise InvalidAdmission("Unsupported admission profile")
        if len(event["PID"][0][3]) != 1:
            raise InvalidAdmission("Ambiguous patient identifier")
        values = [event[key] for key in ("MSH.10", "PID.3.1.1", "PV1.19.1.1")]
        if not all(re.fullmatch(r"[A-Za-z0-9-]{1,48}", value) for value in values):
            raise InvalidAdmission("Missing or invalid identifier")
        return Admission(*values)
    except (IndexError, KeyError, hl7.exceptions.ParseException):
        raise InvalidAdmission("Malformed admission") from None


def transaction(event: Admission) -> dict:
    def entry(kind: str, value: str, **fields: object) -> dict:
        system = f"https://north.example.org/{kind.lower()}"
        identity = f"{system}|{value}"
        return {
            "fullUrl": f"urn:uuid:{uuid5(NAMESPACE_URL, identity)}",
            "resource": {
                "resourceType": kind,
                "identifier": [{"system": system, "value": value}],
                **fields,
            },
            "request": {
                "method": "POST",
                "url": kind,
                "ifNoneExist": urlencode({"identifier": identity}),
            },
        }

    patient = entry("Patient", event.patient)
    encounter = entry(
        "Encounter",
        event.visit,
        **{
            "status": "in-progress",
            "class": {
                "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                "code": "IMP",
            },
            "subject": {"reference": patient["fullUrl"]},
        },
    )
    result = {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [patient, encounter],
    }
    # This subset is shared by R4 and R4B. Validate shape before putting it on the wire.
    Bundle.model_validate(result)
    return result
