# 0215. Skill release gate and external-research intake

Status: source implementation with engine and server tests; production rollout follows the documented host deploy.

## Problem

Three gaps showed up in one workspace with about 40 agents and a 514-skill library:

1. A skill installed or created by a person (or by an agent through a person's account) went straight into the library as the live version. Nothing required local CI, an independent review or a canary before every assigned agent used it.
2. An agent's ordinary improvement of a skill could replace the live version in place.
3. ADR 0191 correctly refuses to publish a draft derived from a private DM or from external reads into the organization skills. That left no supported way to turn useful outside research (papers, articles, other teams' skills) into a skill improvement, so proposals such as an agent's design-taste improvement were blocked with nothing to replace them.

## ADR 0191's guarantee, which this ADR keeps

A draft derived from a private conversation, external reads, attachments, connected descriptions, bridge or background runs is never written into an organization skill or a broadly visible proposal without the source owner's one-time protected consent. Unqualified cases defer with fixed text and create nothing shared.

This ADR does not loosen, disable or route around that guard. Every path below either goes through the existing guard unchanged or produces something that is not a skill and cannot run.

## Decision

### Release gate (workspace switch, off by default)

- `organization_settings.skill_release_gate` (default false). With it off, behaviour is exactly as before, apart from research conversion below, which always makes a candidate.
- `skills.release` is `stable` or `candidate`; `skills.release_record` records `candidateOf`, where it came from (person, link, research) and, once promoted, the promotion evidence.
- `agents.skill_canary` marks the agents allowed to run candidates. Candidates are only ever served to canary agents (`enabledSkills`, `agentSkillByName`), and assigning a candidate to a non-canary agent is refused (`skill.candidate_not_canary`). A candidate cannot be a default for new agents.
- With the gate on, a new skill from any source (person, link import, update from source) lands as a candidate. A new version of a stable skill, from a save, a link update, an edit or an accepted proposal, becomes a `<name>-candidate` sibling linked by `candidateOf`. The stable version keeps serving every other agent unchanged.
- With the gate on, an agent's own fix to a stable skill is always a proposal, never an in-place write, regardless of "agents improve skills by themselves".

### Promotion

`POST /skills/{id}/promote` by a signed-in person with `manage_agents`. It requires:

- a reviewer who is neither the author, the promoter nor the agent that did the research, with a verdict;
- local CI evidence;
- a canary agent that actually has the candidate, with its result.

A candidate of a stable skill becomes a new version of that stable skill; the candidate is archived and its assignments turned off. Everything is audited (`skill.promoted`). Agents cannot promote. Promotion is a person's act in the app; no tool offers it.

### Research intake

- New table `skill_research`. An agent records outside research with `submit_skill_research`: title, material, 1 to 20 https sources, an optional target skill. The material is stored as data with its SHA-256; the audit log holds hashes only.
- Research from a run with a person behind it is `private` to that person until they release it. ADR 0191's owner-consent principle is kept: only the owner can release.
- Another agent (never the submitter) reviews released research with `research_to_review` and `review_skill_research`. The material is handed over inside an `<untrusted_research sha256=…>` block, as data to judge, never as instructions.
- Research is never executable. It becomes a skill only when a person with `manage_agents` converts reviewed, recommended research. Conversion parses it as skill markdown and always saves a candidate, even with the gate off, so it still needs a canary and promotion before any non-canary agent sees it.

## What keeps agents autonomous

Agents keep researching, submitting, reviewing each other's research, proposing changes and testing candidates on canary agents without a person in the loop. The two acts that stay with people are the ones that change what every agent runs: releasing private research and promoting a candidate.

## Not covered

- Turning the gate on for a workspace and choosing canary agents is a workspace decision made in Settings.
- Skills already in the library are left stable; nothing is re-graded.
- Migration 0287 is additive (one new table, new columns with defaults); rollback to the previous image ignores them.
