# AC Compute Hub — PRD (2026-11-23)

Owner goal: one native AC compute plane, separate from the model inference plane. All explicitly permitted agents and routines can request bounded CPU/GPU work; no browser automation, extra purchases, top-ups, private uploads or unapproved production changes.

## Requirements and acceptance
| ID | Requirement | Acceptance |
|---|---|---|
| C0 | Official pinned CLI and skill; existing Google account | CLI version, skill hash, authenticated CU and sessions readback |
| C1 | Real T4 and L4 | CUDA computation, digest, exact requested GPU, named cleanup, zero active sessions; delayed CU settlement separately |
| C2 | Native provider on connected Mac | AC HostMcpManager SDK invocation and same account's fresh status; owner-reviewed immutable profile, no token transfer |
| C3 | Agents and routines share one authorization and account budget | native run/routine identity, explicit grants, cross-agent/routine contention, restart and unknown-effect tests |
| C4 | Dashboard | live status, freshness, actual vs reserved CU, known/unknown/blocked jobs, accessibility, permission states; never fake quota |
| C5 | Budget/session/artifact/recovery guards | transactional reservations, no paid fallback, exact job ownership, verified cleanup, validated atomic artifact receipt; bounded retries before effects only |
| C6 | Representative project recipes | public/synthetic workloads first; explicit manifest and data authorization for any private input |
| C7 | Release | existing CI at exact revision, independent review, owner/protected release gates, live agent/routine user-path evidence |

Non-goals: replace subscription LLM providers; unrestricted code or repo uploads; permanent Colab hosting; purchase more CU; migrate local CI to Colab.

Current behavior and verification are recorded in [Reviewed CPU cloud compute](../adr/reviewed-cpu-cloud-compute.md) and the [general dispatch repair report](general-dispatch-repair-2026-12-02.md).
