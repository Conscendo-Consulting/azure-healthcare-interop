"""Offline partner for the conditional creates and searches used here."""

import json
import sqlite3
from urllib.parse import parse_qs
from uuid import NAMESPACE_URL, uuid5

import httpx


class Partner:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.execute("CREATE TABLE IF NOT EXISTS patients (id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS encounters (id TEXT PRIMARY KEY, patient TEXT NOT NULL)"
        )

    def search(self, request: httpx.Request) -> httpx.Response:
        identifier = request.url.params["identifier"]
        kind = request.url.path.strip("/")
        if kind == "Patient":
            row = self.db.execute(
                "SELECT id FROM patients WHERE id=?", (identifier,)
            ).fetchone()
            resource = row and {"id": _resource_id(row[0])}
        else:
            row = self.db.execute(
                "SELECT patient FROM encounters WHERE id=?", (identifier,)
            ).fetchone()
            resource = row and {
                "id": _resource_id(identifier),
                "subject": {"reference": f"Patient/{_resource_id(row[0])}"},
            }
        if resource:
            system, value = identifier.split("|", 1)
            resource["identifier"] = [{"system": system, "value": value}]
        found = [{"resource": {"resourceType": kind, **resource}}] if resource else []
        return httpx.Response(
            200, json={"resourceType": "Bundle", "type": "searchset", "entry": found}
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return self.search(request)
        patient, visit = json.loads(request.content)["entry"]
        if visit["resource"]["subject"]["reference"] != patient["fullUrl"]:
            return httpx.Response(422)
        patient_id, visit_id = (
            parse_qs(item["request"]["ifNoneExist"])["identifier"][0]
            for item in (patient, visit)
        )
        # FHIR conditional create ignores the body when a match exists.
        with self.db:
            created = self.db.execute(
                "INSERT OR IGNORE INTO patients VALUES (?)", (patient_id,)
            )
            admitted = self.db.execute(
                "INSERT OR IGNORE INTO encounters VALUES (?, ?)", (visit_id, patient_id)
            )
        return httpx.Response(
            200,
            json={
                "resourceType": "Bundle",
                "type": "transaction-response",
                "entry": [
                    {
                        "response": {
                            "status": "201 Created" if cursor.rowcount else "200 OK"
                        }
                    }
                    for cursor in (created, admitted)
                ],
            },
        )


def _resource_id(identifier: str) -> str:
    return uuid5(NAMESPACE_URL, identifier).hex
