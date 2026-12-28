# 001 · Schedule admission retries by eligibility time

## Context

A recovering partner can receive a continuous stream of new admissions. Ordering by attempt count lets new work overtake the backlog indefinitely. The same visit number may also exist at a different facility.

## Decision

Validate entire source identifiers against the agreed NORTH profile before extracting values. Bind each CLI queue to a single origin. Save the intake timestamp and earliest eligible dispatch time. Order eligible work by that time and then insertion order. After transient failures, double the wait from one second up to five minutes and honor a longer `Retry-After` of up to one hour. At the cap, spread retries over 295 to 300 seconds. Apply the partner minimum after jitter. The hundredth failure requires review, which is about 7.7 hours of outage for a dispatcher that runs whenever work is eligible.

A 401 or 403 describes the connection, not the admission. Stop the pass and leave the refused item pending without counting an attempt. Earlier completed items retain their outcomes.

A conditional create that matches an existing Encounter returns success and ignores the submitted body. Read the Patient and Encounter back by identifier and mark the admission sent only when each search yields one matching resource with the expected identifier and no next page. The subject must match the relative Patient reference or its absolute URL under the configured FHIR base. Send ambiguous or unsupported references to review.

A remote commit and a local acknowledgment cannot be one SQLite transaction. Send both conditional creates together and repeat them with stable identifiers when the response is lost. The simulator models both conditional creates and the two identifier searches.

Validate the processing ID before deduplication so a training message cannot reserve a production control ID. A decoding failure can follow a successful partner commit. Isolate that admission for manual reconciliation while the rest of the batch continues.

Keep each accepted message as received, and save a conflicting one before rejecting it, so an analyst can compare the two. Ignore only MSH-7 when comparing, since a sender may restamp a retransmission. Record the message ID in `meta.source` on new FHIR resources. A matched conditional create leaves the existing source unchanged.

Reserve a rejected message ID in the same transaction as the conflict. A correction requires a new ID. Link visit collisions to the earliest accepted admission for that visit. Keep the original eligible for delivery and treat an unchanged retransmission as a duplicate.

Only informational and warning issues may accompany a search match. An error, fatal issue or unrecognized severity sends the admission to review. Commit local inspection metadata before displaying stored messages. The OS controls file access and a database writer can modify the local audit.

A result references a Patient and Encounter the partner has confirmed. It stays pending until the admission for the same patient and visit is marked sent, then the dispatcher reads both records back and searches by order number and code. Use a conditional create for an absent Observation and a version-specific `ifMatch` update for an existing one. An exact repeat is already complete. A newer remote result, an identity mismatch or an uncertain version requires review. Only a strictly later, matching Observation with a compatible status, comparable quantity and a version ID establishes staleness. Record the version with the review and clear it on replay. A dismissal requires a justification and an atomic audit write. Keep a single dispatcher and exclusive ownership of the identifier namespace.

Order comes from the lab's report time and result status. Arrival order would let a delayed preliminary value overwrite a correction. A late older version is stored and marked superseded. A change after a final result that is not marked corrected, a status that disagrees with its report time, two versions with one report time, a reused message ID and a visit owned by another patient are all held for an analyst. Versions of one result are delivered oldest first, and a version in review blocks the ones behind it. An exact patient and visit match releases a waiting result without an analyst, which a real identity service may not allow.

## Tradeoffs

The queue now holds whole messages. In a real feed they carry patient information, so the file needs the protection and retention rules of a clinical record.

A leased queue supports multiple consumers but would obscure the single-dispatcher failure sequence. A file-backed queue can demonstrate process recovery without cloud resources. Use separate, paced workers and partner-specific retry windows before scaling.

[Architecture overview](../README.md) · [Operations](operations.md)
