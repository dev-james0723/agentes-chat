# Reviewed CPU cloud compute

Date: 2026-12-02

Status: implemented; public CPU execution and managed installation verified;
native deployment and project acceptance remain separate gates.

## Context

The existing Compute Hub already has a reviewed-recipe catalog, bounded transfers,
an account ledger and exact native approvals. Its runtime contracts require a
GPU, so ordinary Linux builds cannot use that execution path. The installed
observer can also lag behind the source: its original installer rejects an
otherwise valid older release when the target release changes.

## Decision

Extend the existing Hub with explicit CPU execution. Keep one worker, one account
ledger and the existing approval boundaries. Do not add a parallel dispatcher.

- CPU allocation omits the Colab GPU flag. Before transferring recipe content,
  verify Linux, architecture, positive CPU/memory measurements and absence of GPU
  devices. CPU execution does not import torch or require CUDA.
- Preserve the legacy API fields named `gpu` and `gpus` for compatibility. CPU is
  an explicit value permitted by version 3 policies and reviewed recipes; it is
  not permitted for the GPU smoke recipe or implicitly added to older policies.
- Native approval binds the complete recipe digest and exact runtime. The engine
  and runner validate CPU consistently. Owner-local policy does not confer
  native connector, workspace or agent grants.
- Prepare immutable local bundles from explicit source files. Bind code, inputs,
  declared outputs, runtime choices and execution deadline into the manifest
  digest. Preparation does not upload data or authorize execution.
- Pass input/output locations through `JCC_INPUT_DIR` and `JCC_OUTPUT_DIR`.
  Recipes run subprocesses with explicit argument lists, checked exit status and
  deadlines. Verify returned artifact size and SHA-256 before publication.

Provider authentication, balance, active policy, admission and job completion are
different states. Preserve their individual diagnostics. A submit command succeeds
only when both result verification and exact-session cleanup succeed. Unmeasured
usage remains reserved as `settlement_pending`; it is not reported as free or as
a provider-enforced spending cap.

## Installation and recovery

The v1.1 installer verifies the previous managed release and its links, launcher
and observer configuration. It stages a complete immutable package, records its
manifest, switches managed paths and retains the previous release for explicit
rollback. A journal supports recovery from process interruption. Unknown edits
are preserved for reconciliation; power-loss durability is not claimed.

Installation does not activate dispatch, change credentials or reload the
observer. Observer reload and native deployment require their own verification.

An expired policy may be loaded in inspection/cleanup-only mode for an existing
owned job. This retains structural, account and binary pins, requires the existing
ledger, and cannot submit or replay work. Cleanup does not renew the policy or
turn a failed computation into a successful result.

For a subsequent reviewed workload, policy preparation and activation may name
the exact current policy digest with `--replace-policy-sha256`. Replacement takes
the shared worker lock, requires an idle same-account provider and no held,
running or unknown ledger jobs, preserves the billing window, and archives the
old bytes before an atomic switch. Existing consumption and unresolved
reservations count against the new cap. A stale digest or insufficient cap is
rejected; default activation still refuses an existing active policy.

## Bounds and consequences

Each recipe permits at most 16 inputs and 16 outputs, 100 MiB aggregate input
bytes, 100 MiB aggregate declared output bytes, a 512 KiB entry script and a
30–600 second execution deadline. Longer work needs independently reviewed
bounded stages or a separately reviewed extension.

### Native timeouts and caller boundary

Direct native model calls and their cross-replica machine requests have a
separate bounded transport contract. Only the exact approved `compute_submit`
call on the `compute-hub` profile can use a profile `timeoutMs` up to `900000`.
Existing shorter profiles keep their configured timeout. Increasing it requires
the owner to review and pin the new registry digest and profile revision, then
update the matching connection binding; this change does not update a live
profile or confer an agent grant.

The worker's allocation, bootstrap, execution, up to 16 input uploads and up to
16 output downloads share the manifest's remaining-time budget of at most
600 seconds. Their individual transfer limits do not add independent 600-second
windows. Two three-command preflights have subprocess budgets of 48 seconds in
total; exact-session cleanup has a budget of 44 seconds. The 900-second call
ceiling leaves headroom beyond those 692 seconds for local staging, hashing,
ledger writes and response handling. It is a cancellation ceiling, not a promise
that an overloaded filesystem will complete within it.

Initialization, catalogs, status and every other MCP tool remain capped at
120 seconds, or the owner's lower profile limit. The outer compute RPC budget
is `1025000` ms: 120 seconds for cold initialization, 900 seconds for the call,
and 5 seconds for its reply. The same deadline is derived from the authenticated
serialized request on the owning replica; the remote caller retains its existing
10-second reply grace. Direct RPC records are retained for 60 minutes.

Legacy computer-brain MCP bridges have shorter independent adapter deadlines
and duplicate-record retention. They do not yet have a trusted per-tool wait
contract, so `compute_submit` is hidden and refused before allocation when the
trusted tool context identifies a bridge call. This also rejects a cached tool
invocation. Catalog and status reads remain available. The owner-local reviewed
CLI route is independent of that bridge and retains the bounded recipe contract.
Timeouts or cancellation after dispatch preserve unknown-effect fencing and do
not grant a retry.

Colab executes Linux workloads. Xcode, Apple frameworks, signing and native Mac
or device interaction require an appropriate authorized executor. No silent
heavyweight local fallback is introduced. Private transfers require actual scoped
approval; a syntactically valid consent digest is not proof of consent. No new
purchase, automatic recharge, Drive mounting or paid provider substitution is
enabled.

Fixture tests establish contract and failure behavior. Real allocation, artifact
retrieval, cleanup, installed-agent discovery and native deployment remain
independently evidenced acceptance requirements.
