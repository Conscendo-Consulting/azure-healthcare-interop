# Changelog

## 0.5.0 · 2026-12-27

- Back up the queue before upgrading. Earlier releases leave lab results unsent on rollback. See [upgrade and recovery](docs/operations.md#upgrade-and-recovery).
- Qualify replay and inspection IDs with `ADT:` or `LAB:`. Check remote Observation versions before writing.
- Require `--dismiss LAB:message --justification "reason"` and a confirmed newer partner version. Record the version and reason with the dismissal. Exhausted retries remain in review.
- Accept one numeric ORU^R01 lab result per message and write it as a FHIR Observation once its admission is confirmed.
- Order result versions by report time and status. A late preliminary never replaces a correction, and unclear order or identity is held for an analyst.
- **Report change.** `--report` adds `feed` and `reason` columns at the end, lists results with `waiting`, `held` and `superseded` states and names the oldest unfinished item on standard error.

## 0.4.0 · 2026-12-27

**Upgrading from 0.3.0.** The queue schema and retry behavior are unchanged. If upgrading from an earlier version, stop dispatch and back up the queue before opening it, including for reports. Follow [upgrade and recovery](docs/operations.md#upgrade-and-recovery).

- Register the Azure resource provider the deployment needs, which AzureRM 5 no longer does by default.
- Clarify when admission delivery retries stop for manual review and distinguish the admission sample from the wider HL7 v2 to FHIR design.
- Refresh the architecture diagram and link the walkthrough to related design guidance.
- Enable automatic squash merges for eligible Dependabot patch and minor updates after required checks pass.

## 0.3.0

**Back up the queue first.** Opening an existing database updates the schema. Newly received messages and conflicts can contain sensitive data. [Upgrade and recovery](docs/operations.md#upgrade-and-recovery)

- Keep each message as received and save conflicting messages for review. A changed message under a known ID is now a conflict even when patient and visit match.
- Add `--report` to match admissions to outcomes and `--inspect` to compare stored messages.
- Record the source message ID in `meta.source` on FHIR resources.
- Accept informational and warning outcomes alongside a verified search match. Route errors and unknown severities to review.
- Reserve rejected message IDs, link visit conflicts to the original admission and audit inspection requests before printing messages.
- Print control characters in inspected messages as escaped text.
- Reject ambiguous searches, identifier mismatches and external patient references during reconciliation.
- Honor HTTP dates as well as seconds for `Retry-After`, spread capped retries and report successful multi-item delivery correctly.
- Keep admissions pending through a partner outage, with waits growing to five minutes, `Retry-After` support and review only after 100 failures.
- Stop the pass on 401 or 403 and leave work pending.
- Confirm that an existing Encounter belongs to the same patient before marking it sent. The simulator now ignores a matched conditional create, as FHIR does.
- Add `--replay` and `--replay-all` to requeue reviewed items.
- Added mock-provider Terraform tests for the FHIR role scope and token audience.

## 0.2.1

- Require exactly `P` in MSH-11 before reserving an admission identifier.
- Move unreadable compressed acknowledgments to review and continue dispatching the batch.

## 0.2.0

- Validate complete control, patient and visit identifiers against the NORTH profile.
- Schedule eligible retries fairly and preserve queue timestamps.
- Demonstrate a lost response, restart and reconciliation with a local partner.
- **CLI change**. Supply a dedicated `--queue` file alongside `--fhir`. An existing unbound backlog requires manual reconciliation.
