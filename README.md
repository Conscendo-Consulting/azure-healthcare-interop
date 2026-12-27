![conscendo](docs/conscendo.png)

# Recovering admissions after a partner outage

[![Verify](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/verify.yml/badge.svg)](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/verify.yml) [![Terraform](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/infra.yml/badge.svg)](https://github.com/Conscendo-Consulting/azure-healthcare-interop/actions/workflows/infra.yml)

A hospital records an inpatient admission while its partner is offline. The same HL7 v2 message arrives again. Can we recover without creating a second encounter?

This Python sample accepts a narrow ADT^A01 feed and submits a FHIR R4 transaction. SQLite keeps the receipt and dispatch state together. The partner can be simulated locally or provisioned with Azure Health Data Services. All identifiers are synthetic.

## At a glance

| | |
|---|---|
| **Decision** | Save the message as received before acknowledging it, and retry with stable identifiers until the partner confirms one linked encounter or the message needs manual review. |
| **Tradeoff** | The queue holds whole messages, so it needs the protection and retention rules of a clinical record. |
| **How to check it** | Run the demo below. It loses a response, restarts and shows one linked encounter. |
| **Left out** | Corrected results, transfers, discharges, patient matching and ACK transport. |
| **Status** | An illustrative example with synthetic data, not client work. CI tests run offline and against mocks and do not deploy to Azure. |

[From HL7 v2 events to a FHIR platform](https://conscendoconsulting.com/insights/hl7-fhir/) is the wider design. It adds lab results, corrections, identity matching and a partner API. This sample builds only the admission path, including holding conflicts for review.

![Schedule admission retries by eligibility time](docs/architecture.svg)

<details>
<summary>Follow the workflow step by step</summary>

```mermaid
flowchart TD
    accTitle: Admission delivery and recovery
    accDescr: Validate and deduplicate messages, then reconcile conditional FHIR writes before recording delivery.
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

The demo commits the transaction at a simulated partner, loses the response and reopens a temporary SQLite queue. The partner sees the same conditional creates again. The directory is removed on exit.

```text
Duplicate accepted as new: False
After lost acknowledgement: {'pending': 1}
After restart: {'sent': 1}
Linked encounters: 1
```

| Source field | Interpretation |
| --- | --- |
| MSH-3 / MSH-4 | One trusted feed, ADT / NORTH |
| MSH-9 / MSH-10 | A01 trigger and feed-local deduplication key |
| MSH-11 | Exact value `P` required, including for synthetic messages |
| PID-3 | One NORTH medical record number maps to Patient.identifier |
| PV1-2 / PV1-19 | Inpatient class and a single visit number, unqualified or assigned by NORTH, map to Encounter |
| Encounter.subject | Bundle-local UUID referencing the Patient |

## Reconcile after an outage

The local demo deletes its queue on exit. Use the existing database from the [Azure walkthrough](docs/operations.md#prepare-azure) for this command. A report reads local state without contacting the FHIR service.

```bash
uv run python -m admissions --queue partner.sqlite --report
```

The report lists each accepted admission and saved conflict with its state and age. It shows message IDs and omits patient and visit identifiers. Match it to the sending facility's log message by message, because equal totals can hide one missing and one duplicated.

A delivery in `review` can be [requeued after reconciliation](docs/operations.md#reconciliation). A `conflict` requires a source correction. Use the rejected message ID with `--inspect` to compare a conflict with the original admission. The command records the lookup before printing sensitive content. Restrict access to the queue and follow the [inspection procedure](docs/operations.md#inspecting-a-conflict).

## Architecture decisions

**01 · Commit before acknowledgment.** [Mapping](admissions/mapping.py) extracts only the supported fields. The normalized message ID, patient and visit are saved with the message as received. Reusing an ID with different content, apart from the MSH-7 timestamp, saves the new message for review and raises Conflict. A second visit for the same patient is valid. Transport framing, ACK messages and sender authentication belong to the upstream interface engine.

**02 · Make retry effects explicit.** No network request holds a database write lock. A crash can cause repeat delivery. Conditional creates use stable facility-specific identifiers, including when a new control ID arrives. This assumes exclusive ownership of both identifier namespaces. Reconcile pre-existing records before connecting a populated partner.

**03 · Require affirmative confirmation.** [Delivery](admissions/partner.py) checks the transaction response and both entry statuses. When the Encounter already existed, it reads both records back and confirms the patient link. R4B models check the shared R4 subset locally. The partner's R4 profiles and terminology rules still need separate validation. This example excludes corrections, transfers, discharge events and patient matching.

## From conscendo

- [Healthcare Interoperability](https://conscendoconsulting.com/services/healthcare-interop/) and our [healthcare work](https://conscendoconsulting.com/industries/healthcare/) describe how we approach partner interfaces.
- [Modernizing a national healthcare network](https://conscendoconsulting.com/insights/healthcare-interoperability/) is project experience on a related problem. This repository is not code from that project.

## Further reading

[Decision record](docs/decision-001.md) · [Threat model](docs/threat-model.md) · [GitHub releases](https://github.com/Conscendo-Consulting/azure-healthcare-interop/releases) · [Changelog](CHANGELOG.md) · [Security policy](SECURITY.md) · [MIT and asset terms](NOTICE.md)

[Deploy, operate and tear down](docs/operations.md) · [Engineering guide](AGENTS.md) · [conscendo](https://conscendoconsulting.com/)
