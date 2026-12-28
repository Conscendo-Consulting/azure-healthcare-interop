# Operating the sandbox

Use synthetic data only. The local walkthrough creates no cloud resources. The optional Azure path incurs charges until resources are removed.

## Prepare Azure

Use Terraform 1.12.2 and Azure CLI. Sign in with `az login`, select a dedicated subscription with `az account set --subscription <id>` and check the tenant. The deployer needs resource creation rights and permission to assign roles at the target scope. Terraform registers `Microsoft.HealthcareApis` on the subscription, which needs the `*/register/action` permission that Contributor includes. Without it, have a subscription owner register it first. Run from the repository root in Bash.

```bash
export ARM_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
export TF_VAR_name=csdemo$RANDOM$RANDOM
terraform -chdir=infra init -lockfile=readonly
terraform -chdir=infra validate
```

Terraform provisions a workspace, an R4 service and FHIR Data Writer access for the deploying principal. Use the same Azure CLI identity for the demo. Keep the endpoint dedicated to synthetic data. The Python dispatcher runs on your workstation.

```bash
terraform -chdir=infra plan -out=sandbox.tfplan
# Review the plan and subscription before applying.
terraform -chdir=infra apply sandbox.tfplan
uv run python -m admissions --queue partner.sqlite --fhir "$(terraform -chdir=infra output -raw fhir_origin)"
```

The command sends one synthetic admission, then a preliminary, final and corrected result. Verify conditional creation and version-aware updates inside transactions. Confirm that a stale `ifMatch` fails without changing the Observation. CI checks this only against the simulator, so confirm it in your sandbox. Allow time for role propagation. Repeat with a fresh queue to exercise recovery. Expect the earlier preliminary to enter review and later results to wait behind it. Confirm the remote correction remains intact. Resume with the original queue after reconciliation. Do not replay an older result over a newer one. Reusing the first queue skips a completed event. A fresh queue receives an existing Encounter, so the dispatcher reads both records back before marking it sent. Search the service by the two identifier systems shown in [mapping.py](../admissions/mapping.py). Verify one Patient and one Encounter linked to that Patient. Inspect the service's [transaction capabilities](https://learn.microsoft.com/azure/healthcare-apis/fhir/rest-api-capabilities) before using another implementation.

## Reconciliation

Use the same queue file throughout recovery. Qualify each inspection and replay with the feed, for example `--inspect LAB:R1` and `--replay LAB:R1`. Verify the Observation identifier, patient, encounter, report time, status and value before replaying a lab result. Unqualified IDs are rejected. Run report, inspection and replay commands separately from delivery, without `--fhir`.

| Report state | Next action |
| --- | --- |
| `pending` | Check connectivity and authorization. Run another dispatch pass when due. |
| `review` | Verify the remote outcome and patient link before requeueing. Replay alone sends nothing. |
| `conflict` | Compare the saved messages with the source. Replay cannot change a reserved message ID. |
| `waiting` | A result has no confirmed admission for the same patient and visit. Check the admission feed. |
| `held` | A result's order or identity is unclear. The `reason` column says why. Correct it with the lab and resend under a new message ID. Replay cannot release it. |
| `superseded` | A newer version was already accepted, or an analyst dismissed this one. Nothing to send. |
| `sent` | Match the message ID to the source log. No further dispatch is due. |

A successful dispatch can still leave intake conflicts in the report. Check those separately.

Keep one dispatcher per queue. Stop it before inspecting the file. Back up older databases before first use. Schema upgrades set unknown historical timestamps to zero. To inspect backlog age in seconds, run this query in SQLite.

```sql
SELECT state, COUNT(*), unixepoch() - MIN(NULLIF(received_at, 0)) AS oldest_seconds
FROM admissions WHERE state != 'sent' GROUP BY state;
```

1. Stop the single dispatcher. Run `uv run python -m admissions --queue partner.sqlite --report` and check states, conflicts and the oldest unfinished item, printed after the CSV on standard error. Never paste messages or identifiers into incident tickets.
2. A 401 or 403 stops the pass and leaves work pending. Check the tenant, endpoint audience and role, then rerun. For 429, 5xx or an unreachable partner, the items stay pending and waits grow to five minutes, or longer when the partner sends `Retry-After` as seconds or an HTTP date (up to one hour). At the five-minute cap, retries vary by up to five seconds. A pass succeeds when no pending or review items remain, regardless of how many were sent. The caller schedules each pass, so run the command again periodically. An item moves to review after 100 transient failures.
3. Within an authorized console compare both identifiers and the Encounter subject. If either conflicts, leave the item in review. If records agree or neither exists, requeue with `uv run python -m admissions --queue partner.sqlite --replay ADT:M2` and run the delivery command again. After a long outage, `--replay-all` requeues every reviewed item, so first confirm that none needs correction. The CLI retains the queue. An unbound older queue with existing work must be reconciled before using a new file.
4. A lab version older than what the partner holds returns to review on every replay and blocks the versions behind it. This happens, for example, when the queue was lost and messages were fed again. Only `newer partner version confirmed` permits dismissal. For `retry limit reached`, `delivery requires review` or a missing reason, reconcile first. Replaying clears prior evidence and the next dispatch checks the partner again.
   - Verify the current partner Observation against the lab record. Dismissal uses the last dispatch evidence and makes no network request. If the partner has changed, reconcile again.
   - Run `uv run python -m admissions --queue partner.sqlite --dismiss LAB:R1 --justification "Verified newer correction with lab"`. Use a non-sensitive single line of 1 to 240 characters. Command arguments may appear in shell history. Omit patient information and result values.
   - The queue commits the state change and audit row together. The `dismissals` table records the OS account, time, feed-qualified message ID, observed partner version and justification. If the audit fails the item stays in review. There is no undo.
5. Follow the inspection procedure below for conflicts. Replaying a reviewed delivery does not resolve an intake conflict.
6. For a mapping regression pause intake, preserve the database and revert to the previous mapping. Reconcile previously accepted resources with the partner before any correction.

## Inspecting a conflict

The CSV includes facility and message IDs. It omits patient IDs, visit IDs and message bodies. Treat both the report and the inspection history as sensitive.

1. Use a restricted console under an individual OS account. The local sample relies on file permissions for authorization. Anyone who can read the SQLite file can read messages directly and bypass CLI auditing.
2. Run `uv run python -m admissions --queue partner.sqlite --inspect ADT:M2` with the rejected ID from the report. For a visit collision the output includes the original admission under its own ID. If the original is unavailable, consult the source log. Control characters appear as escaped text, such as `\x1b`, while the stored message stays exact. Keep raw output out of logs, tickets and shared terminals.
3. Correct the source feed and resend under a fresh message ID. The rejected ID stays reserved and the conflict remains visible in the report. An unchanged retransmission of the original accepted admission remains a duplicate.

For each valid inspection request, the CLI commits the OS account identifier, time, requested message ID and record count to `inspections` before displaying messages. A missing ID records zero results. An audit write failure stops the inspection. The audit contains no message bodies. Database writers can alter this history. Before using real data, require application-level access control and an independently protected audit destination. Set retention periods for messages, reports, audit records and backups.

## Upgrade and recovery

Before opening a pre-0.3.0 queue with 0.3.0 or later, stop the dispatcher and back up the SQLite database. Even `--report` initializes the schema. Protect the backup and record the partner origin. If rollback is necessary, preserve the upgraded queue and reconcile any later intake and remote writes before resuming with the prior version and backup.

Back up the queue before upgrading. Older reviews have no evidence of a newer partner version and cannot be dismissed. Historical audit rows retain their original fields.

The release after 0.4.0 adds a `results` table and appends `feed` and `reason` to the report columns. Earlier releases ignore the table, so rolling back leaves results unsent until you upgrade again.

Upgrading adds tables for received messages, conflicts, links and inspection history. Links are recorded for visit collisions detected after upgrade. Admissions accepted earlier have no stored message, so their retries are compared by ID, patient and visit only.

The sample expects MSH-11 to be exactly `P` even for synthetic fixtures. Route training and debugging feeds to separate environments upstream. Before reusing an older queue, reconcile any mixed-mode history against the source feed. Stored originals include the processing ID. Older rows without a stored message cannot establish it.

A malformed compressed acknowledgment leaves the remote outcome unknown. The dispatcher records one attempt, marks that admission for review and continues with the next eligible item. Follow the reconciliation steps above before replay.

## What changes in production?

| Azure Well-Architected pillar | Operational design |
| --- | --- |
| Reliability | Replace local storage with a replicated database and leased outbox. Test recovery after commit and before ACK. |
| Security | A forged facility ID could link the wrong person. Authenticate partners and partition identifiers by trusted connection. Use private connectivity, managed identity, encrypted storage and access auditing. |
| Operational excellence | Alert on oldest pending age, rejection and review counts. Keep payloads and stable identifiers out of logs. |
| Performance efficiency | Default batch size is 50. Measure partner latency, pace retries with jitter and preserve visit ordering when scaling. |
| Cost optimization | At 1,000 new visits per day, budget 30,000 monthly transaction requests and up to 60,000 resource creates before retries. Each lab result version adds up to four requests (two reads of the admission's records, one Observation search and one transaction) and one resource write. Price service hours, throughput, storage, backups and logs separately. |

## Clean up

In the same shell and checkout, run `terraform -chdir=infra destroy`, inspect the resource group names, confirm removal and verify the group is gone. Remove any separately created registrations, grants or images. Retain state until cleanup succeeds. Treat state and saved plans as sensitive. Use encrypted remote state with restricted access and locking before sharing an environment.
