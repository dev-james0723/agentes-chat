# General dispatch repair — 2026-12-02

Baseline: `d56f9f5bd3943819e53a57b048c18d0ae93b5553`.

This checkpoint records a repaired source candidate, verified Mac installation
and an actual public Colab CPU build. Native deployment and project-specific
acceptance remain separate from these observations.

## Changes

| Area | Resulting behavior |
| --- | --- |
| Workload routing | Linux `general`, `build`, `test` and `data` jobs select explicit CPU. Exact GPU requests retain their hardware requirement. |
| Recipes | `recipe --spec` prepares a local immutable bundle with content hashes, declared outputs, runtime choices and deadline. It does not dispatch. |
| Policy setup | `policy prepare-reviewed` produces a reviewable draft for exact jobs or an explicitly selected bounded reusable-recipe scope. Activation binds the exact draft digest and scope. A subsequent policy requires the exact old digest, idle verification and retained ledger accounting. |
| Execution | `submit` uses the existing Hub worker, policy and ledger. CPU is validated before content transfer; subprocess failures remain failures. |
| Native integration | Engine and runner accept reviewed CPU recipes and bind approval to the exact recipe/runtime pair. The status API and client agree on CPU and all supported GPUs. CPU remains invalid for `gpu-smoke`. |
| Diagnostics | Provider balance, policy state/reason, local dispatch, native admission and completed jobs are reported separately. |
| Installation | The v1.1 installer updates verified three-file/four-file historical releases and complete manifested packages, retains rollback, and rejects drift or unrelated files. |
| Recovery | `job` and exact-job `reconcile` can use an expired policy in inspection/cleanup-only mode, without renewing execution authority. |

The native timeout follow-up permits a separately reviewed `compute-hub` profile
to use a 900-second call timeout for direct native model execution. Its cold-start
RPC budget is 1,025 seconds and is preserved across replicas; ordinary MCP calls,
catalogs, status and initialization retain their 120-second ceiling. Existing
profiles are not upgraded automatically. The exact derivation and required owner
review are recorded in [the architecture decision](../adr/reviewed-cpu-cloud-compute.md).

Legacy computer-brain MCP bridges have shorter independent deadlines. Compute
submission through those bridges is refused before allocation, including cached
tool invocations; their catalog and status reads remain available. The verified
owner-local CLI execution route is separate. This repair does not claim that
every Claude Code/Codex bridge can hold a 600-second remote recipe call.

## Recipe contract

Entry scripts read inputs through `JCC_INPUT_DIR` and write declared flat outputs
through `JCC_OUTPUT_DIR`. Their current remote locations are `/content/jcc_inputs`
and `/content/jcc_outputs`; the script working directory is `/content`.

Use `subprocess.run(argv, check=True, timeout=...)` and pinned tool/dependency
versions. Notebook shell output alone is not evidence of a successful build.
Downloaded outputs must match their declared size and SHA-256.

Bounds remain 16 inputs, 16 outputs, 100 MiB total inputs, 100 MiB total declared
outputs, a 512 KiB entry script and 30–600 seconds per recipe. These are bounded
Linux jobs, not a persistent unrestricted build server. Native Apple builds and
device verification need an authorized macOS executor.

## Authorization retained

Existing account-bound evidence keeps its original observation date. Preparing
a draft does not manufacture provider entitlement. Activation requires the
concrete reviewed scope; reusable dispatch is not implied by a one-time canary.
Native grants remain independent of owner-local policy.

Replacement requires `--replace-policy-sha256` on both draft preparation and
activation. It holds the shared worker lock, archives the exact previous policy,
preserves the account/window and ledger, and refuses held/running/unknown jobs.
The new cap must cover retained consumption/reservations and the newly reviewed
jobs. Replacing a policy never resets usage or grants unrelated recipes.

No new compute purchase, recharge, paid fallback, credential transfer or
unapproved private upload is enabled. Recipe review must include archive contents;
path filtering is not a complete secret scanner. Reservation ceilings are local
admission controls, not provider-enforced billing caps or measured job costs.

Expired-policy recovery retains the exact owned job identity, account/binary
pins and existing ledger. It permits inspection and verified cleanup only.
Unknown effects remain fenced; cleanup cannot authorize retry or erase a failed
result. Unmeasured usage retains its settlement reservation.

## Evidence and remaining acceptance

Automated suites exercise runtime/policy validation, recipe integrity, subprocess
failure handling, artifact checks, replay protection, expired-policy recovery,
native CPU approval binding and installer rollback. Installer tests use isolated
temporary homes; CPU transport tests include a simulated remote environment.
Final suite results and the integrated revision are recorded with the release.

The repaired canonical checkout passed 125 Python tests on both Linux and the
target Mac. Eight focused native server/web tests passed with 61 assertions.
Focused formatting/lint and whitespace checks passed. The earlier server
typecheck identified a runtime-enum mismatch; the route and client were aligned,
and the integrated branch's cloud typecheck/build remains the release gate.

The first installed candidate was read back at all five managed agent paths and
its read-only observer was reloaded. A public CPU recipe subsequently executed
through the actual Colab CLI and shared Hub worker. The observed runtime was
Linux x86_64 with 2 CPUs, 13,605,810,176 bytes of memory and no GPU devices. The
recipe compiled generated C with `cc`, executed the binary, and verified output
`42`. The downloaded result matched SHA-256
`12e9bff9c421aa10a55eae94be762611d6eed97ba75ecae392bca96aaaaaf9ef`.
The worker returned both result and cleanup verification. A later same-job
submission returned the stored receipt with `replayed: true`; a fresh provider
observation showed zero active assignments and zero current usage rate.

The job remains `settlement_pending`. Its reservation is preserved; unchanged
reported balance is not evidence that execution was free. This was generated
public code with no project-input upload, and it proves the bounded CPU path,
not arbitrary GPU availability or a native Apple build.

Final managed package digest:
`98a94e93392b49f933f64932c81245e7f0745d80150fc90d0c51bd1254a98144`.
This package includes the reviewed replacement workflow and was verified at the
five managed skill paths with the observer reloaded. Actual replacement retained
the prior reservation and archived the original policy with mode `0400`. A second
public CPU recipe deliberately violated its expected result. The submit command
returned exit 2, `result_verified: false`, and `cleanup_verified: true`; its reported
failure was `missing or tampered recipe receipt`. This verifies rejection of an
unverified result and cleanup, not a detailed remote compiler-error diagnosis.
The ledger retained both receipts and 2,000 mCU of pending reservations; a fresh
provider query showed zero active assignments and zero current usage rate.

The following live gates remain separate at this checkpoint:

1. Verify the deployed native server/runner, connector binding and agent grants;
   an installed skill does not prove a running agent has reloaded its instructions.
2. Complete the integrated branch's cloud CI and deployment acceptance.
3. Validate any real project transfer and build independently. A synthetic public
   canary does not authorize private source transfer or prove a whole project.

The required GitHub Actions checks have not executed successfully for the clean
integration PR. No typecheck, build or test pass is inferred from failed or
skipped checks. An independent Colab verification can provide additional
evidence, but it cannot replace or fabricate the required GitHub check results.
The PR remains a draft pending the required gates.

The installer retains old releases and supports `--rollback` with an exact
managed release name. It reports when the observer needs reloading and never
performs that reload or policy activation itself. Journal recovery covers process
interruption; a machine power-loss guarantee is outside this implementation.
