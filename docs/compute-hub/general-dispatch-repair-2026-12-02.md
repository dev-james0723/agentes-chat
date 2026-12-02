# General dispatch repair — 2026-12-02

Original repair baseline: `d56f9f5bd3943819e53a57b048c18d0ae93b5553`.

Verified integration source: `d25921ef9e87e11f8445f6e892827f48b6c094f1`.

This report records the repaired source, verified managed installation and an
actual public-project production build on Colab CPU, together with independent
tests, typechecks and lint. Required GitHub checks, native deployment and the
intended project's own acceptance remain separate gates.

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
and subsequent independent Colab typechecking/build results are recorded below.
Required GitHub checks and deployment acceptance remain separate gates.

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

Earlier managed package digest:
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

The final instruction package, bound to public native source
`8bd353439f94bdb18377d35c2ec89531f2390a66`, has digest
`54839cf9028226ab1b05fa38f77fed14443cdce6518482cdf209bef12a8e6196`.
Its Skill document matches SHA-256
`4af53a0e35a9b4236cc3e8f85a2eb582195a91ed803a8c714345c182675699c7`.
All eight package files, five managed links, the launcher and observer were
verified against that release. A post-reload read-only observer execution
completed with exit 0. The previous release is retained. This instruction
update does not deploy the native service, change a timeout profile or grant
an agent execution authority.

## Independent Colab verification

The first integrated verification ran public source
`8bd353439f94bdb18377d35c2ec89531f2390a66` on Colab. The worker verified the
returned artifact and exact-session cleanup, but the artifact reported
`all_passed: false`. Transport success is not a successful build. The verification
report matched SHA-256
`baf84ef5d5d02c17f362ea1425f75c85c713344b3e482d32bf99d790e8dce40a`.

| Check | Observed result |
| --- | --- |
| Native server/web tests | 9 passed, 84 assertions; 51.34 seconds test runtime. |
| Direct/cross-replica deadline and cancellation tests | 6 passed, 31 assertions; 11.86 seconds test runtime. |
| Python suite | 125 passed, no failures; 3.935 seconds test runtime. |
| Boundary checks | Passed. |
| Desktop, mobile, adapters, client, config, db and engine typechecks | Passed. |
| Server typecheck | Failed on the new fixture's generic request narrowing. |
| Full lint | Exceeded its 50-second verification step limit. |
| Web typecheck | Exceeded its 95-second verification step limit. |
| Production build | Did not start before the verification script's overall 480-second budget expired. |

The fixture typing defect was fixed in
`d25921ef9e87e11f8445f6e892827f48b6c094f1`. That commit changes only a test's
local type view and type import; production code, the Python worker and the
installed Skill document remain byte-identical to the previously tested source.
Independent source review and focused Biome checks passed for the fix. The first
report is not evidence that corrected server typechecking, full lint, web
typechecking or the production build passed; their follow-up results are recorded
separately below.

### Production build follow-up

A separate Colab CPU job ran the actual root production-build command at
`d25921ef9e87e11f8445f6e892827f48b6c094f1`. This phase reported
`all_passed: true` with all 10 phase checks passing. The root build completed in
216.011 seconds; the whole verification script took 263.343 seconds. The observed
runtime was Linux x86_64 with 2 CPUs and 13,286,932 KiB of memory. No tracked source
drift was found.

The phase verified the actual generated output files on the remote runtime and
recorded their streaming SHA-256 values:

| Remote build output | Bytes | SHA-256 |
| --- | ---: | --- |
| `apps/web/dist/index.html` | 19,012 | `3c817d0d45c9e0454a40b4e7214b6b843f67eab7cc2b1d87191e6550d34b24b9` |
| `apps/server/dist/main.js` | 38,170,706 | `4367dd816d18282e06207788714c0a4b54e8c14d04adabff326e920817fa7542` |

The returned verification report matched SHA-256
`e496708dd176202a94150e42183b41ff28ea3672afc6d71cd04109ddfb2ac753`;
its bounded log matched
`d03874b4c5b6659e4c75cbebf96fa2e63ef4e4a0c3754b8be428e9c9a62ab6b1`.
The worker verified the returned result and exact-session cleanup. The job remains
`settlement_pending`; successful cleanup does not establish a final measured
charge. This is proof of the public AC source's actual production build on Colab,
not a production deployment or a private-project upload. The other independent
validation phases and required GitHub gates are recorded separately.

### Web typecheck and full lint follow-up

A second bounded phase at the same `d25921ef9e87e11f8445f6e892827f48b6c094f1`
source reported `all_passed: true`, with all 11 phase checks passing. Web
typechecking completed in 154.048 seconds. Full lint completed with exit 0 in
76.218 seconds and checked 4,924 files. It reported 610 warnings and 59 informational
diagnostics, with no automatic fixes. This is not a zero-warning lint result, and
these diagnostics have not all been classified as pre-existing.

No tracked source drift was found. The verification script completed in
285.386 seconds; the returned result and exact-session cleanup were verified.
The job remains `settlement_pending`. Its report matched SHA-256
`85ca480dcf9804e36ef236a4811e478c8dd6fd8efba7931c535f63c176dea97b`,
and its bounded log matched
`fa2ac0752e81b566701371a7923da9581aa514c762ff0f0973c511ff858acd87`.
Corrected server/package typechecking and reruns of both native suites completed
in the subsequent bounded phase at the same source revision.

### Corrected server/package and native follow-up

The final bounded phase at `d25921ef9e87e11f8445f6e892827f48b6c094f1` reported
`all_passed: true`, with all 18 phase checks passing. The script completed in
182.277 seconds. The corrected server typecheck passed; the six other package
typechecks in this phase passed as well:

| Typecheck | Seconds |
| --- | ---: |
| Server | 59.136 |
| i18n | 5.840 |
| Modules | 7.621 |
| Providers | 1.127 |
| Setup | 0.614 |
| Tokens | 0.463 |
| UI | 5.749 |

Both focused native suites were rerun on this exact revision: 9 server/web tests
passed with 84 assertions in 50.77 seconds, and 6 deadline/cancellation tests passed
with 31 assertions in 10.97 seconds. The latter run filtered out 63 other tests;
it is not a claim that the whole machine test suite ran.

No tracked source drift was found. The returned result and exact-session cleanup
were verified. The report matched SHA-256
`1eb76189d7a6e4202dbd936235cdf452358a5116207493460f9f25f6425fa15d`,
and the bounded log matched
`25fd7236e858c36a5dc64bfc3cac044f7f2cecaede5883bed3b43ddd1e9dda15`.
The job remains `settlement_pending`.

### Combined independent result

The three follow-up phases establish the actual production build, full lint, web
typechecking, corrected server/package typechecking and 15 focused native tests
at `d25921ef9e87e11f8445f6e892827f48b6c094f1`. Together with the first run, all 15
workspace typechecks are covered: seven passed at `8bd353439f94bdb18377d35c2ec89531f2390a66`
and eight at the final code revision. The intervening commit changes only the
server test fixture's type view; the other workspaces, Python worker and Skill
bytes are unchanged. The first run's 125 Python tests and boundary checks remain
separately identified above; they were not falsely counted as rerun in every phase.

A subsequent read-only observation found no active provider assignments or local
jobs. Unmeasured usage remains reserved for settlement; these receipts do not
establish a measured final cost or free execution. All heavy validation ran on
Colab; the local machine performed bounded control, review and metadata work.

## Remaining acceptance

The following live gates remain separate at this checkpoint:

1. Verify the deployed native server/runner, connector binding and agent grants;
   an installed skill does not prove a running agent has reloaded its instructions.
2. Complete the integrated branch's cloud CI and deployment acceptance.
3. Validate any other or private project, including its transfer, build and
   platform requirements, independently. The verified full public AC build does
   not authorize private source uploads or establish another project's compatibility.

The required GitHub Actions checks have not executed successfully for the clean
integration PR. No typecheck, build or test pass is inferred from failed or
skipped checks. The independent Colab results above provide additional evidence,
but they cannot replace or fabricate the required GitHub check results.
The PR remains a draft pending the required gates.

The installer retains old releases and supports `--rollback` with an exact
managed release name. It reports when the observer needs reloading and never
performs that reload or policy activation itself. Journal recovery covers process
interruption; a machine power-loss guarantee is outside this implementation.
