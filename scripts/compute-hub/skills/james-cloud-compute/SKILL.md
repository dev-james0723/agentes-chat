---
name: james-cloud-compute
description: Route reviewed CPU/GPU scripts or bounded Antigravity agent jobs through the existing AC Compute Hub. Use for Colab cloud builds/tests, coding repairs, experiments, selective context/Skills transfer, AI/CUDA/media batches or reduced local Mac load. Reuse the account, immutable recipes and shared ledger.
---

# James Cloud Compute v2.0

Use `~/.local/bin/james-cloud-compute`. `status`, `plan` and `capabilities` observe; `recipe` prepares a deterministic script and `agent` prepares a bounded Antigravity job; `policy` prepares or activates an exact reviewed policy; `submit` calls the existing Hub worker. There is one executor and account ledger. An installation or a plan is not executed work.

## Route the actual workload

1. Identify task, project, required OS, sensitivity and duration. Preserve existing progress. A session-wide cloud-first request applies to later jobs and subagents; it does not migrate a running process or grant another agent native access.
2. Run `james-cloud-compute status --refresh-provider`. Distinguish provider authentication/balance from `policy_state`, `policy_reason`, `local_dispatch_enabled`, native admission and completed jobs. A missing/expired policy is a setup dependency, not evidence that Colab is unavailable.
3. For Linux builds/tests: `james-cloud-compute plan --kind build --mode cloud --sensitivity public --minutes 5 --refresh-provider`. `general`, `build`, `test` and `data` select CPU. GPU kinds require real acceleration. Exact GPU requests stay exact; fallback requires authorization.
4. Xcode, Apple frameworks, signing and interactive Mac/device verification need an authorized macOS executor. Colab is Linux. If no suitable remote executor exists, defer heavyweight local work under the owner's cloud-first instruction; never silently start it on the overloaded Mac.
5. Choose the execution engine separately from hardware. Repeatable build/test/data jobs keep the script engine. `--kind repair` or `--kind experiment` selects Antigravity in automatic mode; `--execution agent|script` explicitly chooses. `--requires-macos` prevents cloud migration. `plan` reports `engine_readiness: not_checked`; a recommendation never proves cloud authentication or isolation.

## Prepare an Antigravity job

Agent recipes currently require exactly `runtimes: ["CPU"]`. The outer sandbox creates a private device tree; GPU passthrough has not been implemented or verified. GPU/CUDA training, inference and media workloads continue through the existing script recipes. Selecting `--execution agent` cannot override this boundary.

Run `james-cloud-compute capabilities` for bounded **local** version/help evidence. It neither logs in nor invokes a model. The active transport is the reviewed official Colab CLI. The official hosted MCP endpoint is `https://colaboratory.googleapis.com/mcp`; listing it is not a connected MCP integration. Keep execution on the existing worker instead of adding raw MCP calls that bypass its ledger and approvals.

First prepare a **remote diagnostic recipe** with `james-cloud-compute agent --spec /absolute/probe.json`:

```json
{"version":1,"operation":"probe","data_class":"public","consent_ref":null,"prompt":"","context":[],"outputs":[],"runtimes":["CPU"],"wall_seconds":180}
```

Review and execute that exact recipe through the policy/submit flow below. Its `agent-receipt.json` distinguishes runtime CLI capability, native authentication and effective isolation. A successful diagnostic job may report a missing prerequisite; it always says `agent_execution_verified: false`. If the bounded `/usage` subprocess times out, the diagnostic still returns a receipt with `reason: usage_probe_timeout`, `probe_completed: false` and unknown authentication/quota. This preserves prior version/flag/sandbox observations; a model task still fails closed. No API key, local auth cache or browser profile is uploaded. `/usage` checks native runtime authentication/quota without a model-generation prompt; a timeout does not prove the user is signed out.

For an actual agent task, supply an explicit prompt and file list:

```json
{"version":1,"operation":"execute","data_class":"public","consent_ref":null,"prompt":"Use the provided instructions to write the requested result to result.txt. Verify its contents before finishing.","context":[{"path":"/absolute/public/AGENTS.md","target":"AGENTS.md"},{"path":"/absolute/public/SKILL.md","target":".agents/skills/example/SKILL.md"}],"outputs":[{"name":"result.txt","max_bytes":4096}],"runtimes":["CPU"],"wall_seconds":300}
```

Only listed files are packed and hash-pinned; their target paths reconstruct an isolated workspace. Include only the Skills and supporting files this task needs. There is no whole-workspace scan, recursive folder transfer, implicit Shared Brain upload or automatic retrieval of missing dependencies. Symlinks, path traversal, credentials and reserved output/config names are refused. `approved` still requires the actual scoped consent digest. A one-file change creates a different reviewed recipe. Optional `sha256` on an output enforces a known exact result for a canary.

The worker uses argv-based `agy -p ... --output-format json --mode auto --sandbox --print-timeout ...`, a bounded process group and tested outer write isolation. It checks actual isolation before model work; a flag alone is not evidence. Runtime root/native HOME remain readable and read-only; this is not a claim of filesystem confidentiality. CLI availability, native auth and requested model eligibility are separate prerequisites. No automatic install, subscription change, API-key fallback, pay-as-you-go activation or permission bypass is allowed. A missing prerequisite gives a specific diagnostic result; it is not grounds to weaken the worker.

Task success requires a terminal `SUCCESS` result **and** the declared files within their size/hash bounds. Exit zero, prose claiming success, a permission-denied soft failure or an unverified download cannot substitute. A verified artifact proves its bytes and the declared checks; it does not prove arbitrary semantic correctness. Include meaningful tests/checks inside the task and return their artifacts. Keep enough wall time for allocation, transfers and cleanup. Native calls additionally require the verified longer profile described below; an old short profile must not silently retry a timed-out job.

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

For agent jobs, inspect `agent-receipt.json` in the exact verified output bundle. Report diagnostic completion separately from `agent_execution_verified`, and distinguish locally simulated fixtures from a live runtime result. Failed jobs may not return partial outputs through the existing all-or-nothing transport; use the structured remote probe before executing, then reconcile the same job if transport state is uncertain.

## Installation and freshness

Use the tested source's `install_observer.py` for managed updates. It verifies the previous release, stages an immutable package, switches verified links/launcher and retains rollback. The observer remains read-only. Installation does not activate policies or native grants. Re-read the skill at a supported session checkpoint; do not interrupt agents or claim hot reload.
