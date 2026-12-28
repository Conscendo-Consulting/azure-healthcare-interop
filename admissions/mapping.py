"""Accept the agreed ADT and ORU subsets and produce FHIR R4 transactions."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlencode
from uuid import NAMESPACE_URL, uuid5

import hl7
from fhir.resources.R4B.bundle import Bundle

STATUSES = {"P": "preliminary", "F": "final", "C": "corrected"}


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


class InvalidResult(ValueError):
    """The sender must correct the result before resubmission."""


@dataclass(frozen=True)
class Result:
    message: str
    patient: str
    visit: str
    order: str
    code: str
    status: str
    value: str
    unit: str
    # When the lab says this version was reported, in seconds since 1970 UTC.
    reported_at: int
    raw: str = field(default="", compare=False, repr=False)


def parse_result(raw: str) -> Result:
    """One numeric observation per message, from the NORTH lab feed."""
    if not raw.startswith("MSH|^~\\&|") or len(raw) > 65536:
        raise InvalidResult("Unexpected envelope")
    try:
        event = hl7.parse(raw)
        if any(
            len(event.segments(name)) != 1
            for name in ("MSH", "PID", "PV1", "OBR", "OBX")
        ):
            raise InvalidResult("Expected one observation")
        header, order, observation = (
            event["MSH"][0],
            event["OBR"][0],
            event["OBX"][0],
        )
        if (
            str(header[3]) != "LAB"
            or str(header[4]) != "NORTH"
            or str(header[9]) not in {"ORU^R01", "ORU^R01^ORU_R01"}
            or str(header[11]) != "P"
            or str(header[12]) != "2.5.1"
            or str(observation[2]) != "NM"
        ):
            raise InvalidResult("Unsupported result profile")

        message = str(header[10])
        patient = str(event["PID"][0][3])
        visit = str(event["PV1"][0][19])
        filler = str(order[3])
        code = str(observation[3])
        value = str(observation[5])
        unit = str(observation[6])
        status = str(observation[11])
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}", message):
            raise InvalidResult("Expected one message identifier")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}\^\^\^NORTH\^MR", patient):
            raise InvalidResult("Expected one local medical record number")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}(?:\^\^\^NORTH)?", visit):
            raise InvalidResult("Expected one local visit identifier")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,48}(?:\^NORTH)?", filler):
            raise InvalidResult("Expected one filler order number")
        if not re.fullmatch(r"[0-9]{1,7}-[0-9]\^[^\^~&]{0,80}\^LN", code):
            raise InvalidResult("Expected one LOINC code")
        if not re.fullmatch(r"-?(0|[1-9][0-9]{0,8})(\.[0-9]{1,6})?", value):
            raise InvalidResult("Expected one number")
        if not re.fullmatch(r"[A-Za-z0-9/%.\[\]*-]{1,20}", unit):
            raise InvalidResult("Expected one unit")
        if status not in STATUSES:
            raise InvalidResult("Expected a preliminary, final or corrected result")
        # OBR-22 is the agreed version marker. Arrival order is never used.
        stamp = str(order[22])
        if not re.fullmatch(r"[0-9]{14}[+-][0-9]{4}", stamp):
            raise InvalidResult("Expected a report time with its offset")
        reported = datetime.strptime(stamp, "%Y%m%d%H%M%S%z")
        return Result(
            message,
            patient.partition("^")[0],
            visit.partition("^")[0],
            filler.partition("^")[0],
            code.partition("^")[0],
            status,
            value,
            unit,
            int(reported.timestamp()),
            raw,
        )
    except (
        IndexError,
        KeyError,
        ValueError,
        hl7.exceptions.ParseException,
    ) as error:
        if isinstance(error, InvalidResult):
            raise
        raise InvalidResult("Malformed result") from None


def observation(result: Result, patient: str, encounter: str) -> dict:
    """Prepare a conditional create for one Observation, linked to records already confirmed.

    The value stays a string here so delivery can send the digits the lab sent.
    """
    system = "https://north.example.org/result"
    identity = f"{system}|{result.order}-{result.code}"
    reported = datetime.fromtimestamp(result.reported_at, UTC).isoformat()
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {
                "resource": {
                    "resourceType": "Observation",
                    "meta": {
                        "source": f"https://north.example.org/message#{result.message}"
                    },
                    "identifier": [
                        {"system": system, "value": f"{result.order}-{result.code}"}
                    ],
                    "status": STATUSES[result.status],
                    "code": {
                        "coding": [{"system": "http://loinc.org", "code": result.code}]
                    },
                    "subject": {"reference": f"Patient/{patient}"},
                    "encounter": {"reference": f"Encounter/{encounter}"},
                    "issued": reported,
                    "valueQuantity": {
                        "value": result.value,
                        "unit": result.unit,
                        "system": "http://unitsofmeasure.org",
                        "code": result.unit,
                    },
                },
                "request": {
                    "method": "POST",
                    "url": "Observation",
                    "ifNoneExist": urlencode({"identifier": identity}),
                },
            }
        ],
    }
