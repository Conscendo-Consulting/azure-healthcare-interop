# Changelog

## Unreleased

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
