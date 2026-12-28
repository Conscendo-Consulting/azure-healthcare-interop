# Threat model

The example uses synthetic data. Treat caller input and responses from external services as untrusted. The operator controls deployment settings, infrastructure state and the local machine.

| Risk | Implemented control | Operator responsibility |
| --- | --- | --- |
| Facility or visit collision | Reject foreign authorities and repeated identifiers | Authenticate the source connection before parsing |
| Unintended destination | Bind each new queue to one origin and reject unbound backlogs | Verify the partner and Entra tenant before first use |
| Ambiguous patient link | Require a single result per identifier and a subject at the configured FHIR base | Reconcile paginated results and external references before replay |
| Lost acknowledgment | Conditional creates with stable keys, then a read-back of any existing Encounter and its patient | Verify the actual patient link before replaying a conflict |
| Exposure of local records | Synthetic input. Reports omit patient and visit identifiers, and only `--inspect` prints stored messages | Encrypt and restrict the database and its backups, set retention and audit who inspects |
| Terminal control sequences in a message | Print control characters as escaped text during inspection | Apply the same rule in any other viewer of stored messages |
| Untracked access | Commit the local account, time, requested message ID and record count before CLI inspection | Restrict direct file access and keep independent audit records in production |
| Late or out-of-order result overwrites a correction | Order by report time and status, hold what disagrees and deliver one version at a time | Agree the version marker and status rules with the lab |
| Result attached to the wrong patient | Require the same patient and visit as a confirmed admission and read both records back before writing | Match identity with the sending facility. This sample has no patient matching |
| A result the partner still needs is dismissed | Only a confirmed stale result can be dismissed. Record the justification, partner version, account, time and message ID atomically. Replay clears the evidence | Restrict write access to the queue file and check the partner's Observation first. A dismissal has no undo |
| Changed message reuses an ID | Compare content apart from MSH-7 and reserve quarantined IDs | Resolve conflicts with the sending facility and assign corrections a fresh ID |

## Verification

Run the [local checks](../README.md#run-locally) before deployment and follow the [sandbox runbook](operations.md) for live validation. Keep credentials and sensitive payloads out of logs, screenshots and public issues. On suspected exposure, stop the affected workflow, restrict access and reconcile outstanding operations before restarting.
