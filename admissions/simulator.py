"""Offline partner for the conditional writes and searches used here."""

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
        # One row per version, so earlier results stay readable.
        db.execute(
            "CREATE TABLE IF NOT EXISTS observations (id TEXT NOT NULL, body TEXT NOT NULL)"
        )

    def history(self, identifier: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT body FROM observations WHERE id=? ORDER BY rowid", (identifier,)
        )
        return [json.loads(body, parse_float=str) for (body,) in rows]

    def update(self, entry: dict, content: str) -> httpx.Response:
        """A conditional update. An identical repeat adds no version."""
        resource = entry["resource"]
        ident = resource["identifier"][0]
        identifier = ident["system"] + "|" + ident["value"]
        versions = self.history(identifier)
        request = entry["request"]
        if request["method"] == "POST":
            if versions or parse_qs(request["ifNoneExist"])["identifier"] != [
                identifier
            ]:
                return httpx.Response(412)
        elif (
            not versions
            or request["url"] != "Observation/" + _resource_id(identifier)
            or request.get("ifMatch") != f'W/"{len(versions)}"'
        ):
            return httpx.Response(412)
        for kind, reference in (
            ("patients", resource["subject"]),
            ("encounters", resource["encounter"]),
        ):
            known = self.db.execute(f"SELECT id FROM {kind}").fetchall()
            if reference["reference"].partition("/")[2] not in {
                _resource_id(row[0]) for row in known
            }:
                return httpx.Response(422)
        body = json.dumps(
            json.loads(content, parse_float=str)["entry"][0]["resource"], sort_keys=True
        )
        with self.db:
            last = self.db.execute(
                "SELECT body FROM observations WHERE id=? ORDER BY rowid DESC LIMIT 1",
                (identifier,),
            ).fetchone()
            if last != (body,):
                self.db.execute(
                    "INSERT INTO observations VALUES (?, ?)", (identifier, body)
                )
        status = "200 OK" if last else "201 Created"
        return httpx.Response(
            200,
            json={
                "resourceType": "Bundle",
                "type": "transaction-response",
                "entry": [{"response": {"status": status}}],
            },
        )

    def search(self, request: httpx.Request) -> httpx.Response:
        identifier = request.url.params["identifier"]
        kind = request.url.path.strip("/")
        if kind == "Observation":
            versions = self.history(identifier)
            resource = versions[-1] if versions else None
            if resource:
                resource["id"] = _resource_id(identifier)
                resource["meta"]["versionId"] = str(len(versions))
        elif kind == "Patient":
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
        entries = json.loads(request.content)["entry"]
        if entries[0]["resource"]["resourceType"] == "Observation":
            return self.update(entries[0], request.content.decode())
        patient, visit = entries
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
