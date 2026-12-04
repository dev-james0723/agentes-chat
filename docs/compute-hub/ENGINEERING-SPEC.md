# Engineering specification — foundation design

This is the original phased design. Current behavior is defined by [Reviewed CPU cloud compute](../adr/reviewed-cpu-cloud-compute.md); current verification is in the [general dispatch repair report](general-dispatch-repair-2026-12-02.md).

Base: dev-james0723/agentes-chat main 6cda5a656c819c36c100e3314eb47e89b5c64740. Existing older Colab remote MCP branch 0bb543032 is not merged into this base. Do not duplicate or silently merge it.

## Verified interfaces
Official googlecolab/google-colab-cli v0.8.0; upstream HEAD 7eb7a5a748961a1baa0dd1bd035900687cf9595b. CLI usage prints account aggregate balance, usage rate and assignment count. It cannot establish grant provenance, per-job cost or a provider-enforced maximum. Official FAQ documents fallback to free tier when CU exhausted. Never invoke pay, mount Drive, mint VM cloud credentials or upload repository/private files through this provider. Keep OAuth tokens exclusively with the CLI/keyring.

Use existing apps/server/runner/host-mcp.ts and packages/engine/src/connectors/host-mcp.ts, not a new unrestricted remote shell. Existing routes in apps/server/src/routes/app/connectors-custom.ts already require manage_connectors and explicitly create no grants. A local profile must use canonical pinned Python executable, -I, pinned script outside empty cwd, owner-private registry, explicit org/machine/agent/tool mapping and hash. Do not edit production runner or registry until approval. Existing host MCP dispatch identity/unknown-effect reconciliation stays intact.

## Initial implementation
scripts/compute-hub/compute_hub.py: read-only stdio compute_status with sanitized output, strict v0.8.0 parser. No caller-controlled path, arguments, OAuth, uploads, billing or execution tool. SQLite local admission prototype uses integer milli-CU, BEGIN IMMEDIATE, scoped reservations and stale-evidence/unknown-effect fencing. It is not connected to production dispatch. Artifact verification rejects nonregular files, symlinks, path traversal, size/hash mismatches. Recovery classification only permits a single retry before known allocation, never unknown effects. tests cover these components and real local stdio lookup.

## Original integration plan
1. Implement account-bound trustworthy policy/evidence issuer: observed plan, current balance, expiry/grant policy, account fingerprint, no paid fallback and conservative reserve. Never treat user-supplied data or CLI aggregate alone as verified billing policy. Any unknown account/session/billing state blocks autonomous allocation.
2. Native compute job registry: org/agent/run/routine identity and idempotency key, provider job/session ID, immutable approved recipe and input manifest, per-job budget/deadline, states admitted/claimed/allocated/running/cleanup/unknown/settlement_pending/completed. Transactional one-time dispatch claim, account-wide concurrency across windows, durable crash recovery and reconciliation. No implicit retry after possible effects. Never stop human/foreign sessions. Persist no runtime credentials.
3. Job worker uses fixed owner-reviewed argv; validate hardware allowlist and public recipe before allocating, bounded wall-clock/no-output timeout, isolate CLI session state, persist ownership before dispatch, finally reconcile exact named session and retain reservation on unknown. Verify actual GPU, result hash, size and cleanup before success. Account-global usage cannot settle an individual job exactly when other workloads overlap; retain conservative reservations until trusted settlement. Only approved scoped artifacts transfer; no shell injection/Drive mounting. Store outputs on verified external SSD in private per-job directories, with atomic promotion and hashes.
4. Native engine tool gateway and routines use existing grants/approval and task identity; no independent queue or permissive universal grant. A dashboard reads permission-scoped status/job receipts using authenticated API; pending/blocked/stale states are first class, monetary and CU data distinct. Do not show illustrative CU as actual.
5. Add opt-in synthetic live acceptance plus offline native engine/runner/API/UI tests. No cloud jobs in ordinary CI. Validate after auth, restart, denial, timeout, capacity exhaustion, duplicate call, malicious inputs, concurrent agent/routine requests and external jobs.
6. Roll back by disabling exact profile/feature flag and releasing only observed owned sessions. Leave other agents, existing connector and production unchanged.

## Sources
- https://github.com/googlecolab/google-colab-cli
- https://github.com/googlecolab/google-colab-cli/tree/7eb7a5a748961a1baa0dd1bd035900687cf9595b/skills/colab-operator
- https://research.google.com/colaboratory/faq.html
- docs/adr/0179-owner-reviewed-host-mcp-launches.md

## Boundaries
Read-only candidate is NOT a production provider or full compute scheduler. No claim of hard cost cap until provider/account evidence and cleanup controls are verified.
