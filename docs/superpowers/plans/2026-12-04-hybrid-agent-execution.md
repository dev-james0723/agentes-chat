# Hybrid Agent Execution Implementation Plan

> **For agentic workers:** Use the established root integration writer with an isolated worker implementation and independent final review. Continue the owner's explicit execute-and-finish authorization; no repeated planning approval is needed.

**Goal:** Install and verify bounded Antigravity jobs and selective context/Skills support in the existing Compute Hub.

**Architecture:** Generate the new worker as an immutable ordinary reviewed recipe. Retain the current transport, account ledger, policy and native approval boundary; select engine separately from location/hardware. Install through the existing atomic release manager.

**Tech Stack:** Python standard library, existing Colab CLI 0.8.0, native Antigravity CLI, existing Hub and managed macOS observer.

**Spec:** `docs/compute-hub/hybrid-agent-v2-spec.md`

## Global Constraints

- One existing account, ledger and executor; no raw prompt/native execution tool or independent queue.
- No purchase, recharge, API-key fallback, copied Mac authentication, whole repository/home upload or implicit Shared Brain transfer.
- Preserve unknown/settlement-pending obligations and original account evidence on policy replacement.
- Install immutable releases atomically with exact manifest verification, retain the v1.1 release and support rollback.
- Use the existing sanitized integration worktree, preserve unrelated changes, commit only scoped files and perform local verification; do not run GitHub Actions or bypass repository gates.

## Review Focus

- Context target traversal, duplicate/file-directory collisions and symlinks: preparation fails before transfer.
- Version/help or native auth missing: sanitized diagnostic, never a false task success or raw secret output.
- Agent GPU requests: reject until device passthrough is explicitly implemented and verified; ordinary script GPU work remains supported.
- Unsupported effective sandbox and read-only native auth cache: block before model work, preserve explicit prerequisite evidence.
- Exit-zero soft denial, malformed JSON, missing/oversized output and incorrect expected hash: task success remains false.
- Existing v1.1 installation, rollback, uncertain provider effects and retained reservations: preserve exact identities and existing ledger.

## Task 1 — Routing and local capabilities

**Files:** `cloud_router.py`, new `cloud_capabilities.py`, `test_hybrid_routing.py`, `test_cloud_capabilities.py` under `scripts/compute-hub`.

**Interfaces:** `Task` adds execution=auto|script|agent and requires_macos; `decide` adds execution_engine, engine_readiness and prepare_command. `local_capabilities()` returns a sanitized read-only report.

- [x] Preserve original routing and add automatic repair/experiment engine selection and explicit overrides.
- [x] Pin local version/help observations and leave remote/authentication/isolation unverified.
- [x] Verify policy denial, private data denial and macOS requirement cannot be overridden by selecting an agent.
- [x] Run `python3 -m unittest test_cloud_router test_hybrid_routing test_cloud_capabilities test_install_observer` from the scripts directory; 47 tests passed before worker integration.

## Task 2 — Selective recipe and remote worker

**Files:** new `agent_recipe.py`, `antigravity_worker.py`, `test_agent_recipe.py`, `test_antigravity_worker.py`.

**Interfaces:** `prepare_agent(spec, catalog)` calls existing `prepare_recipe`; `main(argv)` powers `agent --spec`. Worker consumes only reviewed config/context files and returns declared artifacts plus `agent-receipt.json`.

- [ ] Write focused failure tests for the five applicable Review Focus conditions.
- [ ] Implement probe and execute operations with bounded process groups, actual isolation check and no copied credentials or API billing.
- [ ] Validate terminal status and exact output contract; distinguish probe completion from task completion.
- [ ] Run focused tests, then the complete Python suite; record simulated evidence separately from live results.

## Task 3 — Migration, independent review and delivery

**Files:** `install_observer.py`, `test_install_observer.py`, `skills/james-cloud-compute/SKILL.md`, the spec and this plan.

**Interfaces:** Existing `install(source,home,python,rollback)` includes three new runtime modules and recognizes only the exact manifested v1.1/current file sets.

- [x] Add complete v2 manifest and tests for v1.1 upgrade, retained rollback and tampered-source rejection.
- [ ] Review the immutable candidate independently; fix and retest real findings.
- [ ] Hash-guard exact transfer to the sanitized worktree, acquire its existing write lease and preserve unrelated files.
- [ ] Commit scoped source, install on M3 Max, read back release/links/launcher/observer, test idempotence and sync the owned skill using its established git mechanism.
- [ ] Prepare/activate one exact public CPU diagnostic with preserved ledger and account evidence, execute once, inspect returned capability artifact and cleanup. Run a real canary only if prerequisites hold.
- [ ] Record verified outcomes, real remaining gates, commit/sync receipts and task continuity. Do not count a passing diagnostic as completed agent work.
