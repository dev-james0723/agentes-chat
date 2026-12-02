---
name: james-cloud-compute
description: Route and execute reviewed remote CPU/GPU jobs through the existing AC Compute Hub. Use for Google Colab, cloud builds/tests, backend or Python jobs, AI/CUDA/media batches, cloud-first engineering, or reduced local Mac load. Reuse the existing provider, immutable recipe catalog and shared ledger.
---

# James Cloud Compute v1.1

Use `~/.local/bin/james-cloud-compute`. `status` and `plan` observe; `recipe` prepares a local bundle; `policy` prepares or activates an exact reviewed policy; `submit` calls the existing Hub worker. There is one executor and account ledger. An installation or a plan is not executed work.

## Route the actual workload

1. Identify task, project, required OS, sensitivity and duration. Preserve existing progress. A session-wide cloud-first request applies to later jobs and subagents; it does not migrate a running process or grant another agent native access.
2. Run `james-cloud-compute status --refresh-provider`. Distinguish provider authentication/balance from `policy_state`, `policy_reason`, `local_dispatch_enabled`, native admission and completed jobs. A missing/expired policy is a setup dependency, not evidence that Colab is unavailable.
3. For Linux builds/tests: `james-cloud-compute plan --kind build --mode cloud --sensitivity public --minutes 5 --refresh-provider`. `general`, `build`, `test` and `data` select CPU. GPU kinds require real acceleration. Exact GPU requests stay exact; fallback requires authorization.
4. Xcode, Apple frameworks, signing and interactive Mac/device verification need an authorized macOS executor. Colab is Linux. If no suitable remote executor exists, defer heavyweight local work under the owner's cloud-first instruction; never silently start it on the overloaded Mac.

## Prepare a general job

Run `james-cloud-compute recipe --spec /absolute/job-spec.json`. This creates an immutable local bundle for review; it does not upload or grant execution.

```json
{"version":1,"script":"/absolute/job.py","data_class":"public","consent_ref":null,"inputs":[{"name":"source.tar","path":"/absolute/source.tar"}],"outputs":[{"name":"build-result.json","max_bytes":1048576}],"runtimes":["CPU"],"wall_seconds":300}
```

Use actual public/generated input or specifically approved project data. Unknown/private data stays blocked. For approved private input use `data_class: approved` and the actual scoped transfer approval's digest as `consent_ref`; a fabricated digest is not consent. Review archive contents too. Exclude credentials, `.env`, personal documents, Shared Brain, unrelated repositories and Drive mounts. Never copy a whole home or repository by default.

The Python entry script runs with `/content` as its working directory. Read inputs from `Path(os.environ["JCC_INPUT_DIR"])` and write declared flat outputs under `Path(os.environ["JCC_OUTPUT_DIR"])`; these are `/content/jcc_inputs` and `/content/jcc_outputs` in the current worker. For example, `(Path(os.environ["JCC_OUTPUT_DIR"]) / "build-result.json").write_text(json.dumps(result))`. Execute programs with argv lists and `subprocess.run(..., check=True, timeout=...)`. IPython `!command` output is not a success check. Pin dependencies/tool versions. Toolchain failures remain failures.

Current bounds: 16 inputs/outputs, 100 MiB total inputs/declared outputs, 512 KiB entry script and 30–600 seconds per recipe. Return checkpoints as artifacts. Larger work needs reviewed bounded stages or a separately reviewed extension.

## Use the existing approval route

- **Native AC, direct model calls:** use workspace-scoped `compute_status`/`compute_submit`; approval binds the exact recipe digest and runtime. For recipes up to 600 seconds, verify a separately owner-reviewed `compute-hub` profile with `timeoutMs: 900000`, its pinned registry digest/profile revision and the matching connection binding. Existing shorter profiles are not upgraded automatically. Legacy computer-brain MCP bridges refuse `compute_submit` before allocation; keep status/catalog reads and use the independently authorized owner-local route for execution. Verify the deployed server/runner, connector and agent grants separately; source changes or a local policy never grant native access.
- **Owner-local:** use an active policy covering the current account, exact recipes/runtimes, CU reservation limit, expiry and dispatch mode. Prepare exact one-time jobs with `james-cloud-compute policy prepare-reviewed --account-sha256 DIGEST --recipe RECIPE_ID --runtime CPU --cap-mcu 1000 --valid-seconds 7200 --account-evidence-file /absolute/record.json`. Reuse actual account-bound evidence with its original observation date.
- Review returned draft digest, jobs, input manifest and reservation estimate. Activate only authorized concrete scope with `james-cloud-compute policy activate --policy-sha256 DIGEST --scope one-time-reviewed-jobs`. Optional `--mode reviewed` / `--scope reviewed-recipes` is a separate time/budget-bounded reusable-recipe grant, never implied by canary approval.
- Default preparation/activation refuses an existing policy. For the next reviewed workload, read and hash the current active policy, then pass `--replace-policy-sha256 OLD_DIGEST` to both `policy prepare-reviewed` and `policy activate`. Review the new digest and scope separately. Replacement archives the exact old policy under the shared worker lock, requires the same account and billing window with no held/running/unknown jobs and an idle provider, and preserves the ledger. Pending reservations still count: a completed 1 CU-reserved canary does not make that 1 CU available again. Set a newly authorized cap that covers existing reservations plus the new job; never reset the ledger to make admission pass.
- Complete independent fixes/preparation before reporting a remaining gate. Actual provider/platform refusal, missing grant or uncertain effect cannot be bypassed through raw `colab`, another account, GCP/Enterprise, another queue or weakened authorization.

## Execute and verify

Run `james-cloud-compute submit --job-id EXACT_JOB_DIGEST --runtime CPU --recipe RECIPE_ID`. Inspect with `james-cloud-compute job --job-id EXACT_JOB_DIGEST`. Keep the same identity. An uncertain effect requires reviewed `reconcile --job-id EXACT_JOB_DIGEST`, never a new ID or blind retry.

The worker verifies actual remote runtime before source transfer, input/script hashes, bounded execution, downloaded output hashes and exact-session cleanup. CPU requires Linux evidence without CUDA; GPU requires requested hardware. CLI success requires both `result_verified` and `cleanup_verified`.

Report job ID, observed runtime, build/test result, artifact checksums and cleanup. Reservations and balance are not a provider-enforced CU cap or exact job cost. `settlement_pending` means cost reconciliation is pending even when computation/cleanup passed. No new purchase, auto-recharge, paid fallback or unapproved data transfer.

## Installation and freshness

Use the tested source's `install_observer.py` for managed updates. It verifies the previous release, stages an immutable package, switches verified links/launcher and retains rollback. The observer remains read-only. Installation does not activate policies or native grants. Re-read the skill at a supported session checkpoint; do not interrupt agents or claim hot reload.
