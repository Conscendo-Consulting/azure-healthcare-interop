# Threat model

The example uses synthetic data. Treat caller input and responses from external services as untrusted. The operator controls deployment settings, infrastructure state and the local machine.

| Risk | Implemented control | Operator responsibility |
| --- | --- | --- |
| Facility or visit collision | Reject foreign authorities and repeated identifiers | Authenticate the source connection before parsing |
| Unintended destination | Bind each new queue to one origin and reject unbound backlogs | Verify the partner and Entra tenant before first use |
| Ambiguous patient link | Require a single result per identifier and a subject at the configured FHIR base | Reconcile paginated results and external references before replay |
| Lost acknowledgment | Conditional creates with stable keys, then a read-back of any existing Encounter and its patient | Verify the actual patient link before replaying a conflict |
| Exposure of local records | Synthetic input. Reports omit patient and visit identifiers, and only `--inspect` prints stored messages | Encrypt and restrict the database and its backups, set retention and audit who inspects |
| Changed message reuses an ID | Compare content apart from MSH-7 and keep both messages | Resolve each conflict with the sending facility |

## Verification

Run the [local checks](../README.md#run-locally) before deployment and follow the [sandbox runbook](operations.md) for live validation. Keep credentials and sensitive payloads out of logs, screenshots and public issues. On suspected exposure, stop the affected workflow, restrict access and reconcile outstanding operations before restarting.
