# Hybrid Agent Execution v2

## Goal and boundary

Add bounded Antigravity agent work and selective context transfer to James Cloud Compute without a second dispatcher. The installed v1.1 script/CPU/GPU workflow remains the execution foundation. A new preparation command produces ordinary immutable reviewed recipes; existing account checks, exact recipe/runtime approvals, shared ledger, reservation retention, replay prevention and cleanup stay authoritative.

This upgrade has two independently reported outcomes: an installed and verified software release, and an observed remote capability/task result. Tests and installation cannot prove remote authentication, isolation, provider quota or a live native AC grant. A diagnostic job that reports a prerequisite failure is useful evidence, not successful agent work.

## Interface and behavior

`plan --kind repair|experiment` selects the Antigravity engine automatically. Existing build, test, data and acceleration kinds retain script execution unless `--execution agent` explicitly requests it. `--execution script` overrides automatic engine selection. `--requires-macos` prevents a Linux cloud recommendation. Planning never allocates, invokes a model or asserts engine readiness.

The initial agent worker supports CPU only. Its outer sandbox replaces the runtime device tree, so unreviewed GPU passthrough must not be inferred from the Hub's pre-upload GPU check. Agent recipes reject every runtime list except `["CPU"]`, and cloud plans for GPU workloads with the agent engine are blocked explicitly. Existing script GPU workloads remain supported. The outer boundary establishes write isolation, not runtime filesystem confidentiality; native HOME remains readable/read-only.

`capabilities` reads only local `colab version`, `agy --version` and `agy --help`. It reports the existing reviewed CLI version (0.8.0), supported flags and unverified remote/authentication status. It exposes the official hosted MCP endpoint for reference but does not configure an unauthenticated connection or bypass the existing worker.

`agent --spec PATH` delegates to `agent_recipe.prepare_agent(spec, catalog)`. The exact spec includes version=1, operation=probe|execute, data_class=public|approved, consent_ref, prompt, context[{path,target}], outputs[{name,max_bytes,optional sha256}], runtimes and wall_seconds; optional model selects an explicitly requested model without paid fallback. Context lists only exact regular files. Hashes bind each source to a deterministic target. `AGENTS.md` and `.agents/skills/NAME/SKILL.md` are supported. Traversal, aliases/symlinks, duplicate targets, secret paths, reserved worker/config/output names and excessive bytes fail before upload. Approved data requires its real transfer consent reference.

The remote worker uses the existing JCC input/output paths, reconstructs a job workspace from verified bytes and emits a bounded `agent-receipt.json`. Probe mode uses CLI version/help, the native no-generation `/usage` check and an actual isolation probe; it never claims task execution. Execute mode requires supported flags, native runtime auth, effective sandboxing, bounded subprocess execution and declared outputs. Structured `SUCCESS` plus output validation is required; exit zero or agent prose alone is insufficient. Optional expected output hashes provide exact canary validation. Missing prerequisites do not cause automatic installs, secret copying, API billing or another account/provider.

## Constraints

A valid read-only probe preserves partial capability observations when the bounded native `/usage` command times out. Its downloadable receipt states `usage_probe_timeout`, authentication/quota unknown, `probe_completed: false` and `agent_execution_verified: false`. A transport success means the diagnostic artifact was delivered. Execute mode, invalid input, an overall deadline or an oversized response still fails closed.

- Python standard library only for local preparation/routing; no new package dependency or model service.
- One existing account, ledger and executor; no raw prompt/native execution tool or independent queue.
- Preserve 16-file/100 MiB input and output ceilings, 512 KiB entry script and 30–600 second recipe wall bounds; the generated worker may impose tighter context/headroom limits.
- Antigravity recipes are CPU-only; source context is at most 15 files, 4 MiB per file and 16 MiB total.
- No purchase, recharge, API-key fallback, copied Mac authentication, whole repository/home upload or implicit Shared Brain transfer.
- Preserve unknown/settlement-pending obligations and original account evidence on policy replacement.
- Install immutable releases atomically with exact manifest verification, retain the v1.1 release and support rollback.
- Use the existing sanitized integration worktree, preserve unrelated changes, commit only scoped files and perform local verification; do not run GitHub Actions or bypass repository gates.

## Acceptance

1. Original 125 Python tests remain green; focused new tests cover routing, diagnostics, context validation, process bounds, output semantics and v1.1 migration/rollback.
2. Independent code review is against the actual candidate and resolves material findings before installation.
3. Installed launcher, managed skill links, complete release manifest and observer executable are read back from the target Mac. Repeat install is unchanged; policy is not activated by installation.
4. A separately reviewed public CPU probe uses current existing-CU authorization and exact job identity. Actual remote capability and exact runtime cleanup are reported. A live agent canary runs only if its actual prerequisites hold; no fixture satisfies this condition.
5. Source and skill changes are persisted through their existing git routes. Native deployment/PR merge is reported only if observed; required platform checks remain real gates.

## Official contracts consulted

- [Google Colab announcement](https://medium.com/google-colab/antigravity-cli-now-works-in-google-colab-f72fc4d45d52)
- [Official Colab CLI](https://github.com/googlecolab/google-colab-cli)
- [Colab MCP endpoint and tools](https://developers.google.com/colab/api/reference/mcp)
- [Colab execute_code semantics](https://developers.google.com/colab/api/reference/mcp/tools_list/execute_code)
- [Antigravity headless mode](https://antigravity.google/docs/cli/headless/)
- [Antigravity sandbox](https://antigravity.google/docs/sandbox/)

The hosted MCP execute_code ID reattaches an outstanding call, but reusing it after a result can execute again. Its timeout does not stop code. Therefore this release keeps the existing durable Hub replay/cleanup controls and does not introduce a raw MCP fallback.
