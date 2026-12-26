# Operating the sandbox

Use synthetic data only. The local walkthrough creates no cloud resources. The optional Azure path incurs charges until resources are removed.

## Prepare Azure

Use Terraform 1.12.2 and Azure CLI. Sign in with `az login`, select a dedicated subscription with `az account set --subscription <id>` and check the tenant. The deployer needs resource creation rights and permission to assign roles at the target scope. Run from the repository root in Bash.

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

Allow time for role propagation. Repeat with a second fresh queue filename to exercise conditional creates. Reusing the first queue skips a completed event. A fresh queue receives an existing Encounter, so the dispatcher reads both records back before marking it sent. Search the service by the two identifier systems shown in [mapping.py](../admissions/mapping.py). Verify one Patient and one Encounter linked to that Patient. Inspect the service's [transaction capabilities](https://learn.microsoft.com/azure/healthcare-apis/fhir/rest-api-capabilities) before using another implementation.

## Reconciliation

Keep one dispatcher per queue. Stop it before inspecting the file. Back up older databases before first use. Schema upgrades set unknown historical timestamps to zero. To inspect backlog age in seconds, run this query in SQLite.

```sql
SELECT state, COUNT(*), unixepoch() - MIN(NULLIF(received_at, 0)) AS oldest_seconds
FROM admissions WHERE state != 'sent' GROUP BY state;
```

1. Stop the single dispatcher. Run `uv run python -m admissions --queue partner.sqlite --report` and check states, conflicts and the oldest age. Never paste messages or identifiers into incident tickets.
2. A 401 or 403 stops the pass and leaves work pending. Check the tenant, endpoint audience and role, then rerun. For 429, 5xx or an unreachable partner, the items stay pending and waits grow to five minutes, or longer when the partner sends `Retry-After` as seconds or an HTTP date (up to one hour). At the five-minute cap, retries vary by up to five seconds. A pass succeeds when no pending or review items remain, regardless of how many were sent. The caller schedules each pass, so run the command again periodically. An item moves to review after 100 transient failures.
3. Within an authorized console compare both identifiers and the Encounter subject. If either conflicts, leave the item in review. If records agree or neither exists, requeue with `uv run python -m admissions --queue partner.sqlite --replay <message>` and run the delivery command again. After a long outage, `--replay-all` requeues every reviewed item, so first confirm that none needs correction. The CLI retains the queue. An unbound older queue with existing work must be reconciled before using a new file.
For a conflict, an authorized analyst runs `--inspect <message>` to compare the stored messages, then corrects the source feed and sends the corrected admission under a new message ID. The output contains identifiers, so do not redirect it to logs or tickets. The saved conflict stays in the report as a record.

4. For a mapping regression pause intake, preserve the database and revert to the previous mapping. Reconcile previously accepted resources with the partner before any correction.

## Upgrade and recovery

Upgrading adds tables for received and conflicting messages. Admissions accepted earlier have no stored message, so their retries are compared by ID, patient and visit only.

The sample expects MSH-11 to be exactly `P` even for synthetic fixtures. Route training and debugging feeds to separate environments upstream. Before reusing an older queue, reconcile any mixed-mode history against the source feed. The queue does not retain the original processing ID.

A malformed compressed acknowledgment leaves the remote outcome unknown. The dispatcher records one attempt, marks that admission for review and continues with the next eligible item. Follow the reconciliation steps above before replay.

## What changes in production?

| Azure Well-Architected pillar | Operational design |
| --- | --- |
| Reliability | Replace local storage with a replicated database and leased outbox. Test recovery after commit and before ACK. |
| Security | A forged facility ID could link the wrong person. Authenticate partners and partition identifiers by trusted connection. Use private connectivity, managed identity, encrypted storage and access auditing. |
| Operational excellence | Alert on oldest pending age, rejection and review counts. Keep payloads and stable identifiers out of logs. |
| Performance efficiency | Default batch size is 50. Measure partner latency, pace retries with jitter and preserve visit ordering when scaling. |
| Cost optimization | At 1,000 new visits per day, budget 30,000 monthly transaction requests and up to 60,000 resource creates before retries. Price service hours, throughput, storage, backups and logs separately. |

## Clean up

In the same shell and checkout, run `terraform -chdir=infra destroy`, inspect the resource group names, confirm removal and verify the group is gone. Remove any separately created registrations, grants or images. Retain state until cleanup succeeds. Treat state and saved plans as sensitive. Use encrypted remote state with restricted access and locking before sharing an environment.
