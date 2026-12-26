# 001 · Schedule admission retries by eligibility time

## Context

A recovering partner can receive a continuous stream of new admissions. Ordering by attempt count lets new work overtake the backlog indefinitely. The same visit number may also exist at a different facility.

## Decision

Validate entire source identifiers against the agreed NORTH profile before extracting values. Bind each CLI queue to a single origin. Save the intake timestamp and earliest eligible dispatch time. Order eligible work by that time and then insertion order. After transient failures, double the wait from one second up to five minutes and honor a longer `Retry-After` of up to one hour. The hundredth failure requires review, which is about 7.7 hours of outage for a dispatcher that runs whenever work is eligible.

A 401 or 403 describes the connection, not the admission. Stop the pass and leave every item pending without counting an attempt.

A conditional create that matches an existing Encounter returns success and ignores the submitted body. Read the Patient and Encounter back by identifier and mark the admission sent only when the encounter refers to that patient.

A remote commit and a local acknowledgment cannot be one SQLite transaction. Send both conditional creates together and repeat them with stable identifiers when the response is lost. The local simulator models these two writes only.

Validate the processing ID before deduplication so a training message cannot reserve a production control ID. A decoding failure can follow a successful partner commit. Isolate that admission for manual reconciliation while the rest of the batch continues.

## Tradeoffs

A leased queue supports multiple consumers but would obscure the single-dispatcher failure sequence. A file-backed queue can demonstrate process recovery without cloud resources. Use separate, paced workers and partner-specific retry windows before scaling.

[Architecture overview](../README.md) · [Operations](operations.md)
