![conscendo](docs/conscendo.svg)

# Recovering admissions after a partner outage

[![Verify](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/verify.yml/badge.svg)](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/verify.yml) [![Terraform](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/infra.yml/badge.svg)](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/infra.yml)

A hospital records an inpatient admission while its partner is offline. The same HL7 v2 message arrives again. Can we recover without creating a second encounter?

This Python sample accepts a narrow ADT^A01 feed and submits a FHIR R4 transaction. SQLite keeps the receipt and dispatch state together. The partner can be simulated locally or provisioned with Azure Health Data Services. All identifiers are synthetic.

```mermaid
flowchart TD
    A[HL7 v2.5.1 ADT] --> B{Profile valid?}
    B -->|No| C[Reject before acknowledgment]
    B -->|Yes| D[SQLite inbox and outbox]
    D --> E[Single dispatcher]
    E --> F[Patient and Encounter transaction]
    F -->|Both confirmed| G[Sent]
    F -->|Transient failure| D
    F -->|Conflict or exhausted retries| H[Manual review]
```

## Run locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run python -m admissions
uv run python -m pytest -q
```

Expect a duplicate flag of `False`, one pending admission and then one sent admission. The CLI uses a fresh in-memory database for each walkthrough. [The restart test](tests/test_admissions.py) reopens a disk database after losing a response. For a durable queue pass a file connection to [initialize](admissions/outbox.py).

| Source field | Interpretation |
| --- | --- |
| MSH-3 / MSH-4 | One trusted feed, ADT / NORTH |
| MSH-9 / MSH-10 | A01 trigger and feed-local deduplication key |
| PID-3 | One NORTH medical record number maps to Patient.identifier |
| PV1-2 / PV1-19 | Inpatient class and local visit number map to Encounter |
| Encounter.subject | Bundle-local UUID referencing the Patient |

## Architecture decisions

**01 · Commit before acknowledgment.** [Mapping](admissions/mapping.py) extracts only the supported fields. The normalized message ID, patient and visit are saved together. Reusing an ID with different mapped fields raises Conflict. A second visit for the same patient is valid. Transport framing, ACK messages and sender authentication belong to the upstream interface engine.

**02 · Make retry effects explicit.** No network request holds a database write lock. A crash can cause repeat delivery. Conditional creates use stable facility-specific identifiers, including when a new control ID arrives. This assumes exclusive ownership of both identifier namespaces. Reconcile pre-existing records before connecting a populated partner.

**03 · Require affirmative confirmation.** [Delivery](admissions/partner.py) checks the transaction response and both entry statuses. R4B models check the shared R4 subset locally. The partner's R4 profiles and terminology rules still need separate validation. This example excludes corrections, transfers, discharge events and patient matching.

[Deploy, operate and tear down](docs/operations.md) · [Engineering guide](AGENTS.md) · [conscendo](https://conscendoconsulting.com/)
