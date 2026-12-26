"""Accept the agreed ADT subset and produce a FHIR R4 transaction."""

import re
from dataclasses import dataclass, field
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
    # The message as received. Excluded from equality and never logged.
    raw: str = field(default="", compare=False, repr=False)


def parse(raw: str) -> Admission:
    if not raw.startswith("MSH|^~\\&|") or len(raw) > 65536:
        raise InvalidAdmission("Unexpected envelope")
    try:
        event = hl7.parse(raw)
        if any(len(event.segments(name)) != 1 for name in ("MSH", "PID", "PV1")):
            raise InvalidAdmission("Expected one admission")
        header = event["MSH"][0]
        if (
            str(header[3]) != "ADT"
            or str(header[4]) != "NORTH"
            or str(header[9]) not in {"ADT^A01", "ADT^A01^ADT_A01"}
            or str(header[11]) != "P"
            or str(header[12]) != "2.5.1"
            or str(event["PV1"][0][2]) != "I"
        ):
            raise InvalidAdmission("Unsupported admission profile")

        # A component lookup alone would silently discard repetitions and authorities.
        message = str(header[10])
        patient = str(event["PID"][0][3])
        visit = str(event["PV1"][0][19])
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}", message):
            raise InvalidAdmission("Expected one message identifier")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}\^\^\^NORTH\^MR", patient):
            raise InvalidAdmission("Expected one local medical record number")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}(?:\^\^\^NORTH)?", visit):
            raise InvalidAdmission("Expected one local visit identifier")
        return Admission(
            message, patient.partition("^")[0], visit.partition("^")[0], raw
        )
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
                "meta": {"source": source},
                "identifier": [{"system": system, "value": value}],
                **fields,
            },
            "request": {
                "method": "POST",
                "url": kind,
                "ifNoneExist": urlencode({"identifier": identity}),
            },
        }

    # A matched conditional create keeps the source that first created the record.
    source = f"https://north.example.org/message#{event.message}"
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
