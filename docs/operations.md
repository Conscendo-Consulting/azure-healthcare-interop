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
uv run python -m admissions --fhir "$(terraform -chdir=infra output -raw fhir_origin)"
```

Allow time for role propagation. Run twice and search the service by the two identifier systems shown in [mapping.py](../admissions/mapping.py). Verify one Patient and one Encounter linked to that Patient. Inspect the service's [transaction capabilities](https://learn.microsoft.com/azure/healthcare-apis/fhir/rest-api-capabilities) before using another implementation.

## Reconciliation

1. Stop the single dispatcher. Inspect aggregate counts and queue age. Never paste messages or identifiers into incident tickets.
2. For 401 or 403, check the tenant, endpoint audience and role. For 429 or 5xx, wait for the partner's retry interval. The caller schedules each pass. Three transient failures move an item to review.
3. Within an authorized console compare both identifiers and the Encounter subject. If either conflicts, leave the item in review. If records agree or neither exists, call `replay(db, message)` and then `dispatch(db, send)` with the same durable connection. Verify both response entries before resuming. The CLI discards its queue on exit.
4. For a mapping regression pause intake, preserve the database and revert to the previous mapping. Reconcile previously accepted resources with the partner before any correction.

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
