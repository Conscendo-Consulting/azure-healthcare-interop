"""Offline partner for the two conditional creates used in this exercise."""

import json
import sqlite3
from urllib.parse import parse_qs

import httpx


class Partner:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.execute("CREATE TABLE IF NOT EXISTS patients (id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS encounters (id TEXT PRIMARY KEY, patient TEXT NOT NULL)"
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        patient, visit = json.loads(request.content)["entry"]
        if visit["resource"]["subject"]["reference"] != patient["fullUrl"]:
            return httpx.Response(422)
        patient_id, visit_id = (
            parse_qs(item["request"]["ifNoneExist"])["identifier"][0]
            for item in (patient, visit)
        )
        with self.db:
            existing = self.db.execute(
                "SELECT patient FROM encounters WHERE id=?", (visit_id,)
            ).fetchone()
            if existing and existing != (patient_id,):
                return httpx.Response(409)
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
