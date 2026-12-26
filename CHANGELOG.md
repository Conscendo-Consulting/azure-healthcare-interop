# Changelog

## Unreleased

- Added mock-provider Terraform tests for the FHIR role scope and token audience.

## 0.2.1

- Require exactly `P` in MSH-11 before reserving an admission identifier.
- Move unreadable compressed acknowledgments to review and continue dispatching the batch.

## 0.2.0

- Validate complete control, patient and visit identifiers against the NORTH profile.
- Schedule eligible retries fairly and preserve queue timestamps.
- Demonstrate a lost response, restart and reconciliation with a local partner.
- **CLI change**. Supply a dedicated `--queue` file alongside `--fhir`. An existing unbound backlog requires manual reconciliation.
