![conscendo](docs/conscendo.png)

# Recovering admissions after a partner outage

[![Verify](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/verify.yml/badge.svg)](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/verify.yml) [![Terraform](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/infra.yml/badge.svg)](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/infra.yml)

A hospital records an inpatient admission while its partner is offline. The same HL7 v2 message arrives again. Can we recover without creating a second encounter?

This Python sample accepts a narrow ADT^A01 admission feed and an ORU^R01 lab result feed and submits FHIR R4 transactions. SQLite keeps the receipt and dispatch state together. A lab result waits until its admission is confirmed, and a correction is never overwritten by an older version that arrives late. The partner can be simulated locally or provisioned with Azure Health Data Services. All identifiers are synthetic.

## At a glance

| | |
|---|---|
| **Decision** | Save the message as received before acknowledging it, order results by the lab's report time and retry with stable identifiers until the partner confirms or the message needs manual review. |
| **Tradeoff** | The queue holds whole messages, so it needs the protection and retention rules of a clinical record. |
| **How to check it** | Run the demo below. It loses a response, restarts, shows one linked encounter and keeps a corrected result on the chart. |
| **Left out** | Transfers, discharges, patient matching, text and multi-observation results and ACK transport. |
| **Status** | An illustrative example with synthetic data, not client work. CI tests run offline and against mocks and do not deploy to Azure. |

[From HL7 v2 events to a FHIR platform](https://conscendoconsulting.com/insights/hl7-fhir/) is the wider design. It adds an identity service and a partner API. This sample builds the admission path and one numeric result, holding anything whose order or identity is unclear.

![Confirm admissions before delivering ordered lab results](docs/architecture.svg)

<details>
<summary>Follow the workflow step by step</summary>

```mermaid
flowchart TD
    accTitle: Admission delivery and recovery
    accDescr: Validate and deduplicate messages, reconcile conditional FHIR writes, then deliver lab result versions in report order once the admission is confirmed.
    A[HL7 v2.5.1 ADT] --> B{Profile valid?}
    B -->|No| C[Reject before acknowledgment]
    B -->|Yes| K{Conflicting message ID or visit?}
    K -->|Yes| L[Save conflict for an analyst]
    K -->|No| D[SQLite inbox and outbox]
    D --> E[Single dispatcher]
    E --> F[Patient and Encounter transaction]
    F -->|Confirmed and linked to this patient| G[Sent]
    F -->|Outage or refused authorization| D
    F -->|Mismatch or exhausted retries| H[Manual review]
    M[HL7 v2.5.1 ORU] --> N{Order and identity clear?}
    N -->|No| L
    N -->|Older version| O[Kept, never sent]
    N -->|Yes| P[Wait for the confirmed admission]
    G --> P
    P -->|Versions in report order| Q[Version-checked Observation write]
    classDef default fill:#f2f5f8,stroke:#65798e,color:#10243d
    classDef focus fill:#10243d,stroke:#ff7900,stroke-width:2px,color:#ffffff
    classDef result fill:#ffffff,stroke:#b44b00,stroke-width:2px,color:#10243d
    class B,K focus
    class G result
```

</details>

**Upgrading from a version before 0.3.0?** Back up the queue before opening it, even for a report. New records include full HL7 messages. [Upgrade and recovery](docs/operations.md#upgrade-and-recovery)

## Run locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run python -m admissions
uv run python -m pytest -q
```

The demo commits the transaction at a simulated partner, loses the response and reopens a temporary SQLite queue. The partner sees the same conditional creates again. A preliminary result arrives before any of this and waits. A final and a corrected result follow, then the preliminary is sent again. The directory is removed on exit.

```text
Result before its admission: waiting
Duplicate accepted as new: False
After lost acknowledgement: {'pending': 1}
After restart: {'sent': 1}
Linked encounters: 1
Replayed preliminary accepted as new: False
Result versions: preliminary, final, corrected
Chart shows: 4.10 mmol/L
```

| Source field | Interpretation |
| --- | --- |
| MSH-3 / MSH-4 | One trusted feed, ADT / NORTH |
| MSH-9 / MSH-10 | A01 trigger and feed-local deduplication key |
| MSH-11 | Exact value `P` required, including for synthetic messages |
| PID-3 | One NORTH medical record number maps to Patient.identifier |
| PV1-2 / PV1-19 | Inpatient class and a single visit number, unqualified or assigned by NORTH, map to Encounter |
| Encounter.subject | Bundle-local UUID referencing the Patient |
| MSH-3 on results | LAB / NORTH, with one PID, PV1, OBR and numeric OBX |
| OBR-3 and OBX-3 | Filler order number and LOINC code together identify one Observation |
| OBR-22 | Report time with offset. This is what orders versions, not arrival |
| OBX-11 | `P` preliminary, `F` final, `C` corrected |

## Reconcile after an outage

The local demo deletes its queue on exit. Use the existing database from the [Azure walkthrough](docs/operations.md#prepare-azure) for this command. A report reads local state without contacting the FHIR service.

```bash
uv run python -m admissions --queue partner.sqlite --report
```

The report lists each accepted admission, result and saved conflict with its state and age, and names the oldest unfinished item. It shows message IDs and omits patient and visit identifiers. Match it to the sending facility's log message by message, because equal totals can hide one missing and one duplicated.

A result shows `waiting` until its admission is confirmed, `held` when an analyst must decide and `superseded` when a newer version already exists. A delivery in `review` can be [requeued after reconciliation](docs/operations.md#reconciliation), and only a lab result flagged `newer partner version confirmed` can be dismissed with a justification. A timeout or ambiguous response never qualifies. A `conflict` requires a source correction. Use a feed-qualified ID such as `--inspect ADT:M2` or `--inspect LAB:R1` to compare a conflict with the original admission. The command records the lookup before printing sensitive content. Restrict access to the queue and follow the [inspection procedure](docs/operations.md#inspecting-a-conflict).

## Architecture decisions

**01 · Commit before acknowledgment.** [Mapping](admissions/mapping.py) extracts only the supported fields. The normalized message ID, patient and visit are saved with the message as received. Reusing an ID with different content, apart from the MSH-7 timestamp, saves the new message for review and raises Conflict. A second visit for the same patient is valid. Transport framing, ACK messages and sender authentication belong to the upstream interface engine.

**02 · Make retry effects explicit.** No network request holds a database write lock. A crash can cause repeat delivery. Conditional creates use stable facility-specific identifiers, including when a new control ID arrives. This assumes exclusive ownership of both identifier namespaces. Reconcile pre-existing records before connecting a populated partner.

**03 · Require affirmative confirmation.** [Delivery](admissions/partner.py) checks the transaction response and both entry statuses. When the Encounter already existed, it reads both records back and confirms the patient link. R4B models check the shared R4 subset locally. The partner's R4 profiles and terminology rules still need separate validation. This example excludes transfers, discharge events and patient matching.

**04 · Order results by what the lab says.** [Results](admissions/results.py) compares OBR-22 and OBX-11, never arrival time. A late preliminary is kept and not sent. A change after a final result must be marked corrected. Two versions with one report time, or a visit that belongs to another patient, are held. The dispatcher checks the partner’s current Observation before each write. A newer remote version stops delivery for review.

## From conscendo

- [Healthcare Interoperability](https://conscendoconsulting.com/services/healthcare-interop/) and our [healthcare work](https://conscendoconsulting.com/industries/healthcare/) describe how we approach partner interfaces.
- [Modernizing a national healthcare network](https://conscendoconsulting.com/insights/healthcare-interoperability/) is project experience on a related problem. This repository is not code from that project.

## Further reading

[Decision record](docs/decision-001.md) · [Threat model](docs/threat-model.md) · [GitHub releases](https://github.com/Conscendo-Consulting/azure-healthcare-interop/releases) · [Changelog](CHANGELOG.md) · [Security policy](SECURITY.md) · [MIT and asset terms](NOTICE.md)

[Deploy, operate and tear down](docs/operations.md) · [Engineering guide](AGENTS.md) · [conscendo](https://conscendoconsulting.com/)
